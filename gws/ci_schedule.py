"""Tâches planifiées : la clé « quand » de .gitwebsyno/ci.ini, lue sur la branche par défaut.

    quand = tous les jours à 03:00
    quand = lundi, jeudi à 3h30, 15:00

L'heure est celle du conteneur (variable TZ), comme pour la sauvegarde. Le fil de fond passe chaque minute (tick) : il
compare la dernière échéance à la dernière fois où la tâche est partie, gardée dans la base. Une échéance manquée
pendant un arrêt est donc rattrapée une fois, dans la limite de 24 heures.
"""
import json
import os
import traceback
from datetime import datetime, time as dtime, timedelta

from .db import _db_write, db
from .gitrepo import branch_sha, default_branch, find_repos, is_archived
from .ci_config import ConfigError, parse_when

CATCH_UP = 86400  # secondes
_active = {}      # {dépôt: (date de son fichier config, CI active ?)}
_read = {}        # {dépôt: (commit dont le ci.ini a été lu, date du fichier config)}


def _times(when, day):
    days, times = when
    return [datetime.combine(day, dtime(h, m)).timestamp() for h, m in times] if day.weekday() in days else []


def last_time(when, now):
    """Dernière échéance passée (secondes)."""
    today = datetime.fromtimestamp(now).date()
    return max(t for d in range(8) for t in _times(when, today - timedelta(days=d)) if t <= now)


def next_time(when, now):
    today = datetime.fromtimestamp(now).date()
    return min(t for d in range(9) for t in _times(when, today + timedelta(days=d)) if t > now)


def sync(name, jobs, now):
    """Met la base d'accord avec les tâches de la branche par défaut. Une tâche nouvelle ou modifiée attend sa prochaine échéance."""
    want = {j["name"]: j["when"] for j in jobs if j["when"]}
    with _db_write, db() as con:
        have = {r["job"]: r["spec"] for r in con.execute("SELECT job, spec FROM ci_schedules WHERE repo=?", (name,))}
        for job in have.keys() - want.keys():
            con.execute("DELETE FROM ci_schedules WHERE repo=? AND job=?", (name, job))
        for job, spec in want.items():
            if have.get(job) != spec:
                con.execute("INSERT OR REPLACE INTO ci_schedules(repo,job,spec,last) VALUES(?,?,?,?)", (name, job, spec, now))


def planned(name):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT job, spec, last FROM ci_schedules WHERE repo=? ORDER BY job", (name,))]


def _is_active(name, repo):
    from .ci import enabled
    st = os.stat(os.path.join(repo, "config"))
    key = (st.st_mtime_ns, st.st_size)
    if _active.get(name, (None,))[0] != key:
        _active[name] = (key, enabled(repo) and not is_archived(repo))
    return _active[name][1]


def _due(name, now):
    """Tâches à lancer maintenant, notées comme parties."""
    out = []
    for r in planned(name):
        t = last_time(parse_when(r["spec"]), now)
        if t > r["last"]:
            with _db_write, db() as con:
                n = con.execute("UPDATE ci_schedules SET last=? WHERE repo=? AND job=? AND last=?", (now, name, r["job"], r["last"])).rowcount
            if n and now - t < CATCH_UP:
                out.append(r["job"])
    return out


def _waiting(name, jobs):
    """La même planification attend ou tourne encore (machine éteinte…) : inutile d'en empiler une autre."""
    with db() as con:
        return con.execute("SELECT 1 FROM ci_runs WHERE repo=? AND planned=? AND state IN ('queued','running')",
                           (name, json.dumps(jobs, ensure_ascii=False))).fetchone() is not None


def tick(now):
    for name, repo in find_repos().items():
        try:
            tick_repo(name, repo, now)
        except Exception:  # noqa: BLE001 : un dépôt abîmé ne doit pas bloquer les autres
            traceback.print_exc()


def tick_repo(name, repo, now):
    """Appelé aussi au push, pour que la page de la CI soit à jour tout de suite."""
    from .ci import launch, load_jobs
    if not _is_active(name, repo):
        if name in _read or planned(name):
            sync(name, [], now)
            _read.pop(name, None)
        return
    branch = default_branch(repo)
    sha = branch and branch_sha(repo, branch)
    if not sha:
        return
    state = (sha, _active[name][0])
    if _read.get(name) != state:
        try:
            sync(name, load_jobs(repo, sha) or [], now)
        except ConfigError:
            return  # l'erreur est affichée par l'exécution du push
        _read[name] = state
    jobs = _due(name, now)
    if jobs and not _waiting(name, jobs):
        launch(name, repo, branch, sha, "", jobs)
