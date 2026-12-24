"""Wiki du dépôt : pages Markdown versionnées dans Git.

Les pages sont des fichiers « Titre-de-la-page.md » à la racine d'une référence à part, refs/gws/wiki, dans le dépôt
lui-même : elles ont un historique, suivent le dépôt (renommage, transfert, sauvegardes) et ne se mêlent pas aux
branches. Liens entre pages : [[Titre]] ou [[texte|Titre]].
On peut aussi les récupérer avec Git : git fetch origin refs/gws/wiki:refs/heads/wiki (et pousser en retour sur
refs/gws/wiki).
Droits : Rapporteur = lire ; Développeur = créer, modifier, supprimer. Le wiki peut être désactivé dans les paramètres.
"""
import re
import subprocess
from urllib.parse import quote, urlencode

from .i18n import T
from .config import e, GIT_ENV, GitError, HTML, NotFound, redirect, url
from .gitrepo import fix_ownership, gconf, git, is_archived, repo_lock, repo_writable
from .accounts import acc, me, need_repo, READ, WRITE
from .secretscan import allow_box, check_web, refusal, warning as secret_warning
from .web import flash_from, md_block, md_textarea, mini_form, page, repo_header, when, who_html

WIKI_REF = "refs/gws/wiki"
HOME = "Home"
ZERO = "0" * 40
_BAD = re.compile(r'[\\/:*?"<>|#%\[\]{}^~\x00-\x1f]')
LINK_RE = re.compile(r"\[\[([^\[\]|\n]+?)(?:\|([^\[\]\n]+?))?\]\]")


def enabled(repo):
    return gconf(repo, "gitwebsyno.wiki", "true").lower() != "false"


def can_edit(name, repo):
    return acc().repo(name) >= WRITE and not is_archived(repo) and repo_writable(repo)


def head(repo):
    return git(repo, "rev-parse", "--verify", "-q", WIKI_REF + "^{commit}", check=False).strip()


def slugify(title):
    s = _BAD.sub("", " ".join((title or "").split()))
    s = re.sub(r"\s+", "-", s).strip("-.")
    return s.lstrip("_")[:120]


def title_of(slug):
    return slug.replace("-", " ")


def page_url(name, slug, sub="", **params):
    return url(name, "wiki/" + quote(slug, safe="") + (("/" + sub) if sub else ""), **params)


def list_pages(repo, sha):
    if not sha:
        return []
    out = git(repo, "ls-tree", "--name-only", sha, check=False)
    slugs = [n[:-3] for n in out.splitlines() if n.endswith(".md") and not n.startswith("_")]
    return sorted(slugs, key=lambda s: (s != HOME, s.lower()))


def read(repo, sha, slug):
    """Contenu de la page, ou None."""
    if not sha or not slug:
        return None
    raw = git(repo, "cat-file", "blob", f"{sha}:{slug}.md", check=False, binary=True)
    return raw.decode("utf-8", "replace") if raw else (None if not _exists(repo, sha, slug) else "")


def _exists(repo, sha, slug):
    return bool(sha) and git(repo, "cat-file", "-t", f"{sha}:{slug}.md", check=False).strip() == "blob"


def _blob(repo, sha, slug):
    return git(repo, "rev-parse", "--verify", "-q", f"{sha}:{slug}.md", check=False).strip() if sha else ""


def history(repo, slug=None, limit=200):
    sha = head(repo)
    if not sha:
        return []
    args = ["log", f"-n{limit}", "--format=%H%x1f%an%x1f%aI%x1f%s", sha]
    if slug:
        args += ["--", f"{slug}.md"]
    rows = []
    for ln in git(repo, *args, check=False).splitlines():
        p = ln.split("\x1f")
        if len(p) == 4:
            rows.append({"sha": p[0], "author": p[1], "date": p[2], "subject": p[3]})
    return rows


def link_pages(text, name, existing):
    """[[Titre]] et [[texte|Titre]] → liens Markdown (hors blocs de code). Lien vers une page absente : marqué « ? »."""
    out, fence = [], False
    for ln in text.split("\n"):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
        if not fence and "[[" in ln:
            def sub(m):
                a, b = m.group(1).strip(), (m.group(2) or "").strip()
                label, target = (a, b) if b else (a, a)
                slug = slugify(target)
                if not slug:
                    return m.group(0)
                mark = "" if slug in existing else " ?"
                return f"[{label.replace(']', '')}{mark}]({page_url(name, slug)})"
            ln = LINK_RE.sub(sub, ln)
        out.append(ln)
    return "\n".join(out)


