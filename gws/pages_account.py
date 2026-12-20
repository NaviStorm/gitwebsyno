"""Connexion, premier lancement, administration, profil et création de dépôt."""
import subprocess
import time
from urllib.parse import quote, urlencode, urlsplit

from .config import (
    e, FormError, GitError, HTML, HTTP_CLONE_URL, NotFound, redirect, REQ, SITE_TITLE, SSH_CLONE_URL,
    SSH_PORT, SSH_PUBLIC_PORT, url)
from .db import _db_write, db, public_url
from .gitrepo import find_repos
from .keys import add_ssh_key, write_authorized_keys
from .accounts import (
    _auth_cache, acc, Access, audit, audit_rows, check_pw, create_org, create_repo, create_user, get_user, is_local_ip,
    list_users, me, namespaces, need_admin, note_fail, org_members, org_teams, password_login,
    ROLE_LABEL, ROLE_NAMES, session_cookie, session_create, session_delete, set_password, throttled,
    token_create, user_count)
from .mail import explain, last_status, mail_ready, save_smtp_settings, SECURITY, send_now, smtp_settings
from .web import (
    admin_tabs, audit_box, auth_page, avatar, flash_from, ICON_KEY, ICON_ORG, ICON_REPO, mini_form, page,
    page_error, safe_next, user_select, when)


def page_login(q, err=""):
    nxt = safe_next(q.get("next", "/"))
    inner = (f'<form method="post" action="/-/login" class="box"><div class="boxhead"><b>Connexion à {e(SITE_TITLE)}</b></div>'
             f'<div class="pad"><label class="lbl">Identifiant</label>'
             f'<input type="text" name="username" class="wide" required autofocus autocomplete="username" value="{e(q.get("username", ""))}">'
             f'<label class="lbl">Mot de passe</label>'
             f'<input type="password" name="password" class="wide" required autocomplete="current-password">'
             f'<input type="hidden" name="next" value="{e(nxt)}">'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">Se connecter</button></div></div></form>'
             '<p class="muted small" style="text-align:center">Mot de passe perdu ? Demandez à un administrateur.</p>')
    return auth_page("Connexion", inner, q, err)


def post_login(f):
    ip = REQ.ip
    if throttled(ip):
        return 429, HTML, page_login({"next": f.get("next", "/")}, "Trop d'essais : réessayez dans quelques minutes."), {}
    u = password_login(f.get("username", ""), f.get("password", ""))
    if not u:
        note_fail(ip)
        time.sleep(0.5)
        return 401, HTML, page_login({"next": f.get("next", "/"), "username": f.get("username", "")},
                                     "Identifiant ou mot de passe incorrect."), {}
    tok = session_create(u["id"])
    return redirect(safe_next(f.get("next", "/")), {"Set-Cookie": session_cookie(tok)})


def post_logout(f):
    session_delete(REQ.cookies.get("gws_session"))
    return redirect("/-/login", {"Set-Cookie": session_cookie("", 0)})


def setup_form(q, err=""):
    inner = ('<form method="post" action="/-/setup" class="box"><div class="boxhead"><b>Premier lancement : '
             'créer le compte administrateur</b></div><div class="pad">'
             '<p class="muted small">Cette page n\'est accessible que depuis le réseau local, tant qu\'aucun compte n\'existe.</p>'
             f'<label class="lbl">Identifiant</label><input type="text" name="username" class="wide" required autofocus value="{e(q.get("username", ""))}">'
             f'<label class="lbl">Nom complet <span class="muted">(facultatif)</span></label><input type="text" name="full_name" class="wide" value="{e(q.get("full_name", ""))}">'
             f'<label class="lbl">E-mail <span class="muted">(facultatif, utilisé pour les commits de fusion)</span></label><input type="email" name="email" class="wide" value="{e(q.get("email", ""))}">'
             '<label class="lbl">Mot de passe <span class="muted">(8 caractères au moins)</span></label><input type="password" name="password" class="wide" required autocomplete="new-password">'
             '<label class="lbl">Confirmation</label><input type="password" name="password2" class="wide" required autocomplete="new-password">'
             '<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">Créer le compte</button></div></div></form>')
    return auth_page("Premier lancement", inner, q, err)


