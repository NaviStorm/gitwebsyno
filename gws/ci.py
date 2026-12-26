"""CI : au push, lance les tâches décrites par .gitwebsyno/ci.ini (ou le script .gitwebsyno/ci.sh) du commit poussé.

- Activée dépôt par dépôt par un administrateur (Paramètres → CI) : les scripts viennent du dépôt, donc de toute
  personne qui peut y pousser.
- Une exécution (ci_runs) regroupe une ou plusieurs tâches (ci_jobs). Une tâche « nas » tourne dans le conteneur ;
  les autres attendent un exécuteur, un programme installé sur une autre machine (voir runners.py).
- Tâches « nas » : une à la fois, dans une copie du code (sans .git), sous un compte sans droits (nobody) quand
  gitwebsyno tourne en root, avec un environnement minimal (aucune variable de gitwebsyno), et un délai maximal.
- La file d'attente est dans la base : un redémarrage n'interrompt que les tâches « nas » en cours.
"""
import codecs
import io
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback

from .i18n import T, TDict
from .config import DATA_DIR, e, url
from .db import _db_write, db, now_iso, public_url
from .gitrepo import default_branch, find_repos, gconf, git, is_archived
from . import ci_files, ci_schedule, ci_secrets, github_status
from .ci_config import ConfigError, NAS, parse, select as select_jobs

SCRIPT = ".gitwebsyno/ci.sh"
CONFIG = ".gitwebsyno/ci.ini"
MAX_LOG = 500_000        # caractères gardés par tâche : le début et la fin
HEAD_LOG = 100_000
MAX_TIMEOUT = 720        # minutes
LOST_AFTER = 180         # secondes sans nouvelles d'un exécuteur
NOBODY = 65534
SECRET_UID = 65533        # tâches avec des variables secrètes : ce qu'une autre tâche aurait laissé tourner n'y a pas accès
RUNNER_TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "gitwebsyno-runner")
STATES = TDict({"queued": "en attente", "running": "en cours", "success": "réussie", "failure": "échouée",
                "error": "erreur", "cancelled": "annulée", "skipped": "ignorée"})
ICONS = {"queued": ("●", "ci-wait"), "running": ("●", "ci-run"), "success": ("✓", "ci-ok"), "failure": ("✗", "ci-ko"),
         "error": ("!", "ci-ko"), "cancelled": ("⊘", "ci-off"), "skipped": ("–", "ci-off")}
ACTIVE = ("queued", "running")

ON_FINISH = []           # fonctions appelées quand une tâche se termine (file de fusion)

_worker = {"t": None}
_lock = threading.Lock()
_wake = threading.Event()


def enabled(repo):
    return gconf(repo, "gitwebsyno.ci").lower() == "true"


def _int_conf(repo, key, default, low, high):
    try:
        return max(low, min(high, int(gconf(repo, key, str(default)))))
    except ValueError:
        return default


def timeout_min(repo):
    return _int_conf(repo, "gitwebsyno.citimeout", 10, 1, MAX_TIMEOUT)


def keep_days(repo):
    """Durée de vie des fichiers produits."""
    return _int_conf(repo, "gitwebsyno.cikeep", 30, 1, 365)


def _has(repo, sha, path):
    return git(repo, "cat-file", "-t", f"{sha}:{path}", check=False).strip() == "blob"


def load_jobs(repo, sha):
    """Tâches du commit ; None s'il n'a ni ci.ini ni ci.sh ; ConfigError si ci.ini est mal écrit."""
    if _has(repo, sha, CONFIG):
        return parse(git(repo, "cat-file", "blob", f"{sha}:{CONFIG}")[:200_000], timeout_min(repo))
    if _has(repo, sha, SCRIPT):
        return [{"name": "ci.sh", "machine": [NAS], "script": f"sh {SCRIPT}\n", "after": [], "files": [],
                 "timeout": timeout_min(repo), "when": ""}]
    return None


# --------------------------------------------------------------------------- base

