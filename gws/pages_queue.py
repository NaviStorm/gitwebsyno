"""File de fusion : page du dépôt, encadré d'une pull request, bouton de la liste des pull requests."""
from .i18n import T
from .config import e, url
from .accounts import acc, need_repo
from . import ci, mergequeue
from .web import flash_from, ICON_PR, mini_form, page, repo_header, when, who_html

METHOD_LABEL = {"merge": "commit de fusion", "squash": "squash", "rebase": "rebase"}  # libellés passés par T()


def _progress(name, en):
    """Où en est l'essai d'une PR."""
    run = ci.run_get(name, en["run_id"]) if en["run_id"] else None
    if run:
        return ci.badge(run, name, True)
    if en["base"] and not en["sha"]:
        return f'<span class="muted">{T("en conflit avec une PR placée devant : attend son tour")}</span>'
    return f'<span class="muted">{T("attend son tour")}</span>'


def queue_button(name, repo):
    n = len(mergequeue.entries(name))
    if not n and not mergequeue.enabled(repo):
        return ""
    return f'<a class="btn" href="{url(name, "queue")}">{T("File de fusion")} <span class="count">{n}</span></a>'


def _leave(name, en):
    return mini_form(url(name, f"pull/{en['number']}/queue"), {"do": "remove"}, "", T("Retirer de la file"), "btn small")


def queue_box(name, pr, rank, en, can_leave):
    """À la place de l'encadré de fusion quand la PR est en file."""
    return (f'<div class="mergebox mok">{ICON_PR}<div><b>'
            + T("Dans la file de fusion vers {target}, position {n}", target=f'<span class="mono">{e(en["target"])}</span>', n=rank)
            + f'</b> · {_progress(name, en)}<p class="muted small" style="margin:6px 0 0">'
            + T("Mise en file {when} par {who}. Elle sera fusionnée toute seule si la CI réussit ; un nouveau push sur sa branche la retire.",
                when=when(en["added"]), who=e(en["who"]))
            + f' <a href="{url(name, "queue")}">{T("Voir la file")}</a></p></div>{_leave(name, en) if can_leave else ""}</div>')


def page_queue(name, repo, q):
    need_repo(name, 1)
    queues = {}
    for en in mergequeue.entries(name):
        queues.setdefault(en["target"], []).append(en)
    body = flash_from(q) + f'<h2 style="margin-top:0">{T("File de fusion")}</h2><p class="muted">'
    if mergequeue.enabled(repo):
        body += T("Chaque pull request est testée par la CI telle qu’elle sera une fois fusionnée, avec celles placées devant elle. La première est fusionnée dès que sa CI réussit, et retirée si elle échoue.")
    elif mergequeue.switched_on(repo):
        body += T("La file de fusion est sans effet : la CI de ce dépôt est désactivée.")
    else:
        body += T("La file de fusion n’est pas activée sur ce dépôt (Paramètres → Branches).")
    body += "</p>"
    write = acc().repo(name) >= 2
    for target, queue in queues.items():
        rows = "".join(
            f'<tr><td class="n"><b>{i}</b><div><a class="t" href="{url(name, "pull/" + str(en["number"]))}">{e(en["title"])}</a> '
            f'<span class="muted">#{en["number"]}</span><div class="muted small">{who_html(en["who"])} · {when(en["added"])} · '
            f'{T(METHOD_LABEL[en["method"]])}</div></div></td><td>{_progress(name, en)}</td>'
            f'<td class="right">{_leave(name, en) if write else ""}</td></tr>' for i, en in enumerate(queue, 1))
        body += (f'<div class="box"><div class="boxhead">{T("Vers {target}", target=f"<b class=mono>{e(target)}</b>")}</div>'
                 f'<table class="list"><tbody>{rows}</tbody></table></div>')
    if not queues:
        body += f'<div class="box empty">{T("Aucune pull request en file.")}</div>'
    else:
        body = '<meta http-equiv="refresh" content="10">' + body
    return page(f"{T('File de fusion')} · {name}", body, repo_header(name, "pulls"))
