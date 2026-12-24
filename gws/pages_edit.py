"""Modifier, créer et supprimer un fichier depuis le navigateur, avec un commit.

Le commit est fait directement dans le dépôt bare (index temporaire, commit-tree, update-ref), puis traité
comme un push (PR mises à jour, mots-clés « Fixes #12 », webhooks, CI). Sur une branche protégée, seuls ceux
que la règle « qui peut pousser directement » autorise committent ; les autres créent une branche et une PR.
Droits : rôle Développeur ou plus.
"""
import os
import tempfile
from urllib.parse import urlencode

from .i18n import T
from .config import e, GIT_ENV, GitError, HTML, MAX_BLOB, MERGE_EMAIL, NotFound, redirect, url
from .gitrepo import (
    branch_sha, clean_path, default_branch, fix_ownership, git, is_archived, is_protected, refs, repo_lock, repo_writable,
    VALID_BRANCH)
from .accounts import acc, get_user, me, need_repo, protected_push_ok, WRITE
from .secretscan import allow_box, check_web, refusal, warning as secret_warning
from .web import crumbs, flash_from, ICON_BRANCH, page, repo_header


class EditError(Exception):
    pass


def can_edit(name, repo):
    return acc().repo(name) >= WRITE and not is_archived(repo) and repo_writable(repo)


def direct_ok(name, repo, branch):
    """Commit direct permis sur cette branche ? (branche non protégée, ou règle de push direct qui l'autorise)"""
    return not is_protected(repo, branch) or protected_push_ok(acc(), name, repo)


def _file_info(repo, sha, path):
    """(mode, blob) du fichier, ou (None, None)."""
    out = git(repo, "ls-tree", sha, "--", path, check=False).strip()
    if not out or "\t" not in out:
        return None, None
    meta, _ = out.split("\t", 1)
    mode, typ, blob = meta.split()
    return (mode, blob) if typ == "blob" else (None, None)


def make_commit(repo, base, changes, message, who):
    """changes : [(chemin, contenu bytes | None pour supprimer, mode)]. Renvoie le sha du nouveau commit."""
    u = get_user(who) or {}
    wname, wmail = u.get("full_name") or who, u.get("email") or MERGE_EMAIL
    ident = dict(GIT_AUTHOR_NAME=wname, GIT_AUTHOR_EMAIL=wmail, GIT_COMMITTER_NAME=wname, GIT_COMMITTER_EMAIL=wmail)
    fd, index = tempfile.mkstemp(prefix="gws-index-")
    os.close(fd)
    os.unlink(index)
    env = dict(GIT_ENV, GIT_INDEX_FILE=index)
    try:
        if base:
            git(repo, "read-tree", base, env=env)
        for path, data, mode in changes:
            if data is None:
                # --index-info avec le mode 0 retire l'entrée (update-index --force-remove exige un arbre de travail).
                git(repo, "update-index", "--index-info", env=env, input=f"0 {'0' * 40}\t{path}\n".encode("utf-8"))
            else:
                blob = git(repo, "hash-object", "-w", "--stdin", input=data).strip()
                git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}", env=env)
        tree = git(repo, "write-tree", env=env).strip()
        if base and tree == git(repo, "rev-parse", f"{base}^{{tree}}").strip():
            raise EditError(T("Aucun changement à enregistrer."))
        parents = ["-p", base] if base else []
        return git(repo, "commit-tree", tree, *parents, "-F", "-", env=dict(GIT_ENV, **ident),
                   input=(message.strip() + "\n").encode("utf-8")).strip()
    finally:
        if os.path.exists(index):
            os.unlink(index)


def after_push(name, repo, who, branch, old, new):
    """Même traitement qu'un push (PR, mots-clés, webhooks, CI)."""
    from .prs import api_push
    api_push({"path": [repo], "pusher": [who], "internal": ["1"], "refs": [f"{old} {new} refs/heads/{branch}"], "opt": []})


def _norm(text, crlf):
    text = text.replace("\r\n", "\n")
    return (text.replace("\n", "\r\n") if crlf else text).encode("utf-8")


# --------------------------------------------------------------------------- pages

