"""Publie sur GitHub l'état de la CI des dépôts recopiés de là-bas (miroir entrant).

- Un jeton par miroir, distinct de celui de la copie : jeton « fine-grained » limité au dépôt, avec le seul droit
  Commit statuses en écriture. Il est gardé dans la base comme les autres secrets, jamais affiché ni journalisé.
- L'état publié est noté sur l'exécution (ci_runs.published) : un fil à part envoie tout ce qui n'est pas à jour.
  GitHub lent ou injoignable ne ralentit donc jamais la CI, et un redémarrage ne perd rien.
- Seule la dernière exécution d'un commit compte, comme dans gitwebsyno.
"""
import json
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from .i18n import T
from .config import GITHUB_URL, VERSION, url
from .db import _db_write, db, now_iso, public_url

API = "https://api.github.com" if GITHUB_URL == "https://github.com" else GITHUB_URL + "/api/v3"
CONTEXT = "gitwebsyno"
MAX_AGE = 7              # jours : au-delà, un état jamais publié est abandonné
RETRY = 60               # secondes, après une panne passagère
RETRY_REFUSED = 900      # après un refus (jeton invalide, droit manquant…)
STATE = {"queued": "pending", "running": "pending", "success": "success", "failure": "failure"}  # sinon « error »

_worker = {"t": None}
_lock = threading.Lock()
_wake = threading.Event()
_paused = {}             # {id du miroir: heure du prochain essai}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Ne suit aucune redirection : le jeton ne part que vers l'API de GitHub."""

    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def github_repo(u):
    """« compte/dépôt » d'une URL de GitHub, sinon None."""
    m = re.fullmatch(re.escape(GITHUB_URL) + r"/([\w.-]+)/([\w.-]+?)(?:\.git)?/?", (u or "").strip(), re.I | re.A)
    return f"{m[1]}/{m[2]}" if m else None


def wake():
    """Une exécution a changé d'état."""
    with _lock:
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_loop, name="gitwebsyno-github", daemon=True)
            _worker["t"].start()
    _wake.set()


def retry(mid):
    """Réessaie sans attendre (« Synchroniser maintenant »), par exemple après avoir ajouté un droit au jeton."""
    _paused.pop(mid, None)
    wake()


def _loop():
    while True:
        _wake.wait(30)
        _wake.clear()
        try:
            _publish_all()
        except Exception:  # noqa: BLE001 : base occupée… on réessaie
            traceback.print_exc()


def _publish_all():
    since = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE)).isoformat()
    with db() as con:
        todo = [dict(r) for r in con.execute(
            "SELECT m.id AS mirror, m.url, m.status_token, r.id, r.repo, r.sha, r.state FROM mirrors m JOIN ci_runs r ON r.repo=m.repo "
            "WHERE m.direction='pull' AND m.enabled=1 AND m.status_token!='' AND r.published!=r.state AND r.created>=? AND r.planned='' "
            "AND r.id=(SELECT MAX(id) FROM ci_runs WHERE repo=r.repo AND sha=r.sha AND planned='') ORDER BY r.id DESC", (since,))]
    for r in todo:
        if _paused.get(r["mirror"], 0) > time.monotonic():
            continue
        error, wait = _send(r)
        if wait:
            _paused[r["mirror"]] = time.monotonic() + wait
        with _db_write, db() as con:
            if not wait:
                con.execute("UPDATE ci_runs SET published=? WHERE id=?", (r["state"], r["id"]))
            if error is not None:  # sauf si le jeton a changé pendant l'envoi
                con.execute("UPDATE mirrors SET status_time=?, status_error=? WHERE id=? AND status_token=?",
                            (now_iso(), error, r["mirror"], r["status_token"]))