def page_setup(q):
    if user_count():
        return redirect("/")
    if not is_local_ip(REQ.ip):
        return 403, HTML, page_error(403, "Aucun compte n'existe encore. Créez le compte administrateur depuis le réseau local, "
                                          "ou avec ADMIN_USER / ADMIN_PASSWORD dans docker-compose.yml."), {}
    return 200, HTML, setup_form(q), {}


def post_setup(f):
    if user_count() or not is_local_ip(REQ.ip):
        return redirect("/")
    if f.get("password") != f.get("password2"):
        return 400, HTML, setup_form(f, "Les deux mots de passe sont différents."), {}
    try:
        u = create_user(f.get("username", ""), f.get("password", ""), f.get("full_name", ""), f.get("email", ""), is_admin=True)
    except FormError as ex:
        return 400, HTML, setup_form(f, str(ex)), {}
    tok = session_create(u["id"])
    return redirect("/?" + urlencode({"msg": "Compte administrateur créé. Bienvenue !"}), {"Set-Cookie": session_cookie(tok)})


# --------------------------------------------------------------------------- pages : administration et profil

def page_admin_users(q):
    need_admin()
    rows = []
    for u in list_users():
        flags = []
        if u["is_admin"]:
            flags.append('<span class="badge">Admin</span>')
        if not u["active"]:
            flags.append('<span class="badge">Désactivé</span>')
        if not u["personal"]:
            flags.append('<span class="badge">Sans dépôt perso</span>')
        rows.append(f'<tr><td class="n">{avatar(u["username"])}<a href="/-/admin/users/{quote(u["username"])}"><b>{e(u["username"])}</b></a>'
                    f'<span class="muted">{e(u["full_name"])}</span>{"".join(flags)}</td>'
                    f'<td class="right muted small">{e(u["email"])}'
                    + (f' · connecté {when(u["last_login"])}' if u["last_login"] else " · jamais connecté") + "</td></tr>")
    body = flash_from(q) + (f'<div class="box"><div class="boxhead"><b>Utilisateurs</b> <span class="count">{len(rows)}</span></div>'
                            f'<table class="list"><tbody>{"".join(rows)}</tbody></table></div>')
    body += ('<form method="post" action="/-/admin/users" class="box"><div class="boxhead"><b>Nouvel utilisateur</b></div><div class="pad">'
             '<div class="grid2"><div><label class="lbl">Identifiant</label><input type="text" name="username" class="wide" required></div>'
             '<div><label class="lbl">Nom complet</label><input type="text" name="full_name" class="wide"></div>'
             '<div><label class="lbl">E-mail</label><input type="email" name="email" class="wide"></div>'
             '<div><label class="lbl">Mot de passe provisoire <span class="muted">(8 caractères au moins)</span></label>'
             '<input type="text" name="password" class="wide" required autocomplete="off"></div></div>'
             '<div class="bar"><label><input type="checkbox" name="personal" value="1" checked> Peut créer des dépôts personnels</label>'
             '<label><input type="checkbox" name="is_admin" value="1"> Administrateur</label>'
             '<span class="grow"></span><button class="btn green">Créer le compte</button></div></div></form>')
    return page("Administration · Utilisateurs", body, admin_tabs("users"))


