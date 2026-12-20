"""Clés d'accès (passkeys, WebAuthn) pour se connecter au site sans mot de passe.

Enregistrement dans Mon compte, connexion par le bouton « Se connecter avec une clé d'accès » (Touch ID, Face ID,
Windows Hello, clé de sécurité, téléphone). Le navigateur n'accepte les clés d'accès que sur une page sécurisée :
HTTPS, ou http://localhost.
Vérification en Python standard : CBOR minimal, signatures ES256 (ECDSA P-256) et RS256. Attestation « none » : on
ne vérifie pas le modèle de l'appareil, seulement que la clé publique enregistrée signe les connexions suivantes.
Une connexion avec vérification de l'utilisateur (empreinte, visage, code de l'appareil) remplace mot de passe et
2FA ; sans cette vérification, le code 2FA est demandé si le compte l'a activée.
Le git en HTTPS n'est pas concerné.
"""
import base64
import hashlib
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

from .i18n import site_title, T
from .config import e, REQ
from .db import _db_write, db, now_iso
from .accounts import get_user, note_fail, session_cookie, session_create, throttled
from .web import safe_next, when

JSON = "application/json; charset=utf-8"
_challenges = {}  # défi → (expiration, user_id ou None, type)
_guard = threading.Lock()
TTL = 300


# --------------------------------------------------------------------------- outils

def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(s):
    s = (s or "").strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def cbor_decode(data):
    """Décodeur CBOR minimal (ce qu'utilise WebAuthn). Renvoie (valeur, octets restants)."""
    def item(i):
        ib = data[i]
        major, info = ib >> 5, ib & 31
        i += 1
        if info < 24:
            val = info
        elif info in (24, 25, 26, 27):
            n = 1 << (info - 24)
            val = int.from_bytes(data[i:i + n], "big")
            i += n
        else:
            raise ValueError("CBOR: longueur indéfinie non prise en charge")
        if major == 0:
            return val, i
        if major == 1:
            return -1 - val, i
        if major == 2:
            return bytes(data[i:i + val]), i + val
        if major == 3:
            return bytes(data[i:i + val]).decode("utf-8"), i + val
        if major == 4:
            out = []
            for _ in range(val):
                v, i = item(i)
                out.append(v)
            return out, i
        if major == 5:
            out = {}
            for _ in range(val):
                k, i = item(i)
                v, i = item(i)
                out[k] = v
            return out, i
        if major == 6:
            return item(i)
        if major == 7:
            return {20: False, 21: True, 22: None}.get(info, val), i
        raise ValueError("CBOR")
    v, end = item(0)
    return v, data[end:]


# ECDSA P-256 (secp256r1)
_P = 2 ** 256 - 2 ** 224 + 2 ** 192 + 2 ** 96 - 1
_A = _P - 3
_B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
      0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0]:
        if (p[1] + q[1]) % _P == 0:
            return None
        lam = (3 * p[0] * p[0] + _A) * pow(2 * p[1], -1, _P) % _P
    else:
        lam = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (lam * lam - p[0] - q[0]) % _P
    return x, (lam * (p[0] - x) - p[1]) % _P


def _mul(k, p):
    r = None
    while k:
        if k & 1:
            r = _add(r, p)
        p = _add(p, p)
        k >>= 1
    return r


def _der_sig(sig):
    """Signature ECDSA DER (SEQUENCE de deux INTEGER) → (r, s)."""
    if len(sig) < 8 or sig[0] != 0x30:
        raise ValueError("signature")
    i = 2 if sig[1] < 0x80 else 2 + (sig[1] & 0x7f)
    out = []
    for _ in range(2):
        if sig[i] != 0x02:
            raise ValueError("signature")
        n = sig[i + 1]
        out.append(int.from_bytes(sig[i + 2:i + 2 + n], "big"))
        i += 2 + n
    return out[0], out[1]


def verify_es256(x, y, msg, sig):
    q = (x, y)
    if not (0 < x < _P and 0 < y < _P) or (y * y - (x ** 3 + _A * x + _B)) % _P:
        return False
    try:
        r, s = _der_sig(sig)
    except (ValueError, IndexError):
        return False
    if not (0 < r < _N and 0 < s < _N):
        return False
    z = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, -1, _N)
    pt = _add(_mul(z * w % _N, _G), _mul(r * w % _N, q))
    return pt is not None and pt[0] % _N == r


_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def verify_rs256(n, ex, msg, sig):
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    m = pow(int.from_bytes(sig, "big"), ex, n).to_bytes(k, "big")
    t = _SHA256_PREFIX + hashlib.sha256(msg).digest()
    return m == b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def verify_sig(key, msg, sig):
    if key.get("alg") == -7:
        return verify_es256(int(key["x"], 16), int(key["y"], 16), msg, sig)
    if key.get("alg") == -257:
        return verify_rs256(int(key["n"], 16), int(key["e"], 16), msg, sig)
    return False


