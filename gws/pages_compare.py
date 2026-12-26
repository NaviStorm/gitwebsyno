"""Comparer deux branches, tags ou commits, sans ouvrir de pull request."""
from urllib.parse import parse_qsl

from .i18n import T
from .config import e, MAX_DIFF, NotFound, url
from .gitrepo import default_branch, git, is_archived, LOG_FMT, parse_log, refs, resolve
from .accounts import acc
from .prs import pr_open_for, pr_url
from .diff import parse_diff, render_diff
from .web import commit_rows, empty_repo, ICON_BRANCH, ICON_COMMIT, ICON_PR, ICON_TAG, menu, page, repo_header

MAX_COMMITS = 250


def _picker(field, cur, heads, tags, to):
    """Menu des branches et des tags ; un commit se saisit dans le champ du bas. to(**champs) : adresse de la page."""
    known = cur in heads or cur in tags
    items = [(cur[:12], to(), True)] if cur and not known else []
    items += [("Branches", None, False)] + [(b, to(**{field: b}), b == cur) for b in heads]
    if tags:
        items += [("Tags", None, False)] + [(t, to(**{field: t}), t == cur and cur not in heads) for t in tags]
    icon = ICON_BRANCH if cur in heads or not cur else ICON_TAG if known else ICON_COMMIT
    action, _, query = to(**{field: ""}).partition("?")
    return menu(icon, (cur if known else cur[:12]) or T("— choisir —"), T("Choisir une branche, un tag ou un commit"), items,
                extra=_commit_form(field, action, query), search=True)


def _commit_form(field, action, query):
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in parse_qsl(query))
    label = T("Hash d'un commit")
    return (f'<form method="get" action="{e(action)}" class="mcommit">{hidden}<input type="text" name="{field}" class="mono" required '
            f'placeholder="{e(label)}" aria-label="{e(label)}"><button class="btn">{T("Choisir")}</button></form>')


def _pr_button(name, repo, base, head, heads, ahead):
    """Lien vers la PR ouverte entre ces deux branches, ou bouton pour en ouvrir une."""
    if base not in heads or head not in heads:
        return ""
    pr = pr_open_for(name, head, base)
    if pr:
        return f'<a class="btn" href="{pr_url(name, pr["number"])}">{ICON_PR} {T("Voir la pull request #{n}", n=pr["number"])}</a>'
    if not ahead or is_archived(repo) or acc().repo(name) < 2:
        return ""
    return f'<a class="btn green" href="{e(url(name, "pulls/new", source=head, target=base))}">{T("Ouvrir une pull request")}</a>'


def page_compare(name, repo, q):
    branches = refs(repo)
    default = default_branch(repo, branches)
    if not default:
        return empty_repo(name)
    heads, tags = [b["name"] for b in branches], [t["name"] for t in refs(repo, "tags")]
    base = (q.get("base") or "").strip() or default
    head = (q.get("head") or "").strip()
    direct = q.get("direct") == "1"
    cur = dict(base=base, head=head, direct="1" if direct else "")

    def to(**kw):
        return url(name, "compare", **(cur | kw))

    swap = (f'<a class="btn" href="{e(to(base=head, head=base))}" title="{T("Inverser")}" aria-label="{T("Inverser")}">⇄</a>'
            if head else "<span>←</span>")
    bar = (f'<div class="bar cfilters"><span class="muted">{T("base :")}</span>{_picker("base", base, heads, tags, to)}{swap}'
           f'<span class="muted">{T("comparer :")}</span>{_picker("head", head, heads, tags, to)}<span class="grow"></span>')

    def done(title, button, content):
        return page(f"{title} · {name}", bar + button + "</div>" + content, repo_header(name, "compare"))

    if not head or head == base:
        return done(T("Comparer"), "", f'<div class="box empty">{T("Choisissez deux branches, tags ou commits à comparer.")}</div>')
    try:
        bsha, hsha = resolve(repo, base), resolve(repo, head)
    except NotFound as ex:
        return done(T("Comparer"), "", f'<div class="flash err">{e(str(ex))}</div>')
    title = f"{base}{'..' if direct else '...'}{head}"
    behind, ahead = (int(n) for n in git(repo, "rev-list", "--left-right", "--count", f"{bsha}...{hsha}").split())
    related = bool(git(repo, "merge-base", bsha, hsha, check=False).strip())
    names = dict(head=f'<span class="mono">{e(head)}</span>', base=f'<span class="mono">{e(base)}</span>')
    if bsha == hsha:
        return done(title, "", f'<div class="box empty">{T("{base} et {head} désignent le même commit.", **names)}</div>')

    summary = T("{n} commits dans {head} absents de {base}." if ahead > 1 else "{n} commit dans {head} absent de {base}.",
                n=f"<b>{ahead}</b>", **names)
    if behind:
        summary += (f' <a href="{e(to(base=head, head=base))}">'
                    + T("{n} commits en sens inverse" if behind > 1 else "{n} commit en sens inverse", n=behind) + "</a>.")
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", f"--max-count={MAX_COMMITS}", f"{bsha}..{hsha}"))
    out = f'<div class="flash">{summary}</div>' + commit_rows(name, commits)
    if ahead > len(commits):
        out += f'<p class="muted">{T("Seuls les {n} commits les plus récents sont affichés.", n=len(commits))}</p>'

    out += f'<h3>{T("Fichiers modifiés")}</h3>'
    if not related:
        out += f'<p class="muted">{T("Aucun ancêtre commun : les deux versions sont comparées directement.")}</p>'
    elif behind:  # sinon l'ancêtre commun est la base : les deux diffs sont identiques
        out += (f'<div class="bar"><span class="seg"><a class="btn{"" if direct else " on"}" href="{e(to(direct=""))}">{T("Depuis l'ancêtre commun")}</a>'
                f'<a class="btn{" on" if direct else ""}" href="{e(to(direct="1"))}">{T("Entre les deux versions")}</a></span><span class="muted small">'
                + (T("Toutes les différences entre {base} et {head}.", **names) if direct else
                   T("Seulement ce que {head} a changé, comme dans une pull request.", **names)) + "</span></div>")
    dots = ".." if direct or not related else "..."
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{bsha}{dots}{hsha}", limit=MAX_DIFF)
    return done(title, _pr_button(name, repo, base, head, heads, ahead), out + render_diff(parse_diff(diff), trunc))