def page_admin_user(username, q):
    need_admin()
    u = get_user(username)
    if not u:
        raise NotFound("Utilisateur introuvable")
    act = f"/-/admin/users/{quote(u['username'])}"
    a = Access(u)
    with db() as con:
        nkeys = con.execute("SELECT COUNT(*) FROM ssh_keys WHERE user_id=?", (u["id"],)).fetchone()[0]
        ntok = con.execute("SELECT COUNT(*) FROM tokens WHERE user_id=?", (u["id"],)).fetchone()[0]
    roles = sorted(a.org_roles.items())
    acc_html = "".join(f'<li>{ICON_ORG} <a href="/{quote(o)}">{e(o)}</a> : {ROLE_LABEL[ROLE_NAMES[l]]}</li>' for o, l in roles)
    acc_html += "".join(f'<li>{ICON_REPO} <a href="{url(r)}">{e(r)}</a> : {ROLE_LABEL[ROLE_NAMES[l]]}</li>' for r, l in sorted(a.repo_roles.items()))
    chk = lambda k: " checked" if u[k] else ""  # noqa: E731
    body = flash_from(q) + f'<h2 style="margin-top:0">{avatar(u["username"])} {e(u["username"])}</h2>'
    body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="do" value="update">'
             '<div class="boxhead"><b>Compte</b></div><div class="pad"><div class="grid2">'
             f'<div><label class="lbl">Nom complet</label><input type="text" name="full_name" class="wide" value="{e(u["full_name"])}"></div>'
             f'<div><label class="lbl">E-mail</label><input type="email" name="email" class="wide" value="{e(u["email"])}"></div>'
             f'<div><label class="lbl">Compte DSM associé <span class="muted">(pushes SSH du NAS attribués à ce compte)</span></label>'
             f'<input type="text" name="dsm_user" class="wide" value="{e(u["dsm_user"])}"></div>'
             f'<div><label class="lbl">Quota de dépôts personnels <span class="muted">(0 = illimité)</span></label>'
             f'<input type="number" name="quota" min="0" class="wide" value="{u["quota"]}"></div></div>'
             f'<div class="bar"><label><input type="checkbox" name="active" value="1"{chk("active")}> Actif</label>'
             f'<label><input type="checkbox" name="personal" value="1"{chk("personal")}> Dépôts personnels</label>'
             f'<label><input type="checkbox" name="is_admin" value="1"{chk("is_admin")}> Administrateur</label>'
             '<span class="grow"></span><button class="btn green">Enregistrer</button></div></div></form>')
    body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="do" value="password">'
             '<div class="boxhead"><b>Nouveau mot de passe</b></div><div class="pad">'
             '<input type="text" name="password" class="wide" required autocomplete="off" placeholder="8 caractères au moins">'
             '<p class="muted small">Les sessions ouvertes de cet utilisateur sont fermées.</p>'
             '<div class="bar" style="margin:0"><span class="grow"></span><button class="btn">Changer le mot de passe</button></div></div></form>')
    body += (f'<div class="box"><div class="boxhead"><b>Accès</b></div><div class="pad">'
             f'<p class="muted small">{nkeys} clé(s) SSH · {ntok} jeton(s) d\'accès.</p>'
             + (f"<ul class=plain>{acc_html}</ul>" if acc_html else '<p class="muted">Aucun accès particulier'
                + (" (administrateur : accès à tout)." if u["is_admin"] else ".") + "</p>") + "</div></div>")
    if u["id"] != REQ.user["id"]:
        body += ('<div class="box setting danger"><div class="boxhead"><b>Zone danger</b></div><div class="pad bar" style="margin:0">'
                 '<span class="grow">Supprime le compte, ses clés, jetons et appartenances. Ses dépôts personnels restent sur le NAS.</span>'
                 + mini_form(act, {"do": "delete"}, "", "Supprimer le compte", "btn red", f"Supprimer le compte {u['username']} ?")
                 + "</div></div>")
    return page(f"{u['username']} · Administration", body, admin_tabs("users"))


