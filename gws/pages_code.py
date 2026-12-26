"""Pages de navigation dans le code : arborescence, fichiers, commits, branches, tags, comparaison."""
import json
import mimetypes
from datetime import date, timedelta
from urllib.parse import urlencode

from .i18n import T
from .config import e, MAX_BLOB, MAX_DIFF, NotFound, PER_PAGE, redirect, url
from .gitrepo import (
    authors, branch_sha, clean_path, default_branch, git, is_archived, log, LOG_FMT, ls_tree, parse_log, read_only_notice, refs,
    repo_writable, resolve)
from .accounts import acc, need_repo, WRITE
from .branches import delete_merged, merged_branches, pull_mirror
from .diff import parse_diff, render_diff
from .web import (
    avatar, clone_box, commit_rows, crumbs, empty_repo, fdate, human_size, ICON_BRANCH, ICON_CAL, ICON_COMMIT, ICON_DIR,
    flash_from, ICON_FILE, ICON_RELEASE, ICON_REPO, ICON_TAG, ICON_TEAM, lang_of, md_block, menu, mini_form, page, ref_selector, repo_header, when)
from .pages_pulls import pr_suggestions
from .pages_edit import can_edit
from .stats import stats_link
from .sitepages import link as site_link
from .packages import link as packages_link
from .lfs import blob_info as lfs_blob_info, obj_path as lfs_obj_path, parse_pointer
from .pages_releases import release_count
from .ci import badge as ci_badge, latest as ci_latest, latest_many as ci_latest_many


def page_tree(name, repo, q):
    heads = refs(repo)
    ref = q.get("ref") or default_branch(repo, heads)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    entries = ls_tree(repo, sha, path)
    if entries is None:
        return page_blob(name, repo, dict(q, ref=ref))
    last = log(repo, sha, path, count=1)
    ncommits = git(repo, "rev-list", "--count", sha).strip()
    ntags = len(refs(repo, "tags"))
    nrel = release_count(name)
    bar = (f'<div class="bar">{ref_selector(repo, name, "tree", ref, {"path": path})}'
           f'<a class="muted" href="{url(name, "branches")}">{ICON_BRANCH} <b>{len(heads)}</b> {T("branches") if len(heads) > 1 else T("branche")}</a>'
           f'<a class="muted" href="{url(name, "tags")}">{ICON_TAG} <b>{ntags}</b> tag{"s" if ntags > 1 else ""}</a>'
           + (f'<a class="muted" href="{url(name, "releases")}">{ICON_RELEASE} <b>{nrel}</b> release{"s" if nrel > 1 else ""}</a>'
              if nrel else "")
           + packages_link(name) + stats_link(name) + site_link(name, repo)
           + f'<span class="grow"></span>'
           + (f'<a class="btn" href="{url(name, "new-file", ref=ref, path=path)}">＋ {T("Nouveau fichier")}</a>'
              if can_edit(name, repo) and branch_sha(repo, ref) else "")
           + f'{clone_box(name)}</div>')
    head = ""
    if last:
        c = last[0]
        head = (f'<div class="boxhead">{avatar(c["author"], c["email"])}<b>{e(c["author"])}</b>'
                f'<a class="msg muted" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"])}</a>'
                f'<span class="sha">{e(c["short"])}</span><span class="muted">{when(c["date"])}</span>'
                f'<a href="{url(name, "commits", ref=ref, path=path)}">{ICON_COMMIT} <b>{e(ncommits)}</b> commits</a></div>')
    rows = []
    if path:
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        rows.append(f'<tr><td class="n"><a href="{url(name, "tree", ref=ref, path=parent)}">..</a></td><td></td></tr>')
    readme = None
    for ent in entries:
        full = f"{path}/{ent['name']}" if path else ent["name"]
        if ent["type"] == "tree":
            rows.append(f'<tr><td class="n">{ICON_DIR}<a href="{url(name, "tree", ref=ref, path=full)}">{e(ent["name"])}</a></td><td></td></tr>')
        elif ent["type"] == "commit":
            rows.append(f'<tr><td class="n">{ICON_REPO}<span>{e(ent["name"])} <span class="muted">{T("(sous-module)")}</span></span></td><td></td></tr>')
        else:
            rows.append(f'<tr><td class="n">{ICON_FILE}<a href="{url(name, "blob", ref=ref, path=full)}">{e(ent["name"])}</a></td>'
                        f'<td class="right muted">{human_size(ent["size"]) if ent["size"] != "-" else ""}</td></tr>')
            if readme is None and ent["name"].lower() in ("readme.md", "readme", "readme.txt", "readme.markdown", "lisezmoi.md"):
                readme = full
    files = f'<div class="box">{head}<table class="list"><tbody>{"".join(rows)}</tbody></table></div>'
    readme_html = ""
    if readme:
        text = git(repo, "cat-file", "blob", f"{sha}:{readme}", binary=True)[:MAX_BLOB].decode("utf-8", "replace")
        body = md_block(text, "readme") if readme.lower().endswith((".md", ".markdown")) \
            else f'<pre class="plain">{e(text)}</pre>'
        readme_html = (f'<div class="box"><div class="boxhead">{ICON_FILE}<b>{e(readme.rsplit("/", 1)[-1])}</b></div>'
                       f'{body}</div>')
    crumb = crumbs(name, ref, path) if path else ""
    sugg = "" if path or q.get("ref") else pr_suggestions(name, repo, heads, ref)
    if not path and branch_sha(repo, ref):
        from .forks import sync_box
        sugg = sync_box(name, repo, ref) + sugg
    return page(f"{name} · {ref}", flash_from(q) + sugg + bar + crumb + files + readme_html, repo_header(name, "code", ref))