RUN_COLS = "id, repo, sha, branch, state, pusher, created, started, finished, exit_code, planned"
JOB_COLS = ("id, run_id, name, machine, script, after, files, timeout, state, runner_id, runner, "
            "started, finished, exit_code, seen, log_bytes, secrets")


def latest(name, sha):
    """Dernière exécution d'un commit au push : une tâche planifiée ne change pas son résultat."""
    with db() as con:
        r = con.execute("SELECT * FROM ci_runs WHERE repo=? AND sha=? AND planned='' ORDER BY id DESC LIMIT 1", (name, sha)).fetchone()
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
            for r in con.execute(f"SELECT {RUN_COLS} FROM ci_runs WHERE repo=? AND planned='' AND sha IN ({q}) ORDER BY id", (name, *part)):
                out[r["sha"]] = dict(r)
    return out


def run_get(name, run_id):
    with db() as con:
        r = con.execute("SELECT * FROM ci_runs WHERE repo=? AND id=?", (name, run_id)).fetchone()
    return dict(r) if r else None


def runs(name, limit=50):
    with db() as con:
        return [dict(r) for r in con.execute(f"SELECT {RUN_COLS} FROM ci_runs WHERE repo=? ORDER BY id DESC LIMIT ?", (name, limit))]


def _job(r):
    d = dict(r)
    d["after"], d["files"] = json.loads(d["after"]), json.loads(d["files"])
    return d


def jobs_of(run_ids):
    """{id d'exécution: [tâches, sans leur journal]}"""
    out = {i: [] for i in run_ids}
    if out:
        with db() as con:
            for r in con.execute(f"SELECT {JOB_COLS} FROM ci_jobs WHERE run_id IN ({','.join('?' * len(out))}) ORDER BY id", tuple(out)):
                out[r["run_id"]].append(_job(r))
    return out


def job_get(job_id):
    """Une tâche et son exécution (repo, sha, branch, pusher), ou None."""
    with db() as con:
        r = con.execute(f"SELECT {', '.join('j.' + c.strip() for c in JOB_COLS.split(','))}, r.repo, r.sha, r.branch, r.pusher, r.planned "
                        "FROM ci_jobs j JOIN ci_runs r ON r.id=j.run_id WHERE j.id=?", (job_id,)).fetchone()
    return _job(r) if r else None


def job_log(job_id):
    with db() as con:
        r = con.execute("SELECT log FROM ci_jobs WHERE id=?", (job_id,)).fetchone()
    return r["log"] if r else ""


def state_icon(state, text=False):
    sym, cls = ICONS.get(state, ("?", ""))
    label = STATES.get(state, state)
    return f'<span class="ci {cls}" title="{e(label)}">{sym}{" " + e(label) if text else ""}</span>'


def badge(run, name=None, text=False):
    """Pastille ✓ / ✗ / ● avec un lien vers le journal."""
    if not run:
        return ""
    sym, cls = ICONS.get(run["state"], ("?", ""))
    label = T("CI {state}", state=STATES.get(run["state"], run["state"]))
    inner = f'{sym} {e(label)}' if text else sym
    href = url(name or run["repo"], f"ci/{run['id']}")
    return f'<a class="ci {cls}" href="{href}" title="{e(label)}">{inner}</a>'


def jobs_line(run, name):
    """Une pastille par tâche (page de la pull request) ; rien s'il n'y en a qu'une."""
    jobs = jobs_of([run["id"]])[run["id"]]
    if len(jobs) < 2:
        return ""
    return '<div class="cijobs">' + "".join(
        f'<a href="{url(name, f"ci/{run["id"]}", job=j["id"])}">{state_icon(j["state"])} {e(j["name"])}</a>' for j in jobs) + "</div>"


# --------------------------------------------------------------------------- file d'attente

