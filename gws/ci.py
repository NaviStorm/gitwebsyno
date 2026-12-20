"""CI légère : au push, lance le script .gitwebsyno/ci.sh du commit poussé et affiche ✓ ou ✗.

- Activée dépôt par dépôt par un administrateur (Paramètres → CI) : le script vient du dépôt, donc de toute
  personne qui peut y pousser.
- Le script tourne dans le conteneur, dans une copie du code (sans .git), sous un compte sans droits (nobody)
  quand gitwebsyno tourne en root, avec un environnement minimal (aucune variable de gitwebsyno), et un délai maximal.
- Une seule exécution à la fois, dans l'ordre des push. Journal gardé en base (200 Ko au plus).
"""
import io
import os
import queue
import shutil
import signal
import subprocess
import tarfile
import tempfile
import threading
import traceback

from .i18n import T, TDict
from .config import DATA_DIR, e, url
from .db import _db_write, db, now_iso, public_url
from .gitrepo import gconf, git

SCRIPT = ".gitwebsyno/ci.sh"
MAX_LOG = 200_000
NOBODY = 65534
STATES = TDict({"queued": "en attente", "running": "en cours", "success": "réussie", "failure": "échouée",
                "error": "erreur"})
ICONS = {"queued": ("●", "ci-wait"), "running": ("●", "ci-run"), "success": ("✓", "ci-ok"), "failure": ("✗", "ci-ko"),
         "error": ("!", "ci-ko")}

_queue = queue.Queue()
_worker = {"t": None}
_lock = threading.Lock()


def enabled(repo):
    return gconf(repo, "gitwebsyno.ci").lower() == "true"


def timeout_min(repo):
    try:
        return max(1, min(120, int(gconf(repo, "gitwebsyno.citimeout", "10"))))
    except ValueError:
        return 10


def has_script(repo, sha):
    return git(repo, "cat-file", "-t", f"{sha}:{SCRIPT}", check=False).strip() == "blob"


# --------------------------------------------------------------------------- base

def latest(name, sha):
    with db() as con:
        r = con.execute("SELECT * FROM ci_runs WHERE repo=? AND sha=? ORDER BY id DESC LIMIT 1", (name, sha)).fetchone()
    return dict(r) if r else None


def latest_many(name, shas):
    shas = list(shas)
    if not shas:
        return {}
    out = {}
    with db() as con:
        for i in range(0, len(shas), 400):
            part = shas[i:i + 400]
            q = ",".join("?" * len(part))
            for r in con.execute(f"SELECT * FROM ci_runs WHERE repo=? AND sha IN ({q}) ORDER BY id", (name, *part)):
                out[r["sha"]] = dict(r)
    return out


def run_get(name, run_id):
    with db() as con:
        r = con.execute("SELECT * FROM ci_runs WHERE repo=? AND id=?", (name, run_id)).fetchone()
    return dict(r) if r else None


def runs(name, limit=50):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT id, repo, sha, branch, state, pusher, created, started, finished, exit_code "
                                             "FROM ci_runs WHERE repo=? ORDER BY id DESC LIMIT ?", (name, limit))]


def _update(run_id, **fields):
    with _db_write, db() as con:
        con.execute(f"UPDATE ci_runs SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), run_id))


def badge(run, name=None, text=False):
    """Pastille ✓ / ✗ / ● avec un lien vers le journal."""
    if not run:
        return ""
    sym, cls = ICONS.get(run["state"], ("?", ""))
    label = T("CI {state}", state=STATES.get(run["state"], run["state"]))
    inner = f'{sym} {e(label)}' if text else sym
    href = url(name or run["repo"], f"ci/{run['id']}")
    return f'<a class="ci {cls}" href="{href}" title="{e(label)}">{inner}</a>'


# --------------------------------------------------------------------------- exécution

def enqueue(name, repo, branch, sha, pusher):
    """Appelé au push. Renvoie la ligne à afficher dans le terminal, ou None."""
    if not enabled(repo) or not has_script(repo, sha):
        return None
    t = now_iso()
    with _db_write, db() as con:
        cur = con.execute("INSERT INTO ci_runs(repo,sha,branch,state,pusher,created) VALUES(?,?,?,?,?,?)",
                          (name, sha, branch, "queued", pusher or "", t))
        run_id = cur.lastrowid
    _start_worker()
    _queue.put((name, repo, run_id))
    return T("CI lancée : {url}", url=public_url() + url(name, f"ci/{run_id}"))


def _start_worker():
    with _lock:
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_run_loop, name="gitwebsyno-ci", daemon=True)
            _worker["t"].start()


