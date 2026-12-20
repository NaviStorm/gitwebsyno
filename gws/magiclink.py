"""Connexion par lien envoyé par e-mail (« lien magique »), en option.

L'administrateur l'active dans Administration → E-mails (il faut un serveur SMTP). Sur la page de connexion, on donne
son identifiant ou son adresse : gitwebsyno envoie un lien à usage unique, valable 15 minutes. Le lien ouvre une page
avec un bouton « Se connecter » (un clic de plus, pour que les antivirus de messagerie qui ouvrent les liens ne le
consomment pas). Si la double authentification est activée sur le compte, le code est demandé ensuite.
Seul le condensat du jeton est gardé en base. Le git en HTTPS n'est pas concerné.
"""
import hashlib
import secrets
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .i18n import site_title, T, user_lang
from .config import e, HTML, redirect, REQ
from .db import _db_write, db, kv_get, kv_set, public_url
from .accounts import get_user, note_fail, session_cookie, session_create, throttled
from .web import auth_page, safe_next

TTL_MIN = 15
_last_sent = {}
_guard = threading.Lock()


def enabled():
    from .mail import mail_ready
    return kv_get("magic_login") == "1" and mail_ready()


def set_enabled(on):
    kv_set("magic_login", "1" if on else "")


def _hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _find_user(ident):
    ident = (ident or "").strip()
    if not ident:
        return None
    u = get_user(ident)
    if not u and "@" in ident:
        with db() as con:
            rows = con.execute("SELECT * FROM users WHERE email=? COLLATE NOCASE AND active=1", (ident,)).fetchall()
        u = dict(rows[0]) if len(rows) == 1 else None
    return u if u and u["active"] and "@" in (u.get("email") or "") else None


def create_link(uid, nxt="/"):
    tok = secrets.token_urlsafe(32)
    exp = (_now() + timedelta(minutes=TTL_MIN)).isoformat(timespec="seconds")
    with _db_write, db() as con:
        con.execute("DELETE FROM login_links WHERE expires<?", (_now().isoformat(timespec="seconds"),))
        con.execute("INSERT INTO login_links(hash,user_id,expires,next) VALUES(?,?,?,?)", (_hash(tok), uid, exp, nxt))
    return tok


def consume(tok):
    """Renvoie (user_id, next) si le jeton est valable, et l'efface ; sinon None."""
    if not tok:
        return None
    h = _hash(tok)
    with _db_write, db() as con:
        r = con.execute("SELECT * FROM login_links WHERE hash=?", (h,)).fetchone()
        if not r:
            return None
        con.execute("DELETE FROM login_links WHERE hash=?", (h,))
    if r["expires"] < _now().isoformat(timespec="seconds"):
        return None
    return r["user_id"], r["next"] or "/"


def valid(tok):
    with db() as con:
        r = con.execute("SELECT expires FROM login_links WHERE hash=?", (_hash(tok or ""),)).fetchone()
    return bool(r) and r["expires"] >= _now().isoformat(timespec="seconds")


def _send(u, link):
    from .mail import send_now
    lang = getattr(REQ, "lang", None)
    try:
        REQ.lang = user_lang(u)
        text = (T("Bonjour {name},", name=u.get("full_name") or u["username"]) + "\n\n"
                + T("Pour vous connecter à {site}, ouvrez ce lien (valable {n} minutes, utilisable une seule fois) :",
                    site=site_title(), n=TTL_MIN) + "\n\n" + link + "\n\n"
                + T("Si vous n'avez rien demandé, ignorez cet e-mail : personne ne peut se connecter sans ce lien."))
        send_now([u["email"]], f"[{site_title()}] " + T("Votre lien de connexion"), text)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    finally:
        REQ.lang = lang


# --------------------------------------------------------------------------- pages