def post_admin(rest, f):
    need_admin()
    if rest == "users":
        try:
            u = create_user(f.get("username", ""), f.get("password", ""), f.get("full_name", ""), f.get("email", ""),
                            bool(f.get("is_admin")), bool(f.get("personal")))
        except FormError as ex:
            return redirect("/-/admin?" + urlencode({"err": str(ex)}))
        with _db_write, db() as con:
            audit(con, f"a créé le compte {u['username']}" + (" (administrateur)" if u["is_admin"] else ""))
        namespaces(True)
        return redirect(f"/-/admin/users/{quote(u['username'])}?" + urlencode({"msg": "Compte créé. Communiquez-lui son mot de passe provisoire."}))
    if rest.startswith("users/"):
        u = get_user(rest[6:])
        if not u:
            raise NotFound("Utilisateur introuvable")
        back = f"/-/admin/users/{quote(u['username'])}"
        do = f.get("do")
        self_ = u["id"] == REQ.user["id"]
        if do == "update":
            if self_ and (not f.get("is_admin") or not f.get("active")):
                return redirect(back + "?" + urlencode({"err": "Vous ne pouvez pas retirer vos propres droits d'administrateur."}))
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
                    audit(con, f"a {'donné' if f.get('is_admin') else 'retiré'} les droits d'administrateur "
                               f"{'à' if f.get('is_admin') else 'de'} {u['username']}")
                if bool(f.get("active")) != bool(u["active"]):
                    audit(con, f"a {'réactivé' if f.get('active') else 'désactivé'} le compte {u['username']}")
            _auth_cache.clear()
            write_authorized_keys()
            return redirect(back + "?" + urlencode({"msg": "Compte enregistré."}))
        if do == "password":
            try:
                set_password(u["id"], f.get("password", ""), REQ.cookies.get("gws_session") if self_ else None)
            except FormError as ex:
                return redirect(back + "?" + urlencode({"err": str(ex)}))
            return redirect(back + "?" + urlencode({"msg": "Mot de passe changé."}))
        if do == "delete" and not self_:
            with _db_write, db() as con:
                con.execute("DELETE FROM users WHERE id=?", (u["id"],))
                audit(con, f"a supprimé le compte {u['username']}")
            namespaces(True)
            _auth_cache.clear()
            write_authorized_keys()
            return redirect("/-/admin?" + urlencode({"msg": f"Compte {u['username']} supprimé."}))
        raise NotFound("Action inconnue")
    if rest == "mail":
        back = "/-/admin/mail?"
        # Le test enregistre d'abord le formulaire : il utilise donc les valeurs affichées, pas d'anciennes valeurs.
        err = save_smtp_settings(f)
        if err:
            return redirect(back + urlencode({"err": err}))
        with _db_write, db() as con:
            audit(con, "a modifié la configuration des e-mails (SMTP)")
        if f.get("do") == "test":
            to = f.get("to", "").strip() or REQ.user["email"]
            if "@" not in to:
                return redirect(back + urlencode({"err": "Configuration enregistrée. Indiquez l'adresse qui doit recevoir l'e-mail de test."}))
            s = smtp_settings()
            if not s["host"] or "@" not in s["sender"]:
                return redirect(back + urlencode({"err": "Configuration enregistrée, mais il manque "
                                                  + ("le serveur SMTP" if not s["host"] else "l'adresse d'expédition")
                                                  + " pour envoyer le test.", "to": to}))
            try:
                send_now([to], f"[{SITE_TITLE}] E-mail de test",
                         f"Bonjour,\n\nCet e-mail de test a été envoyé par gitwebsyno ({public_url()}) "
                         f"à la demande de {REQ.user['username']}.\nLa configuration SMTP fonctionne.\n")
            except Exception as ex:  # noqa: BLE001
                return redirect(back + urlencode({"err": "Échec de l'envoi : " + explain(ex), "to": to}))
            msg = f"Configuration enregistrée et e-mail de test envoyé à {to}. Vérifiez aussi les indésirables."
            if not s["enabled"]:
                return redirect(back + urlencode({"err": msg + " Attention : les notifications ne partiront pas tant que "
                                                  "« Envoyer les notifications par e-mail » n'est pas coché.", "to": to}))
            return redirect(back + urlencode({"msg": msg, "to": to}))
        return redirect(back + urlencode({"msg": "Configuration des e-mails enregistrée."}))
    if rest == "orgs":
        owner = get_user(f.get("owner", "")) if f.get("owner") else None
        try:
            name = create_org(f.get("name", ""), f.get("description", ""), owner, bool(f.get("move_same")))
        except (FormError, OSError) as ex:
            return redirect("/-/admin/orgs?" + urlencode({"err": str(ex)}))
        return redirect(f"/{quote(name)}?" + urlencode({"msg": f"Organisation {name} créée."}))
    raise NotFound("Page introuvable")


