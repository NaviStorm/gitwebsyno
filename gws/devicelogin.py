"""Connexion de git par le navigateur (« device flow », comme gh auth login ou Git Credential Manager).

1. L'outil git-credential-gitwebsyno demande un code : POST /api/device/code → code d'appareil (secret, gardé par
   l'outil) et code utilisateur court (ABCD-EFGH) à saisir sur /-/device.
2. La personne, connectée au site (mot de passe, 2FA, clé d'accès…), ouvre /-/device, vérifie le code et autorise.
   gitwebsyno crée alors un jeton d'accès (lecture et écriture, 1 an, révocable dans Mon compte → Jetons).
3. L'outil interroge POST /api/device/token toutes les 5 secondes et reçoit le jeton une seule fois ; git le range
   dans le trousseau du système.
Les codes vivent en mémoire 15 minutes. L'outil se télécharge sur /-/tools/git-credential-gitwebsyno.
"""
import os
import secrets
import threading
import time

from .i18n import T
from .config import e, HTML, redirect, REQ
from .db import _db_write, db, public_url
from .accounts import audit, note_fail, throttled, token_create
from .web import auth_page, flash_from, page

JSON = "application/json; charset=utf-8"
TTL = 900
INTERVAL = 5
TOKEN_DAYS = 365
_ALPHA = "BCDFGHJKLMNPQRSTVWXZ"  # sans voyelles (pas de mots) ni caractères ambigus
_codes = {}   # device_code → dict
_guard = threading.Lock()
TOOL = os.path.join(os.path.dirname(__file__), "tools", "git-credential-gitwebsyno")


def _json(status, data):
    import json
    return status, JSON, json.dumps(data, ensure_ascii=False), {}


def _purge():
    now = time.time()
    for k in [k for k, v in _codes.items() if v["expires"] < now - 60]:
        del _codes[k]


def _by_user_code(uc):
    uc = (uc or "").upper().replace(" ", "").replace("-", "")
    with _guard:
        for v in _codes.values():
            if v["user_code"].replace("-", "") == uc and v["expires"] >= time.time():
                return v
    return None


def api_code(f):
    if throttled(REQ.ip):
        return _json(429, {"error": "slow_down"})
    note_fail(REQ.ip)  # au plus 10 demandes de code en 10 minutes par adresse IP
    dc = secrets.token_urlsafe(32)
    uc = "".join(secrets.choice(_ALPHA) for _ in range(8))
    uc = uc[:4] + "-" + uc[4:]
    with _guard:
        _purge()
        _codes[dc] = {"device_code": dc, "user_code": uc, "client": " ".join(f.get("client", "git").split())[:80] or "git",
                      "ip": REQ.ip, "expires": time.time() + TTL, "status": "pending", "token": None, "username": None,
                      "polled": 0.0}
    return _json(200, {"device_code": dc, "user_code": uc, "verification_uri": public_url().rstrip("/") + "/-/device",
                       "expires_in": TTL, "interval": INTERVAL})


def api_token(f):
    dc = f.get("device_code", "")
    with _guard:
        v = _codes.get(dc)
        if not v or v["expires"] < time.time():
            _codes.pop(dc, None)
            return _json(400, {"error": "expired_token"})
        now = time.time()
        if now - v["polled"] < INTERVAL - 1:
            v["polled"] = now
            return _json(400, {"error": "slow_down"})
        v["polled"] = now
        if v["status"] == "denied":
            del _codes[dc]
            return _json(400, {"error": "access_denied"})
        if v["status"] != "approved":
            return _json(400, {"error": "authorization_pending"})
        del _codes[dc]  # le jeton n'est remis qu'une fois
    return _json(200, {"username": v["username"], "token": v["token"], "token_type": "basic"})