def page_edit(name, repo, q, new=False, draft=None):
    """draft : formulaire refusé (secret détecté), réaffiché avec la saisie."""
    need_repo(name, WRITE)
    if not can_edit(name, repo):
        raise PermissionError(T("Ce dépôt est archivé ou en lecture seule."))
    heads = refs(repo)
    branch = q.get("ref") or default_branch(repo, heads)
    if not branch or not branch_sha(repo, branch):
        raise NotFound(T("Branche introuvable : {name}", name=branch or ""))
    base = branch_sha(repo, branch)
    path = clean_path(q.get("path"))
    text, crlf = "", False
    if not new:
        mode, blob = _file_info(repo, base, path)
        if not blob:
            raise NotFound(T("Fichier introuvable : {path}", path=path))
        data = git(repo, "cat-file", "blob", blob, binary=True)
        if len(data) > MAX_BLOB or b"\0" in data[:8000]:
            raise PermissionError(T("Fichier binaire ou trop volumineux : modification impossible dans le navigateur."))
        text = data.decode("utf-8", "replace")
        crlf = "\r\n" in text
    folder = path if new else (path.rsplit("/", 1)[0] if "/" in path else "")
    fname = "" if new else path.rsplit("/", 1)[-1]
    direct = direct_ok(name, repo, branch)
    short = (me() or "user").split("@")[0]
    newb = f"{short}-patch-{base[:6]}"
    d = draft or {}
    if draft:
        text, crlf, newb, base = d.get("content", ""), bool(d.get("crlf")), d.get("new_branch") or newb, d.get("base") or base
    in_branch = not direct or d.get("mode") == "branch"
    title = T("Nouveau fichier") if new else T("Modifier {name}", name=fname)
    default_msg = (T("Crée {path}", path=(folder + "/" if folder else "") + "…") if new else T("Modifie {path}", path=path))
    choice = (
        f'<label class="chk"><input type="radio" name="mode" value="direct"{"" if in_branch else " checked"}> '
        f'{T("Committer directement sur {branch}", branch=f"<b>{e(branch)}</b>")}</label>'
        if direct else
        f'<p class="muted small">{T("La branche {branch} est protégée : les changements passent par une nouvelle branche et une pull request.", branch=f"<b>{e(branch)}</b>")}</p>')
    choice += (f'<label class="chk"><input type="radio" name="mode" value="branch"{" checked" if in_branch else ""}> '
               f'{T("Créer une nouvelle branche et ouvrir une pull request")}</label> '
               f'<input type="text" name="new_branch" value="{e(newb)}" class="mono" style="width:260px">')
    act = url(name, "edit")
    body = (flash_from(q) + f'<form method="post" action="{act}" class="box prform">'
            f'<input type="hidden" name="ref" value="{e(branch)}"><input type="hidden" name="base" value="{e(base)}">'
            f'<input type="hidden" name="old_path" value="{"" if new else e(path)}">'
            f'<div class="boxhead"><b>{e(title)}</b> <span class="muted">{ICON_BRANCH} {e(branch)}</span></div><div class="pad">'
            f'<label class="lbl">{T("Chemin du fichier")}</label>'
            f'<input type="text" name="path" class="wide mono" required value="{e(d.get("path") or q.get("newpath") or ((folder + "/") if new and folder else path))}"'
            f' placeholder="dossier/fichier.txt"{" autofocus" if new else ""}>'
            f'<textarea name="content" class="wide mono editor" rows="28" spellcheck="false"{"" if new else " autofocus"}>{e(text)}</textarea>'
            f'<input type="hidden" name="crlf" value="{"1" if crlf else ""}">'
            f'<label class="lbl">{T("Message du commit")}</label><input type="text" name="message" class="wide" value="{e(d.get("message", ""))}" placeholder="{e(default_msg)}">'
            f'<textarea name="description" class="wide" rows="3" placeholder="{T("Description (facultative)")}">{e(d.get("description", ""))}</textarea>'
            f'<div style="margin:10px 0">{choice}</div>{allow_box() if draft else ""}'
            f'<div class="bar" style="margin:0"><a class="btn" href="{url(name, "tree" if new else "blob", ref=branch, path=folder if new else path)}">{T("Annuler")}</a>'
            f'<span class="grow"></span><button class="btn green" name="do" value="save">{T("Enregistrer les changements")}</button></div>'
            "</div></form>"
            + """<script>document.querySelectorAll('textarea.editor').forEach(function(t){t.addEventListener('keydown',function(ev){
if(ev.key==='Tab'&&!ev.shiftKey&&!ev.ctrlKey&&!ev.metaKey){ev.preventDefault();var s=t.selectionStart,en=t.selectionEnd;
t.value=t.value.slice(0,s)+'    '+t.value.slice(en);t.selectionStart=t.selectionEnd=s+4;}})});</script>""")
    return page(f"{title} · {name}", crumbs(name, branch, folder) + body, repo_header(name, "code", branch))