def page_admin_mail(q):
    need_admin()
    s = smtp_settings()
    st = last_status()
    chk = lambda k: " checked" if s[k] else ""  # noqa: E731
    sec = "".join(f'<option value="{k}"{" selected" if k == s["security"] else ""}>{e(v)}</option>' for k, v in SECURITY.items())
    state = ('<span class="badge green">Envoi activé</span>' if mail_ready()
             else '<span class="badge">Envoi désactivé</span>')
    last = ""
    if st:
        last = (f'<p class="small {"ko" if st.get("ok") is False else "muted"}">Dernière notification {when(st.get("at"))} : '
                f'{e(st.get("text", ""))}</p>')
    with db() as con:
        no_mail = [r["username"] for r in con.execute(
            "SELECT username FROM users WHERE active=1 AND email='' ORDER BY username COLLATE NOCASE")]
        off = [r["username"] for r in con.execute(
            "SELECT username FROM users WHERE active=1 AND email!='' AND notify=0 ORDER BY username COLLATE NOCASE")]
    warn = ""
    if no_mail:
        warn += ('<div class="flash warn">Comptes sans e-mail, qui ne reçoivent aucune notification : '
                 + ", ".join(f'<a href="/-/admin/users/{quote(n)}"><b>{e(n)}</b></a>' for n in no_mail)
                 + ". Ajoutez l'adresse dans la fiche du compte (ou chacun dans Mon compte).</div>")
    if off:
        warn += ('<div class="flash">Notifications coupées dans Mon compte : ' + ", ".join(e(n) for n in off) + ".</div>")
    body = flash_from(q) + warn + (
        '<p class="muted">Le NAS ne sait pas envoyer d\'e-mails : gitwebsyno passe par un serveur SMTP externe '
        '(celui de votre fournisseur d\'accès, Gmail, Outlook, OVH, Brevo, le relais SMTP de DSM…). '
        'Les e-mails préviennent des @mentions, des commentaires et réponses, des demandes de revue, '
        'des assignations et des fusions. Chacun peut les couper dans Mon compte.</p>'
        '<form method="post" action="/-/admin/mail" class="box setting">'
        f'<div class="boxhead"><b>Serveur SMTP</b> {state}</div><div class="pad">'
        '<div class="grid2">'
        f'<div><label class="lbl">Serveur</label><input type="text" name="host" class="wide" value="{e(s["host"])}" '
        'placeholder="smtp.gmail.com" autocomplete="off"></div>'
        f'<div class="grid2"><div><label class="lbl">Chiffrement</label><select name="security" id="smtp-sec">{sec}</select></div>'
        f'<div><label class="lbl">Port</label><input type="number" name="port" id="smtp-port" min="1" max="65535" class="wide" value="{s["port"]}"></div></div>'
        f'<div><label class="lbl">Identifiant <span class="muted">(vide : pas d\'authentification)</span></label>'
        f'<input type="text" name="user" class="wide" value="{e(s["user"])}" autocomplete="off"></div>'
        '<div><label class="lbl">Mot de passe '
        + ('<span class="muted">(enregistré ; laissez vide pour le garder)</span>' if s["password"] else
           '<span class="muted">(Gmail, Outlook… : mot de passe d\'application)</span>')
        + '</label><input type="password" name="password" class="wide" autocomplete="new-password"></div>'
        f'<div><label class="lbl">Adresse d\'expédition</label><input type="email" name="sender" class="wide" value="{e(s["sender"])}" '
        'placeholder="git@mon-domaine.fr"></div>'
        f'<div><label class="lbl">Nom de l\'expéditeur</label><input type="text" name="sender_name" class="wide" value="{e(s["sender_name"])}"></div>'
        '</div><div class="bar">'
        f'<label><input type="checkbox" name="enabled" value="1"{chk("enabled")}> Envoyer les notifications par e-mail</label>'
        f'<label><input type="checkbox" name="verify" value="1"{chk("verify")}> Vérifier le certificat du serveur</label>'
        + ('<label><input type="checkbox" name="clear_password" value="1"> Effacer le mot de passe</label>' if s["password"] else "")
        + '<span class="grow"></span><button class="btn green" name="do" value="save">Enregistrer</button></div>'
        + last
        + '<div class="bar" style="margin:12px 0 0;padding-top:12px;border-top:1px solid var(--border)">'
          '<b>E-mail de test</b>'
        + f'<input type="email" name="to" class="grow" value="{e(q.get("to") or REQ.user["email"])}" placeholder="vous@exemple.fr">'
        + '<button class="btn" name="do" value="test">Enregistrer et envoyer un e-mail de test</button></div>'
        + '</div></form>'
        '<script>(function(){var s=document.getElementById("smtp-sec"),p=document.getElementById("smtp-port"),'
        'd={starttls:587,ssl:465,none:25};s.addEventListener("change",function(){if(!p.value||[587,465,25].indexOf(+p.value)>=0)'
        'p.value=d[s.value]})})()</script>')
    return page("Administration · E-mails", body, admin_tabs("mail"))