def _trusted(name, branch, pusher):
    """Une branche recopiée d'un fork vient peut-être de quelqu'un qui ne peut pas pousser ici."""
    if not branch.startswith("fork/"):
        return True
    from .accounts import Access, get_user, WRITE
    u = get_user(pusher) if pusher else None
    return bool(u and u["active"]) and Access(u).repo(name) >= WRITE


def enqueue(name, repo, branch, sha, pusher):
    """Appelé au push. Renvoie la ligne à afficher dans le terminal, ou None."""
    run = launch(name, repo, branch, sha, pusher)
    if branch == default_branch(repo):
        ci_schedule.tick_repo(name, repo, time.time())
    if not run:
        return None
    link = public_url() + url(name, f"ci/{run[0]}")
    return T("CI en erreur : {msg} {url}", msg=run[1], url=link) if run[1] else T("CI lancée : {url}", url=link)


def launch(name, repo, branch, sha, pusher, planned=()):
    """Crée une exécution : les tâches du push, ou les tâches planifiées données et celles dont elles dépendent.
    Renvoie (numéro, erreur), ou None s'il n'y a rien à lancer."""
    if not enabled(repo):
        return None
    error = ""
    try:
        jobs = load_jobs(repo, sha) or []
        jobs = select_jobs(jobs, planned) if planned else [j for j in jobs if not j["when"]]
        if not jobs:
            return None
    except ConfigError as ex:
        jobs, error = [], T("{file} : {msg}", file=CONFIG, msg=ex)
    trusted = _trusted(name, branch, pusher)
    t = now_iso()
    with _db_write, db() as con:
        run_id = con.execute("INSERT INTO ci_runs(repo,sha,branch,state,pusher,created,finished,log,planned) VALUES(?,?,?,?,?,?,?,?,?)",
                             (name, sha, branch, "error" if error else "queued", pusher or "", t, t if error else None, error,
                              json.dumps(list(planned), ensure_ascii=False) if planned else "")).lastrowid
        for j in jobs:
            held = j["machine"] != [NAS] and not trusted
            con.execute("INSERT INTO ci_jobs(run_id,name,machine,script,after,files,timeout,state,finished,log) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (run_id, j["name"], ", ".join(j["machine"]), j["script"], json.dumps(j["after"], ensure_ascii=False),
                         json.dumps(j["files"], ensure_ascii=False), j["timeout"], "error" if held else "queued", t if held else None,
                         T("Cette branche vient d'un fork : un développeur du dépôt doit relire le code puis relancer la CI "
                           "pour qu'il tourne sur vos machines.") if held else ""))
        if jobs:
            _settle(con, run_id)
    _start_worker()
    github_status.wake()
    return run_id, error


def _settle(con, run_id):
    """Après tout changement d'état d'une tâche : ignore les tâches devenues impossibles, met à jour l'exécution."""
    jobs = [_job(r) for r in con.execute(f"SELECT {JOB_COLS} FROM ci_jobs WHERE run_id=? ORDER BY id", (run_id,))]
    state = {j["name"]: j["state"] for j in jobs}
    t = now_iso()
    changed = True
    while changed:
        changed = False
        for j in jobs:
            if state[j["name"]] == "queued" and any(state[a] not in ("queued", "running", "success") for a in j["after"]):
                con.execute("UPDATE ci_jobs SET state='skipped', finished=? WHERE id=?", (t, j["id"]))
                state[j["name"]] = "skipped"
                changed = True
    vals = set(state.values())
    if vals == {"queued"}:
        run = "queued"
    elif vals & set(ACTIVE):
        run = "running"
    else:
        run = next((s for s in ("failure", "error", "cancelled") if s in vals), "success")
    codes = [j["exit_code"] for j in jobs if j["exit_code"] is not None]
    done = run not in ACTIVE
    con.execute("UPDATE ci_runs SET state=?, started=CASE WHEN ?='queued' THEN NULL ELSE COALESCE(started, ?) END, finished=?, exit_code=? "
                "WHERE id=?", (run, run, t, t if done else None, (next((c for c in codes if c), 0) if codes else None) if done else None, run_id))