def page_blob(name, repo, q):
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound(T("Fichier introuvable : {path}", path=path))
    size = int(git(repo, "cat-file", "-s", spec).strip())
    fname = path.rsplit("/", 1)[-1]
    raw = url(name, "raw", ref=sha, path=path)
    last = log(repo, sha, path, count=1)
    lfs = lfs_blob_info(repo, spec, size)
    shown = lfs[1] if lfs else size
    badge = ' <span class="badge" title="Git LFS">LFS</span>' if lfs else ""
    head = f'<div class="boxhead"><span class="msg"><b>{e(fname)}</b>{badge} <span class="muted">· {human_size(shown)}</span></span>'
    if last:
        c = last[0]
        head += (f'<a class="muted" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"][:60])}</a>'
                 f'<span class="muted">{when(c["date"])}</span>')
    head += (f'<a class="btn" href="{url(name, "commits", ref=ref, path=path)}">{T("Historique")}</a>'
             f'<a class="btn" href="{url(name, "blame", ref=ref, path=path)}">Blame</a>'
             f'<a class="btn" href="{raw}">{T("Brut")}</a>')
    if can_edit(name, repo) and branch_sha(repo, ref):  # modifiable seulement sur une branche
        head += (f'<a class="btn" href="{url(name, "edit", ref=ref, path=path)}">✎ {T("Modifier")}</a>'
                 + mini_form(url(name, "edit"), {"do": "delete", "ref": ref, "base": branch_sha(repo, ref), "old_path": path},
                             "", T("Supprimer"), "btn red", T("Supprimer {path} (commit sur {branch}) ?", path=path, branch=ref)))
    head += "</div>"
    mime = mimetypes.guess_type(fname)[0] or ""
    if lfs and not lfs[2]:
        content = (f'<div class="empty">{T("Fichier suivi par Git LFS, mais son contenu n’a pas été envoyé au serveur.")}'
                   f'<div class="muted small mono">git lfs push --all origin</div></div>')
    elif mime.startswith("image/"):
        content = f'<div class="blob"><img src="{raw}" alt="{e(fname)}"></div>'
    elif lfs:
        content = (f'<div class="empty">{T("Fichier stocké avec Git LFS.")} <a href="{raw}">{T("Télécharger")}</a></div>')
    elif size > MAX_BLOB:
        content = f'<div class="empty">{T("Fichier trop volumineux pour être affiché.")} <a href="{raw}">{T("Télécharger")}</a></div>'
    else:
        data = git(repo, "cat-file", "blob", spec, binary=True)
        if b"\0" in data[:8000]:
            content = f'<div class="empty">{T("Fichier binaire.")} <a href="{raw}">{T("Télécharger")}</a></div>'
        else:
            text = data.decode("utf-8", "replace")
            if fname.lower().endswith((".md", ".markdown")):
                content = md_block(text, "mdview")
            else:
                lines = text.split("\n")
                if lines and lines[-1] == "":
                    lines.pop()
                nums = "".join(f'<a id="L{i}" href="#L{i}">{i}</a>' for i in range(1, len(lines) + 1))
                content = (f'<div class="blob"><pre class="nums">{nums}</pre>'
                           f'<pre><code data-lang="{e(lang_of(fname))}">{e(chr(10).join(lines))}</code></pre></div>')
    bar = f'<div class="bar">{ref_selector(repo, name, "blob", ref, {"path": path})}</div>'
    return page(f"{fname} · {name}", flash_from(q) + bar + crumbs(name, ref, path, True)
                + f'<div class="box">{head}{content}</div>', repo_header(name, "code", ref))


