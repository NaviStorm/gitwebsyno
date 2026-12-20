"""Releases : notes de version liées à un tag, archives zip et tar.gz.

Droits : Rapporteur = voir et télécharger ; Développeur = créer (et créer le tag), modifier, supprimer une release ;
Mainteneur = aussi supprimer le tag.
"""
import re
from urllib.parse import urlencode

from .i18n import T
from .config import e, GitError, MERGE_EMAIL, NotFound, redirect, url
from .db import _db_write, db, now_iso
from .gitrepo import (
    branch_sha, default_branch, fix_ownership, git, is_archived, refs, repo_lock, repo_writable, resolve, VALID_BRANCH)
from .accounts import acc, get_user, MAINTAIN, me, need_repo
from .webhooks import fire_release
from .web import flash_from, ICON_TAG, md_block, md_textarea, mini_form, page, repo_header, when, who_html

ICON_ZIP = ('<svg class="ico" viewBox="0 0 16 16"><path d="M3.5 1.75v11.5c0 .09.048.173.126.217a.75.75 0 0 1-.752 1.298A1.748 '
            '1.748 0 0 1 2 13.25V1.75C2 .784 2.784 0 3.75 0h5.586c.464 0 .909.185 1.237.513l2.914 2.914c.329.328.513.773.513 '
            '1.237v8.586A1.75 1.75 0 0 1 12.25 15h-.5a.75.75 0 0 1 0-1.5h.5a.25.25 0 0 0 .25-.25V4.664a.25.25 0 0 0-.073-.177'
            'L10.013 1.573a.25.25 0 0 0-.177-.073H3.75a.25.25 0 0 0-.25.25ZM6.25 7a.75.75 0 0 1 0-1.5h.5a.75.75 0 0 1 0 1.5Zm0'
            '-3a.75.75 0 0 1 0-1.5h.5a.75.75 0 0 1 0 1.5Zm1.5 1.5a.75.75 0 0 1 0-1.5h.5a.75.75 0 0 1 0 1.5ZM6 9.75A.75.75 0 0 1'
            ' 6.75 9h1.5a.75.75 0 0 1 .75.75v4.5a.75.75 0 0 1-.75.75h-1.5a.75.75 0 0 1-.75-.75Z"/></svg>')
FORMATS = {"zip": ("zip", "application/zip"), "tar.gz": ("tar.gz", "application/gzip")}

def release_list(name):
    with db() as con:
        return {r["tag"]: dict(r) for r in con.execute("SELECT * FROM releases WHERE repo=?", (name,))}


def release_count(name):
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM releases WHERE repo=?", (name,)).fetchone()[0]


def release_get(name, tag):
    with db() as con:
        r = con.execute("SELECT * FROM releases WHERE repo=? AND tag=?", (name, tag)).fetchone()
    return dict(r) if r else None


def previous_tag(repo, tag):
    """Tag précédent atteignable depuis tag (pour le lien de comparaison et les notes générées)."""
    return git(repo, "describe", "--tags", "--abbrev=0", f"{tag}^", check=False).strip() or None


def generate_notes(name, repo, tag_sha, prev):
    """Notes de version : PR fusionnées et commits depuis le tag précédent."""
    rng = f"{prev}..{tag_sha}" if prev else tag_sha
    log = git(repo, "log", "--no-merges", "--format=%h%x1f%s%x1f%an", "--max-count=200", rng, check=False)
    lines = []
    for ln in log.splitlines():
        f = ln.split("\x1f")
        if len(f) == 3:
            lines.append(f"- {f[1]} ({f[0]}, {f[2]})")
    merges = git(repo, "log", "--merges", "--format=%H", "--max-count=200", rng, check=False).split()
    prs = []
    if merges:
        with db() as con:
            q = ",".join("?" * len(merges))
            prs = [dict(r) for r in con.execute(
                f"SELECT number, title, author FROM prs WHERE repo=? AND merge_sha IN ({q}) ORDER BY number", (name, *merges))]
    out = []
    if prs:
        out += ["## " + T("Pull requests fusionnées"), ""] + [f"- {p['title']} (#{p['number']}, @{p['author']})" for p in prs] + [""]
    if lines:
        out += ["## " + T("Commits"), ""] + lines
    if prev:
        out += ["", T("Changements depuis {tag}", tag=prev)]
    return "\n".join(out).strip() or T("Première version.")


