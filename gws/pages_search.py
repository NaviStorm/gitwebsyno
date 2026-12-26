"""Recherche : code (branche par défaut), demandes, pull requests et commits, dans les dépôts visibles."""
import re
import subprocess

from .i18n import T
from .config import e, GIT_ENV, REQ, url
from .db import db
from .gitrepo import default_branch, find_repos, parse_log, LOG_FMT
from .accounts import acc, GUEST, me, READ
from .pages_discussions import search_discussions
from .web import ICON_COMMIT, ICON_DISCUSSION, ICON_FILE, ICON_ISSUE, ICON_PR, page, repo_header, when

KINDS = {"code": ("Code", ICON_FILE), "issues": ("Demandes", ICON_ISSUE), "pulls": ("Pull requests", ICON_PR),
         "discussions": ("Discussions", ICON_DISCUSSION), "commits": ("Commits", ICON_COMMIT)}
MAX_HITS = 100          # résultats affichés par type
MAX_PER_FILE = 3        # lignes montrées par fichier


def visible_repos(scope="", level=READ):
    """Dépôts où chercher. Les demandes (level bas) sont visibles des invités ; le code, les PR et commits non."""
    a = acc()
    repos = find_repos()
    if scope:
        return {scope: repos[scope]} if scope in repos and a.repo(scope) >= level else {}
    return {n: p for n, p in sorted(repos.items()) if a.repo(n) >= level}


def _mark(text, q):
    """Texte échappé, occurrences de q surlignées."""
    if not q:
        return e(text)
    parts = re.split("(" + re.escape(q) + ")", text, flags=re.I)
    return "".join(f"<mark>{e(p)}</mark>" if i % 2 else e(p) for i, p in enumerate(parts))


