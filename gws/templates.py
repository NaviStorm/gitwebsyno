"""Modèles de demande (bug, évolution…).

Sources, dans l'ordre : les modèles enregistrés dans Paramètres → Modèles de demande, puis les fichiers Markdown du
dépôt (.gitwebsyno/ISSUE_TEMPLATE/*.md ou .github/ISSUE_TEMPLATE/*.md, branche par défaut, avec un en-tête
« name: », « about: », « title: », « labels: » entre deux lignes ---). Sans aucun modèle, deux modèles par défaut
(bug et évolution) sont proposés, sauf si le dépôt les a désactivés.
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


def defaults_disabled(repo):
    return gconf(repo, "gitwebsyno.notemplates").lower() == "true"


def db_templates(name):
    with db() as con:
        return [dict(r, key=f"db:{r['id']}") for r in con.execute(
            "SELECT * FROM issue_templates WHERE repo=? ORDER BY position, id", (name,))]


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