def can_write(name, repo):
    return acc().repo(name) >= 2 and not is_archived(repo)


def release_html(name, repo, tag, rel, latest, write):
    t = tag["name"]
    prev = previous_tag(repo, t)
    title = (rel["title"] if rel and rel["title"] else t)
    badges = ""
    if latest:
        badges += f'<span class="badge latest">{T("Dernière version")}</span>'
    if rel and rel["prerelease"]:
        badges += f'<span class="badge pre">{T("Préversion")}</span>'
    meta = (f'{ICON_TAG} <a class="mono" href="{url(name, "tree", ref=t)}">{e(t)}</a> · '
            f'<a class="sha" href="{url(name, "commit/" + tag["sha"])}">{tag["sha"][:8]}</a> · ')
    meta += (f'{who_html(rel["author"])} · {when(rel["created"])}' if rel else when(tag["date"]))
    if prev:
        meta += f' · <a href="{url(name, "compare", base=prev, head=t)}">{T("Comparer avec {tag}", tag=e(prev))}</a>'
    actions = ""
    if write:
        if rel:
            actions += f'<a class="btn small" href="{url(name, "releases/edit", tag=t)}">✎ {T("Modifier")}</a>'
            actions += mini_form(url(name, "releases/delete"), {"tag": t}, "", "🗑 " + T("Supprimer"), "btn small red",
                                 T("Supprimer cette release ? Le tag est conservé."))
        else:
            actions += f'<a class="btn small" href="{url(name, "releases/new", tag=t)}">{T("Créer une release")}</a>'
    notes = (f'<div class="markdown">{md_block(rel["body"], "rel" + str(rel["id"]))}</div>'
             if rel and rel["body"].strip() else "")
    dl = "".join(f'<a class="btn small" href="{url(name, "archive", ref=t, format=k)}">{ICON_ZIP} {T("Code source")} ({k})</a>'
                 for k in FORMATS)
    return (f'<div class="box release" id="{e(t)}"><div class="boxhead"><h3 style="margin:0">{e(title)}</h3>{badges}'
            f'<span style="margin-left:auto;display:flex;gap:6px">{actions}</span></div><div class="pad"><div class="muted small">{meta}</div></div>'
            f'{notes}<div class="pad bar" style="margin:0;border-top:1px solid var(--border)"><b>{T("Fichiers")}</b> {dl}</div></div>')


def page_releases(name, repo, q):
    need_repo(name, 1)
    tags = refs(repo, "tags")
    rels = release_list(name)
    write = can_write(name, repo)
    with_rel = [t for t in tags if t["name"] in rels]
    with_rel.sort(key=lambda t: rels[t["name"]]["created"], reverse=True)
    latest = next((t["name"] for t in with_rel if not rels[t["name"]]["prerelease"]), None)
    new_btn = (f'<a class="btn green" href="{url(name, "releases/new")}">{T("Nouvelle release")}</a>'
               if write and default_branch(repo) else "")
    body = (flash_from(q) + f'<div class="bar"><h2 style="margin:0">Releases <span class="count">{len(with_rel)}</span></h2>'
            f'<a class="muted" href="{url(name, "tags")}">{ICON_TAG} {len(tags)} tag{"s" if len(tags) > 1 else ""}</a>'
            f'<span class="grow"></span>{new_btn}</div>')
    if with_rel:
        body += "".join(release_html(name, repo, t, rels[t["name"]], t["name"] == latest, write) for t in with_rel)
    else:
        body += f'<div class="box empty">{T("Aucune release. Une release ajoute des notes de version et des archives à un tag.")}</div>'
    bare = [t for t in tags if t["name"] not in rels]
    if bare:
        rows = "".join(
            f'<tr><td class="n">{ICON_TAG}<a class="mono" href="{url(name, "tree", ref=t["name"])}">{e(t["name"])}</a>'
            f'<span class="muted small">{when(t["date"])}</span></td><td class="right">'
            + "".join(f'<a class="btn small" href="{url(name, "archive", ref=t["name"], format=k)}">{k}</a> ' for k in FORMATS)
            + (f'<a class="btn small" href="{url(name, "releases/new", tag=t["name"])}">{T("Créer une release")}</a>' if write else "")
            + "</td></tr>" for t in bare)
        body += (f'<div class="box"><div class="boxhead"><b>{T("Tags sans release")}</b></div>'
                 f'<table class="list"><tbody>{rows}</tbody></table></div>')
    return page(f"Releases · {name}", body, repo_header(name, "releases"))