def ready_jobs(nas):
    """Tâches en attente dont les précédentes ont réussi, les plus anciennes d'abord : (id, dépôt, étiquettes)."""
    with db() as con:
        rows = [dict(r) for r in con.execute(
            f"SELECT j.id, j.run_id, j.after, j.machine, r.repo FROM ci_jobs j JOIN ci_runs r ON r.id=j.run_id "
            f"WHERE j.state='queued' AND j.machine{'=' if nas else '!='}? ORDER BY j.id", (NAS,))]
        out = []
        for j in rows:
            after = json.loads(j["after"])
            if after:
                ok = {r["name"] for r in con.execute("SELECT name FROM ci_jobs WHERE run_id=? AND state='success'", (j["run_id"],))}
                if not set(after) <= ok:
                    continue
            out.append((j["id"], j["repo"], set(j["machine"].split(", "))))
    return out


def claim(job_id, runner_id=None, runner=""):
    """Réserve une tâche. False si quelqu'un d'autre l'a prise ou si elle a été annulée."""
    with _db_write, db() as con:
        n = con.execute("UPDATE ci_jobs SET state='running', started=?, seen=?, runner_id=?, runner=? WHERE id=? AND state='queued'",
                        (now_iso(), time.time(), runner_id, runner, job_id)).rowcount
        if n:
            _settle(con, con.execute("SELECT run_id FROM ci_jobs WHERE id=?", (job_id,)).fetchone()[0])
    if n:
        github_status.wake()
    return bool(n)


def _trim(log):
    if len(log) <= MAX_LOG:
        return log
    mark = "\n" + T("… journal trop long : partie centrale retirée …") + "\n"
    return log[:HEAD_LOG] + mark + log[-(MAX_LOG - HEAD_LOG - 100_000):]


def append_log(job_id, text, offset=None, size=None):
    """Ajoute au journal d'une tâche en cours. offset (octets déjà envoyés) rend un renvoi sans effet.
    False si la tâche n'est plus en cours : il faut l'arrêter."""
    with _db_write, db() as con:
        r = con.execute("SELECT j.state, j.log_bytes, j.secrets, r.repo FROM ci_jobs j JOIN ci_runs r ON r.id=j.run_id WHERE j.id=?",
                        (job_id,)).fetchone()
        if not r or r["state"] != "running":
            return False
        if text and (offset is None or offset >= r["log_bytes"]):
            log = con.execute("SELECT log FROM ci_jobs WHERE id=?", (job_id,)).fetchone()[0]
            shown = text.replace("\0", "")
            if r["secrets"]:
                shown = ci_secrets.mask(con, job_id, r["repo"], shown)
            con.execute("UPDATE ci_jobs SET log=?, log_bytes=?, seen=? WHERE id=?",
                        (_trim(log + shown), (offset or 0) + (size or len(text)) if offset is not None
                         else r["log_bytes"] + len(text), time.time(), job_id))
        else:
            con.execute("UPDATE ci_jobs SET seen=? WHERE id=?", (time.time(), job_id))
    return True


def finish(job_id, state, exit_code=None, note=""):
    """Termine une tâche en cours ou en attente. False si elle l'était déjà."""
    with _db_write, db() as con:
        r = con.execute("SELECT j.run_id, j.state, j.log, j.secrets, r.repo FROM ci_jobs j JOIN ci_runs r ON r.id=j.run_id WHERE j.id=?",
                        (job_id,)).fetchone()
        if not r or r["state"] not in ACTIVE:
            return False
        log = r["log"]
        if r["secrets"]:
            log += ci_secrets.mask(con, job_id, r["repo"], "", final=True)
            note = ci_secrets.mask(con, job_id, r["repo"], note, final=True)
        if note:
            log += ("" if not log or log.endswith("\n") else "\n") + note + "\n"
        con.execute("UPDATE ci_jobs SET state=?, exit_code=?, finished=?, log=? WHERE id=?", (state, exit_code, now_iso(), log, job_id))
        _settle(con, r["run_id"])
    _wake.set()
    github_status.wake()
    for cb in ON_FINISH:
        cb()
    return True