def cose_to_key(c):
    """Clé COSE → dict JSON enregistré en base."""
    if c.get(3) == -7 and c.get(1) == 2 and c.get(-1) == 1:
        return {"alg": -7, "x": c[-2].hex(), "y": c[-3].hex()}
    if c.get(3) == -257 and c.get(1) == 3:
        return {"alg": -257, "n": c[-1].hex(), "e": c[-2].hex()}
    raise ValueError(T("Type de clé non pris en charge (ES256 ou RS256 attendus)."))


def parse_auth_data(ad):
    if len(ad) < 37:
        raise ValueError("authData")
    out = {"rp_hash": ad[:32], "flags": ad[32], "count": int.from_bytes(ad[33:37], "big")}
    if out["flags"] & 0x40:
        clen = int.from_bytes(ad[53:55], "big")
        out["cred_id"] = ad[55:55 + clen]
        out["cose"], _ = cbor_decode(ad[55 + clen:])
    return out


# --------------------------------------------------------------------------- cérémonie

def rp_id():
    return (urlsplit("//" + (getattr(REQ, "host", "") or "localhost")).hostname or "localhost")


def _new_challenge(kind, uid=None):
    ch = b64u(secrets.token_bytes(32))
    now = time.time()
    with _guard:
        for k in [k for k, v in _challenges.items() if v[0] < now]:
            del _challenges[k]
        _challenges[ch] = (now + TTL, uid, kind)
    return ch


def _take_challenge(ch, kind, uid=None):
    with _guard:
        v = _challenges.pop(ch or "", None)
    return bool(v) and v[0] >= time.time() and v[2] == kind and (uid is None or v[1] == uid)


def _client_data(raw, kind):
    cd = json.loads(raw.decode("utf-8"))
    if cd.get("type") != kind:
        raise ValueError(T("Réponse du navigateur inattendue."))
    host = getattr(REQ, "host", "")
    if urlsplit(cd.get("origin", "")).netloc != host:
        raise ValueError(T("Origine de la clé d’accès incorrecte."))
    return cd


def user_keys(uid):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM passkeys WHERE user_id=? ORDER BY created", (uid,))]


def register_options():
    u = REQ.user
    opts = {"challenge": _new_challenge("create", u["id"]),
            "rp": {"id": rp_id(), "name": site_title()},
            "user": {"id": b64u(str(u["id"]).encode()), "name": u["username"], "displayName": u.get("full_name") or u["username"]},
            "pubKeyCredParams": [{"type": "public-key", "alg": -7}, {"type": "public-key", "alg": -257}],
            "authenticatorSelection": {"residentKey": "required", "requireResidentKey": True, "userVerification": "preferred"},
            "excludeCredentials": [{"type": "public-key", "id": k["cred_id"]} for k in user_keys(u["id"])],
            "attestation": "none", "timeout": TTL * 1000}
    return opts


def register(f):
    """Vérifie la réponse de navigator.credentials.create et enregistre la clé. Renvoie un message d'erreur ou ""."""
    u = REQ.user
    try:
        raw = unb64u(f.get("clientDataJSON"))
        cd = _client_data(raw, "webauthn.create")
        if not _take_challenge(cd.get("challenge"), "create", u["id"]):
            return T("Demande expirée : recommencez.")
        att, _ = cbor_decode(unb64u(f.get("attestationObject")))
        ad = parse_auth_data(att["authData"])
        if ad["rp_hash"] != hashlib.sha256(rp_id().encode()).digest():
            return T("Origine de la clé d’accès incorrecte.")
        if not ad["flags"] & 0x01 or "cred_id" not in ad:
            return T("Réponse du navigateur inattendue.")
        key = cose_to_key(ad["cose"])
    except (ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError) as ex:
        return str(ex) or T("Réponse du navigateur inattendue.")
    name = " ".join(f.get("name", "").split())[:60] or T("Clé d’accès")
    with _db_write, db() as con:
        if con.execute("SELECT 1 FROM passkeys WHERE cred_id=?", (b64u(ad["cred_id"]),)).fetchone():
            return T("Cette clé d’accès est déjà enregistrée.")
        con.execute("INSERT INTO passkeys(user_id,cred_id,public_key,sign_count,name,created) VALUES(?,?,?,?,?,?)",
                    (u["id"], b64u(ad["cred_id"]), json.dumps(key), ad["count"], name, now_iso()))
        from .accounts import audit
        audit(con, "a ajouté la clé d'accès « {name} »", name=name)
    return ""


def login_options():
    return {"challenge": _new_challenge("get"), "rpId": rp_id(), "userVerification": "preferred",
            "allowCredentials": [], "timeout": TTL * 1000}