def page_admin_audit(q):
    need_admin()
    body = (flash_from(q) + '<p class="muted">Les 500 derniers changements de comptes, d\'équipes et de droits.</p>'
            + audit_box(audit_rows(limit=500), "Journal"))
    return page("Administration · Journal", body, admin_tabs("audit"))


def page_admin_orgs(q):
    need_admin()
    repos = find_repos()
    orgs = namespaces(True)[0]
    rows = []
    for o in sorted(orgs, key=str.lower):
        n = sum(1 for r in repos if r.startswith(o + "/"))
        rows.append(f'<tr><td class="n">{ICON_ORG}<a href="/{quote(o)}"><b>{e(o)}</b></a>'
                    f'<span class="muted">{e(orgs[o]["description"])}</span></td>'
                    f'<td class="right muted small">{n} dépôt{"s" if n > 1 else ""} · '
                    f'{len(org_members(o))} membre(s) · {len(org_teams(o))} équipe(s)</td></tr>')
    body = flash_from(q) + ('<div class="box"><div class="boxhead"><b>Organisations</b></div>'
                            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows
                               else '<div class="empty">Aucune organisation.</div>') + "</div>")
    roots = [r for r in repos if "/" not in r]
    body += ('<form method="post" action="/-/admin/orgs" class="box"><div class="boxhead"><b>Nouvelle organisation</b></div><div class="pad">'
             '<div class="grid2"><div><label class="lbl">Nom <span class="muted">(nom du dossier sous le volume des dépôts)</span></label>'
             '<input type="text" name="name" class="wide" required placeholder="novaos"></div>'
             '<div><label class="lbl">Propriétaire <span class="muted">(facultatif)</span></label>'
             + (user_select("owner").replace(" required", "") or '<span class="muted">—</span>') + '</div></div>'
             '<label class="lbl">Description</label><input type="text" name="description" class="wide">'
             '<div class="bar"><label><input type="checkbox" name="move_same" value="1"> Si un dépôt porte déjà ce nom à la racine, '
             'le déplacer dans l\'organisation</label><span class="grow"></span><button class="btn green">Créer l\'organisation</button></div>'
             + (f'<p class="muted small">Dépôts à la racine : {", ".join(e(r) for r in sorted(roots))}. '
                'Pour en ranger un dans une organisation : dépôt → Paramètres → Transférer.</p>' if roots else "")
             + "</div></form>")
    return page("Administration · Organisations", body, admin_tabs("orgs"))


