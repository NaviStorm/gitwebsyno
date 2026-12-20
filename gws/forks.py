"""Forks : copie d'un dépôt dans son espace (ou une organisation), mise à jour depuis le dépôt d'origine, et pull
requests du fork vers le dépôt d'origine.

Un fork est un clone bare (objets partagés par liens physiques) avec ses hooks ; le lien est gardé dans la table
forks. Une PR d'un fork vers l'origine copie la branche du fork dans l'origine sous fork/<fork>/<branche> : la PR,
la revue, la CI et la fusion se passent alors dans l'origine comme pour une PR interne. Chaque push sur la branche du
fork met à jour cette copie (et la PR).
Droits : forker = Rapporteur sur l'origine et droit de créer un dépôt dans l'espace choisi ; PR vers l'origine =
Développeur sur le fork et Rapporteur sur l'origine.
"""
import os
import subprocess
import traceback
from urllib.parse import urlencode

from .lfs import copy_objects
from .i18n import T
from .config import e, FormError, GIT_ENV, GitError, HTML, NotFound, PRError, redirect, REPOS_DIR, url
from .db import _db_write, db, now_iso
from .gitrepo import (
    branch_sha, default_branch, find_repos, fix_ownership, git, install_hooks, is_ancestor, is_archived, refs,
    repo_lock, repo_writable)
from .accounts import (
    acc, chown_new, ensure_ns_dir, me, namespace_taken, need_repo, READ, valid_name, WRITE)
from .web import flash_from, page, repo_header, when

ZERO = "0" * 40
ICON_FORK = ('<svg class="ico" viewBox="0 0 16 16"><path d="M5 5.372v.878c0 .414.336.75.75.75h4.5a.75.75 0 0 0 '
             '.75-.75v-.878a2.25 2.25 0 1 1 1.5 0v.878a2.25 2.25 0 0 1-2.25 2.25h-1.5v2.128a2.251 2.251 0 1 1-1.5 0V8.5h-1.5A2.25 '
             '2.25 0 0 1 3.5 6.25v-.878a2.25 2.25 0 1 1 1.5 0ZM5 3.25a.75.75 0 1 0-1.5 0 .75.75 0 0 0 1.5 0Zm6.75.75a.75.75 0 1 0 '
             '0-1.5.75.75 0 0 0 0 1.5Zm-3 8.75a.75.75 0 1 0-1.5 0 .75.75 0 0 0 1.5 0Z"/></svg>')


# --------------------------------------------------------------------------- données

def parent_of(name):
    with db() as con:
        r = con.execute("SELECT parent FROM forks WHERE repo=?", (name,)).fetchone()
    p = r["parent"] if r else ""
    return p if p and p in find_repos() else ""


def forks_of(name):
    """Forks que l'utilisateur courant peut voir."""
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM forks WHERE parent=? ORDER BY created", (name,))]
    repos = find_repos()
    a = acc()
    return [r for r in rows if r["repo"] in repos and a.repo(r["repo"]) >= READ]


def fork_count(name):
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM forks WHERE parent=?", (name,)).fetchone()[0]


def mirror_branch(fork, branch):
    return f"fork/{fork}/{branch}"


def header_html(name):
    """Bouton Fork (avec le nombre de forks) et ligne « fork de … » pour l'en-tête du dépôt."""
    try:
        parent = parent_of(name)
        n = fork_count(name)
    except Exception:  # noqa: BLE001 : l'en-tête ne doit jamais casser une page
        return "", ""
    btn = ""
    if acc().repo(name) >= READ:
        btn = (f'<span class="forkbtn"><a class="btn small" href="{url(name, "fork")}">{ICON_FORK} Fork</a>'
               f'<a class="btn small count" href="{url(name, "forks")}" title="{T("Forks")}">{n}</a></span>')
    line = ""
    if parent:
        link = (f'<a href="{url(parent)}">{e(parent)}</a>' if acc().repo(parent) >= READ else e(parent))
        line = f'<div class="muted small forkof">{ICON_FORK} {T("Fork de {repo}", repo=link)}</div>'
    return btn, line


# --------------------------------------------------------------------------- créer un fork