def page_request(q, err=""):
    if not enabled():
        return redirect("/-/login")
    if q.get("t"):
        return page_confirm(q)
    nxt = safe_next(q.get("next", "/"))
    inner = (f'<form method="post" action="/-/login/link" class="box"><div class="boxhead"><b>{T("Recevoir un lien de connexion")}</b></div>'
             f'<div class="pad"><p class="muted small">{T("Indiquez votre identifiant ou votre adresse e-mail : vous recevrez un lien qui vous connecte en un clic.")}</p>'
             f'<label class="lbl">{T("Identifiant ou e-mail")}</label>'
             f'<input type="text" name="ident" class="wide" required autofocus autocomplete="username" value="{e(q.get("ident", ""))}">'
             f'<input type="hidden" name="next" value="{e(nxt)}">'
             f'<div class="bar" style="margin:0"><a class="btn" href="/-/login?{urlencode({"next": nxt})}">{T("Retour")}</a>'
             f'<span class="grow"></span><button class="btn green">{T("Envoyer le lien")}</button></div></div></form>')
    return 200, HTML, auth_page(T("Connexion"), inner, q, err), {}


def page_confirm(q):
    tok = q.get("t", "")
    if not valid(tok):
        return 410, HTML, auth_page(T("Connexion"), f'<div class="box pad">{T("Ce lien de connexion a expiré ou a déjà servi.")} '
                                    f'<a href="/-/login/link">{T("Demander un nouveau lien")}</a></div>'), {}
    inner = (f'<form method="post" action="/-/login/link" class="box"><div class="boxhead"><b>{T("Connexion")}</b></div>'
             f'<div class="pad"><p>{T("Cliquez pour ouvrir votre session sur cet appareil.")}</p>'
             f'<input type="hidden" name="t" value="{e(tok)}">'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Se connecter")}</button></div></div></form>')
    return 200, HTML, auth_page(T("Connexion"), inner), {}


def post_link(f):
    if not enabled():
        return redirect("/-/login")
    ip = REQ.ip
    if f.get("t"):
        if throttled(ip):
            return 429, HTML, auth_page(T("Connexion"), "", None, T("Trop d'essais : réessayez dans quelques minutes.")), {}
        got = consume(f["t"])
        u = get_user(uid=got[0]) if got else None
        if not u or not u["active"]:
            note_fail(ip)
            return 410, HTML, auth_page(T("Connexion"), f'<div class="box pad">{T("Ce lien de connexion a expiré ou a déjà servi.")} '
                                        f'<a href="/-/login/link">{T("Demander un nouveau lien")}</a></div>'), {}
        if u.get("totp_secret"):
            from . import twofa
            from .pages_account import page_login_code
            return 200, HTML, page_login_code(twofa.pending_create(u["id"]), got[1]), {}
        tok = session_create(u["id"])
        return redirect(safe_next(got[1]), {"Set-Cookie": session_cookie(tok)})
    if throttled(ip):
        return 429, HTML, auth_page(T("Connexion"), "", None, T("Trop d'essais : réessayez dans quelques minutes.")), {}
    note_fail(ip)  # chaque demande compte : 10 demandes en 10 minutes par adresse IP au plus
    nxt = safe_next(f.get("next", "/"))
    u = _find_user(f.get("ident"))
    if u:
        with _guard:
            recent = time.time() - _last_sent.get(u["id"], 0) < 60
            if not recent:
                _last_sent[u["id"]] = time.time()
        if not recent:
            link = public_url().rstrip("/") + "/-/login/link?" + urlencode({"t": create_link(u["id"], nxt)})
            threading.Thread(target=_send, args=(u, link), daemon=True).start()
    # Même réponse que le compte existe ou non : la page ne révèle pas quels comptes existent.
    inner = (f'<div class="box pad"><p>{T("Si un compte avec une adresse e-mail correspond, un lien de connexion vient d’y être envoyé. Il est valable {n} minutes.", n=TTL_MIN)}</p>'
             f'<p class="muted small">{T("Rien reçu ? Vérifiez les indésirables, ou connectez-vous avec votre mot de passe.")}</p>'
             f'<a class="btn" href="/-/login?{urlencode({"next": nxt})}">{T("Retour")}</a></div>')
    return 200, HTML, auth_page(T("Connexion"), inner), {}
