"""Pull requests : base, fusion, API appelée par les hooks."""
import os
import shutil
import subprocess
import tempfile
import traceback

from .i18n import T, user_lang
from .config import GIT_ENV, MERGE_EMAIL, NotFound, PRError, REQ, url
from .db import _db_write, db, now_iso, public_url
from .gitrepo import (
    branch_sha, default_branch, find_repos, fix_ownership, git, install_hooks, is_ancestor, is_archived,
    LOG_FMT, obj_exists, parse_log, repo_from_path, repo_lock, repo_writable)
from .accounts import acc, get_user, me
from .mail import notify_pr
from .keywords import push_issue, scan_merge, scan_push
from .templates import fill_pull, pull_templates
from .webhooks import fire_push
from .ci import enqueue as ci_enqueue
from .branches import can_delete_source


def pr_list(repo_name, state="open"):
    with db() as con:
        if state == "all":
            rows = con.execute("SELECT * FROM prs WHERE repo=? ORDER BY number DESC", (repo_name,))
        elif state == "closed":
            rows = con.execute("SELECT * FROM prs WHERE repo=? AND state!='open' ORDER BY updated DESC", (repo_name,))
        else:
            rows = con.execute("SELECT * FROM prs WHERE repo=? AND state=? ORDER BY number DESC", (repo_name, state))
        return [dict(r) for r in rows]


def pr_counts(repo_name):
    with db() as con:
        rows = con.execute("SELECT state='open' AS o, COUNT(*) AS n FROM prs WHERE repo=? GROUP BY o", (repo_name,))
        c = {bool(r["o"]): r["n"] for r in rows}
    return c.get(True, 0), c.get(False, 0)


def open_counts():
    with db() as con:
        return {r["repo"]: r["n"] for r in
                con.execute("SELECT repo, COUNT(*) AS n FROM prs WHERE state='open' GROUP BY repo")}


def comment_counts(ids):
    if not ids:
        return {}
    with db() as con:
        q = ",".join("?" * len(ids))
        return {r["pr_id"]: r["n"] for r in con.execute(
            f"SELECT pr_id, COUNT(*) AS n FROM events WHERE kind='comment' AND pr_id IN ({q}) GROUP BY pr_id", ids)}


def pr_get(repo_name, number):
    with db() as con:
        r = con.execute("SELECT * FROM prs WHERE repo=? AND number=?", (repo_name, number)).fetchone()
    if not r:
        raise NotFound(f"Pull request #{number} introuvable")
    return dict(r)


def pr_open_for(repo_name, source, target=None):
    with db() as con:
        if target:
            r = con.execute("SELECT * FROM prs WHERE repo=? AND source=? AND target=? AND state='open'",
                            (repo_name, source, target)).fetchone()
        else:
            r = con.execute("SELECT * FROM prs WHERE repo=? AND source=? AND state='open' ORDER BY number",
                            (repo_name, source)).fetchone()
    return dict(r) if r else None


def pr_events(pr_id):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM events WHERE pr_id=? ORDER BY created, id", (pr_id,))]


def pr_event(pr_id, kind, author="", body="", notify_to=()):
    """Ajoute un événement à la PR et prévient par e-mail les personnes concernées (si l'envoi est configuré)."""
    t = now_iso()
    with _db_write, db() as con:
        eid = con.execute("INSERT INTO events(pr_id,kind,author,body,created) VALUES(?,?,?,?,?)",
                          (pr_id, kind, author, body, t)).lastrowid
        con.execute("UPDATE prs SET updated=? WHERE id=?", (t, pr_id))
    notify_pr(pr_id, kind, author, body, notify_to)
    if kind in ("merged", "closed", "branch_deleted", "draft", "retarget"):
        from .mergequeue import wake as queue_wake
        queue_wake()
    return eid