def cancel(run_id, who):
    """Annule les tâches en attente et en cours ; l'exécuteur l'apprend à son prochain envoi de journal."""
    for j in reversed(jobs_of([run_id])[run_id]):
        if j["state"] in ACTIVE:
            finish(j["id"], "cancelled", note=T("Annulée par {who}.", who=who))


def rerun(name, repo, run, pusher):
    return launch(name, repo, run["branch"], run["sha"], pusher, json.loads(run["planned"] or "[]"))


def job_env(job):
    return {"CI": "true", "GITWEBSYNO": "1", "GWS_REPO": job["repo"], "GWS_BRANCH": job["branch"], "GWS_SHA": job["sha"],
            "GWS_PUSHER": job["pusher"], "GWS_RUN": str(job["run_id"]), "GWS_JOB": job["name"],
            "GWS_EVENT": "schedule" if job["planned"] else "push"}


def inputs(job):
    """Fichiers des tâches « après », à remettre en place avant celle-ci."""
    by_name = {j["name"]: j["id"] for j in jobs_of([job["run_id"]])[job["run_id"]]}
    out = {}
    for a in job["after"]:
        for f in ci_files.files_of([by_name[a]]):
            out[f["path"]] = f
    return list(out.values())


# --------------------------------------------------------------------------- tâches « nas »

def _start_worker():
    with _lock:
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_run_loop, name="gitwebsyno-ci", daemon=True)
            _worker["t"].start()
    _wake.set()


def _run_loop():
    while True:
        try:
            job_id = _next_nas()
            if job_id is None:
                _wake.wait(30)
                _wake.clear()
                continue
            try:
                _execute(job_get(job_id))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                finish(job_id, "error", note=traceback.format_exc()[-5000:])
        except Exception:  # noqa: BLE001 : base occupée… on réessaie
            traceback.print_exc()
            time.sleep(5)


def _next_nas():
    for job_id, name, _labels in ready_jobs(nas=True):
        repo = find_repos().get(name)
        if repo and enabled(repo) and not is_archived(repo) and claim(job_id, runner="nas"):
            return job_id
    return None


def _drop_privileges(uid):
    def drop():
        os.setsid()
        if os.geteuid() == 0:
            os.setgroups([])
            os.setgid(uid)
            os.setuid(uid)
        os.umask(0o022)
    return drop


def _chown_tree(path, uid):
    for root, dirs, files in os.walk(path):
        for n in dirs + files:
            try:
                os.lchown(os.path.join(root, n), uid, uid)
            except OSError:
                pass
    os.chown(path, uid, uid)