def search(repo, sha, q):
    """Pages dont le titre ou le texte contient q (sans tenir compte de la casse)."""
    pages = list_pages(repo, sha)
    if not q:
        return pages
    ql = q.lower()
    hits = set(s for s in pages if ql in title_of(s).lower())
    out = git(repo, "grep", "-i", "-l", "-F", "-e", q, sha, "--", "*.md", check=False)
    for ln in out.splitlines():
        f = ln.split(":", 1)[-1]
        if f.endswith(".md") and "/" not in f:
            hits.add(f[:-3])
    return [s for s in pages if s in hits]


# --------------------------------------------------------------------------- pages

def _check(name, repo):
    need_repo(name, READ)
    if not enabled(repo):
        raise NotFound(T("Le wiki est désactivé pour ce dépôt."))


def _sidebar(name, repo, sha, cur, edit):
    pages = list_pages(repo, sha)
    items = "".join(f'<li{" class=on" if s == cur else ""}><a href="{page_url(name, s)}">{e(title_of(s))}</a></li>'
                    for s in pages[:60])
    more = (f'<li><a class="muted" href="{url(name, "wiki/_pages")}">{T("Toutes les pages")} ({len(pages)})</a></li>'
            if len(pages) > 60 else "")
    return (f'<div class="box wikiside"><div class="boxhead"><b>{T("Pages")}</b> <span class="count">{len(pages)}</span>'
            f'</div><ul>{items}{more}</ul>'
            f'<div class="pad small"><a href="{url(name, "wiki/_pages")}">{T("Toutes les pages")}</a> · '
            f'<a href="{url(name, "wiki/_history")}">{T("Historique du wiki")}</a></div></div>'
            + (f'<a class="btn green" href="{url(name, "wiki/_new")}" style="width:100%;text-align:center">'
               f'{T("Nouvelle page")}</a>' if edit else ""))


def page_wiki(name, repo, arg, q):
    _check(name, repo)
    sha = head(repo)
    edit = can_edit(name, repo)
    hdr = repo_header(name, "wiki")
    title = f"Wiki · {name}"
    slug, _, sub = (arg or "").partition("/")
    if slug == "_new":
        return page(title, page_form(name, repo, None, q), hdr)
    if slug == "_pages":
        return page(title, page_list(name, repo, sha, q), hdr)
    if slug == "_history":
        return page(title, page_history(name, repo, None), hdr)
    if not slug:
        if not sha or not _exists(repo, sha, HOME):
            pages = list_pages(repo, sha)
            if pages:
                return page(title, page_list(name, repo, sha, q), hdr)
            body = (flash_from(q) + f'<div class="box blank"><h2>{T("Bienvenue dans le wiki")}</h2><p class="muted">'
                    f'{T("Le wiki rassemble la documentation du projet : guides, notes, décisions. Chaque page est en Markdown et garde son historique.")}</p>'
                    + (f'<a class="btn green" href="{url(name, "wiki/_new", title=HOME)}">{T("Créer la première page")}</a>'
                       if edit else f'<p>{T("Aucune page pour l’instant.")}</p>') + '</div>')
            return page(title, body, hdr)
        slug = HOME
    if slug.startswith("_") or slugify(slug) != slug:
        raise NotFound(T("Page introuvable"))
    if sub == "_edit":
        if not _exists(repo, sha, slug):
            raise NotFound(T("Page introuvable"))
        return page(title, page_form(name, repo, slug, q), hdr)
    if sub == "_history":
        return page(title, page_history(name, repo, slug), hdr)
    if sub:
        raise NotFound(T("Page introuvable"))
    rev = q.get("rev", "")
    at = sha
    if rev:
        if not re.fullmatch(r"[0-9a-f]{7,40}", rev):
            raise NotFound(T("Version introuvable"))
        at = git(repo, "rev-parse", "--verify", "-q", rev + "^{commit}", check=False).strip()
        if not at or not _is_ancestor(repo, at, sha):
            raise NotFound(T("Version introuvable"))
    text = read(repo, at, slug)
    if text is None:
        if edit and not rev:
            return redirect(url(name, "wiki/_new", title=title_of(slug)))
        raise NotFound(T("Cette page du wiki n’existe pas."))
    last = history(repo, slug, 1)
    existing = set(list_pages(repo, sha))
    meta = ""
    if last:
        meta = T("{who} a modifié cette page {when}", who=who_html(last[0]["author"]), when=when(last[0]["date"]))
        n = len(history(repo, slug))
        meta += f' · <a href="{page_url(name, slug, "_history")}">{T("{n} révisions", n=n) if n > 1 else T("1 révision")}</a>'
    old = (f'<div class="flash">{T("Vous lisez une ancienne version de cette page.")} '
           f'<a href="{page_url(name, slug)}">{T("Voir la version actuelle")}</a></div>' if rev else "")
    btns = (f'<a class="btn" href="{page_url(name, slug, "_edit")}">{T("Modifier")}</a>' if edit and not rev else "")
    body = (flash_from(q) + old
            + f'<div class="issue-grid"><div><div class="bar"><h2 style="margin:0">{e(title_of(slug))}</h2>'
              f'<span class="grow"></span>{btns}</div><p class="muted small">{meta}</p>'
              f'<div class="box">{md_block(link_pages(text, name, existing), "wikibody")}</div>'
              f'</div><div>{_sidebar(name, repo, sha, slug, edit)}</div></div>')
    return page(f"{title_of(slug)} · Wiki · {name}", body, hdr)


