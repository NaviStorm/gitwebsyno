"""Pages de la CI : liste des exécutions, tâches et journal, fichiers produits, relance et annulation."""
import json
import time
from datetime import datetime
from urllib.parse import urlencode

from .i18n import T
from .config import e, NotFound, redirect, url
from .gitrepo import branch_sha, default_branch, is_archived
from .accounts import acc, me, need_repo
from . import ci_files
from .ci import (
    ACTIVE, badge, cancel, CONFIG, enabled, job_get, job_log, jobs_of, launch, rerun, run_get, runs, SCRIPT, state_icon,
    STATES, timeout_min)
from .ci_config import NAS, parse_when
from .ci_schedule import next_time, planned
from .pages_help import help_link
from .runners import waiting_for
from .web import fdate, flash_from, human_size, mini_form, page, repo_header, when, who_html

SHOWN_LOG = 200_000  # au-delà, la page montre la fin du journal


def _plan_box(name, repo):
    """Tâches planifiées : prochaine échéance, et lancement tout de suite."""
    if not enabled(repo):
        return ""
    can = acc().repo(name) >= 2 and not is_archived(repo)
    rows = ""
    for p in planned(name):
        due = datetime.fromtimestamp(next_time(parse_when(p["spec"]), time.time())).isoformat(" ", "minutes")
        rows += (f'<tr><td><b>{e(p["job"])}</b> <span class="muted small">{e(p["spec"])} · {T("prochaine fois {when}", when=f"{fdate(due)} {due[11:]}")}</span></td><td class="right">'
                 + (mini_form(url(name, "ci/plan"), {"job": p["job"]}, "", T("Lancer maintenant"), "btn small") if can else "") + "</td></tr>")
    return (f'<div class="box"><div class="boxhead"><b>{T("Tâches planifiées")}</b></div><table class="list"><tbody>{rows}</tbody></table></div>'
            if rows else "")


def _origin(r):
    """« planifiée : nuit » pour une exécution planifiée, sinon rien."""
    return T("planifiée : {names}", names=", ".join(json.loads(r["planned"]))) if r["planned"] else ""


def page_ci_list(name, repo, q):
    need_repo(name, 1)
    lst = runs(name)
    jobs = jobs_of([r["id"] for r in lst])
    rows = "".join(
        f'<tr><td class="n">{badge(r, name)}<div><a class="t" href="{url(name, "ci/" + str(r["id"]))}">#{r["id"]} · '
        f'{e(r["branch"])}</a> <a class="sha" href="{url(name, "commit/" + r["sha"])}">{r["sha"][:8]}</a>'
        f'<div class="muted small">{e(STATES.get(r["state"], r["state"]))} · {e(" · ".join(x for x in (_origin(r), r["pusher"]) if x) or "?")} · {when(r["created"])}</div></div></td>'
        f'<td class="right">{"".join(state_icon(j["state"]) for j in jobs[r["id"]]) if len(jobs[r["id"]]) > 1 else ""}</td></tr>'
        for r in lst)
    status = (T("CI activée : chaque push lance les tâches de {config}, ou {script} (délai maximal : {n} min).",
                config=f'<span class="mono">{CONFIG}</span>', script=f'<span class="mono">{SCRIPT}</span>',
                n=timeout_min(repo)) if enabled(repo) else T("CI désactivée pour ce dépôt (un administrateur l'active dans Paramètres → CI)."))
    body = (flash_from(q) + f'<h2 style="margin-top:0">CI</h2><p class="muted">{status} {help_link()}</p>' + _plan_box(name, repo)
            + (f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>' if rows
               else f'<div class="box empty">{T("Aucune exécution pour l’instant.")}</div>'))
    return page(f"CI · {name}", body, repo_header(name, "ci"))