def fork_repo(src_name, src_repo, ns, short, user):
    short = (short or "").strip()
    if short.endswith(".git"):
        short = short[:-4]
    if not valid_name(short):
        raise FormError(T("Nom de dépôt invalide : lettres, chiffres, . _ - (39 caractères au plus)."))
    name = f"{ns}/{short}" if ns else short
    if any(r.lower() == name.lower() for r in find_repos(True)):
        raise FormError(T("Un dépôt porte déjà ce nom."))
    if not ns and namespace_taken(short):
        raise FormError(T("Ce nom est déjà utilisé par {taken}.", taken=namespace_taken(short)))
    path = os.path.join(ensure_ns_dir(ns) if ns else REPOS_DIR, short + ".git")
    if os.path.exists(path) or os.path.exists(path[:-4]):
        raise FormError(T("Ce dossier existe déjà sur le NAS."))
    subprocess.run(["git", "clone", "--bare", "-q", src_repo, path], check=True, capture_output=True, env=GIT_ENV,
                   timeout=600)
    try:
        git(path, "remote", "remove", "origin", check=False)
        try:
            with open(os.path.join(src_repo, "description"), encoding="utf-8") as fh:
                desc = fh.read()
            if not desc.startswith("Unnamed repository"):
                with open(os.path.join(path, "description"), "w", encoding="utf-8") as fh:
                    fh.write(desc)
        except OSError:
            pass
        install_hooks(path)
        copy_objects(src_repo, path)
    finally:
        chown_new(path)
    find_repos(True)
    with _db_write, db() as con:
        con.execute("INSERT OR REPLACE INTO forks(repo,parent,created,author) VALUES(?,?,?,?)",
                    (name, src_name, now_iso(), user["username"]))
        if acc().repo(name) < 3:
            con.execute("INSERT OR REPLACE INTO repo_users(repo,user_id,role) VALUES(?,?,'owner')", (name, user["id"]))
    return name