def page_device(q, err=""):
    uc = q.get("code", "")
    v = _by_user_code(uc) if uc else None
    if v and v["status"] == "pending":
        client = f'<b>{e(v["client"])}</b>'
        inner = (f'<form method="post" action="/-/device" class="box"><div class="boxhead"><b>{T("Autoriser git sur un appareil")}</b></div>'
                 f'<div class="pad"><p>{T("Vérifiez que ce code est bien celui affiché dans votre terminal :")}</p>'
                 f'<p class="mono" style="font-size:28px;letter-spacing:4px;text-align:center;margin:12px 0">{e(v["user_code"])}</p>'
                 f'<p>{T("Appareil : {client}", client=client)}<br>'
                 f'<span class="muted small">{T("Adresse : {ip}", ip=e(v["ip"]))}</span></p>'
                 f'<p class="muted small">{T("Si vous autorisez, gitwebsyno crée un jeton d’accès (lecture et écriture, valable 1 an) pour {user}. Vous pourrez le révoquer dans Mon compte → Jetons.", user=e(REQ.user["username"]))}</p>'
                 f'<input type="hidden" name="code" value="{e(v["user_code"])}">'
                 f'<div class="bar" style="margin:0"><button class="btn red" name="do" value="deny">{T("Refuser")}</button>'
                 f'<span class="grow"></span><button class="btn green" name="do" value="approve">{T("Autoriser")}</button></div></div></form>')
        return auth_page(T("Connexion de git"), inner, q, err)
    if uc and not err:
        err = T("Code inconnu ou expiré : relancez la commande git.")
    inner = (f'<form method="get" action="/-/device" class="box"><div class="boxhead"><b>{T("Connexion de git")}</b></div>'
             f'<div class="pad"><p class="muted small">{T("Saisissez le code affiché dans votre terminal par git-credential-gitwebsyno.")}</p>'
             f'<input type="text" name="code" class="wide" required autofocus autocomplete="off" placeholder="ABCD-EFGH" '
             f'style="font-size:22px;letter-spacing:3px;text-align:center;text-transform:uppercase">'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Continuer")}</button></div></div></form>')
    return auth_page(T("Connexion de git"), inner, q, err)


def post_device(f):
    v = _by_user_code(f.get("code"))
    if not v or v["status"] != "pending":
        return 400, HTML, page_device({}, T("Code inconnu ou expiré : relancez la commande git.")), {}
    u = REQ.user
    if f.get("do") == "approve":
        tok = token_create(u["id"], v["client"], True, TOKEN_DAYS)
        with _guard:
            v.update(status="approved", token=tok, username=u["username"])
        with _db_write, db() as con:
            audit(con, "a autorisé git sur l'appareil « {client} »", client=v["client"])
        body = (f'<div class="box pad"><h2 style="margin-top:0">✓ {T("Appareil autorisé")}</h2>'
                f'<p>{T("Vous pouvez revenir à votre terminal : git va recevoir son jeton dans quelques secondes.")}</p>'
                f'<a class="btn" href="/-/profile">{T("Voir mes jetons")}</a></div>')
        return 200, HTML, auth_page(T("Connexion de git"), body), {}
    with _guard:
        v["status"] = "denied"
    return 200, HTML, auth_page(T("Connexion de git"), f'<div class="box pad">{T("Connexion refusée. Aucun jeton n’a été créé.")}</div>'), {}


def page_tool():
    with open(TOOL, "rb") as fh:
        return 200, "text/x-python; charset=utf-8", fh.read(), {
            "Content-Disposition": 'attachment; filename="git-credential-gitwebsyno"'}


def setup_box():
    base = public_url().rstrip("/")
    cmd = (f"curl -fsSL {base}/-/tools/git-credential-gitwebsyno -o ~/.local/bin/git-credential-gitwebsyno\n"
           f"chmod +x ~/.local/bin/git-credential-gitwebsyno\n"
           f"~/.local/bin/git-credential-gitwebsyno setup {base}")
    login = f'<span class="mono">git-credential-gitwebsyno login {e(base)}</span>'
    return (f'<div class="box"><div class="boxhead"><b>{T("Connecter git par le navigateur")}</b></div><div class="pad">'
            f'<p class="muted small">{T("Comme « gh auth login » : au premier push, git ouvre le navigateur, vous autorisez l’appareil et le jeton est rangé dans le trousseau. Plus de mot de passe à taper. À faire une fois par ordinateur (macOS, Linux ; Python 3 requis) :")}</p>'
            f'<pre class="plain mono">{e(cmd)}</pre>'
            f'<p class="muted small">{T("Connexion immédiate, sans attendre le premier push : {cmd}", cmd=login)}</p></div></div>')