def parse_blame(text):
    """git blame --porcelain → [(sha, ligne)] et {sha: {author, time, summary}}."""
    lines, info, cur = [], {}, None
    for ln in text.split("\n"):
        if ln.startswith("\t"):
            lines.append((cur, ln[1:]))
            continue
        parts = ln.split(" ")
        if len(parts) >= 3 and len(parts[0]) == 40 and all(c in "0123456789abcdef" for c in parts[0]):
            cur = parts[0]
            info.setdefault(cur, {})
        elif cur and ln.startswith("author "):
            info[cur]["author"] = ln[7:]
        elif cur and ln.startswith("author-time "):
            info[cur]["time"] = int(ln[12:])
        elif cur and ln.startswith("summary "):
            info[cur]["summary"] = ln[8:]
    return lines, info


def page_blame(name, repo, q):
    """Qui a modifié chaque ligne en dernier (git blame), regroupé par commit."""
    from datetime import datetime, timezone
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound(T("Fichier introuvable : {path}", path=path))
    fname = path.rsplit("/", 1)[-1]
    head = (f'<div class="boxhead"><span class="msg"><b>{e(fname)}</b> <span class="muted">· Blame</span></span>'
            f'<a class="btn" href="{url(name, "blob", ref=ref, path=path)}">{T("Fichier")}</a>'
            f'<a class="btn" href="{url(name, "commits", ref=ref, path=path)}">{T("Historique")}</a></div>')
    size = int(git(repo, "cat-file", "-s", spec).strip())
    data = git(repo, "cat-file", "blob", spec, binary=True) if size <= MAX_BLOB else b""
    if size > MAX_BLOB or b"\0" in data[:8000]:
        content = f'<div class="empty">{T("Blame indisponible pour un fichier binaire ou trop volumineux.")}</div>'
    else:
        lines, info = parse_blame(git(repo, "blame", "--porcelain", sha, "--", path))
        rows, prev = [], None
        for n, (c, text) in enumerate(lines, 1):
            first = c != prev
            prev = c
            meta = ""
            if first:
                i = info.get(c, {})
                d = datetime.fromtimestamp(i.get("time", 0), timezone.utc).isoformat()
                meta = (f'<a class="sha" href="{url(name, "commit/" + c)}">{c[:7]}</a> '
                        f'<a href="{url(name, "commit/" + c)}" title="{e(i.get("summary", ""))}">{e(i.get("summary", "")[:50])}</a>'
                        f' <span class="muted">· {e(i.get("author", ""))} · {when(d)}</span>')
            rows.append(f'<tr class="{"bfirst" if first else ""}"><td class="bmeta">{meta}</td>'
                        f'<td class="bnum"><a id="L{n}" href="#L{n}">{n}</a></td><td class="bcode"><pre>{e(text) or " "}</pre></td></tr>')
        content = f'<div class="blame"><table><tbody>{"".join(rows)}</tbody></table></div>'
    bar = f'<div class="bar">{ref_selector(repo, name, "blame", ref, {"path": path})}</div>'
    return page(f"Blame · {fname} · {name}", bar + crumbs(name, ref, path, True)
                + f'<div class="box">{head}{content}</div>', repo_header(name, "code", ref))


