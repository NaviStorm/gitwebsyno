"""Miroirs : copier un dépôt vers un autre serveur (miroir sortant, ex. GitHub) ou le recopier depuis un autre serveur
(miroir entrant).

- Sortant (push) : après chaque push ou fusion, et au plus tard dans la minute, gitwebsyno pousse branches et tags
  (git push --prune, forcé) vers l'URL. Le wiki et les références internes ne sont pas poussés.
- Entrant (pull) : toutes les N minutes (et sur demande), gitwebsyno récupère branches et tags de l'URL et remplace
  les siens (git fetch --prune, forcé) ; les PR, la CI et les webhooks voient ces changements comme un push.
URL en https:// (ou http://). Identifiant et jeton/mot de passe facultatifs, gardés dans la base de gitwebsyno et
transmis à git par GIT_ASKPASS (jamais dans l'URL ni dans la ligne de commande). Réglages : Paramètres → Miroirs
(Mainteneur).
L'état de la CI d'un dépôt recopié de GitHub peut y être publié : voir github_status.py.
"""
import hashlib
import os
import queue
import stat
import subprocess
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .i18n import T
from .config import DATA_DIR, GIT_ENV
from .db import _db_write, db, now_iso
from . import github_status
from .gitrepo import find_repos, fix_ownership, git, repo_lock

REFSPECS = ["+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"]
_q = queue.Queue()
_worker = {"t": None}
_running = set()
_guard = threading.Lock()
ASKPASS = os.path.join(DATA_DIR, "gws-askpass.sh")


def valid_url(u):
    p = urlsplit((u or "").strip())
    return p.scheme in ("https", "http") and bool(p.hostname) and not p.username and not p.password


def mirrors_of(name, direction=None):
    with db() as con:
        sql, args = "SELECT * FROM mirrors WHERE repo=?", [name]
        if direction:
            sql += " AND direction=?"
            args.append(direction)
        return [dict(r) for r in con.execute(sql + " ORDER BY id", args)]


def _askpass():
    if not os.path.exists(ASKPASS):
        with open(ASKPASS, "w") as fh:
            fh.write('#!/bin/sh\ncase "$1" in\n  Username*|username*) printf "%s\\n" "$GWS_MIRROR_USER" ;;\n'
                     '  *) printf "%s\\n" "$GWS_MIRROR_PASS" ;;\nesac\n')
        os.chmod(ASKPASS, stat.S_IRWXU)
    return ASKPASS


def _env(m):
    return dict(GIT_ENV, GIT_ASKPASS=_askpass(), GIT_TERMINAL_PROMPT="0", GWS_MIRROR_USER=m["username"] or "git",
                GWS_MIRROR_PASS=m["secret"] or "")


def _fingerprint(repo):
    out = git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags", check=False)
    return hashlib.sha1(out.encode()).hexdigest()


def _refs(repo):
    out = git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", check=False)
    return dict(reversed(ln.split(" ", 1)) for ln in out.splitlines() if " " in ln)


def _save(mid, ok, err="", fp=None):
    with _db_write, db() as con:
        con.execute("UPDATE mirrors SET last_run=?, last_status=?, last_error=?" + (", fingerprint=?" if fp else "")
                    + " WHERE id=?", (now_iso(), "ok" if ok else "error", (err or "")[-1000:], *([fp] if fp else []), mid))


def _clean(err, m):
    if m.get("secret"):
        err = err.replace(m["secret"], "***")
    return err.strip()


def run(mid):
    """Exécute un miroir (dans le fil des miroirs). Renvoie (ok, message)."""
    with db() as con:
        r = con.execute("SELECT * FROM mirrors WHERE id=?", (mid,)).fetchone()
    if not r:
        return False, T("Miroir introuvable.")
    m = dict(r)
    repo = find_repos().get(m["repo"])
    if not repo:
        return False, T("Dépôt introuvable : {name}", name=m["repo"])
    with _guard:
        if mid in _running:
            return False, T("Synchronisation déjà en cours.")
        _running.add(mid)
    try:
        if m["direction"] == "push":
            fp = _fingerprint(repo)
            p = subprocess.run(["git", "-c", "credential.helper=", "--git-dir", repo, "push", "--porcelain", "--prune",
                                m["url"], *REFSPECS], capture_output=True, env=_env(m), timeout=900)
            ok = p.returncode == 0
            err = "" if ok else _clean(p.stderr.decode("utf-8", "replace"), m)
            _save(mid, ok, err, fp if ok else None)
            return ok, err
        with repo_lock(repo):
            before = _refs(repo)
            p = subprocess.run(["git", "-c", "credential.helper=", "--git-dir", repo, "fetch", "--prune", "--no-write-fetch-head",
                                m["url"], *REFSPECS], capture_output=True, env=_env(m), timeout=900)
            fix_ownership(repo)
            after = _refs(repo)
        ok = p.returncode == 0
        err = "" if ok else _clean(p.stderr.decode("utf-8", "replace"), m)
        _save(mid, ok, err)
        changed = [f"{before.get(ref, '0' * 40)} {after.get(ref, '0' * 40)} {ref}"
                   for ref in sorted(set(before) | set(after)) if before.get(ref) != after.get(ref)]
        if ok and changed:
            from .prs import api_push
            try:
                api_push({"path": [repo], "pusher": [T("miroir")], "internal": ["1"], "refs": ["\n".join(changed)], "opt": []})
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            find_repos(True)
        return ok, err
    except subprocess.TimeoutExpired:
        _save(mid, False, T("Délai dépassé."))
        return False, T("Délai dépassé.")
    finally:
        with _guard:
            _running.discard(mid)