def login(f):
    """Vérifie navigator.credentials.get. Renvoie (utilisateur, vérifié) ou lève ValueError."""
    raw = unb64u(f.get("clientDataJSON"))
    cd = _client_data(raw, "webauthn.get")
    if not _take_challenge(cd.get("challenge"), "get"):
        raise ValueError(T("Demande expirée : recommencez."))
    cred = f.get("id", "")
    with db() as con:
        k = con.execute("SELECT * FROM passkeys WHERE cred_id=?", (cred,)).fetchone()
    if not k:
        raise ValueError(T("Clé d’accès inconnue : elle a peut-être été supprimée de votre compte."))
    adb = unb64u(f.get("authenticatorData"))
    ad = parse_auth_data(adb)
    if ad["rp_hash"] != hashlib.sha256(rp_id().encode()).digest() or not ad["flags"] & 0x01:
        raise ValueError(T("Origine de la clé d’accès incorrecte."))
    if f.get("userHandle") and unb64u(f["userHandle"]) != str(k["user_id"]).encode():
        raise ValueError(T("Clé d’accès inconnue : elle a peut-être été supprimée de votre compte."))
    if not verify_sig(json.loads(k["public_key"]), adb + hashlib.sha256(raw).digest(), unb64u(f.get("signature"))):
        raise ValueError(T("Signature de la clé d’accès invalide."))
    if k["sign_count"] and ad["count"] and ad["count"] <= k["sign_count"]:
        raise ValueError(T("Compteur de la clé d’accès incohérent : la clé a peut-être été copiée."))
    with _db_write, db() as con:
        con.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?", (ad["count"], now_iso(), k["id"]))
    u = get_user(uid=k["user_id"])
    if not u or not u["active"]:
        raise ValueError(T("Compte désactivé."))
    return u, bool(ad["flags"] & 0x04)


# --------------------------------------------------------------------------- routes

def _json(status, data, headers=None):
    return status, JSON, json.dumps(data, ensure_ascii=False), headers or {}


def post_login_passkey(f):
    ip = REQ.ip
    if throttled(ip):
        return _json(429, {"error": T("Trop d'essais : réessayez dans quelques minutes.")})
    if f.get("do") == "options":
        return _json(200, login_options())
    try:
        u, verified = login(f)
    except (ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError) as ex:
        note_fail(ip)
        return _json(400, {"error": str(ex) or T("Réponse du navigateur inattendue.")})
    nxt = safe_next(f.get("next", "/"))
    if u.get("totp_secret") and not verified:
        from . import twofa
        return _json(200, {"pending": twofa.pending_create(u["id"]), "next": nxt})
    tok = session_create(u["id"])
    return _json(200, {"redirect": nxt}, {"Set-Cookie": session_cookie(tok)})


def post_passkeys(f):
    """Mon compte : options, enregistrement, suppression."""
    do = f.get("do")
    if do == "options":
        return _json(200, register_options())
    if do == "register":
        err = register(f)
        return _json(400 if err else 200, {"error": err} if err else {"ok": True})
    return None


def delete_key(uid, kid):
    with _db_write, db() as con:
        k = con.execute("SELECT name FROM passkeys WHERE id=? AND user_id=?", (kid, uid)).fetchone()
        con.execute("DELETE FROM passkeys WHERE id=? AND user_id=?", (kid, uid))
        if k:
            from .accounts import audit
            audit(con, "a supprimé la clé d'accès « {name} »", name=k["name"])
    return bool(k)


# --------------------------------------------------------------------------- HTML