def page_fork(name, repo, q, err=""):
    need_repo(name, READ)
    a = acc()
    targets = [t for t in a.create_targets() if t]
    short = name.split("/")[-1]
    mine = [f for f in forks_of(name) if a.repo(f["repo"]) >= WRITE]
    hdr = repo_header(name, "code")
    already = ""
    if mine:
        already = (f'<div class="flash">{T("Vous avez déjà un fork de ce dépôt :")} '
                   + ", ".join(f'<a href="{url(f["repo"])}">{e(f["repo"])}</a>' for f in mine) + "</div>")
    if not targets:
        return page(f"Fork · {name}", already + f'<div class="box empty">{T("Vous ne pouvez créer de dépôt nulle part. Demandez à un administrateur ou au propriétaire d'une organisation.")}</div>', hdr)
    cur = q.get("owner", targets[0])
    opts = "".join(f'<option value="{e(t)}"{" selected" if t == cur else ""}>{e(t)}'
                   + (T(" (personnel)") if t == me() else "") + "</option>" for t in targets)
    body = ((f'<div class="flash err">{e(err)}</div>' if err else "") + flash_from(q) + already
            + f'<form method="post" action="{url(name, "fork")}" class="box newrepo"><div class="boxhead"><b>'
              f'{T("Créer un fork de {repo}", repo=e(name))}</b></div><div class="pad">'
              f'<p class="muted">{T("Un fork est votre copie du dépôt : vous y poussez librement, puis vous proposez vos changements au dépôt d’origine par une pull request.")}</p>'
              f'<div class="bar"><div><label class="lbl">{T("Propriétaire")}</label><select name="owner">{opts}</select></div>'
              f'<span style="font-size:20px;margin-top:22px">/</span><div class="grow"><label class="lbl">{T("Nom du dépôt")}</label>'
              f'<input type="text" name="name" class="wide" style="margin:0" required value="{e(q.get("name", short))}"></div></div>'
              f'<div class="bar" style="margin-top:12px"><span class="grow"></span>'
              f'<button class="btn green">{T("Créer le fork")}</button></div></div></form>')
    return page(f"Fork · {name}", body, hdr)


def post_fork(name, repo, f):
    need_repo(name, READ)
    a = acc()
    ns = f.get("owner", "")
    err = a.can_create(ns) if ns else T("Choisissez un propriétaire.")
    if err:
        return 403, HTML, page_fork(name, repo, f, err), {}
    try:
        new = fork_repo(name, repo, ns, f.get("name", ""), a.user)
    except (FormError, GitError, OSError, subprocess.SubprocessError) as ex:
        return 400, HTML, page_fork(name, repo, f, str(ex)), {}
    from .accounts import audit
    with _db_write, db() as con:
        audit(con, "a créé le fork {fork} de {repo}", repo=name, fork=new)
    return redirect(url(new) + "?" + urlencode({"msg": T("Fork créé.")}))


def page_forks(name, repo, q):
    need_repo(name, READ)
    rows = forks_of(name)
    trs = "".join(f'<tr><td class="n">{ICON_FORK} <a href="{url(r["repo"])}">{e(r["repo"])}</a></td>'
                  f'<td class="right muted small">{T("par {who}", who=e(r["author"]))} · {when(r["created"])}</td></tr>'
                  for r in rows)
    hidden = fork_count(name) - len(rows)
    note = f'<p class="muted small">{T("{n} autres forks ne vous sont pas visibles.", n=hidden)}</p>' if hidden > 0 else ""
    body = (f'<div class="bar"><h2 style="margin:0">Forks <span class="count">{len(rows)}</span></h2><span class="grow"></span>'
            f'<a class="btn" href="{url(name, "fork")}">{ICON_FORK} {T("Créer un fork")}</a></div>'
            + (f'<div class="box"><table class="list"><tbody>{trs}</tbody></table></div>' if trs
               else f'<div class="box empty">{T("Aucun fork.")}</div>') + note)
    return page(f"Forks · {name}", body, repo_header(name, "code"))


# --------------------------------------------------------------------------- mise à jour depuis l'origine

def upstream_status(name, repo, branch):
    """(origine, état) pour la branche du fork : 'same', 'behind', 'ahead', 'diverged', ou None."""
    parent = parent_of(name)
    if not parent or acc().repo(parent) < READ:
        return parent, None
    prepo = find_repos().get(parent)
    psha = branch_sha(prepo, branch) if prepo else ""
    fsha = branch_sha(repo, branch)
    if not (psha and fsha):
        return parent, None
    if psha == fsha:
        return parent, "same"
    fetch_upstream(repo, prepo, branch)
    if is_ancestor(repo, fsha, psha):
        return parent, "behind"
    if is_ancestor(repo, psha, fsha):
        return parent, "ahead"
    return parent, "diverged"


def fetch_upstream(repo, prepo, branch):
    git(repo, "fetch", "-q", "--no-tags", prepo, f"+refs/heads/{branch}:refs/gws/upstream/{branch}")
    return git(repo, "rev-parse", f"refs/gws/upstream/{branch}").strip()


def sync_box(name, repo, branch):
    try:
        parent, st = upstream_status(name, repo, branch)
    except GitError:
        return ""
    if not st or st == "same":
        return ""
    txt = {"behind": T("Cette branche est en retard sur {repo}.", repo=e(parent)),
           "ahead": T("Cette branche est en avance sur {repo}.", repo=e(parent)),
           "diverged": T("Cette branche et celle de {repo} ont divergé.", repo=e(parent))}[st]
    btn = ""
    if st == "behind" and acc().repo(name) >= WRITE and not is_archived(repo):
        btn = (f'<form method="post" action="{url(name, "fork-sync")}" style="display:inline">'
               f'<input type="hidden" name="branch" value="{e(branch)}">'
               f'<button class="btn small">{T("Mettre à jour depuis l’origine")}</button></form>')
    elif st in ("ahead", "diverged") and acc().repo(name) >= WRITE:
        btn = (f'<a class="btn small" href="{url(name, "pulls/new", source=branch, target=branch, into=parent)}">'
               f'{T("Proposer à l’origine")}</a>')
    return f'<div class="flash forksync">{ICON_FORK} {txt} {btn}</div>'


def post_fork_sync(name, repo, f):
    need_repo(name, WRITE)
    if is_archived(repo) or not repo_writable(repo):
        raise PermissionError(T("Ce dépôt est archivé ou en lecture seule."))
    branch = f.get("branch", "")
    parent = parent_of(name)
    back = url(name, "tree", ref=branch)
    if not parent or acc().repo(parent) < READ:
        return redirect(back + "&" + urlencode({"err": T("Dépôt d’origine introuvable.")}))
    prepo = find_repos()[parent]
    with repo_lock(repo):
        old = branch_sha(repo, branch)
        if not old:
            raise NotFound(T("Branche introuvable"))
        try:
            new = fetch_upstream(repo, prepo, branch)
        except GitError as ex:
            return redirect(back + "&" + urlencode({"err": str(ex)}))
        if not is_ancestor(repo, old, new):
            return redirect(back + "&" + urlencode({"err": T("La branche a des commits absents de l’origine : mise à jour impossible sans fusion.")}))
        git(repo, "update-ref", "-m", "gitwebsyno: fork sync", f"refs/heads/{branch}", new, old)
        fix_ownership(repo)
    from .pages_edit import after_push
    after_push(name, repo, me(), branch, old, new)
    return redirect(back + "&" + urlencode({"msg": T("Branche mise à jour depuis {repo}.", repo=parent)}))


# --------------------------------------------------------------------------- PR vers l'origine

def can_propose(name):
    parent = parent_of(name)
    return parent if parent and acc().repo(parent) >= READ and acc().repo(name) >= WRITE else ""


def preview_target(repo, prepo, target):
    """sha de la branche cible de l'origine, copiée dans le fork pour calculer commits et diff."""
    if not branch_sha(prepo, target):
        return ""
    return fetch_upstream(repo, prepo, target)


def create_cross_pr(name, repo, parent, source, target, title, body, draft):
    """Copie la branche du fork dans l'origine puis y crée la PR. Renvoie la PR."""
    from .prs import pr_create
    prepo = find_repos().get(parent)
    if not prepo or acc().repo(parent) < READ or parent_of(name) != parent:
        raise PRError(T("Dépôt d’origine introuvable."))
    if is_archived(prepo):
        raise PRError(T("Ce dépôt est archivé."))
    ssha = branch_sha(repo, source)
    if not ssha:
        raise PRError(T("Branche source introuvable : {name}", name=source))
    mirror = mirror_branch(name, source)
    with repo_lock(prepo):
        git(prepo, "fetch", "-q", "--no-tags", repo, f"+refs/heads/{source}:refs/heads/{mirror}")
        fix_ownership(prepo)
    pr, created = pr_create(parent, prepo, mirror, target, title, body, me(), draft)
    with _db_write, db() as con:
        con.execute("INSERT OR REPLACE INTO fork_prs(pr_id,repo,branch) VALUES(?,?,?)", (pr["id"], name, source))
    return pr


def sync_pushed(name, repo, branch, new, pusher):
    """Après un push sur le fork : met à jour la copie de la branche dans l'origine (et donc la PR)."""
    from .prs import api_push, pr_url
    out = []
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT p.repo AS parent, p.number, p.source FROM fork_prs f JOIN prs p ON p.id=f.pr_id "
            "WHERE f.repo=? AND f.branch=? AND p.state='open'", (name, branch))]
    for r in rows:
        prepo = find_repos().get(r["parent"])
        if not prepo:
            continue
        try:
            with repo_lock(prepo):
                old = branch_sha(prepo, r["source"]) or ZERO
                if set(new) == {"0"}:
                    git(prepo, "update-ref", "-d", f"refs/heads/{r['source']}", check=False)
                else:
                    git(prepo, "fetch", "-q", "--no-tags", repo, f"+refs/heads/{branch}:refs/heads/{r['source']}")
                fix_ownership(prepo)
            if old != new:
                api_push({"path": [prepo], "pusher": [pusher], "internal": ["1"],
                          "refs": [f"{old} {new} refs/heads/{r['source']}"], "opt": []})
                out.append(T("PR #{n} de {repo} mise à jour : {url}", n=r["number"], repo=r["parent"],
                             url=pr_url(r["parent"], r["number"], True)))
        except Exception:  # noqa: BLE001 : ne jamais bloquer le push du fork
            traceback.print_exc()
    return out


def fork_origin(pr_id):
    """(fork, branche) d'une PR venue d'un fork, ou None."""
    with db() as con:
        r = con.execute("SELECT repo, branch FROM fork_prs WHERE pr_id=?", (pr_id,)).fetchone()
    return (r["repo"], r["branch"]) if r else None