def page_release_form(name, repo, q, edit=False):
    need_repo(name, 2)
    if not can_write(name, repo):
        raise PermissionError(T("Il faut le rôle Écriture pour gérer les releases."))
    tag = q.get("tag", "")
    rel = release_get(name, tag) if edit else None
    if edit and not rel:
        raise NotFound(T("Release introuvable"))
    heads = refs(repo)
    tags = {t["name"] for t in refs(repo, "tags")}
    if edit:
        tag_field = f'<input type="hidden" name="tag" value="{e(tag)}"><p>{ICON_TAG} <b class="mono">{e(tag)}</b></p>'
    else:
        dl = "".join(f'<option value="{e(t)}">' for t in sorted(tags))
        bopts = "".join(f'<option value="{e(b["name"])}"{" selected" if b["name"] == default_branch(repo, heads) else ""}>'
                        f'{e(b["name"])}</option>' for b in heads)
        tag_field = (f'<div class="grid2"><div><label class="lbl">{T("Tag")} <span class="muted">{T("(existant, ou nouveau : il sera créé)")}</span></label>'
                     f'<input type="text" name="tag" class="wide mono" required list="tags" placeholder="v1.0.0" value="{e(tag)}">'
                     f'<datalist id="tags">{dl}</datalist></div>'
                     f'<div><label class="lbl">{T("Branche pour un nouveau tag")}</label><select name="target">{bopts}</select></div></div>')
    body = (flash_from(q) + f'<form method="post" action="{url(name, "releases/edit" if edit else "releases/new")}" class="box prform">'
            f'<div class="pad"><h2 style="margin-top:0">{T("Modifier la release") if edit else T("Nouvelle release")}</h2>{tag_field}'
            f'<label class="lbl">{T("Titre")}</label><input type="text" name="title" class="wide" maxlength="200" '
            f'value="{e(rel["title"] if rel else q.get("title", ""))}" placeholder="{e(tag or "v1.0.0")}">'
            f'<label class="lbl">{T("Notes de version")} <span class="muted">{T("(Markdown ; laissez vide pour les générer à partir des commits et des PR fusionnées)")}</span></label>'
            + md_textarea("body", 12, "", rel["body"] if rel else "") +
            f'<label class="chk" style="display:block;margin-top:10px"><input type="checkbox" name="prerelease" value="1"'
            f'{" checked" if rel and rel["prerelease"] else ""}> {T("Préversion (bêta, release candidate…)")}</label>'
            f'<div class="bar" style="margin:12px 0 0"><span class="grow"></span><a class="btn" href="{url(name, "releases")}">{T("Annuler")}</a>'
            f'<button class="btn green">{T("Enregistrer") if edit else T("Publier la release")}</button></div></div></form>')
    return page(f"{T('Nouvelle release')} · {name}", body, repo_header(name, "releases"))


