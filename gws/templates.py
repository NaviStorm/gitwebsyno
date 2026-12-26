"""Modèles de demande (bug, évolution…) et de pull request.

Sources des modèles de demande, dans l'ordre : les modèles enregistrés dans Paramètres → Modèles, puis les fichiers Markdown du
dépôt (.gitwebsyno/ISSUE_TEMPLATE/*.md ou .github/ISSUE_TEMPLATE/*.md, branche par défaut, avec un en-tête
« name: », « about: », « title: », « labels: » entre deux lignes ---). Sans aucun modèle, deux modèles par défaut
(bug et évolution) sont proposés, sauf si le dépôt les a désactivés.

Modèles de pull request : ceux des Paramètres, puis PULL_REQUEST_TEMPLATE.md et les fichiers du dossier
PULL_REQUEST_TEMPLATE/ (dans .gitwebsyno/, .github/, docs/ ou à la racine). Le premier est appliqué d'office ; il n'y en a
pas par défaut. {commits} y est remplacé par la description tirée des commits.
"""
import re

from .i18n import T
from .db import db
from .gitrepo import default_branch, gconf, git

DEFAULTS = [
    {"key": "def:bug", "name": "Signaler un bug", "about": "Quelque chose ne fonctionne pas comme prévu.",
     "title": "[Bug] ", "labels": "bug",
     "body": "## Ce qui se passe\n\n\n## Ce qui devrait se passer\n\n\n## Pour reproduire\n1. \n2. \n3. \n\n"
             "## Version, navigateur, système\n"},
    {"key": "def:feature", "name": "Proposer une évolution", "about": "Une idée pour améliorer le projet.",
     "title": "", "labels": "évolution",
     "body": "## Le besoin\n\n\n## La solution proposée\n\n\n## Autres pistes envisagées\n"},
]
FOLDERS = (".gitwebsyno/ISSUE_TEMPLATE", ".github/ISSUE_TEMPLATE")
PULL_FOLDERS = (".gitwebsyno/", ".github/", "docs/", "")
COMMITS = "{commits}"


def defaults_disabled(repo):
    return gconf(repo, "gitwebsyno.notemplates").lower() == "true"


def db_templates(name, kind="issue"):
    with db() as con:
        return [dict(r, key=f"db:{r['id']}") for r in con.execute(
            "SELECT * FROM issue_templates WHERE repo=? AND kind=? ORDER BY position, id", (name, kind))]


def parse_md(text, fname):
    meta, body = {}, text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            if sep:
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                meta[k.strip().lower()] = v
    labels = meta.get("labels", "").strip("[]").replace("'", "").replace('"', "")
    return {"name": meta.get("name") or fname.rsplit(".", 1)[0], "about": meta.get("about", ""),
            "title": meta.get("title", ""), "labels": labels, "body": body.lstrip("\n")}


def file_templates(repo):
    branch = default_branch(repo)
    if not branch:
        return []
    out = []
    for folder in FOLDERS:
        listing = git(repo, "ls-tree", "--name-only", f"refs/heads/{branch}:{folder}", check=False)
        for fname in sorted(listing.splitlines()):
            if not fname.lower().endswith(".md"):
                continue
            text = git(repo, "cat-file", "blob", f"refs/heads/{branch}:{folder}/{fname}", check=False)
            if text:
                out.append(dict(parse_md(text[:65000], fname), key=f"file:{folder}/{fname}"))
        if out:
            break
    return out


def templates_for(name, repo):
    tpls = db_templates(name) + file_templates(repo)
    if tpls or defaults_disabled(repo):
        return tpls
    return [dict(t, name=T(t["name"]), about=T(t["about"]), body=T(t["body"]),
                 labels=T(t["labels"]) if t["labels"] != "bug" else "bug") for t in DEFAULTS]


def template_get(name, repo, key):
    return next((t for t in templates_for(name, repo) if t["key"] == key), None)


def pull_file_templates(repo):
    branch = default_branch(repo)
    if not branch:
        return []

    def names(folder):
        return sorted(git(repo, "ls-tree", "-z", "--name-only", f"refs/heads/{branch}:{folder}", check=False).split("\0"))
    for folder in PULL_FOLDERS:
        paths = []
        for n in names(folder.rstrip("/")):
            if n.lower() == "pull_request_template.md":
                paths.insert(0, folder + n)
            elif n.lower() == "pull_request_template":
                paths += [f"{folder}{n}/{x}" for x in names(folder + n) if x.lower().endswith(".md")]
        out = []
        for path in paths:
            text = git(repo, "cat-file", "blob", f"refs/heads/{branch}:{path}", check=False)
            if text:
                fname = path.rsplit("/", 1)[-1]
                default = T("Modèle du dépôt") if fname.lower() == "pull_request_template.md" else fname
                out.append(dict(parse_md(text[:65000], default), key="file:" + path))
        if out:
            return out
    return []


def pull_templates(name, repo):
    return db_templates(name, "pull") + pull_file_templates(repo)


def fill_pull(tpl, title, desc):
    """(titre, description) d'une PR : le modèle complété par ce que disent les commits."""
    return tpl["title"] + title, tpl["body"].replace(COMMITS, desc)