def _execute(job):
    tmp = tempfile.mkdtemp(prefix="gws-ci-")
    try:
        work = os.path.join(tmp, "src")
        os.makedirs(work)
        data = git(find_repos()[job["repo"]], "archive", "--format=tar", job["sha"], binary=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(work, filter="data")  # noqa: S202 : filtre « data » (pas de lien hors du dossier)
        del data
        for f in inputs(job):
            ci_files.place(f, work)
        given = ci_secrets.give(job, find_repos()[job["repo"]])
        uid = SECRET_UID if given else NOBODY
        with open(os.path.join(tmp, "job.sh"), "w", encoding="utf-8") as fh:
            fh.write(job["script"])
        if os.geteuid() == 0:
            _chown_tree(tmp, uid)
        env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": tmp, "LANG": "C.UTF-8",
               "LC_ALL": "C.UTF-8", "TMPDIR": tmp, **job_env(job)}
        p = subprocess.Popen(["sh", "-e", os.path.join(tmp, "job.sh")], cwd=work, env={**env, **given}, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=_drop_privileges(uid))
        why = _follow(p, job)
        if why == "cancelled":
            return
        note = T("Délai dépassé ({n} min) : script arrêté.", n=job["timeout"]) if why == "timeout" else ""
        rc = p.returncode
        state = "success" if rc == 0 and not why else "failure"
        if job["files"]:
            try:
                kept = _collect(job, work, env, uid)
            except ValueError as ex:
                state, kept = "error", str(ex)
            note = "\n".join(x for x in (note, kept) if x)
        finish(job["id"], state, rc, note)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _follow(p, job):
    """Recopie la sortie dans le journal jusqu'à la fin du script. Renvoie "", "timeout" ou "cancelled"."""
    fd = p.stdout.fileno()
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    deadline = time.monotonic() + job["timeout"] * 60
    buf, last, why, eof = "", time.monotonic(), "", False
    try:
        while True:
            chunk = b""
            if eof:
                time.sleep(0.2)
            elif select.select([fd], [], [], 0.5)[0]:
                chunk = os.read(fd, 1 << 16)
                eof = not chunk
                buf += dec.decode(chunk)
            # Script terminé et plus rien à lire (un processus laissé en arrière-plan peut garder la sortie ouverte).
            if not chunk and p.poll() is not None:
                break
            now = time.monotonic()
            if now > deadline:
                why = "timeout"
                break
            if now - last > 1:
                if not append_log(job["id"], buf):
                    why = "cancelled"
                    break
                buf, last = "", now
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.wait()
        p.stdout.close()
    append_log(job["id"], buf + dec.decode(b"", True))
    return why


def _collect(job, work, env, uid):
    """Garde les fichiers produits. Ils sont lus sous le compte sans droits du script : un lien symbolique
    vers la base ou les clés ne donne donc rien. Renvoie le texte à ajouter au journal."""
    with open(RUNNER_TOOL, encoding="utf-8") as fh:
        code = fh.read()
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen([sys.executable, "-I", "-c", code, "_collect", *job["files"]], cwd=work, env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, preexec_fn=_drop_privileges(uid))
        try:
            with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
                for m in tf:
                    if m.isreg():
                        ci_files.save(job, m.name, tf.extractfile(m), m.size, bool(m.mode & 0o100))
        finally:
            p.stdout.close()
            p.kill()
            p.wait()
        err.seek(0)
        return err.read(20_000).decode("utf-8", "replace").strip()


# --------------------------------------------------------------------------- entretien

def recover():
    """Au démarrage : les tâches « nas » interrompues passent en erreur, les autres continuent ; dossier de données protégé."""
    note = T("Interrompue par un redémarrage de gitwebsyno.")
    with _db_write, db() as con:
        con.execute("UPDATE ci_runs SET state='error', finished=?, log=log || ? WHERE state IN ('queued','running') "
                    "AND id NOT IN (SELECT run_id FROM ci_jobs)", (now_iso(), "\n" + note))
        con.execute("UPDATE ci_jobs SET seen=? WHERE state='running'", (time.time(),))
        lost = [r["id"] for r in con.execute("SELECT id FROM ci_jobs WHERE state='running' AND machine=?", (NAS,))]
    for i in lost:
        finish(i, "error", note=note)
    _start_worker()
    github_status.wake()
    try:
        if os.geteuid() == 0:
            os.chmod(DATA_DIR, 0o700)  # le script de CI (compte nobody) ne doit pas lire la base
    except OSError:
        pass


def tick():
    """Chaque minute : exécuteurs disparus, fichiers expirés et tâches planifiées."""
    with db() as con:
        lost = [(r["id"], r["runner"]) for r in con.execute(
            "SELECT id, runner FROM ci_jobs WHERE state='running' AND machine!=? AND seen<?", (NAS, time.time() - LOST_AFTER))]
    for i, runner in lost:
        finish(i, "error", note=T("Plus de nouvelles de l'exécuteur « {name} » : tâche abandonnée.", name=runner))
    ci_files.purge()
    ci_schedule.tick(time.time())