def post_release(name, repo, sub, f):
    need_repo(name, 2)
    if not can_write(name, repo):
        raise PermissionError(T("Il faut le rôle Écriture pour gérer les releases."))
    tag = (f.get("tag") or "").strip()
    back = url(name, "releases")

    def err(msg, to="releases/new"):
        return redirect(url(name, to) + "?" + urlencode({"err": msg, "tag": tag, "title": f.get("title", "")}))

    if sub == "delete":
        with _db_write, db() as con:
            con.execute("DELETE FROM releases WHERE repo=? AND tag=?", (name, tag))
        if f.get("delete_tag") == "1" and acc().repo(name) >= MAINTAIN:
            git(repo, "update-ref", "-d", f"refs/tags/{tag}", check=False)
            fix_ownership(repo)
        return redirect(back + "?" + urlencode({"msg": T("Release {tag} supprimée.", tag=tag)}))
    title = " ".join((f.get("title") or "").split())[:200]
    body = (f.get("body") or "").replace("\r\n", "\n")[:65000]
    pre = 1 if f.get("prerelease") == "1" else 0
    if sub == "edit":
        rel = release_get(name, tag)
        if not rel:
            raise NotFound(T("Release introuvable"))
        with _db_write, db() as con:
            con.execute("UPDATE releases SET title=?, body=?, prerelease=?, updated=? WHERE id=?",
                        (title, body, pre, now_iso(), rel["id"]))
        return redirect(back + "#" + tag)
    if sub != "new":
        raise NotFound(T("Action inconnue"))
    if not tag or not VALID_BRANCH.match(tag) or tag.startswith("-") or len(tag) > 100:
        return err(T("Nom de tag invalide."))
    if release_get(name, tag):
        return err(T("Une release existe déjà pour {tag}.", tag=tag))
    sha = git(repo, "rev-parse", "--verify", "-q", f"refs/tags/{tag}^{{commit}}", check=False).strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        target = f.get("target") or default_branch(repo)
        tsha = branch_sha(repo, target)
        if not tsha:
            return err(T("Branche introuvable : {name}", name=target))
        if not repo_writable(repo):
            return err(T("Les dépôts sont montés en lecture seule."))
        u = get_user(me()) or {}
        ident = dict(GIT_AUTHOR_NAME=u.get("full_name") or me(), GIT_AUTHOR_EMAIL=u.get("email") or MERGE_EMAIL,
                     GIT_COMMITTER_NAME=u.get("full_name") or me(), GIT_COMMITTER_EMAIL=u.get("email") or MERGE_EMAIL)
        try:
            with repo_lock(repo):
                git(repo, "tag", "-a", tag, "-m", title or tag, tsha, env=ident)
        except GitError as ex:
            return err(T("Échec : {err}", err=ex))
        finally:
            fix_ownership(repo)
        sha = tsha
    if not body.strip():
        body = generate_notes(name, repo, sha, previous_tag(repo, tag))
    t = now_iso()
    with _db_write, db() as con:
        con.execute("INSERT INTO releases(repo,tag,title,body,prerelease,author,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                    (name, tag, title, body, pre, me(), t, t))
    fire_release(name, tag, title, body, pre, me())
    return redirect(back + "?" + urlencode({"msg": T("Release {tag} publiée.", tag=tag)}) + "#" + tag)


def page_archive(name, repo, q):
    """Archive du code à un tag, une branche ou un commit : …/-/archive?ref=v1.0&format=zip"""
    need_repo(name, 1)
    fmt = q.get("format", "zip")
    if fmt not in FORMATS:
        raise NotFound(T("Format inconnu"))
    ref = q.get("ref") or default_branch(repo) or ""
    sha = resolve(repo, ref)
    short = name.split("/")[-1]
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", ref).strip("-") or sha[:8]
    if label.startswith("v") and label[1:2].isdigit():
        label = label[1:]
    prefix = f"{short}-{label}"
    data = git(repo, "archive", f"--format={FORMATS[fmt][0]}", f"--prefix={prefix}/", sha, binary=True)
    return 200, FORMATS[fmt][1], data, {"Content-Disposition": f'attachment; filename="{prefix}.{fmt}"'}
