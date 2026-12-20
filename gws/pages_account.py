"""Connexion, premier lancement, administration, profil et création de dépôt."""
import subprocess
import time
from urllib.parse import quote, urlencode, urlsplit

from .i18n import browser_lang, LANGS, site_title, T
from .config import (
    e, FormError, GitError, HTML, HTTP_CLONE_URL, NotFound, redirect, REQ, SSH_CLONE_URL,
    SSH_PORT, SSH_PUBLIC_PORT, url)
from .db import _db_write, db, kv_get, now_iso, public_url
from .gitrepo import find_repos
from .keys import add_ssh_key, write_authorized_keys
from .accounts import (
    _auth_cache, acc, Access, audit, audit_rows, check_pw, create_org, create_repo, create_user, get_user, is_local_ip,
    list_users, me, namespaces, role_tr, ROLES, team_label, team_url, need_admin, note_fail, org_members, org_teams, password_login,
    ROLE_LABEL, ROLE_NAMES, session_cookie, session_create, session_delete, set_password, throttled,
    token_create, TOKEN_DAYS, user_count)
from .backup import (
    BACKUP_DIR, check_dir as bk_check_dir, dest_ok as bk_dest_ok, listing as bk_listing, run as bk_run, save_settings as bk_save,
    settings as bk_settings, status as bk_status)
from . import extauth, magiclink, passkeys, twofa
from .mail import explain, last_status, mail_ready, save_smtp_settings, SECURITY, send_now, smtp_settings, status_text
from .web import (
    admin_tabs, audit_box, auth_page, avatar, flash_from, human_size, ICON_KEY, ICON_ORG, ICON_REPO, ICON_TEAM, mini_form, page,
    role_select,
    page_error, safe_next, user_select, when)


def page_login(q, err=""):
    nxt = safe_next(q.get("next", "/"))
    inner = (f'<form method="post" action="/-/login" class="box"><div class="boxhead"><b>{T("Connexion à {site}", site=e(site_title()))}</b></div>'
             f'<div class="pad"><label class="lbl">{T("Identifiant")}</label>'
             f'<input type="text" name="username" class="wide" required autofocus autocomplete="username" value="{e(q.get("username", ""))}">'
             f'<label class="lbl">{T("Mot de passe")}</label>'
             f'<input type="password" name="password" class="wide" required autocomplete="current-password">'
             f'<input type="hidden" name="next" value="{e(nxt)}">'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Se connecter")}</button></div></div></form>'
             + extauth.login_buttons(nxt)
             + passkeys.login_button(nxt)
             + (f'<p style="text-align:center"><a class="btn" href="/-/login/link?{urlencode({"next": nxt})}">'
                f'✉ {T("Recevoir un lien de connexion par e-mail")}</a></p>' if magiclink.enabled() else "")
             + f'<p class="muted small" style="text-align:center">{T("Mot de passe perdu ? Demandez à un administrateur.")}</p>')
    return auth_page(T("Connexion"), inner, q, err)


def post_login(f):
    if f.get("pending") and f.get("ask"):  # clé d'accès sans vérification de l'utilisateur : code 2FA demandé
        if not twofa.pending_get(f.get("pending")):
            return 401, HTML, page_login({"next": f.get("next", "/")}, T("Session de connexion expirée : recommencez.")), {}
        return 200, HTML, page_login_code(f["pending"], f.get("next", "/")), {}
    if f.get("pending"):
        return post_login_code(f)
    ip = REQ.ip
    if throttled(ip):
        return 429, HTML, page_login({"next": f.get("next", "/")}, T("Trop d'essais : réessayez dans quelques minutes.")), {}
    u = password_login(f.get("username", ""), f.get("password", ""))
    if not u and extauth.ldap_on():
        u = extauth.ldap_login(f.get("username", ""), f.get("password", ""))
    if not u:
        note_fail(ip)
        time.sleep(0.5)
        return 401, HTML, page_login({"next": f.get("next", "/"), "username": f.get("username", "")},
                                     T("Identifiant ou mot de passe incorrect.")), {}
    if u.get("totp_secret"):
        return 200, HTML, page_login_code(twofa.pending_create(u["id"]), f.get("next", "/")), {}
    tok = session_create(u["id"])
    return redirect(safe_next(f.get("next", "/")), {"Set-Cookie": session_cookie(tok)})


def page_login_code(pending, nxt, err=""):
    inner = (f'<form method="post" action="/-/login" class="box"><div class="boxhead"><b>{T("Double authentification")}</b></div>'
             f'<div class="pad"><p class="muted small">{T("Saisissez le code à 6 chiffres de votre application d’authentification, ou un code de secours.")}</p>'
             f'<label class="lbl">{T("Code")}</label>'
             f'<input type="text" name="code" class="wide" required autofocus autocomplete="one-time-code" inputmode="numeric" '
             f'style="font-size:20px;letter-spacing:4px;text-align:center">'
             f'<input type="hidden" name="pending" value="{e(pending)}"><input type="hidden" name="next" value="{e(safe_next(nxt))}">'
             f'<div class="bar" style="margin:0"><a class="btn" href="/-/login">{T("Annuler")}</a><span class="grow"></span>'
             f'<button class="btn green">{T("Vérifier")}</button></div></div></form>')
    return auth_page(T("Double authentification"), inner, {}, err)


def post_login_code(f):
    ip = REQ.ip
    if throttled(ip):
        return 429, HTML, page_login({"next": f.get("next", "/")}, T("Trop d'essais : réessayez dans quelques minutes.")), {}
    uid = twofa.pending_get(f.get("pending"))
    u = get_user(uid=uid) if uid else None
    if not u or not u["active"]:
        return 401, HTML, page_login({"next": f.get("next", "/")}, T("Session de connexion expirée : recommencez.")), {}
    if not twofa.verify(u, f.get("code", "")):
        note_fail(ip)
        time.sleep(0.5)
        return 401, HTML, page_login_code(f.get("pending"), f.get("next", "/"), T("Code incorrect.")), {}
    twofa.pending_get(f.get("pending"), consume=True)
    tok = session_create(u["id"])
    return redirect(safe_next(f.get("next", "/")), {"Set-Cookie": session_cookie(tok)})


def post_logout(f):
    session_delete(REQ.cookies.get("gws_session"))
    return redirect("/-/login", {"Set-Cookie": session_cookie("", 0)})