def page_raw(name, repo, q):
    sha = resolve(repo, q.get("ref") or "HEAD")
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound(T("Fichier introuvable"))
    data = git(repo, "cat-file", "blob", spec, binary=True)
    fname = path.rsplit("/", 1)[-1]
    ptr = parse_pointer(data)
    if ptr and q.get("pointer") != "1":
        try:  # fichier Git LFS : son contenu, envoyé par morceaux
            data = open(lfs_obj_path(repo, ptr[0]), "rb")
        except OSError:
            pass
    mime = mimetypes.guess_type(fname)[0] or ""
    if not isinstance(data, bytes):
        if not mime.startswith("image/") or mime == "image/svg+xml":
            mime = "application/octet-stream"
    elif not mime.startswith("image/") or mime == "image/svg+xml":
        mime = "text/plain; charset=utf-8" if b"\0" not in data[:8000] else "application/octet-stream"
    if fname.lower().endswith(".svg"):
        mime = "image/svg+xml"
    return 200, mime, data, {"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
                             "X-Content-Type-Options": "nosniff"}


def _day(s):
    """Jour AAAA-MM-JJ valide, sinon chaîne vide."""
    try:
        return date.fromisoformat((s or "").strip()).isoformat()
    except ValueError:
        return ""


def _period_label(since, until):
    if since and until:
        return fdate(since) if since == until else f"{fdate(since)} – {fdate(until)}"
    if since:
        return T("Depuis le {date}", date=fdate(since))
    return T("Jusqu’au {date}", date=fdate(until)) if until else T("Toute la période")


def _commit_filters(name, repo, sha, ref, path, author, since, until):
    """Barre de la page des commits : branche ou tag, auteur, période. Chaque menu garde les autres choix."""
    cur = dict(ref=ref, path=path, author=author, since=since, until=until)

    def to(**kw):
        return url(name, "commits", **(cur | kw))

    heads, tags = [b["name"] for b in refs(repo)], [t["name"] for t in refs(repo, "tags")]
    known = ref in heads or ref in tags
    items = [] if known else [(ref[:12], to(), True)]
    items += [("Branches", None, False)] + [(b, to(ref=b), b == ref) for b in heads]
    if tags:
        items += [("Tags", None, False)] + [(t, to(ref=t), t == ref and ref not in heads) for t in tags]
    icon = ICON_BRANCH if ref in heads else ICON_TAG if known else ICON_COMMIT
    out = menu(icon, ref if known else ref[:12], T("Changer de branche ou de tag"), items, search=True)
    if path:
        out += f'<span class="muted">{T("Historique de {path}", path=f"""<span class="mono">{e(path)}</span>""")}</span>'
    everyone = T("Tous les auteurs")
    people = [(everyone, to(author=""), not author)] + [(a, to(author=a), a == author) for a in authors(repo, sha, path)]
    out += '<span class="grow"></span>' + menu(ICON_TEAM, author or everyone, T("Filtrer par auteur"), people, search=True, right=True)
    today = date.today()
    presets = [(T("Toute la période"), "")] + [
        (label, (today - timedelta(days=n)).isoformat())
        for label, n in ((T("7 derniers jours"), 6), (T("30 derniers jours"), 29), (T("12 derniers mois"), 364))]
    hidden = "".join(f'<input type="hidden" name="{k}" value="{e(cur[k])}">' for k in ("ref", "path", "author") if cur[k])
    form = (f'<form method="get" action="{url(name, "commits")}" class="mdates">{hidden}'
            f'<label for="since">{T("Du")}</label><input type="date" id="since" name="since" value="{since}">'
            f'<label for="until">{T("Au")}</label><input type="date" id="until" name="until" value="{until}">'
            f'<button class="btn">{T("Appliquer")}</button></form>')
    chosen = next((label for label, s in presets if s == since and not until), None)
    out += menu(ICON_CAL, chosen or _period_label(since, until), T("Filtrer par date"),
                [(label, to(since=s, until=""), label == chosen) for label, s in presets], extra=form, right=True)
    return f'<div class="bar cfilters">{out}</div>'


