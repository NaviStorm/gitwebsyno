"""CODEOWNERS : relecteurs ajoutés automatiquement aux pull requests, selon les fichiers modifiés.

Fichier lu sur la branche cible : CODEOWNERS, .github/CODEOWNERS, .gitlab/CODEOWNERS, docs/CODEOWNERS
ou .gitwebsyno/CODEOWNERS. Syntaxe de GitHub : « motif propriétaires… », la dernière règle qui correspond
l'emporte. Propriétaires : @pseudo, @organisation/équipe (ou @équipe pour une équipe globale), ou e-mail.
Option des branches protégées : exiger l'approbation d'un propriétaire du code pour fusionner.
"""
import re

from .i18n import T
from .db import _db_write, db, now_iso
from .gitrepo import gconf, git

PATHS = ("CODEOWNERS", ".github/CODEOWNERS", ".gitlab/CODEOWNERS", "docs/CODEOWNERS", ".gitwebsyno/CODEOWNERS")


def required(repo):
    return gconf(repo, "gitwebsyno.requirecodeowners").lower() == "true"


def _regex(pat):
    """Motif style .gitignore → expression régulière sur le chemin complet (ou un dossier parent)."""
    anchored = pat.startswith("/") or "/" in pat.rstrip("/")
    pat = pat.lstrip("/")
    if pat.endswith("/"):
        pat += "**"
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pat.startswith("**", i):
            out += ".*"
            i += 2
        elif pat[i] == "*":
            out += "[^/]*"
            i += 1
        elif pat[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pat[i])
            i += 1
    return re.compile(("^" if anchored else "^(?:.*/)?") + out + "(?:/.*)?$")


def load(repo, ref):
    """[(regex, motif, [propriétaires])] depuis le fichier CODEOWNERS de ref, ou []."""
    for p in PATHS:
        if git(repo, "cat-file", "-t", f"{ref}:{p}", check=False).strip() == "blob":
            text = git(repo, "cat-file", "blob", f"{ref}:{p}", check=False)
            break
    else:
        return []
    rules = []
    for line in text.splitlines():
        line = line.split(" #", 1)[0].strip() if not line.lstrip().startswith("#") else ""
        if not line:
            continue
        parts = line.split()
        try:
            rules.append((_regex(parts[0]), parts[0], parts[1:]))
        except re.error:
            continue
    return rules


def owners_for(rules, path):
    """Propriétaires du fichier : ceux de la dernière règle qui correspond."""
    found = []
    for rx, _pat, owners in rules:
        if rx.match(path):
            found = owners
    return found


def resolve(name, owner):
    """« @pseudo », « @org/équipe », « e-mail » → ("u", user) ou ("t", team), ou None."""
    from .accounts import get_user, teams_for_repo, team_label
    o = owner.lstrip("@")
    if "@" in owner[1:] and not owner.startswith("@"):
        with db() as con:
            r = con.execute("SELECT username FROM users WHERE lower(email)=lower(?) AND active=1", (owner,)).fetchone()
        u = get_user(r["username"]) if r else None
        return ("u", u) if u else None
    for t in teams_for_repo(name):
        if team_label(t).lower() == o.lower():
            return ("t", t)
    u = get_user(o)
    return ("u", u) if u and u["active"] else None


def pr_owners(name, repo, pr, base=None, head=None):
    """{("u", username) | ("t", team_id): libellé} des propriétaires des fichiers modifiés par la PR."""
    from .prs import pr_shas
    if base is None:
        base, head = pr_shas(repo, pr)
    if not (base and head):
        return {}
    rules = load(repo, pr["target"])
    if not rules:
        return {}
    files = git(repo, "diff", "--name-only", f"{base}...{head}", check=False).splitlines()
    out = {}
    for path in files:
        for o in owners_for(rules, path):
            r = resolve(name, o)
            if not r:
                continue
            if r[0] == "u":
                out[("u", r[1]["username"])] = r[1]["username"]
            else:
                from .accounts import team_label
                out[("t", r[1]["id"])] = team_label(r[1])
    return out


def request_reviews(name, repo, pr):
    """Demande la revue des propriétaires du code qui ne l'ont pas encore (sauf l'auteur). Silencieux en cas d'erreur."""
    from .accounts import Access, get_user
    from .prs import pr_event
    try:
        owners = pr_owners(name, repo, pr)
    except Exception:  # noqa: BLE001
        return []
    added = []
    for (kind, val), label in owners.items():
        to = []
        with _db_write, db() as con:
            if kind == "u":
                u = get_user(val)
                if not u or u["username"] == pr["author"] or Access(u).repo(name) < 1:
                    continue
                if con.execute("SELECT 1 FROM pr_reviews WHERE pr_id=? AND user_id=?", (pr["id"], u["id"])).fetchone():
                    continue
                con.execute("INSERT INTO pr_reviews(pr_id,user_id,requested_by,updated) VALUES(?,?,?,?)",
                            (pr["id"], u["id"], "CODEOWNERS", now_iso()))
                to = [u["username"]]
                ev = label
            else:
                if con.execute("SELECT 1 FROM pr_reviews WHERE pr_id=? AND team_id=?", (pr["id"], val)).fetchone():
                    continue
                con.execute("INSERT INTO pr_reviews(pr_id,team_id,requested_by,updated) VALUES(?,?,?,?)",
                            (pr["id"], val, "CODEOWNERS", now_iso()))
                to = [r["username"] for r in con.execute(
                    "SELECT u.username FROM team_members m JOIN users u ON u.id=m.user_id WHERE m.team_id=?", (val,))
                    if r["username"] != pr["author"]]
                ev = "l'équipe " + label
        pr_event(pr["id"], "review_requested", "CODEOWNERS", ev, notify_to=to)
        added.append(label)
    return added


def owner_approved(name, repo, pr):
    """None si aucun propriétaire n'est concerné ou si l'un d'eux a approuvé ; sinon la raison du refus."""
    owners = pr_owners(name, repo, pr)
    if not owners:
        return None
    users = {v for (k, v) in owners if k == "u"}
    teams = {v for (k, v) in owners if k == "t"}
    with db() as con:
        rows = con.execute("SELECT reviewer FROM pr_reviews WHERE pr_id=? AND state='approved' AND reviewer!=''",
                           (pr["id"],)).fetchall()
        for r in rows:
            if r["reviewer"] in users:
                return None
            if teams:
                ph = ",".join("?" * len(teams))
                if con.execute(f"SELECT 1 FROM team_members m JOIN users u ON u.id=m.user_id WHERE u.username=? AND m.team_id IN ({ph})",
                               (r["reviewer"], *teams)).fetchone():
                    return None
    return T("L'approbation d'un propriétaire du code (CODEOWNERS : {who}) est nécessaire pour fusionner dans {target}.",
             who=", ".join(sorted(owners.values())), target=pr["target"])