def _duration(r):
    if not (r["started"] and r["finished"]):
        return ""
    try:
        s = int((datetime.fromisoformat(r["finished"]) - datetime.fromisoformat(r["started"])).total_seconds())
    except ValueError:
        return ""
    return T("{n} s", n=s) if s < 120 else T("{m} min {s} s", m=s // 60, s=s % 60)


def _pick(jobs, wanted):
    """Tâche dont le journal est affiché : celle demandée, sinon la première en échec, en cours, ou la première."""
    for test in (lambda j: str(j["id"]) == wanted, lambda j: j["state"] in ("failure", "error"), lambda j: j["state"] == "running"):
        for j in jobs:
            if test(j):
                return j
    return jobs[0] if jobs else None


def page_ci_run(name, repo, run_id, q):
    need_repo(name, 1)
    r = run_get(name, run_id)
    if not r:
        raise NotFound(T("Exécution introuvable"))
    jobs = jobs_of([run_id])[run_id]
    cur = _pick(jobs, q.get("job"))
    active = r["state"] in ACTIVE
    btn = ""
    if acc().repo(name) >= 2:
        if active and jobs:
            btn = mini_form(url(name, f"ci/{run_id}/cancel"), {}, "", T("Annuler"), "btn red")
        elif not active and enabled(repo) and not is_archived(repo):
            btn = mini_form(url(name, f"ci/{run_id}/rerun"), {}, "", "↻ " + T("Relancer"), "btn")
    dur = _duration(r)
    refresh = f'<meta http-equiv="refresh" content="{3 if r["state"] == "running" else 10}">' if active else ""
    body = (refresh + flash_from(q)
            + f'<div class="bar"><h2 style="margin:0">CI #{r["id"]}</h2>{badge(r, name, True)}<span class="grow"></span>'
              f'<a class="btn" href="{url(name, "ci")}">{T("Toutes les exécutions")}</a>{btn}</div>'
            + f'<p class="muted">{T("Branche")} <b class="mono">{e(r["branch"])}</b> · commit '
              f'<a class="sha" href="{url(name, "commit/" + r["sha"])}">{r["sha"][:8]}</a> · {e(_origin(r))}{" · " if r["planned"] and r["pusher"] else ""}{who_html(r["pusher"]) if r["pusher"] or not r["planned"] else ""} · '
              f'{when(r["created"])}{" · " + dur if dur else ""}</p>')
    if len(jobs) > 1:
        rows = ""
        for j in jobs:
            info = [e(j["runner"] or j["machine"])] + ([_duration(j)] if _duration(j) else [])
            if j["after"]:
                info.append(T("après {names}", names=e(", ".join(j["after"]))))
            rows += (f'<tr{" class=cur" if j is cur else ""}><td>{state_icon(j["state"])}&ensp;'
                     f'<a class="t" href="{url(name, f"ci/{run_id}", job=j["id"])}">{e(j["name"])}</a></td>'
                     f'<td class="muted small">{e(STATES.get(j["state"], j["state"]))}</td><td class="right muted small">{" · ".join(info)}</td></tr>')
        body += f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>'
    files = ci_files.files_of([j["id"] for j in jobs])
    if files:
        by_id = {j["id"]: j["name"] for j in jobs}
        rows = "".join(
            f'<tr><td><a class="mono" href="{url(name, f"ci/{run_id}/files/{f["id"]}")}">{e(f["path"])}</a>'
            f'<div class="muted small">{e(by_id[f["job_id"]]) + " · " if len(jobs) > 1 else ""}{human_size(f["size"])} · sha256 '
            f'<span class="mono" title="{f["sha256"]}">{f["sha256"][:12]}…</span></div></td>'
            f'<td class="right muted small">{T("expire {when}", when=when(f["expires"]))}</td></tr>' for f in files)
        body += (f'<div class="box"><div class="boxhead"><b>{T("Fichiers produits")}</b> <span class="count">{len(files)}</span></div>'
                 f'<table class="list"><tbody>{rows}</tbody></table></div>')
    note = ""
    if cur:
        log, head = job_log(cur["id"]), f'<b>{e(cur["name"])}</b> {state_icon(cur["state"], True)}'
        if cur["exit_code"] is not None:
            head += f' <span class="muted small">{T("code de sortie {n}", n=cur["exit_code"])}</span>'
        if len(log) > SHOWN_LOG:
            log = "…\n" + log[-SHOWN_LOG:]
        if log:
            head += f'<span class="grow"></span><a class="small" href="{url(name, f"ci/{run_id}/log/{cur["id"]}")}">{T("Journal brut")}</a>'
        if cur["state"] == "queued":
            note = f'<p class="small">{help_link("waiting")}</p>'
            log = (T("En attente de : {names}.", names=", ".join(cur["after"])) if any(
                       j["name"] in cur["after"] and j["state"] != "success" for j in jobs)
                   else T("En attente de son tour sur le NAS.") if cur["machine"] == NAS else waiting_for(name, cur["machine"]))
        elif cur["state"] == "skipped":
            log = T("Ignorée : une tâche précédente n'a pas réussi.")
    else:
        log, head = r["log"], ""
        if r["state"] == "error":  # ci.ini mal écrit
            note = f'<p class="small">{help_link("config")}</p>'
    body += ((f'<div class="box"><div class="boxhead">{head}</div>' if head else '<div class="box">')
             + f'<pre class="plain mono cilog">{e(log) or e(T("(pas encore de sortie)"))}</pre></div>{note}'
             + ("<script>document.querySelectorAll('.cilog').forEach(function(p){p.scrollTop=p.scrollHeight})</script>" if active else ""))
    return page(f"CI #{r['id']} · {name}", body, repo_header(name, "ci"))


def get_ci(name, repo, arg, q):
    """GET ci/<exécution>[/log/<tâche> | /files/<fichier>]"""
    need_repo(name, 1)
    parts = arg.split("/")
    if not all(p.isdigit() for p in parts[::2]):
        raise NotFound(T("Page introuvable"))
    if len(parts) == 1:
        return page_ci_run(name, repo, int(arg), q)
    if len(parts) == 3 and parts[1] == "files":
        return ci_files.download(name, int(parts[0]), int(parts[2]))
    if len(parts) == 3 and parts[1] == "log":
        j = job_get(int(parts[2]))
        if j and j["repo"] == name and j["run_id"] == int(parts[0]):
            return 200, "text/plain; charset=utf-8", job_log(j["id"]), {"X-Content-Type-Options": "nosniff"}
    raise NotFound(T("Page introuvable"))


def post_ci(name, repo, run_id, action):
    need_repo(name, 2)
    r = run_get(name, run_id)
    if not r or action not in ("rerun", "cancel"):
        raise NotFound(T("Exécution introuvable"))
    if action == "cancel":
        cancel(run_id, me())
        return redirect(url(name, f"ci/{run_id}"))
    if is_archived(repo) or not enabled(repo):
        raise PermissionError(T("La CI n'est pas activée pour ce dépôt."))
    new = rerun(name, repo, r, me())
    if not new:
        return redirect(url(name, f"ci/{run_id}") + "?" + urlencode(
            {"err": T("Ce commit n'a ni {config} ni {script}.", config=CONFIG, script=SCRIPT)}))
    return redirect(url(name, f"ci/{new[0]}"))


def post_plan(name, repo, f):
    """Lance tout de suite une tâche planifiée, sur la branche par défaut."""
    need_repo(name, 2)
    if is_archived(repo) or not enabled(repo):
        raise PermissionError(T("La CI n'est pas activée pour ce dépôt."))
    branch = default_branch(repo)
    job = f.get("job", "")
    new = (launch(name, repo, branch, branch_sha(repo, branch), me(), [job])
           if branch and job in [p["job"] for p in planned(name)] else None)
    if not new:
        return redirect(url(name, "ci") + "?" + urlencode({"err": T("Cette tâche n'est plus planifiée.")}))
    return redirect(url(name, f"ci/{new[0]}"))
