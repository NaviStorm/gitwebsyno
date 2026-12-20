"""Connexion par un annuaire ou un fournisseur d'identité : LDAP (Synology Directory Server, Active Directory,
OpenLDAP), OpenID Connect (Authentik, Keycloak, Google, Synology SSO Server…) et GitHub.

Réglages : Administration → Connexion. Python standard uniquement :
- LDAP : « simple bind » (LDAPS sur 636, ou LDAP sur 389 sur un réseau de confiance) avec le DN construit d'après un
  modèle, par exemple uid={username},cn=users,dc=nas,dc=local. Le mot de passe est vérifié par l'annuaire ;
  gitwebsyno ne le garde pas.
- OpenID Connect et GitHub : flux « authorization code » avec PKCE, état et nonce à usage unique ; l'identité vient
  du point « userinfo » du fournisseur (appel serveur à serveur en HTTPS).
Lien avec un compte gitwebsyno : identité déjà liée (table external_ids), sinon compte de même adresse e-mail
vérifiée (OIDC, GitHub) ou de même identifiant (LDAP), sinon création automatique si l'option est cochée.
Chacun peut aussi lier son compte dans Mon compte. La 2FA du compte est demandée ensuite, si elle est activée.
Le git en HTTPS n'est pas concerné (jetons, clés SSH ou connexion de git par le navigateur).
"""
import base64
import hashlib
import json
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .i18n import T
from .config import e, HTML, redirect, REQ
from .db import _db_write, db, kv_get, kv_set, now_iso, public_url
from .accounts import (
    audit, create_user, get_user, namespace_taken, note_fail, session_cookie, session_create, throttled, valid_name)
from .web import auth_page, safe_next

GITHUB = {"authorize": "https://github.com/login/oauth/authorize", "token": "https://github.com/login/oauth/access_token",
          "userinfo": "https://api.github.com/user", "emails": "https://api.github.com/user/emails", "scope": "read:user user:email"}
_states = {}
_guard = threading.Lock()
_disco = {}


# --------------------------------------------------------------------------- réglages

def settings():
    try:
        s = json.loads(kv_get("extauth") or "{}")
    except ValueError:
        s = {}
    s.setdefault("ldap", {})
    s.setdefault("oidc", {})
    s.setdefault("github", {})
    s.setdefault("autocreate", False)
    return s


def save(s):
    kv_set("extauth", json.dumps(s))


def ldap_on():
    c = settings()["ldap"]
    return bool(c.get("enabled") and c.get("host") and "{username}" in c.get("dn", ""))


def oauth_on(p):
    c = settings()[p]
    return bool(c.get("enabled") and c.get("client_id") and c.get("client_secret") and (p == "github" or c.get("issuer")))


def redirect_uri(p):
    return public_url().rstrip("/") + f"/-/oauth/callback/{p}"


# --------------------------------------------------------------------------- LDAP (simple bind)

def _ber_len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, payload):
    return bytes([tag]) + _ber_len(len(payload)) + payload