def _run_loop():
    while True:
        name, repo, run_id = _queue.get()
        try:
            _execute(name, repo, run_id)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            _update(run_id, state="error", finished=now_iso(), log=traceback.format_exc()[-MAX_LOG:])


def _drop_privileges():
    os.setsid()
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(NOBODY)
        os.setuid(NOBODY)
    os.umask(0o022)


def _chown_tree(path, uid):
    for root, dirs, files in os.walk(path):
        for n in dirs + files:
            try:
                os.lchown(os.path.join(root, n), uid, uid)
            except OSError:
                pass
    os.chown(path, uid, uid)


def _execute(name, repo, run_id):
    run = run_get(name, run_id)
    if not run:
        return
    _update(run_id, state="running", started=now_iso())
    tmp = tempfile.mkdtemp(prefix="gws-ci-")
    try:
        work = os.path.join(tmp, "src")
        os.makedirs(work)
        data = git(repo, "archive", "--format=tar", run["sha"], binary=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(work, filter="data")  # noqa: S202 : filtre « data » (pas de lien hors du dossier)
        del data
        if os.geteuid() == 0:
            _chown_tree(tmp, NOBODY)
        env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": tmp, "LANG": "C.UTF-8",
               "LC_ALL": "C.UTF-8", "CI": "true", "GITWEBSYNO": "1", "GWS_REPO": name, "GWS_BRANCH": run["branch"],
               "GWS_SHA": run["sha"], "GWS_PUSHER": run["pusher"], "TMPDIR": tmp}
        limit = timeout_min(repo) * 60
        p = subprocess.Popen(["sh", SCRIPT], cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, preexec_fn=_drop_privileges)
        out = bytearray()
        state = {"timeout": False}
        killer = threading.Timer(limit, lambda: _kill(p, state))
        killer.start()
        try:
            for chunk in iter(lambda: p.stdout.read1(65536), b""):
                if len(out) < MAX_LOG:
                    out += chunk[:MAX_LOG - len(out)]
            rc = p.wait()
        finally:
            killer.cancel()
        log = out.decode("utf-8", "replace")
        if len(out) >= MAX_LOG:
            log += "\n" + T("… journal tronqué (200 Ko).")
        if state["timeout"]:
            log += "\n" + T("Délai dépassé ({n} min) : script arrêté.", n=timeout_min(repo))
        _update(run_id, state="success" if rc == 0 else "failure", exit_code=rc, finished=now_iso(), log=log)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _kill(p, state):
    state["timeout"] = True
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


def recover():
    """Au démarrage : les exécutions interrompues par un arrêt passent en erreur ; dossier de données protégé."""
    with _db_write, db() as con:
        con.execute("UPDATE ci_runs SET state='error', finished=?, log=log || ? WHERE state IN ('queued','running')",
                    (now_iso(), "\n" + T("Interrompue par un redémarrage de gitwebsyno.")))
    try:
        if os.geteuid() == 0:
            os.chmod(DATA_DIR, 0o700)  # le script de CI (compte nobody) ne doit pas lire la base
    except OSError:
        pass


def rerun(name, repo, run, pusher):
    return enqueue(name, repo, run["branch"], run["sha"], pusher)