def page_profile(q, new_token=None):
    u = REQ.user
    with db() as con:
        keys = [dict(r) for r in con.execute("SELECT * FROM ssh_keys WHERE user_id=? ORDER BY id", (u["id"],))]
        toks = [dict(r) for r in con.execute("SELECT * FROM tokens WHERE user_id=? ORDER BY id", (u["id"],))]
    body = flash_from(q) + f'<h2 style="margin-top:0">{avatar(u["username"])} Mon compte · {e(u["username"])}</h2>'
    if new_token:
        body += (f'<div class="flash"><b>Nouveau jeton</b> : copiez-le maintenant, il ne sera plus affiché.'
                 f'<div class="clone" style="margin-top:8px"><input id="newtok" type="text" readonly value="{e(new_token)}">'
                 f'<button class="btn green" data-copy="newtok">Copier</button></div></div>')
    body += ('<form method="post" action="/-/profile" class="box setting"><input type="hidden" name="do" value="info">'
             '<div class="boxhead"><b>Profil</b></div><div class="pad"><div class="grid2">'
             f'<div><label class="lbl">Nom complet</label><input type="text" name="full_name" class="wide" value="{e(u["full_name"])}"></div>'
             f'<div><label class="lbl">E-mail <span class="muted">(commits de fusion, README initiaux et notifications)</span></label>'
             f'<input type="email" name="email" class="wide" value="{e(u["email"])}"></div></div>'
             '<div class="bar" style="margin:0">'
             f'<label><input type="checkbox" name="notify" value="1"{" checked" if u["notify"] else ""}> '
             'Me prévenir par e-mail (mentions, réponses, revues demandées, assignations, fusions)</label>'
             + ("" if mail_ready() else '<span class="muted small">L\'envoi d\'e-mails n\'est pas encore configuré par un administrateur.</span>')
             + ("" if u["email"] else '<span class="ko small">Sans e-mail, vous ne recevez aucune notification.</span>')
             + '<span class="grow"></span><button class="btn green">Enregistrer</button></div></div></form>')
    body += ('<form method="post" action="/-/profile" class="box setting"><input type="hidden" name="do" value="password">'
             '<div class="boxhead"><b>Mot de passe</b></div><div class="pad"><div class="grid2">'
             '<div><label class="lbl">Mot de passe actuel</label><input type="password" name="current" class="wide" required autocomplete="current-password"></div>'
             '<div></div><div><label class="lbl">Nouveau mot de passe</label><input type="password" name="password" class="wide" required autocomplete="new-password"></div>'
             '<div><label class="lbl">Confirmation</label><input type="password" name="password2" class="wide" required autocomplete="new-password"></div></div>'
             '<div class="bar" style="margin:0"><span class="grow"></span><button class="btn">Changer le mot de passe</button></div></div></form>')
    rows = "".join(f'<tr><td class="n">{ICON_KEY}<div><b>{e(k["title"])}</b><div class="mono muted">{e(k["fingerprint"])}</div></div></td>'
                   f'<td class="right muted small">ajoutée {when(k["created"])}'
                   + (f' · utilisée {when(k["last_used"])}' if k["last_used"] else " · jamais utilisée")
                   + " " + mini_form("/-/profile", {"do": "del_key", "id": k["id"]}, "", "Supprimer", "btn red", "Supprimer cette clé ?")
                   + "</td></tr>" for k in keys)
    ssh_note = "" if SSH_PORT > 0 else '<div class="flash warn">Le SSH intégré est désactivé (SSH_PORT=0).</div>'
    body += ('<div class="box"><div class="boxhead"><b>Clés SSH</b></div>' + ssh_note
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else '<div class="empty">Aucune clé SSH.</div>')
             + '<form method="post" action="/-/profile" class="pad" style="border-top:1px solid var(--border)">'
               '<input type="hidden" name="do" value="add_key">'
               '<label class="lbl">Titre</label><input type="text" name="title" class="wide" placeholder="MacBook">'
               '<label class="lbl">Clé publique <span class="muted">(contenu de ~/.ssh/id_ed25519.pub)</span></label>'
               '<textarea name="key" rows="3" required placeholder="ssh-ed25519 AAAA… moi@mac"></textarea>'
               '<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">Ajouter la clé</button></div></form></div>')
    rows = "".join(f'<tr><td class="n">{ICON_KEY}<b>{e(t["name"])}</b><span class="badge">{"lecture et écriture" if t["write"] else "lecture seule"}</span></td>'
                   f'<td class="right muted small">créé {when(t["created"])}'
                   + (f' · utilisé {when(t["last_used"])}' if t["last_used"] else " · jamais utilisé")
                   + " " + mini_form("/-/profile", {"do": "del_token", "id": t["id"]}, "", "Révoquer", "btn red", "Révoquer ce jeton ?")
                   + "</td></tr>" for t in toks)
    body += ('<div class="box"><div class="boxhead"><b>Jetons d\'accès</b> <span class="muted small">(à utiliser comme mot de passe pour git en HTTPS et pour l\'API)</span></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else '<div class="empty">Aucun jeton.</div>')
             + '<form method="post" action="/-/profile" class="pad bar" style="margin:0;border-top:1px solid var(--border)">'
               '<input type="hidden" name="do" value="add_token"><input type="text" name="name" placeholder="Nom du jeton (ex. MacBook)" required>'
               '<label><input type="checkbox" name="write" value="1" checked> Écriture (push)</label>'
               '<span class="grow"></span><button class="btn green">Créer un jeton</button></form></div>')
    host = urlsplit(public_url()).hostname or "IP_DU_NAS"
    ex = [f"git clone {(HTTP_CLONE_URL or public_url())}/organisation/depot.git   # identifiant + mot de passe ou jeton"]
    if SSH_PORT > 0:
        ex.append(f"git clone {SSH_CLONE_URL or f'ssh://git@{host}:{SSH_PUBLIC_PORT}'}/organisation/depot.git   # clé SSH")
    body += ('<div class="box"><div class="boxhead"><b>Cloner</b></div><pre class="plain mono">'
             + e("\n".join(ex)) + "</pre></div>")
    return page("Mon compte", body)