def _send(r):
    """(erreur, délai avant un nouvel essai). Erreur "" : publié ; None : rien à signaler. Délai 0 : ne pas réessayer."""
    body = {"state": STATE.get(r["state"], "error"), "context": CONTEXT, "target_url": public_url() + url(r["repo"], f"ci/{r['id']}"),
            "description": _description(r["state"])}
    req = urllib.request.Request(
        f"{API}/repos/{quote(github_repo(r['url']) or '')}/statuses/{r['sha']}", json.dumps(body).encode(), method="POST",
        headers={"Authorization": "Bearer " + r["status_token"], "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": f"gitwebsyno/{VERSION}"})
    try:
        with _opener.open(req, timeout=15):
            return "", 0
    except urllib.error.HTTPError as ex:
        try:
            msg = str(json.loads(ex.read(20_000))["message"])
        except (OSError, ValueError, KeyError, TypeError):
            msg = ""
        if ex.code == 422 and "No commit found" in msg:
            return None, 0  # branche créée ici, absente de GitHub
        hint = {401: T("jeton refusé ou expiré"), 404: T("dépôt introuvable avec ce jeton")}.get(ex.code, "")
        if ex.code == 403 and "not accessible" in msg:  # un 403 peut aussi venir de la limite d'appels
            hint = T("il manque au jeton le droit Commit statuses en écriture")
        error = f"HTTP {ex.code} : " + " · ".join(x for x in (hint, msg[:200]) if x)
        wait = 0 if ex.code == 422 else RETRY if ex.code >= 500 else RETRY_REFUSED
    except Exception as ex:  # noqa: BLE001 : réseau, DNS, TLS…
        error, wait = str(getattr(ex, "reason", "") or ex)[:200] or type(ex).__name__, RETRY
    return error.replace(r["status_token"], "***"), wait


def _description(state):
    from .ci import STATES
    return T("CI {state}", state=STATES.get(state, state))


# --------------------------------------------------------------------------- Paramètres → Miroirs

def set_token(m, token):
    """Enregistre (ou retire, si vide) le jeton d'un miroir ; ValueError s'il ne convient pas."""
    token = (token or "").strip()
    if token:
        if m["direction"] != "pull" or not github_repo(m["url"]):
            raise ValueError(T("L’état de la CI ne se publie que pour un miroir entrant de GitHub."))
        if not re.fullmatch(r"[A-Za-z0-9_]{10,300}", token):
            raise ValueError(T("Ce texte n’est pas un jeton GitHub."))
    with _db_write, db() as con:
        con.execute("UPDATE mirrors SET status_token=?, status_time=NULL, status_error='' WHERE id=?", (token, m["id"]))
        if token:  # republier la dernière exécution montre tout de suite si le jeton marche
            con.execute("UPDATE ci_runs SET published='' WHERE id=(SELECT MAX(id) FROM ci_runs WHERE repo=? AND planned='')", (m["repo"],))
    retry(m["id"])


def token_box(m, act):
    """Sous un miroir entrant de GitHub : le jeton et le résultat du dernier envoi."""
    if m["direction"] != "pull" or not github_repo(m["url"]):
        return ""
    from .config import e
    from .web import mini_form, when
    if not m["status_token"]:
        status = f'<span class="muted">{T("non publié")}</span>'
    elif m["status_error"]:
        status = f'<span class="ko">{T("échec {when}", when=when(m["status_time"]))}</span> <span class="ko mono">{e(m["status_error"])}</span>'
    elif m["status_time"]:
        status = f'<span class="ok">{T("publié {when}", when=when(m["status_time"]))}</span>'
    else:
        status = f'<span class="muted">{T("jeton enregistré, rien de publié pour l’instant")}</span>'
    remove = (mini_form(act, {"section": "mirrors", "do": "status_del", "id": m["id"]}, "", T("Retirer le jeton"), "btn small red")
              if m["status_token"] else "")
    return (f'<div class="small" style="margin-top:8px">{T("État de la CI sur GitHub")} : {status}'
            f'<div class="bar" style="margin:4px 0"><form method="post" action="{act}" class="bar" style="margin:0">'
            f'<input type="hidden" name="section" value="mirrors"><input type="hidden" name="do" value="status"><input type="hidden" name="id" value="{m["id"]}">'
            f'<input type="password" name="token" required autocomplete="new-password" aria-label="{T("Jeton GitHub")}" '
            f'placeholder="{T("Remplacer le jeton GitHub") if m["status_token"] else T("Jeton GitHub")}">'
            f'<button class="btn small">{T("Enregistrer")}</button></form>{remove}</div>'
            f'<div class="muted">{T("Jeton « fine-grained » limité à ce dépôt, avec le seul droit Commit statuses : Read and write.")}</div></div>')