def _loop():
    while True:
        mid = _q.get()
        try:
            run(mid)
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def enqueue(mid):
    if _worker["t"] is None or not _worker["t"].is_alive():
        _worker["t"] = threading.Thread(target=_loop, name="gitwebsyno-mirrors", daemon=True)
        _worker["t"].start()
    _q.put(mid)


def after_push(name):
    """Appelé après un push ou une fusion : met en file les miroirs sortants du dépôt."""
    try:
        for m in mirrors_of(name, "push"):
            if m["enabled"]:
                enqueue(m["id"])
    except Exception:  # noqa: BLE001
        traceback.print_exc()


def tick():
    """Chaque minute : miroirs entrants arrivés à échéance, miroirs sortants dont les références ont changé."""
    now = datetime.now(timezone.utc)
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM mirrors WHERE enabled=1")]
    repos = find_repos()
    for m in rows:
        repo = repos.get(m["repo"])
        if not repo or m["id"] in _running:
            continue
        if m["direction"] == "pull":
            last = datetime.fromisoformat(m["last_run"]) if m["last_run"] else None
            if not last or now - last >= timedelta(minutes=max(5, m["interval_min"] or 60)):
                enqueue(m["id"])
        elif m["last_status"] == "error":
            # en échec : nouvel essai toutes les 15 minutes (ou au prochain push)
            if m["last_run"] and now - datetime.fromisoformat(m["last_run"]) >= timedelta(minutes=15):
                enqueue(m["id"])
        elif m["fingerprint"] != _fingerprint(repo):
            enqueue(m["id"])


def add(name, direction, url_, username, secret, interval):
    if direction not in ("push", "pull"):
        raise ValueError(T("Sens du miroir inconnu."))
    if not valid_url(url_):
        raise ValueError(T("URL invalide : https://serveur/chemin.git (sans identifiant dans l’URL)."))
    if direction == "pull" and mirrors_of(name, "pull"):
        raise ValueError(T("Ce dépôt a déjà un miroir entrant."))
    with _db_write, db() as con:
        cur = con.execute("INSERT INTO mirrors(repo,direction,url,username,secret,interval_min,enabled,created) "
                          "VALUES(?,?,?,?,?,?,1,?)",
                          (name, direction, url_.strip(), (username or "").strip()[:200], secret or "",
                           max(5, min(1440, interval or 60)), now_iso()))
        return cur.lastrowid


def remove(name, mid):
    with _db_write, db() as con:
        return con.execute("DELETE FROM mirrors WHERE id=? AND repo=?", (mid, name)).rowcount


def set_enabled(name, mid, on):
    with _db_write, db() as con:
        con.execute("UPDATE mirrors SET enabled=? WHERE id=? AND repo=?", (1 if on else 0, mid, name))


def status_text(m):
    """Fragment HTML (when() renvoie une balise <time>)."""
    if not m["last_run"]:
        return T("jamais synchronisé")
    from .web import when
    if m["last_status"] == "ok":
        return T("synchronisé {when}", when=when(m["last_run"]))
    return T("échec {when}", when=when(m["last_run"]))


def _sleep_until_done(mid, timeout=30):
    """Pour « Synchroniser maintenant » : attend la fin (au plus timeout secondes) pour afficher le résultat."""
    end = time.time() + timeout
    with db() as con:
        start = con.execute("SELECT last_run FROM mirrors WHERE id=?", (mid,)).fetchone()
    start = start["last_run"] if start else None
    while time.time() < end:
        time.sleep(0.5)
        with db() as con:
            r = con.execute("SELECT last_run, last_status, last_error FROM mirrors WHERE id=?", (mid,)).fetchone()
        if r and r["last_run"] != start and mid not in _running:
            return dict(r)
    return None


# --------------------------------------------------------------------------- Paramètres → Miroirs