def post_profile(f):
    u = REQ.user
    do = f.get("do")
    back = "/-/profile"

    def done(msg=None, err=None):
        return redirect(back + "?" + urlencode({"err": err} if err else {"msg": msg}))

    try:
        if do == "info":
            with _db_write, db() as con:
                con.execute("UPDATE users SET full_name=?, email=?, notify=? WHERE id=?",
                            (f.get("full_name", "").strip()[:100], f.get("email", "").strip()[:200],
                             1 if f.get("notify") else 0, u["id"]))
            return done("Profil enregistré.")
        if do == "password":
            if not check_pw(f.get("current", ""), u["pw_hash"]):
                return done(err="Mot de passe actuel incorrect.")
            if f.get("password") != f.get("password2"):
                return done(err="Les deux mots de passe sont différents.")
            set_password(u["id"], f.get("password", ""), REQ.cookies.get("gws_session"))
            return done("Mot de passe changé. Vos autres sessions ont été fermées.")
        if do == "add_key":
            fp = add_ssh_key(f.get("key", ""), f.get("title", ""), user_id=u["id"])
            return done(f"Clé ajoutée : {fp}")
        if do == "del_key":
            with _db_write, db() as con:
                con.execute("DELETE FROM ssh_keys WHERE id=? AND user_id=?", (int(f.get("id") or 0), u["id"]))
            write_authorized_keys()
            return done("Clé supprimée.")
        if do == "add_token":
            tok = token_create(u["id"], f.get("name", ""), bool(f.get("write")))
            return 200, HTML, page_profile({"msg": "Jeton créé."}, tok), {}
        if do == "del_token":
            with _db_write, db() as con:
                con.execute("DELETE FROM tokens WHERE id=? AND user_id=?", (int(f.get("id") or 0), u["id"]))
            _auth_cache.clear()
            return done("Jeton révoqué.")
    except (FormError, ValueError) as ex:
        return done(err=str(ex))
    raise NotFound("Action inconnue")


def page_new_repo(q, err=""):
    a = acc()
    targets = a.create_targets()
    if not targets:
        return page("Nouveau dépôt", '<div class="box empty">Vous ne pouvez créer de dépôt nulle part. '
                                     'Demandez à un administrateur ou au propriétaire d\'une organisation.</div>')
    cur = q.get("owner", targets[0])
    opts = "".join(f'<option value="{e(t)}"{" selected" if t == cur else ""}>'
                   + (e(t) + (" (personnel)" if t == me() else "") if t else "(racine, sans organisation)") + "</option>"
                   for t in targets)
    body = ((f'<div class="flash err">{e(err)}</div>' if err else "") + flash_from(q)
            + '<form method="post" action="/-/new" class="box newrepo"><div class="boxhead"><b>Nouveau dépôt</b></div><div class="pad">'
            f'<div class="bar"><div><label class="lbl">Propriétaire</label><select name="owner">{opts}</select></div><span style="font-size:20px;margin-top:22px">/</span>'
            f'<div class="grow"><label class="lbl">Nom du dépôt</label><input type="text" name="name" class="wide" style="margin:0" required value="{e(q.get("name", ""))}" placeholder="mon-projet"></div></div>'
            f'<label class="lbl">Description <span class="muted">(facultatif)</span></label><input type="text" name="description" class="wide" value="{e(q.get("description", ""))}">'
            f'<label class="lbl">Branche par défaut</label><input type="text" name="branch" value="{e(q.get("branch", "main"))}">'
            '<div class="bar" style="margin-top:12px"><label><input type="checkbox" name="readme" value="1"> Créer un README initial</label>'
            '<span class="grow"></span><button class="btn green">Créer le dépôt</button></div></div></form>')
    return page("Nouveau dépôt", body)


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
    return redirect(url(name) + "?" + urlencode({"msg": "Dépôt créé."}))