JS = r"""
(function(){
  function b2u(b){var s='',a=new Uint8Array(b);for(var i=0;i<a.length;i++)s+=String.fromCharCode(a[i]);
    return btoa(s).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'')}
  function u2b(s){s=s.replace(/-/g,'+').replace(/_/g,'/');while(s.length%4)s+='=';var r=atob(s),a=new Uint8Array(r.length);
    for(var i=0;i<r.length;i++)a[i]=r.charCodeAt(i);return a.buffer}
  function post(url,data){return fetch(url,{method:'POST',credentials:'same-origin',
    headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams(data)}).then(function(r){return r.json()})}
  function err(box,msg){if(box){box.textContent=msg;box.style.display='block'}}
  window.gwsPasskeyLogin=function(btn){
    var box=document.getElementById('pk-err'),next=btn.dataset.next||'/';
    if(!window.PublicKeyCredential){err(box,btn.dataset.unsupported);return}
    post('/-/login/passkey',{do:'options'}).then(function(o){
      if(o.error)throw new Error(o.error);
      o.challenge=u2b(o.challenge);return navigator.credentials.get({publicKey:o});
    }).then(function(c){
      return post('/-/login/passkey',{do:'verify',next:next,id:c.id,clientDataJSON:b2u(c.response.clientDataJSON),
        authenticatorData:b2u(c.response.authenticatorData),signature:b2u(c.response.signature),
        userHandle:c.response.userHandle?b2u(c.response.userHandle):''});
    }).then(function(r){
      if(r.error)throw new Error(r.error);
      if(r.pending){var f=document.getElementById('pk-2fa');f.pending.value=r.pending;f.next.value=r.next;f.submit();return}
      location.href=r.redirect||'/';
    }).catch(function(x){if(x&&x.name==='NotAllowedError')return;err(box,(x&&x.message)||String(x))});
  };
  window.gwsPasskeyAdd=function(btn){
    var box=document.getElementById('pk-err'),name=document.getElementById('pk-name');
    if(!window.PublicKeyCredential){err(box,btn.dataset.unsupported);return}
    post('/-/profile',{do:'passkey',sub:'options'}).then(function(o){
      if(o.error)throw new Error(o.error);
      o.challenge=u2b(o.challenge);o.user.id=u2b(o.user.id);
      o.excludeCredentials.forEach(function(c){c.id=u2b(c.id)});
      return navigator.credentials.create({publicKey:o});
    }).then(function(c){
      return post('/-/profile',{do:'passkey',sub:'register',name:name?name.value:'',
        clientDataJSON:b2u(c.response.clientDataJSON),attestationObject:b2u(c.response.attestationObject)});
    }).then(function(r){
      if(r.error)throw new Error(r.error);
      location.href='/-/profile?msg='+encodeURIComponent(btn.dataset.ok)+'#passkeys';
    }).catch(function(x){if(x&&x.name==='NotAllowedError')return;err(box,(x&&x.message)||String(x))});
  };
})();
"""


def _secure_note():
    return (f'<p class="muted small" id="pk-insecure" style="display:none">{T("Les clés d’accès ne fonctionnent que sur une page sécurisée : ouvrez gitwebsyno en HTTPS.")}</p>'
            "<script>if(!window.isSecureContext)document.getElementById('pk-insecure').style.display='block'</script>")


def login_button(nxt):
    return (f'<p style="text-align:center"><button type="button" class="btn" data-next="{e(nxt)}" '
            f'data-unsupported="{e(T("Ce navigateur ne gère pas les clés d’accès."))}" onclick="gwsPasskeyLogin(this)">'
            f'🔑 {T("Se connecter avec une clé d’accès")}</button></p>'
            f'<div class="flash err" id="pk-err" style="display:none"></div>'
            f'<form method="post" action="/-/login" id="pk-2fa" style="display:none"><input type="hidden" name="pending">'
            f'<input type="hidden" name="next"><input type="hidden" name="ask" value="1"></form>'
            + _secure_note() + f"<script>{JS}</script>")


def profile_box(u):
    keys = user_keys(u["id"])
    rows = "".join(
        f'<tr><td class="n">🔑 <b>{e(k["name"])}</b> <span class="muted small">{T("ajoutée {when}", when=when(k["created"]))}'
        + (f' · {T("utilisée {when}", when=when(k["last_used"]))}' if k["last_used"] else "") + '</span></td>'
        f'<td class="right"><form method="post" action="/-/profile" onsubmit="return confirm(this.dataset.c)" '
        f'data-c="{e(T("Supprimer la clé d’accès « {name} » ?", name=k["name"]))}">'
        f'<input type="hidden" name="do" value="passkey"><input type="hidden" name="sub" value="delete">'
        f'<input type="hidden" name="id" value="{k["id"]}"><button class="btn small red">{T("Supprimer")}</button></form></td></tr>'
        for k in keys)
    return (f'<div class="box setting" id="passkeys"><div class="boxhead"><b>{T("Clés d’accès (passkeys)")}</b>'
            f' <span class="count">{len(keys)}</span></div>'
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "")
            + f'<div class="pad"><p class="muted small">{T("Une clé d’accès vous connecte sans mot de passe, avec l’empreinte, le visage ou le code de votre appareil (Touch ID, Face ID, Windows Hello, téléphone, clé de sécurité). Elle remplace aussi le code de double authentification.")}</p>'
              f'<div class="flash err" id="pk-err" style="display:none"></div>'
              f'<div class="bar" style="margin:0"><input type="text" id="pk-name" placeholder="{T("Nom (ex. MacBook)")}" maxlength="60">'
              f'<button type="button" class="btn green" data-ok="{e(T("Clé d’accès ajoutée."))}" '
              f'data-unsupported="{e(T("Ce navigateur ne gère pas les clés d’accès."))}" onclick="gwsPasskeyAdd(this)">'
              f'{T("Ajouter une clé d’accès")}</button></div>' + _secure_note() + f'</div></div><script>{JS}</script>')