def page_commits(name, repo, q):
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    author = " ".join((q.get("author") or "").split("\n")).replace("\0", "").strip()[:200]
    since, until = _day(q.get("since")), _day(q.get("until"))
    if since and until and since > until:
        since, until = until, since
    try:
        pg = max(1, int(q.get("page", "1")))
    except ValueError:
        pg = 1
    commits = log(repo, sha, path, skip=(pg - 1) * PER_PAGE, author=author, since=since, until=until)
    more = len(commits) > PER_PAGE
    commits = commits[:PER_PAGE]
    body = ('<h2 class="ctitle">Commits</h2>' + _commit_filters(name, repo, sha, ref, path, author, since, until)
            + commit_rows(name, commits))
    if not commits:
        filtered = author or since or until
        body += (f'<div class="box empty">{T("Aucun commit ne correspond à ces filtres.") if filtered else T("Aucun commit.")}'
                 + (f' <a href="{url(name, "commits", ref=ref, path=path)}">{T("Effacer les filtres")}</a>' if filtered else "")
                 + "</div>")
    keep = dict(ref=ref, path=path, author=author, since=since, until=until)
    pager = '<div class="pager">'
    if pg > 1:
        pager += f'<a class="btn" href="{e(url(name, "commits", **keep, page=pg - 1))}">← {T("Plus récents")}</a>'
    if more:
        pager += f'<a class="btn" href="{e(url(name, "commits", **keep, page=pg + 1))}">{T("Plus anciens")} →</a>'
    pager += "</div>"
    return page(f"Commits · {name}", body + pager, repo_header(name, "commits", ref))


def page_commit(name, repo, sha_arg):
    sha = resolve(repo, sha_arg)
    meta = git(repo, "show", "-s", "--format=%H%x1f%an%x1f%ae%x1f%aI%x1f%cn%x1f%P%x1f%B", sha)
    f = meta.split("\x1f", 6)
    full, author, email, date, committer, parents, msg = f
    parents = parents.split()
    subject, _, rest = msg.strip().partition("\n")
    if parents:
        diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", parents[0], sha, limit=MAX_DIFF)
    else:
        diff, trunc = git(repo, "diff-tree", "-p", "-r", "-M", "--root", "--no-color", "--no-commit-id", sha, limit=MAX_DIFF)
    plinks = " ".join(f'<a class="sha" href="{url(name, "commit/" + p)}">{p[:8]}</a>' for p in parents)
    head = (f'<div class="commit-head"><div class="title">{e(subject)}</div>'
            + (f'<div class="body">{e(rest.strip())}</div>' if rest.strip() else "")
            + f'<div class="foot">{avatar(author, email)}<b>{e(author)}</b>'
            + (f'<span class="muted">{T("(validé par {name})", name=e(committer))}</span>' if committer != author else "")
            + f'<span class="muted">{when(date)}</span><span class="grow" style="flex:1"></span>'
            + (f'<span class="muted">{T("Parents") if len(parents) > 1 else T("Parent")}</span> {plinks}' if parents else "")
            + f'{ci_badge(ci_latest(name, full), name, True)}<span class="muted">commit</span> <span class="sha">{full}</span>'
            + f'<a class="btn" href="{url(name, "tree", ref=full)}">{T("Parcourir les fichiers")}</a></div></div>')
    if len(parents) > 1:
        head += f'<div class="flash">{T("Commit de fusion : le diff est affiché par rapport au premier parent.")}</div>'
    return page(f"{subject} · {name}", head + render_diff(parse_diff(diff), trunc),
                repo_header(name, "commits"))