def _is_ancestor(repo, a, b):
    return subprocess.run(["git", "--git-dir", repo, "merge-base", "--is-ancestor", a, b],
                          env=GIT_ENV, capture_output=True).returncode == 0


def page_list(name, repo, sha, q):
    qq = q.get("q", "").strip()
    pages = search(repo, sha, qq)
    edit = can_edit(name, repo)
    rows = "".join(f'<tr><td class="n"><a href="{page_url(name, s)}">{e(title_of(s))}</a></td>'
                   f'<td class="right muted small">{when(h[0]["date"]) if (h := history(repo, s, 1)) else ""}</td></tr>'
                   for s in pages)
    form = (f'<form method="get" action="{url(name, "wiki/_pages")}" class="grow"><input type="search" name="q" '
            f'value="{e(qq)}" placeholder="{T("Rechercher dans le wiki")}" class="wide"></form>')
    new = f'<a class="btn green" href="{url(name, "wiki/_new")}">{T("Nouvelle page")}</a>' if edit else ""
    empty = T("Aucune page ne correspond.") if qq else T("Aucune page pour l’instant.")
    return (flash_from(q) + f'<div class="bar"><h2 style="margin:0">{T("Pages du wiki")} <span class="count">'
            f'{len(list_pages(repo, sha))}</span></h2>{form}{new}</div>'
            + (f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>' if rows
               else f'<div class="box empty">{empty}</div>')
            + f'<p class="muted small">{T("Récupérer le wiki avec Git :")} '
              f'<span class="mono">git fetch origin {WIKI_REF}:refs/heads/wiki</span></p>')


def page_history(name, repo, slug):
    rows = history(repo, slug)
    trs = "".join(
        f'<tr><td class="n">{who_html(r["author"])} <a href="{url(name, "commit/" + r["sha"])}">{e(r["subject"])}</a></td>'
        f'<td class="right muted small">{when(r["date"])} '
        + (f'<a class="btn small" href="{page_url(name, slug, rev=r["sha"][:12])}">{T("Voir")}</a> ' if slug else "")
        + f'<a class="mono small" href="{url(name, "commit/" + r["sha"])}">{r["sha"][:7]}</a></td></tr>' for r in rows)
    what = (f'<a href="{page_url(name, slug)}">{e(title_of(slug))}</a>' if slug else T("Wiki"))
    return (f'<div class="bar"><h2 style="margin:0">{T("Historique")} · {what}</h2></div>'
            + (f'<div class="box"><table class="list"><tbody>{trs}</tbody></table></div>' if trs
               else f'<div class="box empty">{T("Aucune révision.")}</div>'))


def page_form(name, repo, slug, q, draft=None):
    """draft : formulaire refusé (secret détecté), réaffiché avec la saisie."""
    need_repo(name, WRITE)
    if not can_edit(name, repo):
        raise PermissionError(T("Ce dépôt est archivé ou en lecture seule."))
    sha = draft["base"] if draft else head(repo)
    content = q.get("content")
    if content is None:
        content = (read(repo, sha, slug) or "") if slug else ""
    ttl = q.get("title") or (title_of(slug) if slug else "")
    act = url(name, "wiki")
    err = f'<div class="flash err">{e(q["err"])}</div>' if q.get("err") else ""
    delete = (mini_form(act, {"do": "delete", "slug": slug, "base": sha}, "", T("Supprimer la page"), "btn red",
                        confirm=T("Supprimer la page « {title} » ?", title=title_of(slug))) if slug else "")
    return (err + f'<div class="bar"><h2 style="margin:0">{T("Modifier la page") if slug else T("Nouvelle page")}</h2>'
            f'<span class="grow"></span>{delete}</div>'
            f'<form method="post" action="{act}" class="box pad">'
            f'<input type="hidden" name="do" value="save"><input type="hidden" name="base" value="{e(sha)}">'
            f'<input type="hidden" name="old" value="{e(slug or "")}">'
            f'<label class="lbl">{T("Titre")}</label><input type="text" name="title" class="wide" required value="{e(ttl)}">'
            f'<label class="lbl">{T("Contenu")} <span class="muted small">'
            f'{T("Markdown ; lien vers une autre page : [[Titre de la page]] ou [[texte|Titre]]")}</span></label>'
            + md_textarea("content", rows=20, value=content)
            + f'<label class="lbl">{T("Message de modification")}</label>'
              f'<input type="text" name="message" class="wide" value="{e((draft or {}).get("message", ""))}" placeholder="{T("(facultatif)")}">'
              f'{allow_box() if draft else ""}<div class="bar"><span class="grow"></span>'
              f'<a class="btn" href="{page_url(name, slug) if slug else url(name, "wiki")}">{T("Annuler")}</a>'
              f'<button class="btn green">{T("Enregistrer la page")}</button></div></form>')