def _int(v):
    return _tlv(0x02, v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big"))


def bind_request(msgid, dn, pw):
    op = _tlv(0x60, _int(3) + _tlv(0x04, dn.encode()) + _tlv(0x80, pw.encode()))
    return _tlv(0x30, _int(msgid) + op)


def _read_tlv(buf, i):
    tag = buf[i]
    ln = buf[i + 1]
    i += 2
    if ln & 0x80:
        n = ln & 0x7f
        ln = int.from_bytes(buf[i:i + n], "big")
        i += n
    return tag, buf[i:i + ln], i + ln


def parse_bind_response(data):
    """Renvoie le resultCode (0 = succès)."""
    tag, msg, _ = _read_tlv(data, 0)
    if tag != 0x30:
        raise ValueError("LDAP")
    _t, _mid, j = _read_tlv(msg, 0)
    tag, op, _ = _read_tlv(msg, j)
    if tag != 0x61:
        raise ValueError("LDAP")
    t, code, _ = _read_tlv(op, 0)
    return int.from_bytes(code, "big")


def ldap_escape_dn(v):
    out = "".join("\\" + c if c in ',+"\\<>;=' else c for c in v)
    if out.startswith((" ", "#")):
        out = "\\" + out
    return out


def ldap_bind(username, pw, cfg=None):
    """True si l'annuaire accepte le mot de passe ; lève OSError/ValueError si l'annuaire est injoignable."""
    c = cfg or settings()["ldap"]
    if not pw:  # un bind sans mot de passe est un bind anonyme, qui « réussit » : refusé
        return False
    dn = c["dn"].replace("{username}", ldap_escape_dn(username))
    port = int(c.get("port") or (636 if c.get("tls") else 389))
    raw = socket.create_connection((c["host"], port), timeout=10)
    try:
        if c.get("tls"):
            ctx = ssl.create_default_context()
            if not c.get("verify", True):
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            raw = ctx.wrap_socket(raw, server_hostname=c["host"])
        raw.sendall(bind_request(1, dn, pw))
        data = b""
        while True:
            chunk = raw.recv(4096)
            if not chunk:
                break
            data += chunk
            try:
                if _read_tlv(data, 0)[2] <= len(data):
                    break
            except IndexError:  # réponse incomplète : on lit la suite
                continue
        return parse_bind_response(data) == 0
    finally:
        try:
            raw.close()
        except OSError:
            pass


def ldap_login(username, pw):
    """Compte gitwebsyno si l'annuaire valide le mot de passe ; None sinon."""
    username = (username or "").strip()
    if not ldap_on() or not valid_name(username):
        return None
    try:
        ok = ldap_bind(username, pw)
    except (OSError, ValueError, IndexError):
        import traceback
        traceback.print_exc()
        return None
    if not ok:
        return None
    return _account("ldap", username.lower(), {"username": username, "email": "", "name": "", "email_verified": False})


# --------------------------------------------------------------------------- OAuth / OIDC

def _http(url, data=None, headers=None, token=None):
    h = {"Accept": "application/json", "User-Agent": "gitwebsyno"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data is not None else None, headers=h)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def endpoints(p):
    if p == "github":
        return GITHUB
    issuer = settings()["oidc"]["issuer"].rstrip("/")
    hit = _disco.get(issuer)
    if hit and hit[0] > time.time():
        return hit[1]
    d = _http(issuer + "/.well-known/openid-configuration")
    ep = {"authorize": d["authorization_endpoint"], "token": d["token_endpoint"], "userinfo": d["userinfo_endpoint"],
          "scope": "openid profile email"}
    _disco[issuer] = (time.time() + 3600, ep)
    return ep


def start(p, nxt, link_uid=None):
    if p not in ("oidc", "github") or not oauth_on(p):
        return redirect("/-/login")
    c = settings()[p]
    ep = endpoints(p)
    st, verifier, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(48), secrets.token_urlsafe(16)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with _guard:
        for k in [k for k, v in _states.items() if v["exp"] < time.time()]:
            del _states[k]
        _states[st] = {"p": p, "verifier": verifier, "nonce": nonce, "next": safe_next(nxt), "link": link_uid,
                       "exp": time.time() + 600}
    q = {"response_type": "code", "client_id": c["client_id"], "redirect_uri": redirect_uri(p), "scope": ep["scope"],
         "state": st, "code_challenge": challenge, "code_challenge_method": "S256"}
    if p == "oidc":
        q["nonce"] = nonce
    return redirect(ep["authorize"] + ("&" if "?" in ep["authorize"] else "?") + urllib.parse.urlencode(q))


def _identity(p, code, verifier):
    c = settings()[p]
    ep = endpoints(p)
    tok = _http(ep["token"], {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(p),
                              "client_id": c["client_id"], "client_secret": c["client_secret"], "code_verifier": verifier})
    at = tok.get("access_token")
    if not at:
        raise ValueError(tok.get("error_description") or tok.get("error") or "token")
    info = _http(ep["userinfo"], token=at)
    if p == "github":
        email, verified = "", False
        try:
            for m in _http(GITHUB["emails"], token=at):
                if m.get("primary"):
                    email, verified = m.get("email") or "", bool(m.get("verified"))
        except (urllib.error.URLError, ValueError):
            pass
        return str(info["id"]), {"username": info.get("login") or "", "email": email, "email_verified": verified,
                                 "name": info.get("name") or ""}
    if not info.get("sub"):
        raise ValueError("userinfo")
    return str(info["sub"]), {"username": info.get("preferred_username") or info.get("nickname") or "",
                              "email": info.get("email") or "", "email_verified": bool(info.get("email_verified")),
                              "name": info.get("name") or ""}


def callback(p, q):
    with _guard:
        st = _states.pop(q.get("state", ""), None)
    if not st or st["p"] != p or st["exp"] < time.time():
        return 400, HTML, auth_page(T("Connexion"), "", None, T("Session de connexion expirée : recommencez.")), {}
    if q.get("error"):
        return 400, HTML, auth_page(T("Connexion"), "", None, T("Le fournisseur a refusé la connexion : {err}", err=q.get("error_description") or q["error"])), {}
    try:
        sub, info = _identity(p, q.get("code", ""), st["verifier"])
    except (urllib.error.URLError, ValueError, KeyError, OSError) as ex:
        return 502, HTML, auth_page(T("Connexion"), "", None, T("Échec de la connexion auprès du fournisseur : {err}", err=str(ex))), {}
    if st["link"]:
        return _link(p, sub, st["link"], info)
    u = _account(p, sub, info)
    if not u:
        note_fail(REQ.ip)
        return 403, HTML, auth_page(T("Connexion"), "", None, T("Aucun compte gitwebsyno n’est associé à cette identité. Connectez-vous avec votre mot de passe puis liez-la dans Mon compte, ou demandez à un administrateur.")), {}
    return finish(u, st["next"])


def finish(u, nxt):
    if u.get("totp_secret"):
        from . import twofa
        from .pages_account import page_login_code
        return 200, HTML, page_login_code(twofa.pending_create(u["id"]), nxt), {}
    tok = session_create(u["id"])
    return redirect(safe_next(nxt), {"Set-Cookie": session_cookie(tok)})


# --------------------------------------------------------------------------- comptes

PROVIDER_LABEL = {"ldap": "LDAP", "oidc": "OpenID Connect", "github": "GitHub"}


def linked(uid):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM external_ids WHERE user_id=? ORDER BY provider", (uid,))]


def _account(p, sub, info):
    with db() as con:
        r = con.execute("SELECT user_id FROM external_ids WHERE provider=? AND subject=?", (p, sub)).fetchone()
    u = get_user(uid=r["user_id"]) if r else None
    if not u and p == "ldap":
        u = get_user(info["username"])
    if not u and info.get("email") and info.get("email_verified"):
        with db() as con:
            rows = con.execute("SELECT id FROM users WHERE email=? COLLATE NOCASE", (info["email"],)).fetchall()
        if len(rows) == 1:
            u = get_user(uid=rows[0]["id"])
    if not u and settings()["autocreate"]:
        u = _create(info)
    if not u or not u["active"]:
        return None
    with _db_write, db() as con:
        con.execute("INSERT OR IGNORE INTO external_ids(provider,subject,user_id,login,created) VALUES(?,?,?,?,?)",
                    (p, sub, u["id"], info.get("username") or info.get("email") or "", now_iso()))
    return u


def _create(info):
    base = re.sub(r"[^A-Za-z0-9._-]", "", info.get("username") or (info.get("email") or "").split("@")[0])[:30] or "user"
    name = base
    for i in range(2, 100):
        if valid_name(name) and not get_user(name) and not namespace_taken(name):
            break
        name = f"{base}{i}"
    else:
        return None
    try:
        u = create_user(name, secrets.token_urlsafe(24) + "aA1!", info.get("name") or "",
                        info.get("email") if info.get("email_verified") else "")
    except Exception:  # noqa: BLE001
        return None
    with _db_write, db() as con:
        con.execute("UPDATE users SET pw_hash='' WHERE id=?", (u["id"],))  # pas de mot de passe local
        audit(con, "a créé le compte {name} à la première connexion externe", name=name, actor=name)
    return get_user(uid=u["id"])


def _link(p, sub, uid, info):
    with _db_write, db() as con:
        other = con.execute("SELECT user_id FROM external_ids WHERE provider=? AND subject=?", (p, sub)).fetchone()
        if other and other["user_id"] != uid:
            return redirect("/-/profile?" + urllib.parse.urlencode({"err": T("Cette identité est déjà liée à un autre compte.")}))
        con.execute("INSERT OR REPLACE INTO external_ids(provider,subject,user_id,login,created) VALUES(?,?,?,?,?)",
                    (p, sub, uid, info.get("username") or info.get("email") or "", now_iso()))
        audit(con, "a lié son compte à {provider} ({login})", provider=PROVIDER_LABEL[p], login=info.get("username") or "")
    return redirect("/-/profile?" + urllib.parse.urlencode({"msg": T("Compte lié à {provider}.", provider=PROVIDER_LABEL[p])}) + "#linked")


def unlink(uid, p):
    with _db_write, db() as con:
        n = con.execute("DELETE FROM external_ids WHERE user_id=? AND provider=?", (uid, p)).rowcount
        if n:
            audit(con, "a délié son compte de {provider}", provider=PROVIDER_LABEL.get(p, p))
    return n


# --------------------------------------------------------------------------- HTML

def login_buttons(nxt):
    s = settings()
    out = ""
    for p in ("oidc", "github"):
        if oauth_on(p):
            label = s[p].get("label") or PROVIDER_LABEL[p] if p == "oidc" else "GitHub"
            out += (f'<p style="text-align:center"><a class="btn" href="/-/oauth/{p}?{urllib.parse.urlencode({"next": nxt})}">'
                    f'{T("Se connecter avec {provider}", provider=e(label))}</a></p>')
    if ldap_on():
        out += f'<p class="muted small" style="text-align:center">{T("Vous pouvez aussi utiliser le mot de passe de l’annuaire ({label}).", label=e(s["ldap"].get("label") or "LDAP"))}</p>'
    return out


def profile_box(u):
    s = settings()
    rows = ""
    mine = {x["provider"]: x for x in linked(u["id"])}
    for p in ("oidc", "github", "ldap"):
        on = oauth_on(p) if p != "ldap" else ldap_on()
        if not on and p not in mine:
            continue
        label = (s[p].get("label") or PROVIDER_LABEL[p]) if p != "github" else "GitHub"
        if p in mine:
            act = (f'<form method="post" action="/-/profile" style="display:inline"><input type="hidden" name="do" value="unlink">'
                   f'<input type="hidden" name="provider" value="{p}"><button class="btn small">{T("Délier")}</button></form>')
            state = f'<span class="ok">✓ {T("lié")}</span> <span class="muted small">{e(mine[p]["login"])}</span>'
        elif p == "ldap":
            act, state = "", f'<span class="muted small">{T("même identifiant que dans l’annuaire")}</span>'
        else:
            act = f'<a class="btn small" href="/-/oauth/{p}?link=1">{T("Lier")}</a>'
            state = f'<span class="muted small">{T("non lié")}</span>'
        rows += f'<tr><td class="n"><b>{e(label)}</b> {state}</td><td class="right">{act}</td></tr>'
    if not rows:
        return ""
    return (f'<div class="box setting" id="linked"><div class="boxhead"><b>{T("Comptes liés")}</b></div>'
            f'<table class="list"><tbody>{rows}</tbody></table></div>')


def page_admin(q):
    from .web import admin_tabs, flash_from, page
    s = settings()
    lc, oc, gc = s["ldap"], s["oidc"], s["github"]
    chk = lambda c, k, d=False: " checked" if c.get(k, d) else ""  # noqa: E731
    sec = lambda c: f'<span class="muted small">{T("(enregistré ; laissez vide pour le garder)")}</span>' if c.get("client_secret") else ""  # noqa: E731
    with db() as con:
        counts = {r["provider"]: r["n"] for r in con.execute("SELECT provider, COUNT(*) n FROM external_ids GROUP BY provider")}
    def box(p, title, inner, on):
        badge = f'<span class="badge green">{T("activé")}</span>' if on else f'<span class="badge">{T("désactivé")}</span>'
        n = counts.get(p, 0)
        return (f'<form method="post" action="/-/admin/auth" class="box setting"><input type="hidden" name="section" value="{p}">'
                f'<div class="boxhead"><b>{title}</b> {badge} <span class="muted small">{T("{n} comptes liés", n=n)}</span></div>'
                f'<div class="pad">{inner}<div class="bar" style="margin:0"><span class="grow"></span>'
                f'<button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    body = flash_from(q) + f'<p class="muted">{T("Laissez vos utilisateurs se connecter avec un annuaire ou un fournisseur d’identité. Le mot de passe local, les clés d’accès et la 2FA restent disponibles. Le git en HTTPS n’est pas concerné : il utilise les jetons, les clés SSH ou la connexion de git par le navigateur.")}</p>'
    body += box("ldap", "LDAP", (
        f'<label><input type="checkbox" name="enabled" value="1"{chk(lc, "enabled")}> {T("Accepter le mot de passe de l’annuaire sur la page de connexion")}</label>'
        f'<div class="grid2"><div><label class="lbl">{T("Serveur")}</label><input type="text" name="host" class="wide" value="{e(lc.get("host", ""))}" placeholder="nas.local"></div>'
        f'<div class="grid2"><div><label class="lbl">{T("Port")}</label><input type="number" name="port" class="wide" value="{e(str(lc.get("port") or ""))}" placeholder="636"></div>'
        f'<div><label class="lbl">&nbsp;</label><label><input type="checkbox" name="tls" value="1"{chk(lc, "tls", True)}> LDAPS (TLS)</label></div></div></div>'
        f'<label class="lbl">{T("Modèle de DN")} <span class="muted">{T("({username} est remplacé par l’identifiant saisi)")}</span></label>'
        f'<input type="text" name="dn" class="wide mono" value="{e(lc.get("dn", ""))}" placeholder="uid={{username}},cn=users,dc=nas,dc=local">'
        f'<div class="grid2"><div><label class="lbl">{T("Nom affiché")}</label><input type="text" name="label" class="wide" value="{e(lc.get("label", ""))}" placeholder="Synology Directory Server"></div>'
        f'<div><label class="lbl">&nbsp;</label><label><input type="checkbox" name="verify" value="1"{chk(lc, "verify", True)}> {T("Vérifier le certificat du serveur")}</label></div></div>'
        f'<p class="muted small">{T("Synology Directory Server : uid={username},cn=users,dc=… ; Active Directory : {username}@domaine.local. Un compte existant de même identifiant est accepté ; sinon, voir « Créer les comptes automatiquement ».")}</p>'
        f'<div class="bar" style="margin:0 0 8px"><input type="text" name="test_user" placeholder="{T("identifiant de test")}" autocomplete="off">'
        f'<input type="password" name="test_pw" placeholder="{T("mot de passe")}" autocomplete="new-password">'
        f'<button class="btn" name="do" value="test">{T("Tester")}</button></div>'), ldap_on())
    body += box("oidc", "OpenID Connect", (
        f'<label><input type="checkbox" name="enabled" value="1"{chk(oc, "enabled")}> {T("Afficher le bouton sur la page de connexion")}</label>'
        f'<div class="grid2"><div><label class="lbl">{T("Émetteur (issuer)")}</label><input type="url" name="issuer" class="wide" value="{e(oc.get("issuer", ""))}" placeholder="https://sso.mon-nas.example"></div>'
        f'<div><label class="lbl">{T("Nom du bouton")}</label><input type="text" name="label" class="wide" value="{e(oc.get("label", ""))}" placeholder="Synology SSO"></div>'
        f'<div><label class="lbl">Client ID</label><input type="text" name="client_id" class="wide" value="{e(oc.get("client_id", ""))}" autocomplete="off"></div>'
        f'<div><label class="lbl">Client secret {sec(oc)}</label><input type="password" name="client_secret" class="wide" autocomplete="new-password"></div></div>'
        f'<p class="muted small">{T("URL de redirection à déclarer chez le fournisseur :")} <span class="mono">{e(redirect_uri("oidc"))}</span></p>'), oauth_on("oidc"))
    body += box("github", "GitHub", (
        f'<label><input type="checkbox" name="enabled" value="1"{chk(gc, "enabled")}> {T("Afficher le bouton « Se connecter avec GitHub »")}</label>'
        f'<div class="grid2"><div><label class="lbl">Client ID</label><input type="text" name="client_id" class="wide" value="{e(gc.get("client_id", ""))}" autocomplete="off"></div>'
        f'<div><label class="lbl">Client secret {sec(gc)}</label><input type="password" name="client_secret" class="wide" autocomplete="new-password"></div></div>'
        f'<p class="muted small">{T("Créez une « OAuth App » dans GitHub → Settings → Developer settings, avec comme Authorization callback URL :")} <span class="mono">{e(redirect_uri("github"))}</span></p>'), oauth_on("github"))
    body += (f'<form method="post" action="/-/admin/auth" class="box setting"><input type="hidden" name="section" value="general">'
             f'<div class="boxhead"><b>{T("Comptes")}</b></div><div class="pad">'
             f'<label><input type="checkbox" name="autocreate" value="1"{" checked" if s["autocreate"] else ""}> '
             f'{T("Créer automatiquement un compte gitwebsyno à la première connexion d’une identité inconnue")}</label>'
             f'<p class="muted small">{T("Sans cette option, seules les identités liées à un compte existant (même e-mail vérifié, même identifiant LDAP, ou liaison dans Mon compte) peuvent se connecter. Avec GitHub, l’option ouvre gitwebsyno à tout compte GitHub : à éviter.")}</p>'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    return page(T("Administration · Connexion"), body, admin_tabs("auth"))


def post_admin(f):
    s = settings()
    sec = f.get("section")
    back = "/-/admin/auth?"
    if sec == "general":
        s["autocreate"] = bool(f.get("autocreate"))
    elif sec == "ldap":
        port = f.get("port", "").strip()
        s["ldap"] = {"enabled": bool(f.get("enabled")), "host": f.get("host", "").strip(), "port": int(port) if port.isdigit() else None,
                     "tls": bool(f.get("tls")), "verify": bool(f.get("verify")), "dn": f.get("dn", "").strip(),
                     "label": " ".join(f.get("label", "").split())[:60]}
        if s["ldap"]["enabled"] and "{username}" not in s["ldap"]["dn"]:
            return redirect(back + urllib.parse.urlencode({"err": T("Le modèle de DN doit contenir {username}.")}))
        if f.get("do") == "test":
            save(s)
            try:
                ok = ldap_bind(f.get("test_user", "").strip(), f.get("test_pw", ""), s["ldap"])
            except (OSError, ValueError, IndexError) as ex:
                return redirect(back + urllib.parse.urlencode({"err": T("Annuaire injoignable : {err}", err=str(ex))}))
            return redirect(back + urllib.parse.urlencode(
                {"msg": T("Réglages enregistrés. Test réussi : l’annuaire accepte ce mot de passe.")} if ok
                else {"err": T("Réglages enregistrés. Test : l’annuaire refuse cet identifiant ou ce mot de passe.")}))
    elif sec in ("oidc", "github"):
        old = s[sec]
        c = {"enabled": bool(f.get("enabled")), "client_id": f.get("client_id", "").strip(),
             "client_secret": f.get("client_secret") or old.get("client_secret", "")}
        if sec == "oidc":
            c |= {"issuer": f.get("issuer", "").strip().rstrip("/"), "label": " ".join(f.get("label", "").split())[:60]}
            if c["enabled"] and not c["issuer"].startswith(("https://", "http://")):
                return redirect(back + urllib.parse.urlencode({"err": T("Indiquez l’URL de l’émetteur (https://…).")}))
            _disco.pop(c.get("issuer", ""), None)
        s[sec] = c
    else:
        return redirect(back + urllib.parse.urlencode({"err": T("Action inconnue.")}))
    save(s)
    with _db_write, db() as con:
        audit(con, "a modifié la connexion externe ({what})", what=PROVIDER_LABEL.get(sec, sec))
    return redirect(back + urllib.parse.urlencode({"msg": T("Réglages de connexion enregistrés.")}))