def setup_form(q, err=""):
    inner = (f'<form method="post" action="/-/setup" class="box"><div class="boxhead"><b>{T("Premier lancement : créer le compte administrateur")}'
             '</b></div><div class="pad">'
             f'<p class="muted small">{T("Cette page n'est accessible que depuis le réseau local, tant qu'aucun compte n'existe.")}</p>'
             f'<label class="lbl">{T("Identifiant")}</label><input type="text" name="username" class="wide" required autofocus value="{e(q.get("username", ""))}">'
             f'<label class="lbl">{T("Nom complet")} <span class="muted">{T("(facultatif)")}</span></label><input type="text" name="full_name" class="wide" value="{e(q.get("full_name", ""))}">'
             f'<label class="lbl">{T("E-mail")} <span class="muted">{T("(facultatif, utilisé pour les commits de fusion)")}</span></label><input type="email" name="email" class="wide" value="{e(q.get("email", ""))}">'
             f'<label class="lbl">{T("Mot de passe")} <span class="muted">{T("(8 caractères au moins)")}</span></label><input type="password" name="password" class="wide" required autocomplete="new-password">'
             f'<label class="lbl">{T("Confirmation")}</label><input type="password" name="password2" class="wide" required autocomplete="new-password">'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Créer le compte")}</button></div></div></form>')
    return auth_page(T("Premier lancement"), inner, q, err)


def page_setup(q):
    if user_count():
        return redirect("/")
    if not is_local_ip(REQ.ip):
        return 403, HTML, page_error(403, T("Aucun compte n'existe encore. Créez le compte administrateur depuis le réseau local, "
                                            "ou avec ADMIN_USER / ADMIN_PASSWORD dans docker-compose.yml.")), {}
    return 200, HTML, setup_form(q), {}


def post_setup(f):
    if user_count() or not is_local_ip(REQ.ip):
        return redirect("/")
    if f.get("password") != f.get("password2"):
        return 400, HTML, setup_form(f, T("Les deux mots de passe sont différents.")), {}
    try:
        u = create_user(f.get("username", ""), f.get("password", ""), f.get("full_name", ""), f.get("email", ""), is_admin=True)
    except FormError as ex:
        return 400, HTML, setup_form(f, str(ex)), {}
    tok = session_create(u["id"])
    return redirect("/?" + urlencode({"msg": T("Compte administrateur créé. Bienvenue !")}), {"Set-Cookie": session_cookie(tok)})


# --------------------------------------------------------------------------- pages : administration et profil

def page_admin_users(q):
    need_admin()
    rows = []
    for u in list_users():
        flags = []
        if u["is_admin"]:
            flags.append(f'<span class="badge">{T("Admin")}</span>')
        if not u["active"]:
            flags.append(f'<span class="badge">{T("Désactivé")}</span>')
        if not u["personal"]:
            flags.append(f'<span class="badge">{T("Sans dépôt perso")}</span>')
        rows.append(f'<tr><td class="n">{avatar(u["username"])}<a href="/-/admin/users/{quote(u["username"])}"><b>{e(u["username"])}</b></a>'
                    f'<span class="muted">{e(u["full_name"])}</span>{"".join(flags)}</td>'
                    f'<td class="right muted small">{e(u["email"])}'
                    + (" · " + T("connecté {when}", when=when(u["last_login"])) if u["last_login"] else " · " + T("jamais connecté")) + "</td></tr>")
    body = flash_from(q) + (f'<div class="box"><div class="boxhead"><b>{T("Utilisateurs")}</b> <span class="count">{len(rows)}</span></div>'
                            f'<table class="list"><tbody>{"".join(rows)}</tbody></table></div>')
    body += (f'<form method="post" action="/-/admin/users" class="box"><div class="boxhead"><b>{T("Nouvel utilisateur")}</b></div><div class="pad">'
             f'<div class="grid2"><div><label class="lbl">{T("Identifiant")}</label><input type="text" name="username" class="wide" required></div>'
             f'<div><label class="lbl">{T("Nom complet")}</label><input type="text" name="full_name" class="wide"></div>'
             f'<div><label class="lbl">{T("E-mail")}</label><input type="email" name="email" class="wide"></div>'
             f'<div><label class="lbl">{T("Mot de passe provisoire")} <span class="muted">{T("(8 caractères au moins)")}</span></label>'
             '<input type="text" name="password" class="wide" required autocomplete="off"></div></div>'
             f'<div class="bar"><label><input type="checkbox" name="personal" value="1" checked> {T("Peut créer des dépôts personnels")}</label>'
             f'<label><input type="checkbox" name="is_admin" value="1"> {T("Administrateur")}</label>'
             f'<span class="grow"></span><button class="btn green">{T("Créer le compte")}</button></div></div></form>')
    return page(T("Administration · Utilisateurs"), body, admin_tabs("users"))


def page_admin_user(username, q):
    need_admin()
    u = get_user(username)
    if not u:
        raise NotFound(T("Utilisateur introuvable"))
    act = f"/-/admin/users/{quote(u['username'])}"
    a = Access(u)
    with db() as con:
        nkeys = con.execute("SELECT COUNT(*) FROM ssh_keys WHERE user_id=?", (u["id"],)).fetchone()[0]
        ntok = con.execute("SELECT COUNT(*) FROM tokens WHERE user_id=?", (u["id"],)).fetchone()[0]
    roles = sorted(a.org_roles.items())
    acc_html = "".join(f'<li>{ICON_ORG} <a href="/{quote(o)}">{e(o)}</a> : {ROLE_LABEL[ROLE_NAMES[l]]}</li>' for o, l in roles)
    # Dépôts : l'accès direct se modifie ici ; l'accès par une équipe se gère dans l'équipe.
    with db() as con:
        direct = {r["repo"]: r["role"] for r in con.execute("SELECT repo, role FROM repo_users WHERE user_id=?", (u["id"],))}
        via = {}
        for r in con.execute("SELECT rt.repo, rt.role, t.id, t.org, t.name FROM repo_teams rt JOIN teams t ON t.id=rt.team_id "
                             "JOIN team_members m ON m.team_id=t.id WHERE m.user_id=? ORDER BY t.org, t.name", (u["id"],)):
            via.setdefault(r["repo"], []).append(r)
    known = find_repos()
    rrows = ""
    for r in sorted(set(direct) | set(via), key=str.lower):
        link = f'<a href="{url(r)}"><b>{e(r)}</b></a>' if r in known else f'<b>{e(r)}</b> <span class="muted">{T("(introuvable)")}</span>'
        teams = "".join('<div class="muted small">' + ICON_TEAM + " "
                        + T("par l'équipe {team} ({role})", team=f'<a href="{team_url(t)}">{e(team_label(t))}</a>', role=ROLE_LABEL[t["role"]])
                        + "</div>" for t in via.get(r, []))
        if r in direct:
            ctl = (mini_form(act, {"do": "repo_set", "repo": r}, role_select("role", direct[r], submit=True), T("Changer"), "btn hidden-js")
                   + mini_form(act, {"do": "repo_del", "repo": r}, "", T("Retirer"), "btn red",
                               T("Retirer {user} du dépôt {repo} ?", user=u["username"], repo=r)))
        else:
            ctl = f'<span class="muted small">{T("pas d'accès direct")}</span>'
        rrows += f'<tr><td class="n">{ICON_REPO} {link}{teams}</td><td class="right">{ctl}</td></tr>'
    addable = [r for r in sorted(known, key=str.lower) if r not in direct]
    add_form = (mini_form(act, {"do": "repo_set"},
                          '<select name="repo" required><option value="">' + T("— dépôt —") + "</option>"
                          + "".join(f'<option value="{e(r)}">{e(r)}</option>' for r in addable) + "</select>" + role_select("role", "developer"),
                          T("Donner accès"), "btn green") if addable else "")
    chk = lambda k: " checked" if u[k] else ""  # noqa: E731
    body = flash_from(q) + f'<h2 style="margin-top:0">{avatar(u["username"])} {e(u["username"])}</h2>'
    body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="do" value="update">'
             f'<div class="boxhead"><b>{T("Compte")}</b></div><div class="pad"><div class="grid2">'
             f'<div><label class="lbl">{T("Nom complet")}</label><input type="text" name="full_name" class="wide" value="{e(u["full_name"])}"></div>'
             f'<div><label class="lbl">{T("E-mail")}</label><input type="email" name="email" class="wide" value="{e(u["email"])}"></div>'
             f'<div><label class="lbl">{T("Compte DSM associé")} <span class="muted">{T("(pushes SSH du NAS attribués à ce compte)")}</span></label>'
             f'<input type="text" name="dsm_user" class="wide" value="{e(u["dsm_user"])}"></div>'
             f'<div><label class="lbl">{T("Quota de dépôts personnels")} <span class="muted">{T("(0 = illimité)")}</span></label>'
             f'<input type="number" name="quota" min="0" class="wide" value="{u["quota"]}"></div></div>'
             f'<div class="bar"><label><input type="checkbox" name="active" value="1"{chk("active")}> {T("Actif")}</label>'
             f'<label><input type="checkbox" name="personal" value="1"{chk("personal")}> {T("Dépôts personnels")}</label>'
             f'<label><input type="checkbox" name="is_admin" value="1"{chk("is_admin")}> {T("Administrateur")}</label>'
             f'<span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="do" value="password">'
             f'<div class="boxhead"><b>{T("Nouveau mot de passe")}</b></div><div class="pad">'
             f'<input type="text" name="password" class="wide" required autocomplete="off" placeholder="{T("8 caractères au moins")}">'
             f'<p class="muted small">{T("Les sessions ouvertes de cet utilisateur sont fermées.")}</p>'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn">{T("Changer le mot de passe")}</button></div></div></form>')
    if twofa.enabled(u):
        body += (f'<div class="box setting"><div class="boxhead"><b>{T("Double authentification (2FA)")}</b> <span class="badge green">{T("activée")}</span></div>'
                 f'<div class="pad bar" style="margin:0"><span class="grow muted small">{T("Si la personne a perdu son téléphone et ses codes de secours : désactivez-la, elle pourra la réactiver dans Mon compte.")}</span>'
                 + mini_form(act, {"do": "2fa_reset"}, "", T("Désactiver la 2FA"), "btn red", T("Désactiver la double authentification de {name} ?", name=u["username"]))
                 + "</div></div>")
    body += (f'<div class="box setting"><div class="boxhead"><b>{T("Accès")}</b></div><div class="pad">'
             f'<p class="muted small" style="margin-top:0">{T("{nkeys} clé(s) SSH · {ntok} jeton(s) d'accès.", nkeys=nkeys, ntok=ntok)}'
             + (" " + T("Administrateur : accès à tout.") if u["is_admin"] else "") + "</p>"
             + (f"<ul class=plain>{acc_html}</ul>" if acc_html else "") + "</div>"
             + (f'<table class="list"><tbody>{rrows}</tbody></table>' if rrows else
                f'<div class="empty">{T("Aucun accès direct à un dépôt.")}</div>')
             + f'<div class="pad" style="border-top:1px solid var(--border)"><p class="muted small" style="margin-top:0">'
             + T("Rôle donné directement sur un dépôt (comme dans Paramètres → Accès du dépôt). L'accès par une équipe ou une organisation se gère dans l'équipe ou l'organisation ; le plus élevé compte.")
             + f'</p><div class="bar" style="margin:0">{add_form}</div></div></div>')
    if u["id"] != REQ.user["id"]:
        body += (f'<div class="box setting danger"><div class="boxhead"><b>{T("Zone danger")}</b></div><div class="pad bar" style="margin:0">'
                 f'<span class="grow">{T("Supprime le compte, ses clés, jetons et appartenances. Ses dépôts personnels restent sur le NAS.")}</span>'
                 + mini_form(act, {"do": "delete"}, "", T("Supprimer le compte"), "btn red", T("Supprimer le compte {name} ?", name=u["username"]))
                 + "</div></div>")
    return page(f"{u['username']} · {T('Administration')}", body, admin_tabs("users"))


def post_admin(rest, f):
    need_admin()
    if rest == "users":
        try:
            u = create_user(f.get("username", ""), f.get("password", ""), f.get("full_name", ""), f.get("email", ""),
                            bool(f.get("is_admin")), bool(f.get("personal")))
        except FormError as ex:
            return redirect("/-/admin?" + urlencode({"err": str(ex)}))
        with _db_write, db() as con:
            audit(con, "a créé le compte {name} (administrateur)" if u["is_admin"] else "a créé le compte {name}",
                  name=u["username"])
        namespaces(True)
        return redirect(f"/-/admin/users/{quote(u['username'])}?" + urlencode({"msg": T("Compte créé. Communiquez-lui son mot de passe provisoire.")}))
    if rest.startswith("users/"):
        u = get_user(rest[6:])
        if not u:
            raise NotFound(T("Utilisateur introuvable"))
        back = f"/-/admin/users/{quote(u['username'])}"
        do = f.get("do")
        self_ = u["id"] == REQ.user["id"]
        if do == "update":
            if self_ and (not f.get("is_admin") or not f.get("active")):
                return redirect(back + "?" + urlencode({"err": T("Vous ne pouvez pas retirer vos propres droits d'administrateur.")}))
            try:
                quota = max(0, int(f.get("quota") or 0))
            except ValueError:
                quota = 0
            with _db_write, db() as con:
                con.execute("UPDATE users SET full_name=?, email=?, dsm_user=?, quota=?, active=?, personal=?, is_admin=? WHERE id=?",
                            (f.get("full_name", "").strip()[:100], f.get("email", "").strip()[:200], f.get("dsm_user", "").strip()[:80],
                             quota, 1 if f.get("active") else 0, 1 if f.get("personal") else 0, 1 if f.get("is_admin") else 0, u["id"]))
                if not f.get("active"):
                    con.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
                if bool(f.get("is_admin")) != bool(u["is_admin"]):
                    audit(con, "a donné les droits d'administrateur à {name}" if f.get("is_admin")
                          else "a retiré les droits d'administrateur de {name}", name=u["username"])
                if bool(f.get("active")) != bool(u["active"]):
                    audit(con, "a réactivé le compte {name}" if f.get("active") else "a désactivé le compte {name}",
                          name=u["username"])
            _auth_cache.clear()
            write_authorized_keys()
            return redirect(back + "?" + urlencode({"msg": T("Compte enregistré.")}))
        if do == "password":
            try:
                set_password(u["id"], f.get("password", ""), REQ.cookies.get("gws_session") if self_ else None)
            except FormError as ex:
                return redirect(back + "?" + urlencode({"err": str(ex)}))
            return redirect(back + "?" + urlencode({"msg": T("Mot de passe changé.")}))
        if do == "2fa_reset":
            twofa.disable(u["id"])
            with _db_write, db() as con:
                audit(con, "a désactivé la double authentification de {name}", name=u["username"])
            return redirect(back + "?" + urlencode({"msg": T("Double authentification désactivée.")}))
        if do in ("repo_set", "repo_del"):
            repo, role = f.get("repo", ""), f.get("role", "")
            with _db_write, db() as con:
                if do == "repo_del":
                    con.execute("DELETE FROM repo_users WHERE repo=? AND user_id=?", (repo, u["id"]))
                    audit(con, "a retiré l'accès direct de {user} à {repo}", repo=repo, user=u["username"])
                    msg = T("{user} retiré du dépôt.", user=u["username"])
                else:
                    if role not in ROLES:
                        return redirect(back + "?" + urlencode({"err": T("Rôle invalide.")}))
                    if repo not in find_repos():
                        return redirect(back + "?" + urlencode({"err": T("Dépôt introuvable.")}))
                    con.execute("INSERT OR REPLACE INTO repo_users(repo,user_id,role) VALUES(?,?,?)", (repo, u["id"], role))
                    audit(con, "a donné à {user} le rôle {role} sur {repo}", repo=repo, user=u["username"], role=role_tr(role))
                    msg = f"{repo} : {ROLE_LABEL[role]}."
            _auth_cache.clear()
            return redirect(back + "?" + urlencode({"msg": msg}))
        if do == "delete" and not self_:
            with _db_write, db() as con:
                con.execute("DELETE FROM users WHERE id=?", (u["id"],))
                audit(con, "a supprimé le compte {name}", name=u["username"])
            namespaces(True)
            _auth_cache.clear()
            write_authorized_keys()
            return redirect("/-/admin?" + urlencode({"msg": T("Compte {name} supprimé.", name=u["username"])}))
        raise NotFound(T("Action inconnue"))
    if rest == "backup":
        try:
            hour, keep = int(f.get("hour", "3")), int(f.get("keep", "7"))
        except ValueError:
            hour, keep = 3, 7
        dest, err = bk_check_dir(f.get("dir", ""))
        if err:
            return redirect("/-/admin/backup?" + urlencode({"err": err}))
        bk_save(bool(f.get("enabled")), hour, keep, dest)
        if f.get("do") == "now":
            ok, msg = bk_run("manual")
            return redirect("/-/admin/backup?" + urlencode({"msg" if ok else "err": msg}))
        return redirect("/-/admin/backup?" + urlencode({"msg": T("Réglages de sauvegarde enregistrés.")}))
    if rest == "mail":
        back = "/-/admin/mail?"
        if f.get("do") == "magic":
            on = bool(f.get("magic"))
            if on != (kv_get("magic_login") == "1"):
                magiclink.set_enabled(on)
                with _db_write, db() as con:
                    audit(con, "a activé la connexion par lien envoyé par e-mail" if on
                          else "a désactivé la connexion par lien envoyé par e-mail")
            return redirect(back + urlencode({"msg": T("Réglage de connexion enregistré.")}))
        # Le test enregistre d'abord le formulaire : il utilise donc les valeurs affichées, pas d'anciennes valeurs.
        err = save_smtp_settings(f)
        if err:
            return redirect(back + urlencode({"err": err}))
        with _db_write, db() as con:
            audit(con, "a modifié la configuration des e-mails (SMTP)")
        if f.get("do") == "test":
            to = f.get("to", "").strip() or REQ.user["email"]
            if "@" not in to:
                return redirect(back + urlencode({"err": T("Configuration enregistrée. Indiquez l'adresse qui doit recevoir l'e-mail de test.")}))
            s = smtp_settings()
            if not s["host"] or "@" not in s["sender"]:
                return redirect(back + urlencode({"err": T("Configuration enregistrée, mais il manque le serveur SMTP pour envoyer le test.")
                                                  if not s["host"] else
                                                  T("Configuration enregistrée, mais il manque l'adresse d'expédition pour envoyer le test."),
                                                  "to": to}))
            try:
                send_now([to], f"[{site_title()}] " + T("E-mail de test"),
                         T("Bonjour,\n\nCet e-mail de test a été envoyé par gitwebsyno ({url}) "
                           "à la demande de {name}.\nLa configuration SMTP fonctionne.\n", url=public_url(), name=REQ.user["username"]))
            except Exception as ex:  # noqa: BLE001
                return redirect(back + urlencode({"err": T("Échec de l'envoi : ") + explain(ex), "to": to}))
            msg = T("Configuration enregistrée et e-mail de test envoyé à {to}. Vérifiez aussi les indésirables.", to=to)
            if not s["enabled"]:
                return redirect(back + urlencode({"err": msg + " " + T("Attention : les notifications ne partiront pas tant que "
                                                  "« Envoyer les notifications par e-mail » n'est pas coché."), "to": to}))
            return redirect(back + urlencode({"msg": msg, "to": to}))
        return redirect(back + urlencode({"msg": T("Configuration des e-mails enregistrée.")}))
    if rest == "orgs":
        owner = get_user(f.get("owner", "")) if f.get("owner") else None
        try:
            name = create_org(f.get("name", ""), f.get("description", ""), owner, bool(f.get("move_same")))
        except (FormError, OSError) as ex:
            return redirect("/-/admin/orgs?" + urlencode({"err": str(ex)}))
        return redirect(f"/{quote(name)}?" + urlencode({"msg": T("Organisation {name} créée.", name=name)}))
    raise NotFound(T("Page introuvable"))


def page_admin_backup(q):
    need_admin()
    s = bk_settings()
    st = bk_status()
    why = bk_dest_ok()
    hours = "".join(f'<option value="{h}"{" selected" if h == s["hour"] else ""}>{h:02d}:00</option>' for h in range(24))
    last = ""
    if st:
        last = (f'<p class="{"ok" if st.get("ok") else "ko"}">' + (f'✓ ' if st.get("ok") else "⚠ ")
                + T("Dernière sauvegarde {when} : {msg}", when=when(st.get("at")), msg=e(st.get("msg", "")))
                + (f' · {human_size(st["size"])}' if st.get("size") else "") + (f' · {st["secs"]} s' if st.get("secs") is not None else "")
                + "</p>")
    backups = bk_listing()
    rows = "".join(f'<tr><td class="n mono">{e(n)}</td><td class="right muted">{human_size(size)}</td>'
                   f'<td class="right muted">{when(w) if w else ""}</td></tr>' for n, size, w in backups)
    body = (flash_from(q) + f'<div class="box setting"><div class="boxhead"><b>{T("Sauvegarde automatique")}</b></div><div class="pad">'
            + (f'<div class="flash warn">{e(why)}</div>' if why else
               f'<p class="muted">{T("Destination :")} <span class="mono">{e(s["dir"])}</span></p>')
            + last
            + '<form method="post" action="/-/admin/backup">'
              f'<label class="lbl">{T("Dossier de destination")}</label>'
              f'<input type="text" name="dir" class="mono" value="{e(s["dir"])}" placeholder="{e(BACKUP_DIR)}">'
              f'<p class="muted small">{T("Chemin vu par gitwebsyno ({default} par défaut). Avec Docker, ce dossier doit être monté depuis le NAS dans docker-compose.yml (voir le manuel) ; laisser vide revient à {default}.", default=e(BACKUP_DIR))}</p>'
              f'<label><input type="checkbox" name="enabled" value="1"{" checked" if s["enabled"] else ""}> '
              f'{T("Sauvegarder chaque jour les dépôts et la base")}</label>'
              f'<div class="grid2"><div><label class="lbl">{T("Heure")} <span class="muted">{T("(heure du conteneur, variable TZ)")}</span></label>'
              f'<select name="hour">{hours}</select></div>'
              f'<div><label class="lbl">{T("Sauvegardes gardées")}</label><input type="number" name="keep" min="1" max="90" value="{s["keep"]}"></div></div>'
              f'<div class="bar" style="margin:12px 0 0"><span class="grow"></span>'
              f'<button class="btn" name="do" value="now"{" disabled" if why else ""}>{T("Sauvegarder maintenant")}</button>'
              f'<button class="btn green" name="do" value="save">{T("Enregistrer")}</button></div></form></div></div>'
            + f'<div class="box"><div class="boxhead"><b>{T("Sauvegardes")}</b> <span class="count">{len(backups)}</span></div>'
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucune sauvegarde.")}</div>')
            + "</div>")
    return page(T("Administration · Sauvegarde"), body, admin_tabs("backup"))


def page_admin_mail(q):
    need_admin()
    s = smtp_settings()
    st = last_status()
    chk = lambda k: " checked" if s[k] else ""  # noqa: E731
    sec = "".join(f'<option value="{k}"{" selected" if k == s["security"] else ""}>{e(v)}</option>' for k, v in SECURITY.items())
    state = (f'<span class="badge green">{T("Envoi activé")}</span>' if mail_ready()
             else f'<span class="badge">{T("Envoi désactivé")}</span>')
    last = ""
    if st:
        last = (f'<p class="small {"ko" if st.get("ok") is False else "muted"}">{T("Dernière notification {when} :", when=when(st.get("at")))} '
                f'{e(status_text(st))}</p>')
    with db() as con:
        no_mail = [r["username"] for r in con.execute(
            "SELECT username FROM users WHERE active=1 AND email='' ORDER BY username COLLATE NOCASE")]
        off = [r["username"] for r in con.execute(
            "SELECT username FROM users WHERE active=1 AND email!='' AND notify=0 ORDER BY username COLLATE NOCASE")]
    warn = ""
    if no_mail:
        warn += ('<div class="flash warn">' + T("Comptes sans e-mail, qui ne reçoivent aucune notification : {list}. Ajoutez l'adresse dans la fiche du compte (ou chacun dans Mon compte).",
                                                list=", ".join(f'<a href="/-/admin/users/{quote(n)}"><b>{e(n)}</b></a>' for n in no_mail))
                 + '</div>')
    if off:
        warn += ('<div class="flash">' + T("Notifications coupées dans Mon compte : {list}.", list=", ".join(e(n) for n in off)) + '</div>')
    body = flash_from(q) + warn + (
        f'<p class="muted">{T("Le NAS ne sait pas envoyer d'e-mails : gitwebsyno passe par un serveur SMTP externe (celui de votre fournisseur d'accès, Gmail, Outlook, OVH, Brevo, le relais SMTP de DSM…). Les e-mails préviennent des @mentions, des commentaires et réponses, des demandes de revue, des assignations et des fusions. Chacun peut les couper dans Mon compte.")}</p>'
        '<form method="post" action="/-/admin/mail" class="box setting">'
        f'<div class="boxhead"><b>{T("Serveur SMTP")}</b> {state}</div><div class="pad">'
        '<div class="grid2">'
        f'<div><label class="lbl">{T("Serveur")}</label><input type="text" name="host" class="wide" value="{e(s["host"])}" '
        'placeholder="smtp.gmail.com" autocomplete="off"></div>'
        f'<div class="grid2"><div><label class="lbl">{T("Chiffrement")}</label><select name="security" id="smtp-sec">{sec}</select></div>'
        f'<div><label class="lbl">{T("Port")}</label><input type="number" name="port" id="smtp-port" min="1" max="65535" class="wide" value="{s["port"]}"></div></div>'
        f'<div><label class="lbl">{T("Identifiant")} <span class="muted">{T("(vide : pas d'authentification)")}</span></label>'
        f'<input type="text" name="user" class="wide" value="{e(s["user"])}" autocomplete="off"></div>'
        f'<div><label class="lbl">{T("Mot de passe")} '
        + (f'<span class="muted">{T("(enregistré ; laissez vide pour le garder)")}</span>' if s["password"] else
           f'<span class="muted">{T("(Gmail, Outlook… : mot de passe d'application)")}</span>')
        + '</label><input type="password" name="password" class="wide" autocomplete="new-password"></div>'
        f'<div><label class="lbl">{T("Adresse d'expédition")}</label><input type="email" name="sender" class="wide" value="{e(s["sender"])}" '
        'placeholder="git@mon-domaine.fr"></div>'
        f'<div><label class="lbl">{T("Nom de l'expéditeur")}</label><input type="text" name="sender_name" class="wide" value="{e(s["sender_name"])}"></div>'
        '</div><div class="bar">'
        f'<label><input type="checkbox" name="enabled" value="1"{chk("enabled")}> {T("Envoyer les notifications par e-mail")}</label>'
        f'<label><input type="checkbox" name="verify" value="1"{chk("verify")}> {T("Vérifier le certificat du serveur")}</label>'
        + (f'<label><input type="checkbox" name="clear_password" value="1"> {T("Effacer le mot de passe")}</label>' if s["password"] else "")
        + f'<span class="grow"></span><button class="btn green" name="do" value="save">{T("Enregistrer")}</button></div>'
        + last
        + '<div class="bar" style="margin:12px 0 0;padding-top:12px;border-top:1px solid var(--border)">'
        + f'<b>{T("E-mail de test")}</b>'
        + f'<input type="email" name="to" class="grow" value="{e(q.get("to") or REQ.user["email"])}" placeholder="{T("vous@exemple.fr")}">'
        + f'<button class="btn" name="do" value="test">{T("Enregistrer et envoyer un e-mail de test")}</button></div>'
        + '</div></form>'
        '<script>(function(){var s=document.getElementById("smtp-sec"),p=document.getElementById("smtp-port"),'
        'd={starttls:587,ssl:465,none:25};s.addEventListener("change",function(){if(!p.value||[587,465,25].indexOf(+p.value)>=0)'
        'p.value=d[s.value]})})()</script>')
    on = kv_get("magic_login") == "1"
    body += ('<form method="post" action="/-/admin/mail" class="box setting"><input type="hidden" name="do" value="magic">'
             f'<div class="boxhead"><b>{T("Connexion par lien envoyé par e-mail")}</b></div><div class="pad">'
             f'<label><input type="checkbox" name="magic" value="1"{" checked" if on else ""}> '
             f'{T("Proposer sur la page de connexion de recevoir un lien de connexion par e-mail")}</label>'
             f'<p class="muted small">{T("Le lien est à usage unique et valable 15 minutes. Si la double authentification est activée sur le compte, son code est demandé ensuite. Qui a accès à la boîte e-mail d’un compte peut s’y connecter. Le git en HTTPS n’est pas concerné.")}</p>'
             + (f'<p class="ko small">{T("L’envoi d’e-mails n’est pas activé : l’option restera sans effet tant que le serveur SMTP n’est pas configuré.")}</p>'
                if on and not mail_ready() else "")
             + f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    return page(T("Administration · E-mails"), body, admin_tabs("mail"))


def page_admin_audit(q):
    need_admin()
    body = (flash_from(q) + f'<p class="muted">{T("Les 500 derniers changements de comptes, d'équipes et de droits.")}</p>'
            + audit_box(audit_rows(limit=500), T("Journal")))
    return page(T("Administration · Journal"), body, admin_tabs("audit"))


def page_admin_orgs(q):
    need_admin()
    repos = find_repos()
    orgs = namespaces(True)[0]
    rows = []
    for o in sorted(orgs, key=str.lower):
        n = sum(1 for r in repos if r.startswith(o + "/"))
        rows.append(f'<tr><td class="n">{ICON_ORG}<a href="/{quote(o)}"><b>{e(o)}</b></a>'
                    f'<span class="muted">{e(orgs[o]["description"])}</span></td>'
                    f'<td class="right muted small">{T("{n} dépôts" if n > 1 else "{n} dépôt", n=n)} · '
                    f'{T("{n} membre(s)", n=len(org_members(o)))} · {T("{n} équipe(s)", n=len(org_teams(o)))}</td></tr>')
    body = flash_from(q) + (f'<div class="box"><div class="boxhead"><b>{T("Organisations")}</b></div>'
                            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows
                               else f'<div class="empty">{T("Aucune organisation.")}</div>') + "</div>")
    roots = [r for r in repos if "/" not in r]
    body += (f'<form method="post" action="/-/admin/orgs" class="box"><div class="boxhead"><b>{T("Nouvelle organisation")}</b></div><div class="pad">'
             f'<div class="grid2"><div><label class="lbl">{T("Nom")} <span class="muted">{T("(nom du dossier sous le volume des dépôts)")}</span></label>'
             '<input type="text" name="name" class="wide" required placeholder="novaos"></div>'
             f'<div><label class="lbl">{T("Propriétaire")} <span class="muted">{T("(facultatif)")}</span></label>'
             + (user_select("owner").replace(" required", "") or '<span class="muted">—</span>') + '</div></div>'
             f'<label class="lbl">{T("Description")}</label><input type="text" name="description" class="wide">'
             f'<div class="bar"><label><input type="checkbox" name="move_same" value="1"> {T("Si un dépôt porte déjà ce nom à la racine, le déplacer dans l'organisation")}'
             f'</label><span class="grow"></span><button class="btn green">{T("Créer l'organisation")}</button></div>'
             + (f'<p class="muted small">{T("Dépôts à la racine : {list}.", list=", ".join(e(r) for r in sorted(roots)))} '
                f'{T("Pour en ranger un dans une organisation : dépôt → Paramètres → Transférer.")}</p>' if roots else "")
             + "</div></form>")
    return page(T("Administration · Organisations"), body, admin_tabs("orgs"))


_totp_setup = {}  # user_id → secret proposé, en attente de confirmation par un code


def twofa_box(u, setup=None, codes=None):
    """Encadré « Double authentification » de Mon compte."""
    head = f'<div class="box setting" id="2fa"><div class="boxhead"><b>{T("Double authentification (2FA)")}</b>'
    if codes:
        lst = "".join(f"<li class=mono>{e(c)}</li>" for c in codes)
        return (head + f' <span class="badge green">{T("activée")}</span></div><div class="pad">'
                f'<div class="flash"><b>{T("Codes de secours")}</b> : {T("notez-les maintenant, ils ne seront plus affichés. Chacun sert une seule fois, si vous perdez votre téléphone.")}'
                f'<ul style="columns:2;margin:8px 0">{lst}</ul></div></div></div>')
    if setup:
        link = twofa.uri(setup, u["username"], site_title())
        return (head + '</div><div class="pad">'
                f'<p>{T("1. Scannez ce QR code avec votre application d’authentification (ou saisissez la clé à la main) :")}</p>'
                f'<div id="qr2fa" data-uri="{e(link)}" style="background:#fff;padding:8px;display:inline-block"></div>'
                f'<p class="muted small">{T("Clé")} : <span class="mono">{e(" ".join(setup[i:i + 4] for i in range(0, len(setup), 4)))}</span>'
                f' · <a href="{e(link)}">otpauth://</a></p>'
                f'<form method="post" action="/-/profile"><input type="hidden" name="do" value="2fa_enable">'
                f'<label class="lbl">{T("2. Saisissez le code à 6 chiffres affiché :")}</label>'
                f'<div class="bar" style="margin:0"><input type="text" name="code" required autocomplete="one-time-code" inputmode="numeric" style="width:160px">'
                f'<button class="btn green">{T("Activer")}</button><a class="btn" href="/-/profile">{T("Annuler")}</a></div></form>'
                '<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>'
                "<script>(function(){var d=document.getElementById('qr2fa');if(window.QRCode&&d)new QRCode(d,{text:d.dataset.uri,width:180,height:180});"
                "else if(d)d.style.display='none';})();</script></div></div>")
    if twofa.enabled(u):
        return (head + f' <span class="badge green">{T("activée")}</span></div><div class="pad">'
                f'<p class="muted small">{T("Connexion : mot de passe puis code. Git en HTTPS : utilisez un jeton d’accès à la place du mot de passe.")} '
                + T("{n} codes de secours restants.", n=twofa.recovery_left(u)) + '</p>'
                '<form method="post" action="/-/profile" class="bar" style="margin:0 0 8px">'
                f'<input type="hidden" name="do" value="2fa_codes"><input type="text" name="code" required placeholder="{T("Code")}" style="width:140px">'
                f'<button class="btn">{T("Nouveaux codes de secours")}</button></form>'
                '<form method="post" action="/-/profile" class="bar" style="margin:0">'
                f'<input type="hidden" name="do" value="2fa_disable"><input type="password" name="current" required placeholder="{T("Mot de passe actuel")}" autocomplete="current-password">'
                f'<input type="text" name="code" required placeholder="{T("Code")}" style="width:140px">'
                f'<button class="btn red">{T("Désactiver")}</button></form></div></div>')
    return (head + f' <span class="badge">{T("désactivée")}</span></div><div class="pad bar" style="margin:0">'
            f'<span class="grow muted small">{T("Protège votre compte : après le mot de passe, un code à 6 chiffres de votre téléphone est demandé.")}</span>'
            + mini_form("/-/profile", {"do": "2fa_start"}, "", T("Activer"), "btn green") + "</div></div>")


def page_profile(q, new_token=None, setup=None, codes=None):
    u = REQ.user
    with db() as con:
        keys = [dict(r) for r in con.execute("SELECT * FROM ssh_keys WHERE user_id=? ORDER BY id", (u["id"],))]
        toks = [dict(r) for r in con.execute("SELECT * FROM tokens WHERE user_id=? ORDER BY id", (u["id"],))]
    body = flash_from(q) + f'<h2 style="margin-top:0">{avatar(u["username"])} {T("Mon compte")} · {e(u["username"])}</h2>'
    if new_token:
        body += (f'<div class="flash"><b>{T("Nouveau jeton")}</b> : {T("copiez-le maintenant, il ne sera plus affiché.")}'
                 f'<div class="clone" style="margin-top:8px"><input id="newtok" type="text" readonly value="{e(new_token)}">'
                 f'<button class="btn green" data-copy="newtok">{T("Copier")}</button></div></div>')
    blang = browser_lang(REQ.headers_lang) if getattr(REQ, "headers_lang", "") else (u.get("browser_lang") or "")
    langs = (f'<option value=""{"" if u.get("lang") in LANGS else " selected"}>'
             + e(T("Langue du navigateur") + (f" ({LANGS[blang]})" if blang in LANGS else "")) + "</option>"
             + "".join(f'<option value="{k}"{" selected" if u.get("lang") == k else ""}>{e(v)}</option>' for k, v in LANGS.items()))
    body += ('<form method="post" action="/-/profile" class="box setting"><input type="hidden" name="do" value="info">'
             f'<div class="boxhead"><b>{T("Profil")}</b></div><div class="pad"><div class="grid2">'
             f'<div><label class="lbl">{T("Nom complet")}</label><input type="text" name="full_name" class="wide" value="{e(u["full_name"])}"></div>'
             f'<div><label class="lbl">{T("E-mail")} <span class="muted">{T("(commits de fusion, README initiaux et notifications)")}</span></label>'
             f'<input type="email" name="email" class="wide" value="{e(u["email"])}"></div>'
             f'<div><label class="lbl">{T("Langue de l'interface")} <span class="muted">{T("(et de vos e-mails)")}</span></label>'
             f'<select name="lang">{langs}</select></div></div>'
             '<div class="bar" style="margin:0">'
             f'<label><input type="checkbox" name="notify" value="1"{" checked" if u["notify"] else ""}> '
             f'{T("Me prévenir par e-mail (mentions, réponses, revues demandées, assignations, fusions)")}</label>'
             + ("" if mail_ready() else f'<span class="muted small">{T("L'envoi d'e-mails n'est pas encore configuré par un administrateur.")}</span>')
             + ("" if u["email"] else f'<span class="ko small">{T("Sans e-mail, vous ne recevez aucune notification.")}</span>')
             + f'<span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    body += ('<form method="post" action="/-/profile" class="box setting"><input type="hidden" name="do" value="password">'
             f'<div class="boxhead"><b>{T("Mot de passe")}</b></div><div class="pad"><div class="grid2">'
             f'<div><label class="lbl">{T("Mot de passe actuel")}</label><input type="password" name="current" class="wide" required autocomplete="current-password"></div>'
             f'<div></div><div><label class="lbl">{T("Nouveau mot de passe")}</label><input type="password" name="password" class="wide" required autocomplete="new-password"></div>'
             f'<div><label class="lbl">{T("Confirmation")}</label><input type="password" name="password2" class="wide" required autocomplete="new-password"></div></div>'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn">{T("Changer le mot de passe")}</button></div></div></form>')
    body += twofa_box(u, setup, codes)
    body += passkeys.profile_box(u)
    body += extauth.profile_box(u)
    rows = "".join(f'<tr><td class="n">{ICON_KEY}<div><b>{e(k["title"])}</b><div class="mono muted">{e(k["fingerprint"])}</div></div></td>'
                   f'<td class="right muted small">{T("ajoutée {when}", when=when(k["created"]))}'
                   + (" · " + T("utilisée {when}", when=when(k["last_used"])) if k["last_used"] else " · " + T("jamais utilisée"))
                   + " " + mini_form("/-/profile", {"do": "del_key", "id": k["id"]}, "", T("Supprimer"), "btn red", T("Supprimer cette clé ?"))
                   + "</td></tr>" for k in keys)
    ssh_note = "" if SSH_PORT > 0 else f'<div class="flash warn">{T("Le SSH intégré est désactivé (SSH_PORT=0).")}</div>'
    body += (f'<div class="box"><div class="boxhead"><b>{T("Clés SSH")}</b></div>' + ssh_note
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucune clé SSH.")}</div>')
             + '<form method="post" action="/-/profile" class="pad" style="border-top:1px solid var(--border)">'
               '<input type="hidden" name="do" value="add_key">'
               f'<label class="lbl">{T("Titre")}</label><input type="text" name="title" class="wide" placeholder="MacBook">'
               f'<label class="lbl">{T("Clé publique")} <span class="muted">{T("(contenu de ~/.ssh/id_ed25519.pub)")}</span></label>'
               f'<textarea name="key" rows="3" required placeholder="ssh-ed25519 AAAA… {T("moi@mac")}"></textarea>'
               f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Ajouter la clé")}</button></div></form></div>')
    now = now_iso()

    def expiry(tk):
        if not tk.get("expires"):
            return f' <span class="badge">{T("sans expiration")}</span>'
        if tk["expires"] <= now:
            return f' <span class="badge ko">{T("expiré")}</span>'
        return f' <span class="badge" title="{e(tk["expires"][:10])}">{T("expire {when}", when=when(tk["expires"]))}</span>'
    rows = "".join(f'<tr><td class="n">{ICON_KEY}<b>{e(tk["name"])}</b><span class="badge">{T("lecture et écriture") if tk["write"] else T("lecture seule")}</span>{expiry(tk)}</td>'
                   f'<td class="right muted small">{T("créé {when}", when=when(tk["created"]))}'
                   + (" · " + T("utilisé {when}", when=when(tk["last_used"])) if tk["last_used"] else " · " + T("jamais utilisé"))
                   + " " + mini_form("/-/profile", {"do": "del_token", "id": tk["id"]}, "", T("Révoquer"), "btn red", T("Révoquer ce jeton ?"))
                   + "</td></tr>" for tk in toks)
    body += (f'<div class="box"><div class="boxhead"><b>{T("Jetons d'accès")}</b> <span class="muted small">{T("(à utiliser comme mot de passe pour git en HTTPS et pour l'API)")}</span>'
             f'<a class="small" style="margin-left:auto" href="/-/api">{T("Documentation de l’API")}</a></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucun jeton.")}</div>')
             + '<form method="post" action="/-/profile" class="pad bar" style="margin:0;border-top:1px solid var(--border)">'
               f'<input type="hidden" name="do" value="add_token"><input type="text" name="name" placeholder="{T("Nom du jeton (ex. MacBook)")}" required>'
               f'<label><input type="checkbox" name="write" value="1" checked> {T("Écriture (push)")}</label>'
               f'<select name="days" title="{T("Expiration")}">'
               + "".join(f'<option value="{d}"{" selected" if d == 90 else ""}>'
                         + (T("Expire dans {n} jours", n=d) if d else T("N’expire jamais")) + "</option>" for d in TOKEN_DAYS)
               + "</select>"
               + f'<span class="grow"></span><button class="btn green">{T("Créer un jeton")}</button></form></div>')
    from .devicelogin import setup_box
    body += setup_box()
    host = urlsplit(public_url()).hostname or "IP_DU_NAS"
    ex = [f"git clone {(HTTP_CLONE_URL or public_url())}/{T('organisation/depot.git')}   # {T('identifiant + mot de passe ou jeton')}"]
    if SSH_PORT > 0:
        ex.append(f"git clone {SSH_CLONE_URL or f'ssh://git@{host}:{SSH_PUBLIC_PORT}'}/{T('organisation/depot.git')}   # {T('clé SSH')}")
    body += (f'<div class="box"><div class="boxhead"><b>{T("Cloner")}</b></div><pre class="plain mono">'
             + e("\n".join(ex)) + "</pre></div>")
    return page(T("Mon compte"), body)


def post_profile(f):
    u = REQ.user
    do = f.get("do")
    back = "/-/profile"

    def done(msg=None, err=None):
        return redirect(back + "?" + urlencode({"err": err} if err else {"msg": msg}))

    if do == "unlink":
        n = extauth.unlink(u["id"], f.get("provider", ""))
        return done(T("Compte délié.")) if n else done(err=T("Aucun lien à supprimer."))
    if do == "passkey":
        if f.get("sub") == "delete":
            ok = passkeys.delete_key(u["id"], int(f.get("id") or 0))
            return done(T("Clé d’accès supprimée.")) if ok else done(err=T("Clé d’accès introuvable."))
        r = passkeys.post_passkeys({"do": f.get("sub"), **{k: v for k, v in f.items() if k not in ("do", "sub")}})
        if r:
            return r
        return done(err=T("Action inconnue."))
    try:
        if do == "info":
            code = f.get("lang", "") if f.get("lang", "") in LANGS else ""
            with _db_write, db() as con:
                con.execute("UPDATE users SET full_name=?, email=?, notify=?, lang=? WHERE id=?",
                            (f.get("full_name", "").strip()[:100], f.get("email", "").strip()[:200],
                             1 if f.get("notify") else 0, code, u["id"]))
            if code:
                REQ.lang = code
            elif getattr(REQ, "headers_lang", ""):
                REQ.lang = browser_lang(REQ.headers_lang)
            return done(T("Profil enregistré."))
        if do == "password":
            if not check_pw(f.get("current", ""), u["pw_hash"]):
                return done(err=T("Mot de passe actuel incorrect."))
            if f.get("password") != f.get("password2"):
                return done(err=T("Les deux mots de passe sont différents."))
            set_password(u["id"], f.get("password", ""), REQ.cookies.get("gws_session"))
            return done(T("Mot de passe changé. Vos autres sessions ont été fermées."))
        if do == "2fa_start":
            if twofa.enabled(u):
                return done(err=T("La double authentification est déjà activée."))
            _totp_setup[u["id"]] = twofa.new_secret()
            return 200, HTML, page_profile({}, setup=_totp_setup[u["id"]]), {}
        if do == "2fa_enable":
            secret = _totp_setup.get(u["id"])
            if not secret:
                return done(err=T("Recommencez l'activation."))
            counter = twofa.check_code(secret, f.get("code", ""))
            if not counter:
                return 200, HTML, page_profile({"err": T("Code incorrect : vérifiez l'heure du téléphone et réessayez.")}, setup=secret), {}
            codes = twofa.enable(u["id"], secret, counter)
            _totp_setup.pop(u["id"], None)
            _auth_cache.clear()
            with _db_write, db() as con:
                audit(con, "a activé la double authentification")
            REQ.user = get_user(uid=u["id"])
            return 200, HTML, page_profile({"msg": T("Double authentification activée.")}, codes=codes), {}
        if do == "2fa_codes":
            if not twofa.verify(u, f.get("code", "")):
                return done(err=T("Code incorrect."))
            codes = twofa.regenerate_recovery(u["id"])
            REQ.user = get_user(uid=u["id"])
            return 200, HTML, page_profile({"msg": T("Nouveaux codes de secours créés ; les anciens ne marchent plus.")}, codes=codes), {}
        if do == "2fa_disable":
            if not check_pw(f.get("current", ""), u["pw_hash"]) or not twofa.verify(u, f.get("code", "")):
                return done(err=T("Mot de passe ou code incorrect."))
            twofa.disable(u["id"])
            with _db_write, db() as con:
                audit(con, "a désactivé la double authentification")
            return done(T("Double authentification désactivée."))
        if do == "add_key":
            fp = add_ssh_key(f.get("key", ""), f.get("title", ""), user_id=u["id"])
            return done(T("Clé ajoutée : {fp}", fp=fp))
        if do == "del_key":
            with _db_write, db() as con:
                con.execute("DELETE FROM ssh_keys WHERE id=? AND user_id=?", (int(f.get("id") or 0), u["id"]))
            write_authorized_keys()
            return done(T("Clé supprimée."))
        if do == "add_token":
            days = int(f["days"]) if f.get("days", "").isdigit() and int(f["days"]) in TOKEN_DAYS else 0
            tok = token_create(u["id"], f.get("name", ""), bool(f.get("write")), days)
            return 200, HTML, page_profile({"msg": T("Jeton créé.")}, tok), {}
        if do == "del_token":
            with _db_write, db() as con:
                con.execute("DELETE FROM tokens WHERE id=? AND user_id=?", (int(f.get("id") or 0), u["id"]))
            _auth_cache.clear()
            return done(T("Jeton révoqué."))
    except (FormError, ValueError) as ex:
        return done(err=str(ex))
    raise NotFound(T("Action inconnue"))


def page_new_repo(q, err=""):
    a = acc()
    targets = a.create_targets()
    if not targets:
        return page(T("Nouveau dépôt"), f'<div class="box empty">{T("Vous ne pouvez créer de dépôt nulle part. Demandez à un administrateur ou au propriétaire d'une organisation.")}</div>')
    cur = q.get("owner", targets[0])
    opts = "".join(f'<option value="{e(tg)}"{" selected" if tg == cur else ""}>'
                   + (e(tg) + (T(" (personnel)") if tg == me() else "") if tg else T("(racine, sans organisation)")) + "</option>"
                   for tg in targets)
    body = ((f'<div class="flash err">{e(err)}</div>' if err else "") + flash_from(q)
            + f'<form method="post" action="/-/new" class="box newrepo"><div class="boxhead"><b>{T("Nouveau dépôt")}</b></div><div class="pad">'
            f'<div class="bar"><div><label class="lbl">{T("Propriétaire")}</label><select name="owner">{opts}</select></div><span style="font-size:20px;margin-top:22px">/</span>'
            f'<div class="grow"><label class="lbl">{T("Nom du dépôt")}</label><input type="text" name="name" class="wide" style="margin:0" required value="{e(q.get("name", ""))}" placeholder="{T("mon-projet")}"></div></div>'
            f'<label class="lbl">{T("Description")} <span class="muted">{T("(facultatif)")}</span></label><input type="text" name="description" class="wide" value="{e(q.get("description", ""))}">'
            f'<label class="lbl">{T("Branche par défaut")}</label><input type="text" name="branch" value="{e(q.get("branch", "main"))}">'
            f'<div class="bar" style="margin-top:12px"><label><input type="checkbox" name="readme" value="1"> {T("Créer un README initial")}</label>'
            f'<span class="grow"></span><button class="btn green">{T("Créer le dépôt")}</button></div></div></form>')
    return page(T("Nouveau dépôt"), body)


def post_new_repo(f):
    a = acc()
    ns = f.get("owner", "")
    err = a.can_create(ns)
    if err:
        return 403, HTML, page_new_repo(f, err), {}
    try:
        name = create_repo(ns, f.get("name", ""), f.get("description", "").strip(), f.get("branch", "main"),
                           bool(f.get("readme")), REQ.user)
    except (FormError, GitError, OSError, subprocess.CalledProcessError) as ex:
        return 400, HTML, page_new_repo(f, str(ex)), {}
    if a.repo(name) < 3:
        with _db_write, db() as con:
            con.execute("INSERT OR REPLACE INTO repo_users(repo,user_id,role) VALUES(?,?,'owner')", (name, REQ.user["id"]))
    return redirect(url(name) + "?" + urlencode({"msg": T("Dépôt créé.")}))