def post_wiki(name, repo, f):
    from .pages_edit import EditError, make_commit
    need_repo(name, WRITE)
    if not enabled(repo):
        raise NotFound(T("Le wiki est désactivé pour ce dépôt."))
    if not can_edit(name, repo):
        raise PermissionError(T("Ce dépôt est archivé ou en lecture seule."))
    who = me()
    base = f.get("base", "")
    do = f.get("do")
    old = f.get("old", "") if do == "save" else f.get("slug", "")
    if old and slugify(old) != old:
        raise NotFound(T("Page introuvable"))
    title = " ".join(f.get("title", "").split())
    slug = old if do == "delete" else slugify(title)

    def fail(msg):
        if do == "delete":
            return redirect(page_url(name, old, "_edit", err=msg))
        params = {"title": title, "content": f.get("content", ""), "err": msg}
        return redirect((page_url(name, old, "_edit") if old else url(name, "wiki/_new")) + "?" + urlencode(params))

    if do not in ("save", "delete"):
        return fail(T("Action inconnue."))
    if not slug:
        return fail(T("Indiquez un titre."))
    with repo_lock(repo):
        cur = head(repo)
        # Une autre page a pu changer entre-temps : on refuse seulement si c'est celle-ci.
        if cur != base:
            if old and _blob(repo, cur, old) != _blob(repo, base, old):
                return fail(T("La page a été modifiée par quelqu’un d’autre depuis l’ouverture de l’éditeur. Rechargez la page."))
        if old and not _exists(repo, cur, old):
            return fail(T("Page introuvable"))
        if slug != old and _exists(repo, cur, slug):
            return fail(T("Une page « {title} » existe déjà.", title=title_of(slug)))
        changes, warned = [], []
        if do == "delete":
            changes.append((old + ".md", None, None))
            msg = T("Supprime la page {title}", title=title_of(old))
        else:
            if old and old != slug:
                changes.append((old + ".md", None, None))
            text = f.get("content", "").replace("\r\n", "\n")
            if text and not text.endswith("\n"):
                text += "\n"
            changes.append((slug + ".md", text.encode("utf-8"), "100644"))
            block, warned = check_web(name, repo, cur, slug + ".md", text, read(repo, cur, old) or "" if old else "",
                                      bool(f.get("secret_allow")), who)
            if block:
                body = page_form(name, repo, old, {"title": title, "content": f.get("content", ""), "err": refusal(block)},
                                 dict(f, base=base))
                return 422, HTML, page(f"Wiki · {name}", body, repo_header(name, "wiki")), {}
            msg = " ".join(f.get("message", "").split()) or (
                T("Crée la page {title}", title=title_of(slug)) if not old else
                T("Renomme la page {old} en {new}", old=title_of(old), new=title_of(slug)) if old != slug else
                T("Modifie la page {title}", title=title_of(slug)))
        try:
            new = make_commit(repo, cur, changes, msg, who)
            git(repo, "update-ref", "-m", "gitwebsyno: wiki", WIKI_REF, new, cur or ZERO)
        except EditError as ex:
            if do == "save" and old:
                return redirect(page_url(name, slug, msg=str(ex)))
            return fail(str(ex))
        except GitError as ex:
            return fail(T("Commit impossible : {err}", err=str(ex)))
        finally:
            fix_ownership(repo)
    if do == "delete":
        return redirect(url(name, "wiki/_pages", msg=T("Page supprimée.")))
    return redirect(page_url(name, slug, msg=T("Page enregistrée.") + secret_warning(warned)))
