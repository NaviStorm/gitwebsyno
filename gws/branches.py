"""Branches déjà fusionnées : lesquelles peuvent être supprimées sans rien perdre, et leur suppression.

Une branche est « déjà fusionnée » si son dernier commit est dans la branche par défaut, ou si c'est celui d'une PR
fusionnée (squash, rebase) dont le résultat est dans la branche par défaut. Un commit poussé après la fusion suffit
donc à garder la branche.
"""
from .config import GitError
from .db import _db_write, db
from .gitrepo import branch_sha, default_branch, fix_ownership, gconf, git, is_ancestor, is_protected, repo_lock


def delete_after_merge(repo, unset=True):
    """Réglage « supprimer la branche source après la fusion » ; unset : valeur tant qu'il n'a jamais été enregistré."""
    v = gconf(repo, "gitwebsyno.deletemerged").lower()
    return v == "true" if v else unset


def pull_mirror(name):
    """Miroir entrant actif : il recrée à chaque synchronisation les branches supprimées ici."""
    from .mirrors import mirrors_of
    return next((m for m in mirrors_of(name, "pull") if m["enabled"]), None)


def _in_use(name, repo, except_pr=None):
    """Branches à garder : celle par défaut, celle du site statique, celles d'une PR ouverte (ici ou vers l'origine d'un fork)."""
    from .sitepages import settings as pages_settings
    used = {default_branch(repo), git(repo, "symbolic-ref", "-q", "HEAD", check=False).strip().removeprefix("refs/heads/")}
    pages = pages_settings(repo)
    if pages["enabled"]:
        used.add(pages["branch"])
    with db() as con:
        for r in con.execute("SELECT id, source, target FROM prs WHERE repo=? AND state='open'", (name,)):
            if r["id"] != except_pr:
                used |= {r["source"], r["target"]}
        used |= {r["branch"] for r in con.execute(
            "SELECT f.branch FROM fork_prs f JOIN prs p ON p.id=f.pr_id WHERE f.repo=? AND p.state='open'", (name,))}
    return used


def can_delete_source(name, repo, pr):
    """La branche source de cette PR peut-elle être supprimée à la fusion ?"""
    return not is_protected(repo, pr["source"]) and pr["source"] not in _in_use(name, repo, pr["id"])


def _heads(repo, *args):
    out = git(repo, "for-each-ref", "--sort=-committerdate", *args,
              "--format=%(refname)%1f%(objectname)%1f%(committerdate:iso-strict)%1f%(subject)", "refs/heads")
    rows = [line.split("\x1f", 3) for line in out.splitlines()]
    return [dict(name=r[0].removeprefix("refs/heads/"), sha=r[1], date=r[2], subject=r[3]) for r in rows if len(r) == 4]


def merged_branches(name, repo):
    """[{name, sha, date, subject, pr}] ; pr : numéro de la PR fusionnée, None si la branche est simplement contenue."""
    dsha = branch_sha(repo, default_branch(repo))
    if not dsha:
        return []
    used = _in_use(name, repo)
    inside = {b["name"] for b in _heads(repo, f"--merged={dsha}")}
    with db() as con:
        prs = {(r["source"], r["head_sha"]): r for r in con.execute(
            "SELECT number, source, head_sha, merge_sha FROM prs WHERE repo=? AND state='merged' ORDER BY number", (name,))}
    out = []
    for b in _heads(repo):
        if b["name"] in used or is_protected(repo, b["name"]):
            continue
        pr = prs.get((b["name"], b["sha"]))
        if b["name"] in inside or (pr and pr["merge_sha"] and is_ancestor(repo, pr["merge_sha"], dsha)):
            out.append(dict(b, pr=pr["number"] if pr else None))
    return out


def delete_merged(name, repo, wanted):
    """Supprime les branches choisies, {(nom, commit affiché)}, qui sont encore fusionnées et n'ont pas bougé. Renvoie leurs noms."""
    from .accounts import audit
    from .mirrors import after_push
    done = []
    with repo_lock(repo):
        try:
            for b in merged_branches(name, repo):
                if (b["name"], b["sha"]) not in wanted:
                    continue
                try:
                    git(repo, "update-ref", "--no-deref", "-d", f"refs/heads/{b['name']}", b["sha"])
                except GitError:  # la branche vient de bouger
                    continue
                done.append(b)
        finally:
            fix_ownership(repo)
    if done:
        with _db_write, db() as con:
            audit(con, "a supprimé des branches fusionnées de {repo} : {branches}", repo=name,
                  branches=", ".join(f"{b['name']} ({b['sha'][:12]})" for b in done))
        after_push(name)
    return [b["name"] for b in done]