def settings_box(name, act):
    from .config import e
    from .web import mini_form
    rows = ""
    for m in mirrors_of(name):
        st = m["last_status"]
        badge = (f'<span class="badge">{T("sortant") if m["direction"] == "push" else T("entrant")}</span>'
                 + ("" if m["enabled"] else f' <span class="badge">{T("désactivé")}</span>'))
        status = f'<span class="{"ok" if st == "ok" else "ko" if st == "error" else "muted"}">{status_text(m)}</span>'
        err = f'<div class="ko small mono" style="white-space:pre-wrap">{e(m["last_error"][-400:])}</div>' if st == "error" and m["last_error"] else ""
        every = (f' · {T("toutes les {n} min", n=m["interval_min"])}' if m["direction"] == "pull" else "")
        who = f' · {e(m["username"])}' if m["username"] else ""
        rows += (f'<tr><td class="n"><div><b class="mono">{e(m["url"])}</b> {badge}'
                 f'<div class="muted small">{status}{every}{who}</div>{err}{github_status.token_box(m, act)}</div></td><td class="right small">'
                 + mini_form(act, {"section": "mirrors", "do": "sync", "id": m["id"]}, "", T("Synchroniser maintenant"), "btn small")
                 + mini_form(act, {"section": "mirrors", "do": "toggle", "id": m["id"]}, "",
                             T("Désactiver") if m["enabled"] else T("Activer"), "btn small")
                 + mini_form(act, {"section": "mirrors", "do": "del", "id": m["id"]}, "", T("Supprimer"), "btn small red",
                             T("Supprimer ce miroir ?"))
                 + "</td></tr>")
    sep = ' style="border-top:1px solid var(--border)"' if rows else ""
    return (f'<div class="box setting" id="mirrors"><div class="boxhead"><b>{T("Miroirs")}</b> <span class="muted small">'
            f'{T("(copie automatique vers ou depuis un autre serveur Git, par exemple GitHub)")}</span></div>'
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "")
            + f'<form method="post" action="{act}" class="pad"{sep}>'
              '<input type="hidden" name="section" value="mirrors"><input type="hidden" name="do" value="add">'
              f'<div class="grid2"><div><label class="lbl">{T("Sens")}</label><select name="direction">'
              f'<option value="push">{T("Sortant : pousser ce dépôt vers l’URL après chaque push")}</option>'
              f'<option value="pull">{T("Entrant : recopier ce dépôt depuis l’URL régulièrement")}</option></select></div>'
              f'<div><label class="lbl">{T("Toutes les (minutes, miroir entrant)")}</label>'
              f'<input type="number" name="interval" min="5" max="1440" value="60"></div></div>'
              f'<label class="lbl">URL</label><input type="url" name="url" class="wide" required placeholder="https://github.com/moi/projet.git">'
              f'<div class="grid2"><div><label class="lbl">{T("Identifiant")} <span class="muted">{T("(facultatif)")}</span></label>'
              f'<input type="text" name="username" class="wide" autocomplete="off"></div>'
              f'<div><label class="lbl">{T("Jeton ou mot de passe")} <span class="muted">{T("(facultatif)")}</span></label>'
              f'<input type="password" name="secret" class="wide" autocomplete="new-password"></div></div>'
              f'<p class="muted small">{T("GitHub : identifiant GitHub et jeton « fine-grained » avec le droit Contents en écriture sur ce seul dépôt. Le miroir sortant remplace les branches et tags de la destination (push forcé, branches supprimées comprises). Le miroir entrant remplace ceux d’ici : ne poussez pas directement dans un dépôt recopié.")}</p>'
              f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Ajouter le miroir")}</button></div></form></div>')


def post_settings(name, f, done):
    from .accounts import audit
    do = f.get("do")
    try:
        mid = int(f.get("id") or 0)
    except ValueError:
        mid = 0
    if do == "add":
        try:
            interval = int(f.get("interval") or 60)
        except ValueError:
            interval = 60
        try:
            new = add(name, f.get("direction"), f.get("url", ""), f.get("username", ""), f.get("secret", ""), interval)
        except ValueError as ex:
            return done(err=str(ex))
        with _db_write, db() as con:
            audit(con, "a ajouté un miroir {dir} {url} à {repo}", repo=name, url=f.get("url", "").strip(),
                  dir={"t": "sortant" if f.get("direction") == "push" else "entrant"})
        enqueue(new)
        return done(T("Miroir ajouté : première synchronisation en cours."))
    m = next((x for x in mirrors_of(name) if x["id"] == mid), None)
    if not m:
        return done(err=T("Miroir introuvable."))
    if do == "del":
        remove(name, mid)
        with _db_write, db() as con:
            audit(con, "a supprimé le miroir {url} de {repo}", repo=name, url=m["url"])
        return done(T("Miroir supprimé."))
    if do in ("status", "status_del"):
        try:
            github_status.set_token(m, f.get("token") if do == "status" else "")
        except ValueError as ex:
            return done(err=str(ex))
        with _db_write, db() as con:
            audit(con, "a enregistré le jeton GitHub du miroir {url} de {repo}" if do == "status"
                  else "a retiré le jeton GitHub du miroir {url} de {repo}", repo=name, url=m["url"])
        return done(T("Jeton enregistré : l’état de la CI sera publié sur GitHub.") if do == "status" else T("Jeton retiré."))
    if do == "toggle":
        set_enabled(name, mid, not m["enabled"])
        return done(T("Miroir activé.") if not m["enabled"] else T("Miroir désactivé."))
    if do == "sync":
        enqueue(mid)
        github_status.retry(mid)
        r = _sleep_until_done(mid)
        if r is None:
            return done(T("Synchronisation en cours."))
        return done(T("Synchronisation réussie.")) if r["last_status"] == "ok" else done(err=T("Échec de la synchronisation : {err}", err=r["last_error"][-300:]))
    return done(err=T("Action inconnue."))