def page_branches(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    ci_runs = ci_latest_many(name, [b["sha"] for b in heads])
    rows = []
    for b in heads:
        ahead = ""
        if default and b["name"] != default:
            out = git(repo, "rev-list", "--left-right", "--count", f"{default}...{b['sha']}", check=False).split()
            if len(out) == 2:
                ahead = (f'<span class="ahead" title="{T("par rapport à {branch}", branch=e(default))}">'
                         f'{T("{behind} en retard · {ahead} en avance", behind=out[0], ahead=out[1])}</span>')
        badge = f' <span class="badge">{T("par défaut")}</span>' if b["name"] == default else ""
        cmp = "" if b["name"] == default else f'<a class="btn" href="{url(name, "compare", base=default, head=b["name"])}">{T("Comparer")}</a>'
        rows.append(f'<tr><td class="n">{ICON_BRANCH}<a class="mono" href="{url(name, "tree", ref=b["name"])}">{e(b["name"])}</a>{badge}'
                    f'{ci_badge(ci_runs.get(b["sha"]), name)}</td>'
                    f'<td class="muted">{e(b["subject"][:70])}</td>'
                    f'<td class="right muted">{when(b["date"])}</td><td class="right">{ahead}</td>'
                    f'<td class="right"><a href="{url(name, "commits", ref=b["name"])}">Commits</a> {cmp}</td></tr>')
    clean = (f'<a class="btn" href="{url(name, "branches/merged")}">{T("Branches fusionnées")}</a>'
             if len(heads) > 1 and acc().repo(name) >= WRITE else "")
    body = (f'<div class="bar"><h2 class="grow" style="margin:0">Branches <span class="count">{len(heads)}</span></h2>{clean}'
            f'<input type="search" id="filter" placeholder="{T("Filtrer…")}"></div>')
    body += (f'<div class="box"><table class="list"><tbody>'
             + "".join(r.replace("<tr>", f'<tr data-name="{e(b["name"].lower())}">', 1) for r, b in zip(rows, heads))
             + "</tbody></table></div>") if rows else f'<div class="box empty">{T("Aucune branche.")}</div>'
    return page(f"Branches · {name}", body, repo_header(name, "branches"))


def page_merged_branches(name, repo, q):
    """Liste des branches déjà fusionnées, à cocher, avant de les supprimer d'un coup."""
    need_repo(name, WRITE)
    default = default_branch(repo)
    found = merged_branches(name, repo)
    mirror = pull_mirror(name)
    note = ""
    if not repo_writable(repo):
        note = read_only_notice()
    elif is_archived(repo):
        note = f'<div class="flash warn">{T("Ce dépôt est archivé.")}</div>'
    elif mirror:
        note = (f'<div class="flash warn">{T("Ce dépôt est recopié de {url} (miroir entrant) : une branche supprimée ici reviendrait à la synchronisation suivante. Supprimez-la sur ce serveur, elle disparaîtra d’ici toute seule.", url=e(mirror["url"]))}'
                + (f' {T("Sur GitHub, l’option « Automatically delete head branches » (Settings → General) le fait à chaque fusion.")}' if "github.com/" in mirror["url"] else "")
                + "</div>")
    rows = ""
    for b in found:
        why = (f'<a href="{url(name, "pull/" + str(b["pr"]))}">{T("PR #{n} fusionnée", n=b["pr"])}</a>' if b["pr"]
               else T("contenue dans {branch}", branch=e(default)))
        box = "" if note else f'<input type="checkbox" name="branch" value="{b["sha"]} {e(b["name"])}" checked aria-label="{e(b["name"])}"> '
        rows += (f'<tr><td class="n"><label>{box}{ICON_BRANCH}<span class="mono">{e(b["name"])}</span></label></td>'
                 f'<td class="muted">{e(b["subject"][:70])}</td><td class="muted">{why}</td><td class="right muted">{when(b["date"])}</td></tr>')
    table = f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>'
    if not found:
        table = f'<div class="box empty">{T("Aucune branche fusionnée à supprimer.")}</div>'
    elif not note:
        ask = e(json.dumps(T("Supprimer les branches cochées ?")))
        table = (f'<form method="post" action="{url(name, "branches/merged")}" onsubmit="return confirm({ask})">{table}'
                 f'<div class="bar"><span class="grow"></span><button class="btn red">{T("Supprimer les branches cochées")}</button></div></form>')
    body = (f'<div class="bar"><h2 class="grow" style="margin:0">{T("Branches fusionnées")} <span class="count">{len(found)}</span></h2>'
            f'<a class="btn" href="{url(name, "branches")}">{T("Toutes les branches")}</a></div>{flash_from(q)}{note}'
            f'<p class="muted">{T("Tout leur contenu est déjà dans {branch}. Ne sont jamais proposées : la branche par défaut, les branches protégées, celle du site statique, celles d’une PR ouverte et celles qui ont reçu des commits après leur fusion.", branch=f"<b class=mono>{e(default or '')}</b>")}</p>{table}')
    return page(f"{T('Branches fusionnées')} · {name}", body, repo_header(name, "branches"))


def post_merged_branches(name, repo, form):
    need_repo(name, WRITE)
    back = url(name, "branches/merged")

    def done(**kw):
        return redirect(back + "?" + urlencode(kw))
    if not repo_writable(repo):
        return done(err=T("Les dépôts sont montés en lecture seule."))
    if is_archived(repo):
        return done(err=T("Ce dépôt est archivé."))
    if pull_mirror(name):
        return done(err=T("Ce dépôt est recopié d’un autre serveur (miroir entrant) : une branche supprimée ici revient à la synchronisation suivante."))
    wanted = {(b, sha) for sha, _, b in (v.partition(" ") for v in form.get("branch", []))}
    if not wanted:
        return done(err=T("Aucune branche cochée."))
    gone = delete_merged(name, repo, wanted)
    left = len(wanted) - len(gone)
    msg = T("Branches supprimées : {names}.", names=", ".join(gone[:10]) + ("…" if len(gone) > 10 else "")) if gone else ""
    if left:
        return done(err=(msg + " " + T("Gardées, car elles ont changé entre-temps : {n}.", n=left)).strip())
    return done(msg=msg)


def page_tags(name, repo, q):
    tags = refs(repo, "tags")
    rows = "".join(
        f'<tr><td class="n">{ICON_TAG}<a class="mono" href="{url(name, "tree", ref=t["name"])}">{e(t["name"])}</a></td>'
        f'<td class="muted">{e(t["subject"][:80])}</td><td class="right muted">{when(t["date"])}</td>'
        f'<td class="right"><a class="sha" href="{url(name, "commit/" + t["sha"])}">{t["sha"][:8]}</a></td></tr>'
        for t in tags)
    body = f'<h2 style="margin-top:0">Tags <span class="count">{len(tags)}</span></h2>'
    body += f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>' if tags \
        else f'<div class="box empty">{T("Aucun tag.")}</div>'
    return page(f"Tags · {name}", body, repo_header(name, "tags"))


def page_compare(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    if not default:
        return empty_repo(name)
    base = q.get("base") or default
    head = q.get("head") or ""
    if head == base:
        head = ""

    def sel(field, cur):
        opts = "".join(f'<option value="{e(b["name"])}"{" selected" if b["name"] == cur else ""}>{e(b["name"])}</option>'
                       for b in heads)
        if cur and cur not in {b["name"] for b in heads}:
            opts = f'<option selected value="{e(cur)}">{e(cur)}</option>' + opts
        if field == "head" and not cur:
            opts = f'<option value="" selected>{T("— choisir —")}</option>' + opts
        return f'<select name="{field}" onchange="this.form.submit()">{opts}</select>'

    form = (f'<form method="get" action="{url(name, "compare")}" class="bar">{ICON_BRANCH}'
            f'<span class="muted">{T("base :")}</span>{sel("base", base)}<span>←</span>'
            f'<span class="muted">{T("comparer :")}</span>{sel("head", head)}</form>')
    if not head:
        body = form + f'<div class="box empty">{T("Choisissez une branche à comparer avec la base.")}</div>'
        return page(f"{T('Comparer')} · {name}", body, repo_header(name, "compare"))
    bsha, hsha = resolve(repo, base), resolve(repo, head)
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{bsha}..{hsha}"))
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{bsha}...{hsha}", limit=MAX_DIFF)
    files = parse_diff(diff)
    summary = ('<div class="flash">' + T("{n} commits dans {head} absents de {base}." if len(commits) > 1 else
                                         "{n} commit dans {head} absent de {base}.",
                                         n=f"<b>{len(commits)}</b>", head=f'<span class="mono">{e(head)}</span>',
                                         base=f'<span class="mono">{e(base)}</span>') + '</div>')
    body = form + summary + commit_rows(name, commits) + f'<h3>{T("Fichiers modifiés")}</h3>' + render_diff(files, trunc)
    return page(f"{base}...{head} · {name}", body, repo_header(name, "compare", head))