def _snippet(text, q, width=160):
    text = " ".join((text or "").split())
    i = text.lower().find(q.lower())
    if i < 0:
        return _mark(text[:width] + ("…" if len(text) > width else ""), q)
    start = max(0, i - width // 3)
    s = ("…" if start else "") + text[start:start + width] + ("…" if start + width < len(text) else "")
    return _mark(s, q)


def search_code(repos, q):
    hits = []
    for name, path in repos.items():
        branch = default_branch(path)
        if not branch:
            continue
        p = subprocess.run(["git", "--git-dir", path, "grep", "-I", "-n", "-i", "-F", "--full-name", "-e", q,
                            f"refs/heads/{branch}", "--"], capture_output=True, env=GIT_ENV, timeout=60)
        files = {}
        for line in p.stdout.decode("utf-8", "replace").splitlines():
            # refs/heads/main:chemin:ligne:texte
            _ref, _, rest = line.partition(":")
            fpath, _, rest = rest.partition(":")
            num, _, txt = rest.partition(":")
            if not num.isdigit():
                continue
            files.setdefault(fpath, []).append((int(num), txt))
        for fpath, lines in files.items():
            hits.append(dict(repo=name, branch=branch, path=fpath, lines=lines[:MAX_PER_FILE], more=len(lines) - MAX_PER_FILE))
            if len(hits) >= MAX_HITS:
                return hits, True
        # nom de fichier : aussi un résultat
        p = subprocess.run(["git", "--git-dir", path, "ls-tree", "-r", "--name-only", "-z", f"refs/heads/{branch}"],
                           capture_output=True, env=GIT_ENV, timeout=60)
        for fpath in p.stdout.decode("utf-8", "replace").split("\0"):
            if fpath and q.lower() in fpath.rsplit("/", 1)[-1].lower() and fpath not in files:
                hits.append(dict(repo=name, branch=branch, path=fpath, lines=[], more=0))
                if len(hits) >= MAX_HITS:
                    return hits, True
    return hits, False


def search_issues(repos, q, table="issues"):
    if not repos:
        return [], False
    like = f"%{q}%"
    names = list(repos)
    ph = ",".join("?" * len(names))
    if table == "issues":
        vis, vp = " AND (i.private=0 OR i.author=? OR ?)", (me() or "", 1 if acc().admin else 0)
        sql = (f"SELECT i.*, (SELECT body FROM issue_events c WHERE c.issue_id=i.id AND c.kind='comment' AND c.body LIKE ? "
               f"LIMIT 1) AS hitc FROM issues i WHERE i.repo IN ({ph}){vis} AND (i.title LIKE ? OR i.body LIKE ? OR "
               f"EXISTS(SELECT 1 FROM issue_events c WHERE c.issue_id=i.id AND c.kind='comment' AND c.body LIKE ?)) "
               f"ORDER BY i.updated DESC LIMIT {MAX_HITS + 1}")
        args = (like, *names, *vp, like, like, like)
    else:
        sql = (f"SELECT i.*, (SELECT body FROM events c WHERE c.pr_id=i.id AND c.kind='comment' AND c.body LIKE ? LIMIT 1)"
               f" AS hitc FROM prs i WHERE i.repo IN ({ph}) AND (i.title LIKE ? OR i.body LIKE ? OR i.source LIKE ? OR "
               f"EXISTS(SELECT 1 FROM events c WHERE c.pr_id=i.id AND c.kind='comment' AND c.body LIKE ?)) "
               f"ORDER BY i.updated DESC LIMIT {MAX_HITS + 1}")
        args = (like, *names, like, like, like, like)
    with db() as con:
        rows = [dict(r) for r in con.execute(sql, args)]
    return rows[:MAX_HITS], len(rows) > MAX_HITS


def search_commits(repos, q):
    hits = []
    for name, path in repos.items():
        out = subprocess.run(["git", "--git-dir", path, "log", "--branches", "-i", "--fixed-strings", f"--grep={q}",
                              f"--format={LOG_FMT}", f"--max-count={MAX_HITS}"], capture_output=True, env=GIT_ENV, timeout=60)
        for c in parse_log(out.stdout.decode("utf-8", "replace")):
            hits.append(dict(c, repo=name))
    hits.sort(key=lambda c: c["date"], reverse=True)
    return hits[:MAX_HITS], len(hits) > MAX_HITS


def page_search(q, scope=""):
    query = " ".join((q.get("q") or "").split())[:200]
    kind = q.get("type", "code")
    if kind not in KINDS:
        kind = "code"
    scope = scope or q.get("repo", "")
    if scope and kind not in ("issues", "discussions") and acc().repo(scope) < READ:
        kind = "issues"  # Invité / Planificateur : pas de code, de PR ni de commits
    REQ.search_q = query
    repos = visible_repos(scope)
    act = url(scope, "search") if scope else "/-/search"
    form = (f'<form method="get" action="{act}" class="bar"><input type="search" name="q" value="{e(query)}" autofocus '
            f'placeholder="{T("Rechercher dans ce dépôt") if scope else T("Rechercher dans tous les dépôts")}" style="flex:1;min-width:240px">'
            f'<input type="hidden" name="type" value="{kind}"><button class="btn green">{T("Rechercher")}</button></form>')
    body = form
    if len(query) < 2:
        body += f'<div class="box empty">{T("Tapez au moins deux caractères. La recherche porte sur le code de la branche par défaut, les demandes, les pull requests, les discussions (titres, descriptions, commentaires) et les messages de commit.")}</div>'
        return page(T("Recherche"), body, repo_header(scope, "search") if scope else "")
    results = {}
    results["code"] = search_code(repos, query) if kind == "code" else None
    results["issues"] = search_issues(visible_repos(scope, GUEST), query) if kind == "issues" else None
    results["discussions"] = search_discussions(visible_repos(scope, GUEST), query, MAX_HITS) if kind == "discussions" else None
    results["pulls"] = search_issues(repos, query, "prs") if kind == "pulls" else None
    results["commits"] = search_commits(repos, query) if kind == "commits" else None
    tabs = "".join(f'<a class="{"on" if k == kind else ""}" href="{url(scope, "search", q=query, type=k) if scope else "/-/search?" + _qs(query, k)}">'
                   f'{icon} {T(lbl)}</a>' for k, (lbl, icon) in KINDS.items())
    hits, more = results[kind]
    rows = []
    multi = not scope
    for h in hits:
        prefix = f'<a class="muted" href="{url(h["repo"])}">{e(h["repo"])}</a> · ' if multi else ""
        if kind == "code":
            lines = "".join(f'<div class="mono small"><a class="muted" href="{url(h["repo"], "blob", ref=h["branch"], path=h["path"])}#L{n}">{n}</a> '
                            f'{_mark(txt.strip()[:300], query)}</div>' for n, txt in h["lines"])
            if h["more"] > 0:
                lines += f'<div class="muted small">{T("… et {n} autres lignes", n=h["more"])}</div>'
            rows.append(f'<tr><td>{prefix}{ICON_FILE} <a class="t" href="{url(h["repo"], "blob", ref=h["branch"], path=h["path"])}">'
                        f'{_mark(h["path"], query)}</a>{lines}</td></tr>')
        elif kind in ("issues", "pulls", "discussions"):
            link = url(h["repo"], {"issues": "issue/", "pulls": "pull/", "discussions": "discussion/"}[kind] + str(h["number"]))
            st = {"open": T("ouverte"), "closed": T("fermée"), "merged": T("fusionnée")}.get(h["state"], h["state"])
            text = h["body"] if query.lower() in (h["body"] or "").lower() else (h.get("hitc") or h["body"])
            rows.append(f'<tr><td>{prefix}{KINDS[kind][1]} <a class="t" href="{link}">{_mark(h["title"], query)}</a> '
                        f'<span class="muted">#{h["number"]} · {e(st)} · {when(h["updated"])}</span>'
                        + (f'<div class="muted small">{_snippet(text, query)}</div>' if text else "") + "</td></tr>")
        else:
            rows.append(f'<tr><td>{prefix}{ICON_COMMIT} <a class="t" href="{url(h["repo"], "commit/" + h["sha"])}">{_mark(h["subject"], query)}</a> '
                        f'<span class="muted"><b>{e(h["author"])}</b> · {when(h["date"])}</span> '
                        f'<a class="sha" href="{url(h["repo"], "commit/" + h["sha"])}">{e(h["short"])}</a></td></tr>')
    n = len(hits)
    count = T("{n} résultats" if n > 1 else "{n} résultat", n=n) + (" " + T("(premiers seulement)") if more else "")
    body += (f'<div class="box"><div class="boxhead subtabs">{tabs}<span class="grow"></span><span class="muted small">{count}</span></div>'
             + (f'<table class="list search"><tbody>{"".join(rows)}</tbody></table>' if rows
                else f'<div class="empty">{T("Aucun résultat pour « {q} ».", q=e(query))}</div>') + "</div>")
    return page(f"{T('Recherche')} · {query}", body, repo_header(scope, "search") if scope else "")


def _qs(query, kind):
    from urllib.parse import urlencode
    return urlencode({"q": query, "type": kind})