def pr_update(pr_id, **fields):
    fields["updated"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    with _db_write, db() as con:
        con.execute(f"UPDATE prs SET {cols} WHERE id=?", (*fields.values(), pr_id))


def pr_create(name, repo, source, target, title, body="", author="", draft=False):
    """Crée une PR. Renvoie (pr, créée?) ; lève PRError si c'est impossible."""
    source, target, title = (source or "").strip(), (target or "").strip(), (title or "").strip()
    if is_archived(repo):
        raise PRError(T("Ce dépôt est archivé."))
    ssha, tsha = branch_sha(repo, source), branch_sha(repo, target)
    if not ssha:
        raise PRError(T("Branche source introuvable : {name}", name=source))
    if not tsha:
        raise PRError(T("Branche cible introuvable : {name}", name=target))
    if source == target:
        raise PRError(T("La branche source et la branche cible sont identiques."))
    existing = pr_open_for(name, source, target)
    if existing:
        return existing, False
    if is_ancestor(repo, ssha, tsha):
        raise PRError(T("{source} ne contient aucun commit absent de {target}.", source=source, target=target))
    if not title:
        title = git(repo, "log", "-1", "--format=%s", ssha).strip() or source
    t = now_iso()
    with _db_write, db() as con:
        n = con.execute("SELECT COALESCE(MAX(number),0)+1 FROM prs WHERE repo=?", (name,)).fetchone()[0]
        con.execute("INSERT INTO prs(repo,number,title,body,source,target,draft,author,created,updated) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (name, n, title[:300], body or "", source, target, 1 if draft else 0, author or "", t, t))
    pr = pr_get(name, n)
    notify_pr(pr["id"], "opened", author or "", body or "")
    if not draft:
        from .codeowners import request_reviews
        request_reviews(name, repo, pr)
    return pr, True


def text_from_commits(repo, target, ssha, commits=None):
    """(titre, description) tirés des commits de la branche : message du seul commit, sinon titre du dernier et liste."""
    if commits is None:
        tsha = branch_sha(repo, target)
        commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{tsha}..{ssha}")) if tsha else []
    title = commits[0]["subject"] if commits else ""
    if len(commits) == 1:
        return title, git(repo, "log", "-1", "--format=%b", ssha).strip()
    return title, "\n".join(f"- {c['subject']}" for c in reversed(commits))


def pr_url(name, number, absolute=False):
    u = url(name, f"pull/{number}")
    return public_url() + u if absolute else u


def pr_shas(repo, pr):
    """(base, head) du diff de la PR, ou (None, None)."""
    if pr["state"] == "open":
        t, s = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
        if not (t and s):  # PR importée de GitHub dont la branche n'est pas ici (fork)
            return (pr["base_sha"], pr["head_sha"]) if pr["base_sha"] and pr["head_sha"] and obj_exists(repo, pr["head_sha"]) else (None, None)
        base = git(repo, "merge-base", t, s, check=False).strip() or t
        return base, s
    if pr["base_sha"] and pr["head_sha"] and obj_exists(repo, pr["head_sha"]):
        return pr["base_sha"], pr["head_sha"]
    return None, None


def mark_merged(repo, pr, by, merge_sha, ssha, tsha):
    base = git(repo, "merge-base", tsha, ssha, check=False).strip() or tsha
    pr_update(pr["id"], state="merged", draft=0, closed_at=now_iso(), merged_by=by,
              base_sha=base, head_sha=ssha, merge_sha=merge_sha)


def mark_closed(repo, pr, by, kind="closed", head=None):
    head = head or branch_sha(repo, pr["source"])
    t = branch_sha(repo, pr["target"])
    base = git(repo, "merge-base", t, head, check=False).strip() if (t and head) else None
    pr_update(pr["id"], state="closed", closed_at=now_iso(), head_sha=head, base_sha=base or None)
    pr_event(pr["id"], kind, by)


def merge_check(repo, tsha, ssha):
    """Teste la fusion sans rien écrire dans le dépôt (objets dans un dossier temporaire)."""
    import tempfile
    if is_ancestor(repo, ssha, tsha):
        return "uptodate", []
    ff = is_ancestor(repo, tsha, ssha)
    with tempfile.TemporaryDirectory(prefix="gws-") as tmp:
        p = subprocess.run(["git", "--git-dir", repo, "merge-tree", "--write-tree", "--name-only",
                            "--no-messages", tsha, ssha], capture_output=True, timeout=120,
                           env=dict(GIT_ENV, GIT_OBJECT_DIRECTORY=tmp,
                                    GIT_ALTERNATE_OBJECT_DIRECTORIES=os.path.join(repo, "objects")))
    out = p.stdout.decode("utf-8", "replace").splitlines()
    if p.returncode == 0:
        return ("ff" if ff else "clean"), []
    if p.returncode == 1:
        return "conflict", [x for x in out[1:] if x]
    return "error", [p.stderr.decode("utf-8", "replace").strip()]


def rebase_commits(repo, tsha, ssha, ident):
    """Fusion « rebase » : rejoue les commits de la PR (sans les commits de fusion) au-dessus de la cible,
    dans un clone temporaire. Les auteurs d'origine sont gardés ; le committer est la personne qui fusionne.
    Renvoie le nouveau sommet, dont les objets sont rapatriés dans le dépôt (fetch, sans hook)."""
    tmp = tempfile.mkdtemp(prefix="gws-rebase-")
    env = dict(GIT_ENV, GIT_COMMITTER_NAME=ident["GIT_COMMITTER_NAME"], GIT_COMMITTER_EMAIL=ident["GIT_COMMITTER_EMAIL"])

    def run(*args):
        return subprocess.run(["git", "-C", tmp, *args], capture_output=True, env=env, timeout=300)
    try:
        p = subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", repo, tmp], capture_output=True, env=GIT_ENV, timeout=300)
        if p.returncode:
            raise PRError(p.stderr.decode("utf-8", "replace").strip())
        run("checkout", "-q", "--detach", tsha)
        commits = run("rev-list", "--reverse", "--no-merges", f"{tsha}..{ssha}").stdout.decode().split()
        for c in commits:
            p = run("cherry-pick", "--allow-empty", "--keep-redundant-commits", c)
            if p.returncode:
                run("cherry-pick", "--abort")
                raise PRError(T("Rebase impossible : conflit en rejouant {sha}. Fusionnez autrement ou rebasez localement.", sha=c[:8]))
        new = run("rev-parse", "HEAD").stdout.decode().strip()
        run("branch", "-f", "gws-rebase", new)
        p = subprocess.run(["git", "--git-dir", repo, "fetch", "-q", "--no-tags", tmp, "refs/heads/gws-rebase"], capture_output=True, env=GIT_ENV, timeout=300)
        if p.returncode:
            raise PRError(p.stderr.decode("utf-8", "replace").strip())
        return new
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class TargetMoved(PRError):
    """La branche cible ou la source n'est plus celle qui a été testée (file de fusion)."""


def build_merge(repo, pr, tsha, ssha, method, who):
    """Prépare le commit qui fusionne ssha sur tsha, sans toucher à aucune branche ; PRError en cas de conflit.
    À appeler sous repo_lock, suivi de fix_ownership."""
    wu = get_user(who) or {}
    wname, wmail = wu.get("full_name") or who, wu.get("email") or MERGE_EMAIL
    ident = dict(GIT_AUTHOR_NAME=wname, GIT_AUTHOR_EMAIL=wmail,
                 GIT_COMMITTER_NAME=wname, GIT_COMMITTER_EMAIL=wmail)
    if method == "ff":
        if not is_ancestor(repo, tsha, ssha):
            raise PRError(T("Avance rapide impossible : la cible a divergé."))
        return ssha
    if method == "rebase":
        return rebase_commits(repo, tsha, ssha, ident)
    p = subprocess.run(["git", "--git-dir", repo, "merge-tree", "--write-tree", "--no-messages",
                        tsha, ssha], capture_output=True, env=GIT_ENV, timeout=120)
    if p.returncode == 1:
        raise PRError(T("Conflits : fusionnez localement puis poussez."))
    if p.returncode != 0:
        raise PRError(p.stderr.decode("utf-8", "replace").strip() or T("merge-tree a échoué"))
    tree = p.stdout.decode().split()[0]
    if method == "squash":
        commits = git(repo, "log", "--format=* %s", "--reverse", f"{tsha}..{ssha}").strip()
        msg = f"{pr['title']} (#{pr['number']})\n\n{pr['body'].strip()}\n\n{commits}\n"
        parents = ["-p", tsha]
    else:
        msg = (T("Fusion de la PR #{n} depuis {source}", n=pr["number"], source=pr["source"])
               + f"\n\n{pr['title']}\n\n{pr['body'].strip()}\n")
        parents = ["-p", tsha, "-p", ssha]
    return git(repo, "commit-tree", tree, *parents, "-F", "-", env=ident, input=msg.encode("utf-8")).strip()


def do_merge(name, repo, pr, method, who, delete_branch=False, tested=None):
    """Fusionne la PR. tested (cible, source, commit) : commit déjà préparé par la file de fusion, posé tel quel si
    les deux branches n'ont pas bougé, sinon TargetMoved."""
    if not repo_writable(repo):
        raise PRError(T("Les dépôts sont montés en lecture seule."))
    if is_archived(repo):
        raise PRError(T("Ce dépôt est archivé."))
    if pr["state"] != "open":
        raise PRError(T("Cette pull request n'est pas ouverte."))
    if pr["draft"]:
        raise PRError(T("Cette pull request est un brouillon."))
    who = who or "gitwebsyno"
    with repo_lock(repo):
        tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
        if not (tsha and ssha):
            raise PRError(T("Une des deux branches n'existe plus."))
        if tested and (tsha, ssha) != tested[:2]:
            raise TargetMoved(T("La branche a changé pendant la fusion."))
        if is_ancestor(repo, ssha, tsha):
            mark_merged(repo, pr, who, tsha, ssha, tsha)
            pr_event(pr["id"], "merged", who, tsha)
            return tsha
        try:
            new = tested[2] if tested else build_merge(repo, pr, tsha, ssha, method, who)
            git(repo, "update-ref", "-m", f"gitwebsyno: PR #{pr['number']}",
                f"refs/heads/{pr['target']}", new, tsha)
            delete_branch = delete_branch and can_delete_source(name, repo, pr)
            if delete_branch:
                git(repo, "update-ref", "--no-deref", "-d", f"refs/heads/{pr['source']}", ssha, check=False)
        finally:
            fix_ownership(repo)
        mark_merged(repo, pr, who, new, ssha, tsha)
        pr_event(pr["id"], "merged", who, new)
        if delete_branch:
            pr_event(pr["id"], "branch_deleted", who, pr["source"])
    try:
        scan_merge(name, repo, pr, tsha, new, who, default_branch(repo))
    except Exception:  # noqa: BLE001 : la fusion est faite, les demandes ne doivent pas la faire échouer
        traceback.print_exc()
    from .mirrors import after_push as mirrors_after_push
    mirrors_after_push(name)
    return new


def parse_push_options(opts):
    o = {}
    for raw in opts:
        k, sep, v = raw.partition("=")
        k = k.strip().lower()
        if k in ("pr", "pr.create", "pr.new"):
            o["create"] = True
        elif k == "pr.title":
            o["title"], o["create"] = v, True
        elif k in ("pr.target", "pr.base"):
            o["target"], o["create"] = v, True
        elif k in ("pr.description", "pr.desc", "pr.body"):
            o["body"], o["create"] = v.replace("\\n", "\n"), True
        elif k == "pr.template":
            o["template"], o["create"] = v.strip(), True
        elif k == "pr.draft":
            o["draft"], o["create"] = (not sep or v.lower() not in ("0", "false", "non", "no")), True
    return o


def push_account(form):
    """Compte de la personne qui pousse (appel d'un hook) ; les messages passent dans sa langue."""
    pusher = form.get("pusher", [""])[0] or T("inconnu")
    if form.get("internal", [""])[0] != "1":
        # Push par le SSH de DSM : on retrouve le compte gitwebsyno associé au compte DSM.
        with db() as con:
            r = con.execute("SELECT username FROM users WHERE dsm_user=? AND dsm_user!=''", (pusher,)).fetchone()
        if r:
            pusher = r["username"]
    pu = get_user(pusher)
    if pu:
        # Messages affichés par git dans la langue de la personne qui pousse.
        REQ.lang = user_lang(pu)
    return pusher


def api_push(form):
    name, repo = repo_from_path(form.get("path", [""])[0])
    if not repo:
        return "gitwebsyno : " + T("dépôt non reconnu, pull requests ignorées.") + "\n"
    pusher = push_account(form)
    opts = parse_push_options(form.get("opt", []))
    default = default_branch(repo)
    out = []
    for line in form.get("refs", [""])[0].splitlines():
        parts = line.split()
        if len(parts) != 3 or not parts[2].startswith("refs/heads/"):
            continue
        old, new, branch = parts[0], parts[1], parts[2][len("refs/heads/"):]
        if set(new) == {"0"}:
            try:
                from .forks import sync_pushed
                out += sync_pushed(name, repo, branch, new, pusher)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            for pr in pr_list(name, "open"):
                if pr["source"] == branch:
                    mark_closed(repo, pr, pusher, "branch_deleted", head=old)
                    out.append(T("PR #{n} fermée (branche {branch} supprimée).", n=pr["number"], branch=branch))
            continue
        # PR dont la cible vient de recevoir la branche source : fusionnées en dehors de gitwebsyno.
        for pr in pr_list(name, "open"):
            if pr["target"] == branch and pr["source"] != branch:
                ssha = branch_sha(repo, pr["source"])
                if ssha and is_ancestor(repo, ssha, new):
                    mark_merged(repo, pr, pusher, new, ssha, new)
                    pr_event(pr["id"], "merged", pusher, new)
                    out.append(T("PR #{n} marquée comme fusionnée dans {branch}.", n=pr["number"], branch=branch))
                    try:
                        out += scan_merge(name, repo, pr, new, new, pusher, default)
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
        try:
            out += scan_push(name, repo, branch, old, new, pusher, default)
        except Exception:  # noqa: BLE001 : les mots-clés ne doivent jamais bloquer le reste
            traceback.print_exc()
        try:
            fire_push(name, repo, branch, old, new, pusher)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        try:
            line = ci_enqueue(name, repo, branch, new, pusher)
            if line:
                out.append(line)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        synced = []
        try:
            from .forks import sync_pushed
            synced = sync_pushed(name, repo, branch, new, pusher)
            out += synced
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        existing = pr_open_for(name, branch)
        if existing:
            if set(old) != {"0"}:
                n = git(repo, "rev-list", "--count", f"{old}..{new}", check=False).strip() or "0"
                forced = not is_ancestor(repo, old, new)
                pr_event(existing["id"], "push", pusher, f"{n}|{old[:12]}|{new[:12]}|{1 if forced else 0}")
            if not existing["draft"]:
                from .codeowners import request_reviews
                request_reviews(name, repo, existing)
            out.append(T("PR #{n} mise à jour : {url}", n=existing["number"], url=pr_url(name, existing["number"], True)))
            continue
        if branch == default:
            continue
        if opts.get("create"):
            target, title, body = opts.get("target") or default, opts.get("title", ""), opts.get("body", "")
            if opts.get("template"):
                tpl = next((t for t in pull_templates(name, repo) if t["name"].lower() == opts["template"].lower()), None)
                if tpl:
                    auto_title, auto_body = fill_pull(tpl, *text_from_commits(repo, target, new))
                    title, body = title or auto_title, body or auto_body
                else:
                    out.append(T("Modèle de pull request introuvable : {name}", name=opts["template"]))
            try:
                pr, created = pr_create(name, repo, branch, target, title,
                                        body, pusher, opts.get("draft", False))
                out.append(T("PR #{n} créée ({branch} → {target}) : {url}" if created else
                             "PR #{n} existe déjà ({branch} → {target}) : {url}",
                             n=pr["number"], branch=branch, target=pr["target"], url=pr_url(name, pr["number"], True)))
            except PRError as ex:
                out.append(T("PR non créée : {err}", err=ex))
        elif not synced and default and branch_sha(repo, default) and not is_ancestor(repo, new, branch_sha(repo, default)):
            out.append(T("Créer une pull request pour {branch} :", branch=branch))
            out.append("  " + public_url() + url(name, "pulls/new", source=branch))
    from .mirrors import after_push as mirrors_after_push
    mirrors_after_push(name)
    from .mergequeue import wake as queue_wake
    queue_wake()
    try:
        out += push_issue(name, form.get("opt", []), pusher)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    if not out:
        return ""
    return "\ngitwebsyno\n" + "\n".join("  " + x for x in out) + "\n\n"


def api_install_hooks(form):
    wanted = form.get("repo", [])
    out = []
    for name, path in sorted(find_repos(True).items()):
        if wanted and name not in wanted:
            continue
        try:
            install_hooks(path)
            out.append(f"OK      {name}")
        except Exception as ex:  # noqa: BLE001
            out.append(f"{T('ÉCHEC'):<7} {name} : {ex}")
    return "\n".join(out) + "\n" if out else T("Aucun dépôt trouvé.") + "\n"


def api_create_pr(form):
    name = form.get("repo", [""])[0]
    repos = find_repos(True)
    if name not in repos or not acc().repo(name):
        return 404, {"error": T("Dépôt introuvable : {name}", name=name)}
    if acc().repo(name) < 2:
        return 403, {"error": T("Droits insuffisants : écriture requise.")}
    f = {k: v[0] for k, v in form.items()}
    f["author"] = me()
    try:
        pr, created = pr_create(name, repos[name], f.get("source"), f.get("target") or default_branch(repos[name]),
                                f.get("title", ""), f.get("description", ""), f.get("author", ""),
                                f.get("draft", "") not in ("", "0", "false"))
    except PRError as ex:
        return 400, {"error": str(ex)}
    return (201 if created else 200), {"number": pr["number"], "created": created,
                                       "url": pr_url(name, pr["number"], True)}