def post_edit(name, repo, f):
    need_repo(name, WRITE)
    if not can_edit(name, repo):
        raise PermissionError(T("Ce dépôt est archivé ou en lecture seule."))
    who = me()
    branch = f.get("ref", "")
    base = f.get("base", "")
    old_path = clean_path(f.get("old_path", ""))
    delete = f.get("do") == "delete"
    path = old_path if delete else clean_path(f.get("path", ""))
    back_q = {"ref": branch, "path": old_path} if old_path else {"ref": branch, "path": path}

    def fail(msg):
        if delete:
            return redirect(url(name, "blob", ref=branch, path=old_path) + "&" + urlencode({"err": msg}))
        return redirect(url(name, "edit" if old_path else "new-file", **back_q) + "&" + urlencode({"err": msg}))

    if not path or path.endswith("/"):
        return fail(T("Indiquez le nom du fichier."))
    if any(p == ".git" for p in path.split("/")):
        return fail(T("Chemin invalide"))
    mode = "direct" if f.get("mode", "direct") == "direct" else "branch"
    target = branch
    if mode == "branch" or not direct_ok(name, repo, branch):
        mode = "branch"
        target = f.get("new_branch", "").strip() or f"{(who or 'user').split('@')[0]}-patch-{base[:6]}"
        if not target or not VALID_BRANCH.match(target):
            return fail(T("Nom de branche invalide."))
        if branch_sha(repo, target):
            return fail(T("La branche {name} existe déjà.", name=target))
    msg = " ".join(f.get("message", "").split())
    if not msg:
        msg = (T("Supprime {path}", path=path) if delete else
               T("Modifie {path}", path=path) if old_path == path else
               T("Renomme {old} en {new}", old=old_path, new=path) if old_path else T("Crée {path}", path=path))
    if f.get("description", "").strip():
        msg += "\n\n" + f["description"].strip().replace("\r\n", "\n")
    with repo_lock(repo):
        cur = branch_sha(repo, branch)
        if not cur:
            return fail(T("Branche introuvable : {name}", name=branch))
        if cur != base:
            return fail(T("La branche {branch} a changé depuis l'ouverture de l'éditeur. Rechargez la page.", branch=branch))
        omode, oblob = _file_info(repo, base, old_path) if old_path else (None, None)
        if old_path and not oblob:
            return fail(T("Fichier introuvable : {path}", path=old_path))
        if path != old_path:
            if git(repo, "cat-file", "-t", f"{base}:{path}", check=False).strip():
                return fail(T("Un fichier ou dossier {path} existe déjà.", path=path))
        changes, warned = [], []
        if delete:
            changes.append((old_path, None, None))
        else:
            if old_path and old_path != path:
                changes.append((old_path, None, None))
            changes.append((path, _norm(f.get("content", ""), bool(f.get("crlf"))), omode or "100644"))
            old_text = git(repo, "cat-file", "blob", oblob) if oblob else ""
            block, warned = check_web(name, repo, base, path, f.get("content", ""), old_text, bool(f.get("secret_allow")), who)
            if block:
                if not old_path:
                    back_q["path"] = path.rpartition("/")[0]
                return 422, HTML, page_edit(name, repo, dict(back_q, err=refusal(block)), not old_path, f), {}
        try:
            new = make_commit(repo, base, changes, msg, who)
            if mode == "direct":
                git(repo, "update-ref", "-m", "gitwebsyno: édition web", f"refs/heads/{branch}", new, base)
            else:
                git(repo, "update-ref", "-m", "gitwebsyno: édition web", f"refs/heads/{target}", new, "0" * 40)
        except EditError as ex:
            return fail(str(ex))
        except GitError as ex:
            return fail(T("Commit impossible : {err}", err=str(ex)))
        finally:
            fix_ownership(repo)
    after_push(name, repo, who, target, base if mode == "direct" else "0" * 40, new)
    if mode == "branch":
        return redirect(url(name, "pulls/new", source=target, target=branch, title=msg.split("\n")[0],
                            err=secret_warning(warned).strip()))
    if delete:
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        while folder and git(repo, "cat-file", "-t", f"{new}:{folder}", check=False).strip() != "tree":
            folder = folder.rsplit("/", 1)[0] if "/" in folder else ""  # dossier vidé : on remonte
        return redirect(url(name, "tree", ref=branch, path=folder) + "&" + urlencode({"msg": T("Fichier supprimé.")}))
    return redirect(url(name, "blob", ref=branch, path=path) + "&" + urlencode({"msg": T("Changements enregistrés.") + secret_warning(warned)}))
