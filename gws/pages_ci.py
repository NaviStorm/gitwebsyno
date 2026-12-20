"""Pages de la CI : liste des exécutions, journal, relance."""
from urllib.parse import urlencode

from .i18n import T
from .config import e, NotFound, redirect, url
from .gitrepo import is_archived
from .accounts import acc, me, need_repo
from .ci import badge, enabled, rerun, run_get, runs, SCRIPT, STATES, timeout_min
from .web import flash_from, mini_form, page, repo_header, when, who_html


def page_ci_list(name, repo, q):
    need_repo(name, 1)
    rows = "".join(
        f'<tr><td class="n">{badge(r, name)}<div><a class="t" href="{url(name, "ci/" + str(r["id"]))}">#{r["id"]} · '
        f'{e(r["branch"])}</a> <a class="sha" href="{url(name, "commit/" + r["sha"])}">{r["sha"][:8]}</a>'
        f'<div class="muted small">{e(STATES.get(r["state"], r["state"]))} · {e(r["pusher"] or "?")} · {when(r["created"])}</div></div></td></tr>'
        for r in runs(name))
    status = (T("CI activée : chaque push lance {script} (délai maximal : {n} min).", script=f'<span class="mono">{SCRIPT}</span>',
                n=timeout_min(repo)) if enabled(repo) else T("CI désactivée pour ce dépôt (un administrateur l'active dans Paramètres → CI)."))
    body = (flash_from(q) + f'<h2 style="margin-top:0">CI</h2><p class="muted">{status}</p>'
            + (f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>' if rows
               else f'<div class="box empty">{T("Aucune exécution pour l’instant.")}</div>'))
    return page(f"CI · {name}", body, repo_header(name, "ci"))


def page_ci_run(name, repo, run_id, q):
    need_repo(name, 1)
    r = run_get(name, run_id)
    if not r:
        raise NotFound(T("Exécution introuvable"))
    dur = ""
    if r["started"] and r["finished"]:
        from datetime import datetime
        try:
            s = (datetime.fromisoformat(r["finished"]) - datetime.fromisoformat(r["started"])).total_seconds()
            dur = " · " + T("{n} s", n=int(s))
        except ValueError:
            pass
    again = ""
    if acc().repo(name) >= 2 and r["state"] not in ("queued", "running") and enabled(repo) and not is_archived(repo):
        again = mini_form(url(name, f"ci/{run_id}/rerun"), {}, "", "↻ " + T("Relancer"), "btn")
    refresh = '<meta http-equiv="refresh" content="3">' if r["state"] in ("queued", "running") else ""
    body = (refresh + flash_from(q)
            + f'<div class="bar"><h2 style="margin:0">CI #{r["id"]}</h2>{badge(r, name, True)}<span class="grow"></span>'
              f'<a class="btn" href="{url(name, "ci")}">{T("Toutes les exécutions")}</a>{again}</div>'
            + f'<p class="muted">{T("Branche")} <b class="mono">{e(r["branch"])}</b> · commit '
              f'<a class="sha" href="{url(name, "commit/" + r["sha"])}">{r["sha"][:8]}</a> · {who_html(r["pusher"])} · '
              f'{when(r["created"])}{dur}'
            + (f' · {T("code de sortie {n}", n=r["exit_code"])}' if r["exit_code"] is not None else "") + "</p>"
            + f'<div class="box"><pre class="plain mono cilog">{e(r["log"]) or e(T("(pas encore de sortie)"))}</pre></div>')
    return page(f"CI #{r['id']} · {name}", body, repo_header(name, "ci"))


def post_ci(name, repo, run_id, action):
    need_repo(name, 2)
    r = run_get(name, run_id)
    if not r or action != "rerun":
        raise NotFound(T("Exécution introuvable"))
    if is_archived(repo) or not enabled(repo):
        raise PermissionError(T("La CI n'est pas activée pour ce dépôt."))
    line = rerun(name, repo, r, me())
    if not line:
        return redirect(url(name, f"ci/{run_id}") + "?" + urlencode({"err": T("Le script {script} est absent de ce commit.", script=SCRIPT)}))
    from .ci import latest
    new = latest(name, r["sha"])
    return redirect(url(name, f"ci/{new['id']}"))
