#!/usr/bin/env python3
"""Explorateur Git façon GitHub pour des dépôts « bare », avec pull requests.

Aucune dépendance Python : bibliothèque standard + commande `git`.
Variables d'environnement :
  REPOS_DIR         dossier des dépôts (défaut /repos)
  PORT              port d'écoute (défaut 8080)
  SITE_TITLE        titre affiché (défaut « Dépôts Git »)
  CLONE_URL_PREFIX  préfixe des URL de clonage, ex. ssh://user@nas/volume1/git/
  DATA_DIR          dossier de la base SQLite des pull requests (défaut /data)
  PUBLIC_URL        URL de l'interface affichée par les hooks (défaut : dernière adresse vue)
  HOOK_URL          URL utilisée par les hooks pour joindre gitwebsyno (défaut http://127.0.0.1:8200)
  AUTO_HOOKS        1 = installe les hooks dans les dépôts qui n'en ont pas (défaut 1)
  MERGE_EMAIL       e-mail des commits de fusion (défaut gitwebsyno@localhost)
"""
import difflib
import html
import json
import sqlite3
import threading
from datetime import datetime, timezone
import mimetypes
import os
import re
import subprocess
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

REPOS_DIR = os.path.abspath(os.environ.get("REPOS_DIR", "/repos"))
PORT = int(os.environ.get("PORT", "8080"))
SITE_TITLE = os.environ.get("SITE_TITLE", "Dépôts Git")
CLONE_PREFIX = os.environ.get("CLONE_URL_PREFIX", "")
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", "/data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
HOOK_URL = os.environ.get("HOOK_URL", "http://127.0.0.1:8200").rstrip("/")
AUTO_HOOKS = os.environ.get("AUTO_HOOKS", "1") not in ("0", "false", "no", "")
MERGE_EMAIL = os.environ.get("MERGE_EMAIL", "gitwebsyno@localhost")
MAX_BLOB = 1_000_000      # au-delà : pas d'affichage du contenu
MAX_DIFF = 1_500_000      # au-delà : diff tronqué
PER_PAGE = 30

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_COUNT="2",
    GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*",
    GIT_CONFIG_KEY_1="core.quotePath", GIT_CONFIG_VALUE_1="false",
    GIT_TERMINAL_PROMPT="0",
    LC_ALL="C.UTF-8",
)

MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
        "juil.", "août", "sept.", "oct.", "nov.", "déc."]


class NotFound(Exception):
    pass


class GitError(Exception):
    pass


e = html.escape


# --------------------------------------------------------------------------- git

def git(repo, *args, check=True, binary=False, limit=None, env=None, input=None):
    p = subprocess.run(["git", "--git-dir", repo, *args], input=input,
                       capture_output=True, env=dict(GIT_ENV, **env) if env else GIT_ENV, timeout=120)
    if check and p.returncode != 0:
        raise GitError(p.stderr.decode("utf-8", "replace").strip() or "erreur git")
    out = p.stdout
    truncated = False
    if limit and len(out) > limit:
        out, truncated = out[:limit], True
    if binary:
        return out
    text = out.decode("utf-8", "replace")
    return (text, truncated) if limit else text


_repo_cache = {"t": 0.0, "repos": {}}


def find_repos(force=False):
    """Cherche les dépôts bare (jusqu'à 3 niveaux), en ignorant #recycle et @eaDir."""
    now = time.time()
    if not force and now - _repo_cache["t"] < 20:
        return _repo_cache["repos"]
    repos = {}
    for root, dirs, _files in os.walk(REPOS_DIR):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("#", "@")))
        if root != REPOS_DIR and os.path.isfile(os.path.join(root, "HEAD")) \
                and os.path.isdir(os.path.join(root, "objects")):
            rel = os.path.relpath(root, REPOS_DIR).replace(os.sep, "/")
            repos[rel[:-4] if rel.endswith(".git") else rel] = root
            dirs[:] = []
            continue
        if root[len(REPOS_DIR):].count(os.sep) >= 3:
            dirs[:] = []
    _repo_cache.update(t=now, repos=repos)
    if AUTO_HOOKS:
        for path in repos.values():
            try:
                st = hook_status(path)
                if not (st["pre"] and st["post"]) and repo_writable(path):
                    install_hooks(path)
                    print(f"Hooks installés dans {path}", flush=True)
            except Exception as ex:  # noqa: BLE001
                print(f"Hooks non installés dans {path} : {ex}", flush=True)
    return repos


def refs(repo, kind="heads"):
    sort = "-committerdate" if kind == "heads" else "-creatordate"
    out = git(repo, "for-each-ref", f"--sort={sort}",
              "--format=%(refname:short)%1f%(objectname)%1f%(committerdate:iso-strict)"
              "%1f%(authorname)%1f%(subject)%1f%(creatordate:iso-strict)",
              f"refs/{kind}", check=False)
    res = []
    for line in out.splitlines():
        f = line.split("\x1f")
        if len(f) >= 6:
            res.append(dict(name=f[0], sha=f[1], date=f[2] or f[5], author=f[3], subject=f[4]))
    return res


def default_branch(repo, branches=None):
    names = [b["name"] for b in (branches if branches is not None else refs(repo))]
    head = git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip()
    if head in names:
        return head
    for b in ("main", "master"):
        if b in names:
            return b
    return names[0] if names else None


def resolve(repo, ref):
    if not ref or ref.startswith("-") or "\0" in ref or ".." in ref:
        raise NotFound("Référence invalide")
    sha = git(repo, "rev-parse", "--verify", "-q", ref + "^{commit}", check=False).strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise NotFound(f"Branche ou commit introuvable : {ref}")
    return sha


def clean_path(path):
    parts = [p for p in (path or "").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise NotFound("Chemin invalide")
    return "/".join(parts)


LOG_FMT = "%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s%x1f%P%x1e"


def parse_log(out):
    commits = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        f = rec.split("\x1f")
        commits.append(dict(sha=f[0], short=f[1], author=f[2], email=f[3],
                            date=f[4], subject=f[5], parents=f[6].split()))
    return commits


def log(repo, rev, path="", skip=0, count=PER_PAGE + 1):
    args = ["log", f"--format={LOG_FMT}", f"--skip={skip}", f"--max-count={count}", rev]
    if path:
        args += ["--", path]
    return parse_log(git(repo, *args))


def ls_tree(repo, sha, path):
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "tree":
        return None
    entries = []
    for rec in git(repo, "ls-tree", "-z", "-l", spec).split("\0"):
        if not rec:
            continue
        meta, name = rec.split("\t", 1)
        mode, typ, _obj, size = meta.split()
        entries.append(dict(mode=mode, type=typ, name=name, size=size))
    entries.sort(key=lambda x: (x["type"] != "tree", x["name"].lower()))
    return entries


# --------------------------------------------------------------------------- écriture dans les dépôts

ZERO = "0" * 40
_repo_locks = {}
_locks_guard = threading.Lock()


def repo_lock(path):
    with _locks_guard:
        return _repo_locks.setdefault(path, threading.Lock())


def repo_writable(repo):
    try:
        if os.statvfs(repo).f_flag & os.ST_RDONLY:
            return False
    except OSError:
        return False
    return os.access(repo, os.W_OK)


def fix_ownership(repo):
    """Les fichiers créés par le conteneur (root) sont rendus au propriétaire du dépôt,
    sinon les pushes SSH suivants ne pourraient plus écrire dans les mêmes dossiers."""
    me = os.geteuid()
    st = os.stat(repo)
    if st.st_uid == me:
        return
    uid, gid = st.st_uid, st.st_gid
    stack = [repo]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for ent in it:
                    try:
                        est = ent.stat(follow_symlinks=False)
                        if est.st_uid == me:
                            os.lchown(ent.path, uid, est.st_gid if est.st_gid != 0 else gid)
                        if ent.is_dir(follow_symlinks=False):
                            stack.append(ent.path)
                    except OSError:
                        pass
        except OSError:
            pass


def read_only_notice():
    return ('<div class="flash warn">Les dépôts sont montés en lecture seule : retirez <span class="mono">:ro</span> '
            'du volume <span class="mono">/repos</span> dans docker-compose.yml pour activer cette fonction.</div>')


def gconf(repo, key, default=""):
    v = git(repo, "config", "--get", key, check=False).strip()
    return v or default


def repo_description(repo):
    try:
        with open(os.path.join(repo, "description"), encoding="utf-8", errors="replace") as fh:
            desc = fh.read().strip()
    except OSError:
        return ""
    return "" if desc.startswith("Unnamed repository") else desc


def is_archived(repo):
    return gconf(repo, "gitwebsyno.archived").lower() == "true"


def is_ancestor(repo, a, b):
    return subprocess.run(["git", "--git-dir", repo, "merge-base", "--is-ancestor", a, b],
                          capture_output=True, env=GIT_ENV, timeout=60).returncode == 0


def branch_sha(repo, branch):
    if not branch or branch.startswith("-") or ".." in branch:
        return None
    sha = git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}", check=False).strip()
    return sha if re.fullmatch(r"[0-9a-f]{40,64}", sha) else None


VALID_BRANCH = re.compile(r"^(?!/)(?!.*//)(?!.*\.\.)(?!.*@\{)[^\x00-\x20~^:?*\[\\\x7f]+(?<![/.])$")


# --------------------------------------------------------------------------- hooks

HOOK_MARK = "# gitwebsyno-hook"

PRE_RECEIVE = r"""#!/bin/sh
# gitwebsyno-hook v1 (pre-receive) : dépôt archivé et branches protégées.
# Réglages dans gitwebsyno → Paramètres. Ne pas modifier : ce fichier est réécrit à la réinstallation.
input=$(cat)
if [ "$(git config --bool gitwebsyno.archived 2>/dev/null)" = "true" ]; then
  echo "gitwebsyno : ce dépôt est archivé, les pushes sont refusés." >&2
  exit 1
fi
protected=$(git config gitwebsyno.protected 2>/dev/null | tr ',' ' ')
if [ -n "$protected" ]; then
  printf '%s\n' "$input" | while read -r old new ref; do
    b=${ref#refs/heads/}
    [ "$b" = "$ref" ] && continue
    for p in $protected; do
      case "$b" in
        $p) echo "gitwebsyno : la branche $b est protégée. Poussez une autre branche et ouvrez une pull request." >&2
            exit 1 ;;
      esac
    done
  done || exit 1
fi
if [ -x hooks/pre-receive.local ]; then
  printf '%s\n' "$input" | hooks/pre-receive.local || exit $?
fi
exit 0
"""

POST_RECEIVE = r"""#!/bin/sh
# gitwebsyno-hook v1 (post-receive) : crée et met à jour les pull requests.
# Options : git push -o pr.title="Titre" -o pr.target=main -o pr.description="…" -o pr.draft origin ma-branche
input=$(cat)
GWS_URL="__HOOK_URL__"
set --
i=0
while [ "$i" -lt "${GIT_PUSH_OPTION_COUNT:-0}" ]; do
  eval "o=\${GIT_PUSH_OPTION_$i}"
  set -- "$@" --data-urlencode "opt=$o"
  i=$((i + 1))
done
if command -v curl >/dev/null 2>&1; then
  curl -s -m 20 -H "X-Gitwebsyno: hook" \
    --data-urlencode "path=$(pwd)" \
    --data-urlencode "refs=$input" \
    --data-urlencode "pusher=${USER:-$(id -un 2>/dev/null)}" \
    "$@" "$GWS_URL/api/push" 2>/dev/null
fi
if [ -x hooks/post-receive.local ]; then
  printf '%s\n' "$input" | hooks/post-receive.local
fi
exit 0
"""


def hook_status(repo):
    res = {}
    for kind in ("pre", "post"):
        p = os.path.join(repo, "hooks", f"{kind}-receive")
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                res[kind] = HOOK_MARK in fh.read(4096)
        except OSError:
            res[kind] = False
    res["options"] = gconf(repo, "receive.advertisePushOptions").lower() == "true"
    return res


def install_hooks(repo):
    if not repo_writable(repo):
        raise GitError("dépôt en lecture seule")
    hooks = os.path.join(repo, "hooks")
    os.makedirs(hooks, exist_ok=True)
    for kind, content in (("pre-receive", PRE_RECEIVE), ("post-receive", POST_RECEIVE.replace("__HOOK_URL__", HOOK_URL))):
        p = os.path.join(hooks, kind)
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="replace") as fh:
                ours = HOOK_MARK in fh.read(4096)
            if not ours:
                local = p + ".local"
                if os.path.exists(local):
                    raise GitError(f"{kind} existe déjà ainsi que {kind}.local")
                os.rename(p, local)
        tmp = p + ".gws-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.chmod(tmp, 0o755)
        os.replace(tmp, p)
    git(repo, "config", "receive.advertisePushOptions", "true")
    fix_ownership(repo)


# --------------------------------------------------------------------------- base de données des PR

SCHEMA = """
CREATE TABLE IF NOT EXISTS prs(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  number INTEGER NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open',
  draft INTEGER NOT NULL DEFAULT 0,
  author TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  closed_at TEXT,
  merged_by TEXT,
  base_sha TEXT,
  head_sha TEXT,
  merge_sha TEXT,
  UNIQUE(repo, number));
CREATE INDEX IF NOT EXISTS prs_repo_state ON prs(repo, state);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_pr ON events(pr_id);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""

_db_write = threading.Lock()
_db_ready = False


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db():
    global _db_ready
    if not _db_ready:
        os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA_DIR, "gitwebsyno.db"), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    if not _db_ready:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        _db_ready = True
    return con


def kv_get(k, default=""):
    with db() as con:
        r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(k, v):
    with _db_write, db() as con:
        con.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


_public = {"url": None}


def public_url():
    if PUBLIC_URL:
        return PUBLIC_URL
    if _public["url"] is None:
        _public["url"] = kv_get("public_url")
    return _public["url"] or HOOK_URL


def remember_host(host):
    """Mémorise l'adresse utilisée dans le navigateur, pour les liens affichés au push."""
    if PUBLIC_URL or not host or host.split(":")[0] in ("localhost", "127.0.0.1", "[::1]"):
        return
    if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", host):
        return
    u = "http://" + host
    if _public["url"] != u:
        _public["url"] = u
        kv_set("public_url", u)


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
        return [dict(r) for r in con.execute("SELECT * FROM events WHERE pr_id=? ORDER BY id", (pr_id,))]


def pr_event(pr_id, kind, author="", body=""):
    t = now_iso()
    with _db_write, db() as con:
        con.execute("INSERT INTO events(pr_id,kind,author,body,created) VALUES(?,?,?,?,?)",
                    (pr_id, kind, author, body, t))
        con.execute("UPDATE prs SET updated=? WHERE id=?", (t, pr_id))


def pr_update(pr_id, **fields):
    fields["updated"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    with _db_write, db() as con:
        con.execute(f"UPDATE prs SET {cols} WHERE id=?", (*fields.values(), pr_id))


class PRError(Exception):
    pass


def pr_create(name, repo, source, target, title, body="", author="", draft=False):
    """Crée une PR. Renvoie (pr, créée?) ; lève PRError si c'est impossible."""
    source, target, title = (source or "").strip(), (target or "").strip(), (title or "").strip()
    if is_archived(repo):
        raise PRError("Ce dépôt est archivé.")
    ssha, tsha = branch_sha(repo, source), branch_sha(repo, target)
    if not ssha:
        raise PRError(f"Branche source introuvable : {source}")
    if not tsha:
        raise PRError(f"Branche cible introuvable : {target}")
    if source == target:
        raise PRError("La branche source et la branche cible sont identiques.")
    existing = pr_open_for(name, source, target)
    if existing:
        return existing, False
    if is_ancestor(repo, ssha, tsha):
        raise PRError(f"{source} ne contient aucun commit absent de {target}.")
    if not title:
        title = git(repo, "log", "-1", "--format=%s", ssha).strip() or source
    t = now_iso()
    with _db_write, db() as con:
        n = con.execute("SELECT COALESCE(MAX(number),0)+1 FROM prs WHERE repo=?", (name,)).fetchone()[0]
        con.execute("INSERT INTO prs(repo,number,title,body,source,target,draft,author,created,updated) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (name, n, title[:300], body or "", source, target, 1 if draft else 0, author or "", t, t))
    return pr_get(name, n), True


def pr_url(name, number, absolute=False):
    u = url(name, f"pull/{number}")
    return public_url() + u if absolute else u


def pr_shas(repo, pr):
    """(base, head) du diff de la PR, ou (None, None)."""
    if pr["state"] == "open":
        t, s = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
        if not (t and s):
            return None, None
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


def do_merge(name, repo, pr, method, who, delete_branch=False):
    if not repo_writable(repo):
        raise PRError("Les dépôts sont montés en lecture seule.")
    if is_archived(repo):
        raise PRError("Ce dépôt est archivé.")
    if pr["state"] != "open":
        raise PRError("Cette pull request n'est pas ouverte.")
    if pr["draft"]:
        raise PRError("Cette pull request est un brouillon.")
    who = who or "gitwebsyno"
    with repo_lock(repo):
        tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
        if not (tsha and ssha):
            raise PRError("Une des deux branches n'existe plus.")
        if is_ancestor(repo, ssha, tsha):
            mark_merged(repo, pr, who, tsha, ssha, tsha)
            pr_event(pr["id"], "merged", who, tsha)
            return tsha
        ident = dict(GIT_AUTHOR_NAME=who, GIT_AUTHOR_EMAIL=MERGE_EMAIL,
                     GIT_COMMITTER_NAME=who, GIT_COMMITTER_EMAIL=MERGE_EMAIL)
        try:
            if method == "ff":
                if not is_ancestor(repo, tsha, ssha):
                    raise PRError("Avance rapide impossible : la cible a divergé.")
                new = ssha
            else:
                p = subprocess.run(["git", "--git-dir", repo, "merge-tree", "--write-tree", "--no-messages",
                                    tsha, ssha], capture_output=True, env=GIT_ENV, timeout=120)
                if p.returncode == 1:
                    raise PRError("Conflits : fusionnez localement puis poussez.")
                if p.returncode != 0:
                    raise PRError(p.stderr.decode("utf-8", "replace").strip() or "merge-tree a échoué")
                tree = p.stdout.decode().split()[0]
                if method == "squash":
                    commits = git(repo, "log", "--format=* %s", "--reverse", f"{tsha}..{ssha}").strip()
                    msg = f"{pr['title']} (#{pr['number']})\n\n{pr['body'].strip()}\n\n{commits}\n"
                    parents = ["-p", tsha]
                else:
                    msg = (f"Fusion de la PR #{pr['number']} depuis {pr['source']}\n\n{pr['title']}\n\n"
                           f"{pr['body'].strip()}\n")
                    parents = ["-p", tsha, "-p", ssha]
                new = git(repo, "commit-tree", tree, *parents, "-F", "-", env=ident,
                          input=msg.encode("utf-8")).strip()
            git(repo, "update-ref", "-m", f"gitwebsyno: PR #{pr['number']}",
                f"refs/heads/{pr['target']}", new, tsha)
            if delete_branch:
                git(repo, "update-ref", "-d", f"refs/heads/{pr['source']}", ssha, check=False)
        finally:
            fix_ownership(repo)
        mark_merged(repo, pr, who, new, ssha, tsha)
        pr_event(pr["id"], "merged", who, new)
        if delete_branch:
            pr_event(pr["id"], "branch_deleted", who, pr["source"])
        return new


# --------------------------------------------------------------------------- diff

HUNK_RE = re.compile(r"^@@+ -(\d+)(?:,\d+)? \+(\d+)")


def parse_diff(text):
    files, cur = [], None
    for line in text.split("\n"):
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            cur = dict(header=line, old=None, new=None, lines=[], add=0, rem=0,
                       binary=False, status="modifié", rename=None)
            files.append(cur)
            continue
        if cur is None:
            continue
        if not cur["lines"]:
            if line.startswith("--- "):
                cur["old"] = line[4:]
                continue
            if line.startswith("+++ "):
                cur["new"] = line[4:]
                continue
            if line.startswith("Binary files"):
                cur["binary"] = True
                continue
            if line.startswith("new file"):
                cur["status"] = "ajouté"
                continue
            if line.startswith("deleted file"):
                cur["status"] = "supprimé"
                continue
            if line.startswith("rename from "):
                cur["status"], cur["rename"] = "renommé", line[12:]
                continue
            if line.startswith(("rename to", "similarity", "dissimilarity", "index ",
                                "old mode", "new mode", "copy ")):
                continue
        if line.startswith("@@"):
            m = HUNK_RE.match(line)
            cur["lines"].append(("hunk", line, None, None))
            cur["o"], cur["n"] = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        elif line.startswith("+"):
            cur["add"] += 1
            cur["lines"].append(("add", line, None, cur.get("n")))
            cur["n"] = cur.get("n", 0) + 1
        elif line.startswith("-"):
            cur["rem"] += 1
            cur["lines"].append(("rem", line, cur.get("o"), None))
            cur["o"] = cur.get("o", 0) + 1
        elif line.startswith("\\"):
            cur["lines"].append(("meta", line, None, None))
        elif cur["lines"]:
            cur["lines"].append(("ctx", line, cur.get("o"), cur.get("n")))
            cur["o"] = cur.get("o", 0) + 1
            cur["n"] = cur.get("n", 0) + 1
    for f in files:
        name = None
        if f["new"] and f["new"] != "/dev/null":
            name = f["new"][2:] if f["new"].startswith("b/") else f["new"]
        elif f["old"] and f["old"] != "/dev/null":
            name = f["old"][2:] if f["old"].startswith("a/") else f["old"]
        else:
            h = f["header"]
            name = h[h.rfind(" b/") + 3:] if " b/" in h else h
        f["name"] = name
        while f["lines"] and f["lines"][-1][0] == "ctx" and f["lines"][-1][1] == "":
            f["lines"].pop()
    return files


def intraline(a, b):
    """Met en évidence les caractères modifiés entre deux lignes appariées."""
    if len(a) > 1000 or len(b) > 1000:
        return e(a), e(b)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if sm.ratio() < 0.35:
        return e(a), e(b)
    ra, rb = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            ra.append(e(a[i1:i2]))
            rb.append(e(b[j1:j2]))
        else:
            if i2 > i1:
                ra.append(f'<span class="x">{e(a[i1:i2])}</span>')
            if j2 > j1:
                rb.append(f'<span class="x">{e(b[j1:j2])}</span>')
    return "".join(ra), "".join(rb)


def split_rows(lines):
    """Lignes du diff unifié → lignes côte à côte (ancien | nouveau)."""
    rows, rem, add = [], [], []

    def flush():
        for k in range(max(len(rem), len(add))):
            r = rem[k] if k < len(rem) else None
            a = add[k] if k < len(add) else None
            lt, rt = (r[1][1:] if r else None), (a[1][1:] if a else None)
            if r and a:
                lh, rh = intraline(lt, rt)
            else:
                lh, rh = (e(lt) if r else ""), (e(rt) if a else "")
            rows.append(((("rem", r[2], lh) if r else ("empty", "", "")),
                         (("add", a[3], rh) if a else ("empty", "", ""))))
        rem.clear()
        add.clear()

    for ln in lines:
        kind = ln[0]
        if kind == "rem":
            if add:
                flush()
            rem.append(ln)
        elif kind == "add":
            add.append(ln)
        else:
            flush()
            if kind == "hunk":
                rows.append(("hunk", ln[1]))
            elif kind == "meta":
                rows.append(("meta", ln[1]))
            else:
                t = e(ln[1][1:])
                rows.append((("ctx", ln[2], t), ("ctx", ln[3], t)))
    flush()
    return rows


def diff_view():
    return "split" if getattr(REQ, "diff", "") == "split" else "unified"


def render_diff(files, truncated):
    if not files:
        return '<div class="box empty">Aucune différence.</div>'
    split = diff_view() == "split"
    adds = sum(f["add"] for f in files)
    rems = sum(f["rem"] for f in files)
    toggle = ('<span class="seg">'
              f'<button type="button" class="btn{"" if split else " on"}" data-diffview="unified">Unifié</button>'
              f'<button type="button" class="btn{" on" if split else ""}" data-diffview="split">Côte à côte</button></span>')
    out = [f'<div class="diffstat"><span><b>{len(files)}</b> fichier{"s" if len(files) > 1 else ""} '
           f'modifié{"s" if len(files) > 1 else ""} · <span class="plus">+{adds}</span> '
           f'<span class="minus">−{rems}</span></span>{toggle}</div>']
    if truncated:
        out.append('<div class="flash">Le diff est trop volumineux : il a été tronqué.</div>')
    budget = 4000
    for i, f in enumerate(files):
        is_open = budget > 0
        budget -= len(f["lines"])
        label = e(f["name"])
        if f["rename"]:
            label = f'{e(f["rename"])} → {label}'
        out.append(f'<details class="file" id="f{i}"{" open" if is_open else ""}><summary>'
                   f'<span class="chev">▸</span><span class="plus">+{f["add"]}</span> '
                   f'<span class="minus">−{f["rem"]}</span> '
                   f'<span class="tag tag-{f["status"]}">{f["status"]}</span> '
                   f'<span class="mono">{label}</span></summary>')
        if f["binary"]:
            out.append('<div class="empty">Fichier binaire.</div>')
        elif not f["lines"]:
            out.append('<div class="empty">Pas de changement de contenu.</div>')
        else:
            if split:
                longest = max((len(t) - 1 for k, t, _o, _n in f["lines"] if k in ("add", "rem", "ctx")), default=0)
                out.append(f'<table class="diff split" data-longest="{min(longest, 400)}"><colgroup><col class="cl"><col><col class="cl"><col></colgroup><tbody>')
                for row in split_rows(f["lines"]):
                    if row[0] in ("hunk", "meta"):
                        out.append(f'<tr class="{row[0]}"><td colspan="4">{e(row[1])}</td></tr>')
                        continue
                    (lk, lo, lh), (rk, rn, rh) = row
                    out.append(f'<tr><td class="ln {lk}">{"" if lo is None else lo}</td><td class="code {lk}">{lh}</td>'
                               f'<td class="ln {rk}">{"" if rn is None else rn}</td><td class="code {rk}">{rh}</td></tr>')
                out.append("</tbody></table>")
                out.append("</details>")
                continue
            out.append('<table class="diff"><tbody>')
            for kind, text, o, n in f["lines"]:
                if kind == "hunk":
                    out.append(f'<tr class="hunk"><td colspan="3">{e(text)}</td></tr>')
                else:
                    out.append(f'<tr class="{kind}"><td class="ln">{"" if o is None else o}</td>'
                               f'<td class="ln">{"" if n is None else n}</td>'
                               f'<td class="code">{e(text)}</td></tr>')
            out.append("</tbody></table>")
        out.append("</details>")
    return "".join(out)


# --------------------------------------------------------------------------- html helpers

def url(name, action=None, **params):
    u = "/" + "/".join(quote(p) for p in name.split("/"))
    if action:
        u += "/-/" + action
    params = {k: v for k, v in params.items() if v not in (None, "")}
    if params:
        u += "?" + urlencode(params)
    return u


def fdate(iso):
    if not iso:
        return ""
    try:
        y, m, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
        return f"{d} {MOIS[m - 1]} {y}"
    except (ValueError, IndexError):
        return iso


def when(iso):
    return f'<time datetime="{e(iso)}" title="{e(iso)}">{e(fdate(iso))}</time>'


def avatar(name, email=""):
    initials = "".join(w[0] for w in re.split(r"[\s._-]+", name) if w)[:2].upper() or "?"
    hue = sum(ord(c) for c in (email or name)) * 37 % 360
    return f'<span class="avatar" style="--h:{hue}" title="{e(name)}">{e(initials)}</span>'


def human_size(n):
    n = int(n)
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024:
            return f"{n} {unit}" if unit == "o" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} To"


ICON_DIR = '<svg class="ico dir" viewBox="0 0 16 16"><path d="M1.75 1A1.75 1.75 0 0 0 0 2.75v10.5C0 14.22.78 15 1.75 15h12.5A1.75 1.75 0 0 0 16 13.25v-8.5A1.75 1.75 0 0 0 14.25 3H7.5a.25.25 0 0 1-.2-.1l-.9-1.2C6.07 1.26 5.55 1 5 1H1.75Z"/></svg>'
ICON_FILE = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 1.75C2 .78 2.78 0 3.75 0h6.59c.46 0 .91.18 1.24.51l2.91 2.91c.33.33.51.78.51 1.24v9.59A1.75 1.75 0 0 1 13.25 16h-9.5A1.75 1.75 0 0 1 2 14.25Zm1.75-.25a.25.25 0 0 0-.25.25v12.5c0 .14.11.25.25.25h9.5a.25.25 0 0 0 .25-.25V6h-2.75A1.75 1.75 0 0 1 9 4.25V1.5Zm6.75.06V4.25c0 .14.11.25.25.25h2.69Z"/></svg>'
ICON_REPO = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.71 1.71.75.75 0 0 1-1.06 1.06A2.49 2.49 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.71A2.49 2.49 0 0 1 4.5 9h8ZM5 12.25a.25.25 0 0 1 .25-.25h3.5a.25.25 0 0 1 .25.25v3.25a.25.25 0 0 1-.4.2l-1.45-1.09a.25.25 0 0 0-.3 0L5.4 15.7a.25.25 0 0 1-.4-.2Z"/></svg>'
ICON_BRANCH = '<svg class="ico" viewBox="0 0 16 16"><path d="M9.5 3.25a2.25 2.25 0 1 1 3 2.12V6A2.5 2.5 0 0 1 10 8.5H6a1 1 0 0 0-1 1v1.13a2.25 2.25 0 1 1-1.5 0V5.37a2.25 2.25 0 1 1 1.5 0v1.66A2.49 2.49 0 0 1 6 7h4a1 1 0 0 0 1-1v-.63A2.25 2.25 0 0 1 9.5 3.25Zm-6 0a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Zm8.25-.75a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5ZM4.25 12a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Z"/></svg>'
ICON_TAG = '<svg class="ico" viewBox="0 0 16 16"><path d="M1 7.78V2.75C1 1.78 1.78 1 2.75 1h5.03c.46 0 .91.18 1.24.51l6.25 6.25a1.75 1.75 0 0 1 0 2.48l-5.03 5.03a1.75 1.75 0 0 1-2.48 0L1.51 9.02A1.75 1.75 0 0 1 1 7.78Zm1.5 0c0 .07.03.13.07.18l6.25 6.25c.1.1.26.1.36 0l5.03-5.03a.25.25 0 0 0 0-.36L7.96 2.57a.25.25 0 0 0-.18-.07H2.75a.25.25 0 0 0-.25.25ZM6 5a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z"/></svg>'
ICON_COMMIT = '<svg class="ico" viewBox="0 0 16 16"><path d="M11.93 8.5a4 4 0 0 1-7.86 0H.75a.75.75 0 0 1 0-1.5h3.32a4 4 0 0 1 7.86 0h3.32a.75.75 0 0 1 0 1.5Zm-1.43-.75a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Z"/></svg>'

CSS = """
:root{--bg:#fff;--bg2:#f6f8fa;--fg:#1f2328;--muted:#59636e;--border:#d1d9e0;--link:#0969da;
--accent:#1f883d;--hover:#f3f5f7;--add-bg:#dafbe1;--add-ln:#aceebb;--rem-bg:#ffebe9;--rem-ln:#ffcecb;
--hunk:#ddf4ff;--plus:#1a7f37;--minus:#d1242f;--badge:#eff2f5}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--bg2:#151b23;--fg:#f0f6fc;--muted:#9198a1;
--border:#3d444d;--link:#4493f8;--accent:#238636;--hover:#151b23;--add-bg:#12261e;--add-ln:#1b4721;
--rem-bg:#25171c;--rem-ln:#542426;--hunk:#121d2f;--plus:#3fb950;--minus:#f85149;--badge:#212830}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.mono,code,pre,.code,.ln{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;font-size:12px}
header.top{background:var(--bg2);border-bottom:1px solid var(--border);padding:14px 24px;display:flex;gap:12px;align-items:center}
header.top a.site{color:var(--fg);font-weight:600;font-size:16px;display:flex;gap:8px;align-items:center}
.wrap{max-width:1280px;margin:0 auto;padding:24px}
.repohead{background:var(--bg2);border-bottom:1px solid var(--border);padding:16px 24px 0}
.repohead h1{margin:0 0 12px;font-size:20px;font-weight:400;display:flex;gap:8px;align-items:center}
.repohead h1 b{font-weight:600}
.tabs{display:flex;gap:4px;overflow-x:auto}
.tabs a{color:var(--fg);padding:8px 12px;border-bottom:2px solid transparent;display:flex;gap:6px;align-items:center;white-space:nowrap}
.tabs a:hover{text-decoration:none;background:var(--hover);border-radius:6px 6px 0 0}
.tabs a.on{border-bottom-color:#fd8c73;font-weight:600}
.count{background:var(--badge);border-radius:20px;padding:0 7px;font-size:12px;color:var(--fg)}
.ico{width:16px;height:16px;fill:var(--muted);vertical-align:text-bottom;flex:none}.ico.dir{fill:#54aeff}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
.bar .grow{flex:1}
select,input[type=text],input[type=search]{background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:5px 10px;font:inherit}
.btn{display:inline-flex;gap:6px;align-items:center;background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:5px 12px;font:inherit;font-weight:500;cursor:pointer}
.btn:hover{background:var(--hover);text-decoration:none}
.btn.green{background:var(--accent);border-color:rgba(0,0,0,.15);color:#fff}
.box{border:1px solid var(--border);border-radius:6px;overflow:hidden;margin-bottom:16px}
.boxhead{background:var(--bg2);padding:10px 16px;border-bottom:1px solid var(--border);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.boxhead .msg{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
table.list{width:100%;border-collapse:collapse}
table.list td{padding:8px 16px;border-top:1px solid var(--border);vertical-align:middle}
table.list tr:first-child td{border-top:0}
table.list tr:hover td{background:var(--hover)}
table.list td.n{display:flex;gap:8px;align-items:center}
.muted{color:var(--muted)}.right{text-align:right;white-space:nowrap}
.empty{padding:24px;text-align:center;color:var(--muted)}
.avatar{display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:50%;font-size:9px;font-weight:700;color:#fff;background:hsl(var(--h) 55% 45%);flex:none}
.crumbs{font-size:16px;margin:0 0 12px}.crumbs b{font-weight:600}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px}
.card{border:1px solid var(--border);border-radius:6px;padding:16px;display:flex;flex-direction:column;gap:6px}
.card h3{margin:0;font-size:16px;display:flex;gap:8px;align-items:center}
.card .meta{display:flex;gap:16px;color:var(--muted);font-size:12px;margin-top:auto}
.sha{font-family:ui-monospace,monospace;font-size:12px;background:var(--badge);padding:2px 6px;border-radius:6px;color:var(--fg)}
.badge{border:1px solid var(--border);border-radius:20px;padding:0 8px;font-size:12px;color:var(--muted)}
.day{margin:20px 0 8px;color:var(--muted);display:flex;gap:8px;align-items:center}
.commit-row td.n{flex-direction:column;align-items:flex-start;gap:2px}
.commit-row .t{font-weight:600;color:var(--fg)}
.pager{display:flex;gap:8px;justify-content:center;margin:16px 0}
.blob{display:flex;overflow:auto}
.blob pre{margin:0;padding:8px 0;line-height:20px}
.blob .nums{text-align:right;padding:8px 10px 8px 16px;color:var(--muted);user-select:none;border-right:1px solid var(--border)}
.blob .nums a{color:inherit;display:block}
.blob code{display:block;padding:0 16px;background:none!important}
.blob img{max-width:100%;margin:16px auto;display:block}
.markdown{padding:24px 32px;line-height:1.6;font-size:15px}
.markdown img{max-width:100%}.markdown pre{background:var(--bg2);padding:12px;border-radius:6px;overflow:auto}
.markdown code{background:var(--badge);padding:2px 5px;border-radius:5px}.markdown pre code{background:none;padding:0}
.markdown table{border-collapse:collapse}.markdown td,.markdown th{border:1px solid var(--border);padding:6px 12px}
.markdown h1,.markdown h2{border-bottom:1px solid var(--border);padding-bottom:.3em}
pre.plain{padding:16px;margin:0;white-space:pre-wrap}
.diffstat{margin:8px 0 12px}.plus{color:var(--plus);font-weight:600}.minus{color:var(--minus);font-weight:600}
details.file{border:1px solid var(--border);border-radius:6px;margin-bottom:12px;overflow:hidden}
details.file>summary{background:var(--bg2);padding:8px 12px;cursor:pointer;list-style:none;display:flex;gap:8px;align-items:center;position:sticky;top:0}
details.file>summary::-webkit-details-marker{display:none}
details.file[open] .chev{transform:rotate(90deg)}.chev{display:inline-block;transition:transform .1s;color:var(--muted)}
.tag{font-size:11px;border-radius:10px;padding:0 7px;background:var(--badge);color:var(--muted)}
.tag-ajouté{color:var(--plus)}.tag-supprimé{color:var(--minus)}
table.diff{width:100%;border-collapse:collapse;font-family:ui-monospace,monospace;font-size:12px}
table.diff td{padding:0 8px;line-height:20px;vertical-align:top}
table.diff td.ln{width:1%;min-width:44px;text-align:right;color:var(--muted);user-select:none}
table.diff td.code{white-space:pre-wrap;word-break:break-all}
tr.add td{background:var(--add-bg)}tr.add td.ln{background:var(--add-ln)}
tr.rem td{background:var(--rem-bg)}tr.rem td.ln{background:var(--rem-ln)}
tr.hunk td{background:var(--hunk);color:var(--muted);padding:4px 8px}
tr.meta td{color:var(--muted)}
.diffstat{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.diffstat>span:first-child{flex:1}
.seg{display:inline-flex}.seg .btn{border-radius:0;font-size:12px;padding:3px 10px}
.seg .btn:first-child{border-radius:6px 0 0 6px}.seg .btn:last-child{border-radius:0 6px 6px 0;border-left:0}
.seg .btn.on{background:var(--link);color:#fff;border-color:var(--link)}
body.wide .wrap{padding-left:16px;padding-right:16px}
table.diff.split{table-layout:fixed}table.diff.split col.cl{width:50px}
table.diff.split td.code{width:auto}table.diff.split td.ln{min-width:0}
table.diff.split td.code.rem+td.ln,table.diff.split td.code+td.ln{border-left:1px solid var(--border)}
td.code.add,td.ln.add{background:var(--add-bg)}td.ln.add{background:var(--add-ln)}
td.code.rem,td.ln.rem{background:var(--rem-bg)}td.ln.rem{background:var(--rem-ln)}
td.empty{background:var(--bg2);padding:0}
tr.add .x,td.add .x{background:var(--add-ln);border-radius:2px}tr.rem .x,td.rem .x{background:var(--rem-ln);border-radius:2px}
@media (prefers-color-scheme:dark){td.add .x{background:#2ea04366}td.rem .x{background:#f8514966}}
.clone{display:flex;gap:6px;align-items:center}
.clone input{width:340px;font-family:ui-monospace,monospace;font-size:12px}
.flash{background:var(--hunk);border:1px solid var(--border);border-radius:6px;padding:10px 16px;margin-bottom:16px}
.commit-head{border:1px solid var(--border);border-radius:6px;margin-bottom:16px}
.commit-head .title{padding:16px;font-size:18px;font-weight:600;white-space:pre-wrap}
.commit-head .body{padding:0 16px 16px;white-space:pre-wrap;font-family:ui-monospace,monospace;font-size:12px;color:var(--muted)}
.commit-head .foot{background:var(--bg2);border-top:1px solid var(--border);padding:10px 16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.ahead{font-size:12px;color:var(--muted);white-space:nowrap}
.small{font-size:12px}.pad{padding:16px}
.flash.err{background:var(--rem-bg);border-color:var(--minus)}.flash.warn{background:#fff8c5;color:#4d2d00}
@media (prefers-color-scheme:dark){.flash.warn{background:#272115;color:#e3b341}}
.btn.red{color:var(--minus)}.btn.red:hover{background:var(--minus);color:#fff}
.btn[disabled],select[disabled],input[disabled]{opacity:.5;cursor:not-allowed}
.suggest{display:flex;gap:10px;align-items:center;flex-wrap:wrap;background:#fff8c5;border:1px solid #d4a72c66;border-radius:6px;padding:10px 16px;margin-bottom:16px;color:#1f2328}
@media (prefers-color-scheme:dark){.suggest{background:#272115;color:var(--fg)}}
.state{display:inline-flex;gap:4px;align-items:center;border-radius:20px;padding:3px 10px;font-size:12px;font-weight:600;color:#fff;white-space:nowrap}
.state .ico{fill:#fff}.state-open{background:#1f883d}.state-merged{background:#8250df}.state-closed{background:#cf222e}.state-draft{background:#6e7781}
.pr-row{gap:12px!important}.pr-row .t{font-weight:600;color:var(--fg);font-size:15px}
.boxhead.subtabs{gap:16px}.subtabs a{color:var(--muted)}.subtabs a.on{color:var(--fg);font-weight:600}
textarea{width:100%;background:var(--bg);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:8px 10px;font:inherit;resize:vertical;margin-bottom:10px}
.prform input.title,.wide{width:100%;font-size:15px;margin-bottom:10px;background:var(--bg)}
input.who{width:160px}label{display:inline-flex;gap:6px;align-items:center}
.lbl{display:block;font-weight:600;margin:4px 0 6px}
.setting select{margin-bottom:12px}.setting.danger{border-color:var(--minus)}.setting.danger .boxhead{color:var(--minus)}
.ok{color:var(--plus);font-weight:600}.ko{color:#9a6700;font-weight:600}
.prhead h1{font-size:26px;font-weight:400;margin:0 0 8px}
a.br{background:var(--hunk);padding:2px 6px;border-radius:6px}
.prtabs{border-bottom:1px solid var(--border);margin-bottom:16px}
.comment{border:1px solid var(--border);border-radius:6px;margin-bottom:16px;overflow:hidden}
.comment .chead{background:var(--bg2);border-bottom:1px solid var(--border);padding:8px 16px;display:flex;gap:6px;align-items:center}
.comment .markdown,.comment pre.plain{padding:12px 16px}
.timeline{margin:0 0 16px 12px}
.ev{color:var(--muted);padding:6px 0;display:flex;gap:6px;align-items:center;flex-wrap:wrap}.ev b{color:var(--fg)}
.ev-merged .ico{fill:#8250df}.ev-closed .ico{fill:var(--minus)}.ev-reopened .ico{fill:var(--plus)}
.mergebox{display:flex;gap:12px;align-items:flex-start;border:1px solid var(--border);border-left:4px solid var(--border);border-radius:6px;padding:14px 16px;margin-bottom:16px}
.mergebox>div{flex:1}.mergebox ul{margin:6px 0}.mergebox pre{background:var(--bg2);border-radius:6px;font-size:12px}
.mergebox.mok{border-left-color:var(--plus)}.mergebox.merged{border-left-color:#8250df}.mergebox.closed,.mergebox.conflict{border-left-color:var(--minus)}
.mergebox.draft{border-left-color:#6e7781}
@media (max-width:700px){.wrap{padding:12px}.clone input{width:200px}.cards{grid-template-columns:1fr}}
"""

JS = """
(function(){
  var rtf = window.Intl && Intl.RelativeTimeFormat ? new Intl.RelativeTimeFormat('fr',{numeric:'auto'}) : null;
  var steps=[[60,'second'],[60,'minute'],[24,'hour'],[30,'day'],[12,'month'],[Infinity,'year']];
  document.querySelectorAll('time[datetime]').forEach(function(t){
    var d=new Date(t.getAttribute('datetime')); if(isNaN(d)||!rtf) return;
    var v=(d-new Date())/1000;
    for(var i=0;i<steps.length;i++){ if(Math.abs(v)<steps[i][0]){ t.textContent=rtf.format(Math.round(v),steps[i][1]); break;} v/=steps[i][0]; }
    t.title=d.toLocaleString('fr-FR');
  });
  document.querySelectorAll('[data-copy]').forEach(function(b){
    b.addEventListener('click',function(){
      var i=document.getElementById(b.getAttribute('data-copy')); i.select();
      var done=function(){var o=b.textContent;b.textContent='Copié ✓';setTimeout(function(){b.textContent=o},1500)};
      if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(i.value).then(done)}
      else{try{document.execCommand('copy');done()}catch(x){}}
    });
  });
  // Côte à côte : largeur adaptée à la ligne la plus longue, sans dépasser la fenêtre.
  var splits=document.querySelectorAll('table.diff.split[data-longest]');
  if(splits.length){
    var longest=0; splits.forEach(function(t){longest=Math.max(longest,+t.getAttribute('data-longest')||0)});
    var probe=document.createElement('span'); probe.className='mono'; probe.style.cssText='position:absolute;visibility:hidden;white-space:pre';
    probe.textContent='0'.repeat(100); document.body.appendChild(probe);
    var cw=probe.getBoundingClientRect().width/100||7.3; probe.remove();
    var need=Math.ceil(2*(50+16+longest*cw)+2+32);
    if(need>1280){document.body.classList.add('wide'); document.querySelector('main.wrap').style.maxWidth=need+'px';}
  }
  document.querySelectorAll('[data-diffview]').forEach(function(b){
    b.addEventListener('click',function(){
      document.cookie='gws_diff='+b.getAttribute('data-diffview')+'; Path=/; Max-Age=31536000; SameSite=Lax';
      location.reload();
    });
  });
  var f=document.getElementById('filter');
  if(f){f.addEventListener('input',function(){var q=f.value.toLowerCase();
    document.querySelectorAll('[data-name]').forEach(function(c){c.style.display=c.getAttribute('data-name').indexOf(q)>=0?'':'none'})})}
  document.querySelectorAll('script[type="application/json"][data-md]').forEach(function(s){
    var target=document.getElementById(s.getAttribute('data-md'));
    if(!window.marked||!target) return;
    var h=marked.parse(JSON.parse(s.textContent));
    if(window.DOMPurify) h=DOMPurify.sanitize(h);
    target.innerHTML=h; target.className='markdown';
    if(window.hljs) target.querySelectorAll('pre code').forEach(function(c){hljs.highlightElement(c)});
  });
  if(window.hljs){document.querySelectorAll('code[data-lang]').forEach(function(c){
    var l=c.getAttribute('data-lang');
    try{ if(l&&hljs.getLanguage(l)){c.innerHTML=hljs.highlight(c.textContent,{language:l}).value}
         else if(c.textContent.length<100000){c.innerHTML=hljs.highlightAuto(c.textContent).value} }catch(x){}
  })}
})();
"""

CDN = """
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github.min.css" media="(prefers-color-scheme: light)">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github-dark.min.css" media="(prefers-color-scheme: dark)">
<script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js" defer></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js" defer></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/dompurify/3.1.6/purify.min.js" defer></script>
"""


def page(title, body, repo_header=""):
    return f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title>
<style>{CSS}</style>{CDN}
<script>document.addEventListener('DOMContentLoaded',function(){{ {JS} }});</script>
</head><body>
<header class="top"><a class="site" href="/">{ICON_REPO} {e(SITE_TITLE)}</a></header>
{repo_header}
<main class="wrap">{body}</main>
</body></html>"""


def repo_header(name, tab, ref=None):
    tabs = [("code", "Code", url(name, "tree", ref=ref), ICON_FILE),
            ("commits", "Commits", url(name, "commits", ref=ref), ICON_COMMIT),
            ("branches", "Branches", url(name, "branches"), ICON_BRANCH),
            ("tags", "Tags", url(name, "tags"), ICON_TAG),
            ("compare", "Comparer", url(name, "compare", head=ref), ICON_BRANCH),
            ("pulls", "Pull requests", url(name, "pulls"), ICON_PR),
            ("settings", "Paramètres", url(name, "settings"), ICON_GEAR)]
    n_open = 0
    try:
        n_open = pr_counts(name)[0]
    except sqlite3.Error:
        pass
    t = "".join(f'<a class="{"on" if k == tab else ""}" href="{h}">{i}{lbl}'
                + (f' <span class="count">{n_open}</span>' if k == "pulls" and n_open else "") + "</a>"
                for k, lbl, h, i in tabs)
    repo = find_repos().get(name)
    archived = ' <span class="badge">Archivé</span>' if repo and is_archived(repo) else ""
    parts = name.split("/")
    title = " / ".join(e(p) for p in parts[:-1])
    title = (title + " / " if title else "") + f'<b><a href="{url(name)}">{e(parts[-1])}</a></b>'
    return f'<div class="repohead"><h1>{ICON_REPO} {title}{archived}</h1><nav class="tabs">{t}</nav></div>'


def ref_selector(repo, name, action, ref, extra=None):
    heads, tags = refs(repo), refs(repo, "tags")
    opts = []
    names = {b["name"] for b in heads} | {t["name"] for t in tags}
    if ref not in names:
        opts.append(f'<option selected value="{e(ref)}">{e(ref[:12])}</option>')
    opts.append('<optgroup label="Branches">' + "".join(
        f'<option value="{e(b["name"])}"{" selected" if b["name"] == ref else ""}>{e(b["name"])}</option>'
        for b in heads) + "</optgroup>")
    if tags:
        opts.append('<optgroup label="Tags">' + "".join(
            f'<option value="{e(t["name"])}"{" selected" if t["name"] == ref else ""}>{e(t["name"])}</option>'
            for t in tags) + "</optgroup>")
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">'
                     for k, v in (extra or {}).items() if v)
    return (f'<form method="get" action="{url(name, action)}" class="clone">{ICON_BRANCH}'
            f'<select name="ref" onchange="this.form.submit()">{"".join(opts)}</select>{hidden}</form>')


def crumbs(name, ref, path, last_is_file=False):
    out = [f'<a href="{url(name, "tree", ref=ref)}"><b>{e(name.split("/")[-1])}</b></a>']
    parts = path.split("/") if path else []
    for i, p in enumerate(parts):
        sub = "/".join(parts[:i + 1])
        if i == len(parts) - 1:
            out.append(f"<b>{e(p)}</b>")
        else:
            out.append(f'<a href="{url(name, "tree", ref=ref, path=sub)}">{e(p)}</a>')
    return '<div class="crumbs">' + " / ".join(out) + "</div>"


def clone_box(name):
    if not CLONE_PREFIX:
        return ""
    u = CLONE_PREFIX.rstrip("/") + "/" + name + ".git"
    return (f'<div class="clone"><input id="clone-url" type="text" readonly value="{e(u)}">'
            f'<button class="btn green" data-copy="clone-url">Copier</button></div>')


def md_block(text, target_id):
    payload = json.dumps(text).replace("<", "\\u003c")
    return (f'<div id="{target_id}"><pre class="plain">{e(text)}</pre></div>'
            f'<script type="application/json" data-md="{target_id}">{payload}</script>')


LANG_BY_NAME = {"makefile": "makefile", "dockerfile": "dockerfile", "cmakelists.txt": "cmake",
                "cargo.lock": "toml", "justfile": "makefile"}


def lang_of(filename):
    low = filename.lower()
    if low in LANG_BY_NAME:
        return LANG_BY_NAME[low]
    return low.rsplit(".", 1)[1] if "." in low else ""


# --------------------------------------------------------------------------- pages

def page_index(q):
    repos = find_repos()
    prs = open_counts()
    items = []
    for name, path in repos.items():
        heads = refs(path)
        items.append(dict(name=name, desc=repo_description(path), branches=len(heads),
                          date=heads[0]["date"] if heads else "", prs=prs.get(name, 0),
                          archived=is_archived(path)))
    items.sort(key=lambda x: x["date"], reverse=True)
    if not items:
        cards = (f'<div class="box empty">Aucun dépôt trouvé dans <span class="mono">{e(REPOS_DIR)}</span>.'
                 '<br>Vérifiez le volume monté et les droits d\'accès.</div>')
    else:
        cards = '<div class="cards">' + "".join(
            f'<div class="card" data-name="{e(i["name"].lower())}">'
            f'<h3>{ICON_REPO}<a href="{url(i["name"])}">{e(i["name"])}</a>'
            + (' <span class="badge">Archivé</span>' if i["archived"] else "") + '</h3>'
            f'<div class="muted">{e(i["desc"]) if i["desc"] else "&nbsp;"}</div>'
            f'<div class="meta"><span>{ICON_BRANCH} {i["branches"]} branche{"s" if i["branches"] > 1 else ""}</span>'
            + (f'<a href="{url(i["name"], "pulls")}">{ICON_PR} {i["prs"]} PR</a>' if i["prs"] else "")
            + (f'<span>Mis à jour {when(i["date"])}</span>' if i["date"] else '<span>Vide</span>')
            + "</div></div>" for i in items) + "</div>"
    body = (f'<div class="bar"><h2 style="margin:0" class="grow">Dépôts <span class="count">{len(items)}</span></h2>'
            f'<input type="search" id="filter" placeholder="Rechercher un dépôt…"></div>{cards}')
    return page(SITE_TITLE, flash_from(q) + body)


def empty_repo(name):
    return page(name, '<div class="box empty">Ce dépôt est vide : aucun commit n\'a encore été poussé.</div>'
                + f'<div style="text-align:center">{clone_box(name)}</div>', repo_header(name, "code"))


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
    bar = (f'<div class="bar">{ref_selector(repo, name, "tree", ref, {"path": path})}'
           f'<a class="muted" href="{url(name, "branches")}">{ICON_BRANCH} <b>{len(heads)}</b> branche{"s" if len(heads) > 1 else ""}</a>'
           f'<a class="muted" href="{url(name, "tags")}">{ICON_TAG} <b>{ntags}</b> tag{"s" if ntags > 1 else ""}</a>'
           f'<span class="grow"></span>{clone_box(name)}</div>')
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
            rows.append(f'<tr><td class="n">{ICON_REPO}<span>{e(ent["name"])} <span class="muted">(sous-module)</span></span></td><td></td></tr>')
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
    return page(f"{name} · {ref}", sugg + bar + crumb + files + readme_html, repo_header(name, "code", ref))


def page_blob(name, repo, q):
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound(f"Fichier introuvable : {path}")
    size = int(git(repo, "cat-file", "-s", spec).strip())
    fname = path.rsplit("/", 1)[-1]
    raw = url(name, "raw", ref=sha, path=path)
    last = log(repo, sha, path, count=1)
    head = f'<div class="boxhead"><span class="msg"><b>{e(fname)}</b> <span class="muted">· {human_size(size)}</span></span>'
    if last:
        c = last[0]
        head += (f'<a class="muted" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"][:60])}</a>'
                 f'<span class="muted">{when(c["date"])}</span>')
    head += (f'<a class="btn" href="{url(name, "commits", ref=ref, path=path)}">Historique</a>'
             f'<a class="btn" href="{raw}">Brut</a></div>')
    mime = mimetypes.guess_type(fname)[0] or ""
    if mime.startswith("image/"):
        content = f'<div class="blob"><img src="{raw}" alt="{e(fname)}"></div>'
    elif size > MAX_BLOB:
        content = f'<div class="empty">Fichier trop volumineux pour être affiché. <a href="{raw}">Télécharger</a></div>'
    else:
        data = git(repo, "cat-file", "blob", spec, binary=True)
        if b"\0" in data[:8000]:
            content = f'<div class="empty">Fichier binaire. <a href="{raw}">Télécharger</a></div>'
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
    return page(f"{fname} · {name}", bar + crumbs(name, ref, path, True)
                + f'<div class="box">{head}{content}</div>', repo_header(name, "code", ref))


def page_raw(name, repo, q):
    sha = resolve(repo, q.get("ref") or "HEAD")
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound("Fichier introuvable")
    data = git(repo, "cat-file", "blob", spec, binary=True)
    fname = path.rsplit("/", 1)[-1]
    mime = mimetypes.guess_type(fname)[0] or ""
    if not mime.startswith("image/") or mime == "image/svg+xml":
        mime = "text/plain; charset=utf-8" if b"\0" not in data[:8000] else "application/octet-stream"
    if fname.lower().endswith(".svg"):
        mime = "image/svg+xml"
    return 200, mime, data, {"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
                             "X-Content-Type-Options": "nosniff"}


def commit_rows(name, commits):
    out, day = [], None
    for c in commits:
        d = c["date"][:10]
        if d != day:
            if day is not None:
                out.append("</tbody></table></div>")
            day = d
            out.append(f'<div class="day">{ICON_COMMIT} Commits du {e(fdate(c["date"]))}</div>'
                       '<div class="box"><table class="list"><tbody>')
        out.append(f'<tr class="commit-row"><td class="n"><a class="t" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"])}</a>'
                   f'<span class="muted">{avatar(c["author"], c["email"])} <b>{e(c["author"])}</b> · {when(c["date"])}</span></td>'
                   f'<td class="right"><a class="sha" href="{url(name, "commit/" + c["sha"])}">{e(c["short"])}</a> '
                   f'<a class="btn" title="Parcourir les fichiers" href="{url(name, "tree", ref=c["sha"])}">&lt;&gt;</a></td></tr>')
    if day is not None:
        out.append("</tbody></table></div>")
    return "".join(out)


def page_commits(name, repo, q):
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    try:
        pg = max(1, int(q.get("page", "1")))
    except ValueError:
        pg = 1
    commits = log(repo, sha, path, skip=(pg - 1) * PER_PAGE)
    more = len(commits) > PER_PAGE
    commits = commits[:PER_PAGE]
    bar = f'<div class="bar">{ref_selector(repo, name, "commits", ref, {"path": path})}'
    if path:
        bar += f'<span class="muted">Historique de <span class="mono">{e(path)}</span></span>'
    bar += "</div>"
    body = commit_rows(name, commits) or '<div class="box empty">Aucun commit.</div>'
    pager = '<div class="pager">'
    if pg > 1:
        pager += f'<a class="btn" href="{url(name, "commits", ref=ref, path=path, page=pg - 1)}">← Plus récents</a>'
    if more:
        pager += f'<a class="btn" href="{url(name, "commits", ref=ref, path=path, page=pg + 1)}">Plus anciens →</a>'
    pager += "</div>"
    return page(f"Commits · {name}", bar + body + pager, repo_header(name, "commits", ref))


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
            + (f'<span class="muted">(validé par {e(committer)})</span>' if committer != author else "")
            + f'<span class="muted">{when(date)}</span><span class="grow" style="flex:1"></span>'
            + (f'<span class="muted">{"Parents" if len(parents) > 1 else "Parent"}</span> {plinks}' if parents else "")
            + f'<span class="muted">commit</span> <span class="sha">{full}</span>'
            + f'<a class="btn" href="{url(name, "tree", ref=full)}">Parcourir les fichiers</a></div></div>')
    if len(parents) > 1:
        head += '<div class="flash">Commit de fusion : le diff est affiché par rapport au premier parent.</div>'
    return page(f"{subject} · {name}", head + render_diff(parse_diff(diff), trunc),
                repo_header(name, "commits"))


def page_branches(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    rows = []
    for b in heads:
        ahead = ""
        if default and b["name"] != default:
            out = git(repo, "rev-list", "--left-right", "--count", f"{default}...{b['sha']}", check=False).split()
            if len(out) == 2:
                ahead = (f'<span class="ahead" title="par rapport à {e(default)}">'
                         f'{out[0]} en retard · {out[1]} en avance</span>')
        badge = ' <span class="badge">par défaut</span>' if b["name"] == default else ""
        cmp = "" if b["name"] == default else f'<a class="btn" href="{url(name, "compare", base=default, head=b["name"])}">Comparer</a>'
        rows.append(f'<tr><td class="n">{ICON_BRANCH}<a class="mono" href="{url(name, "tree", ref=b["name"])}">{e(b["name"])}</a>{badge}</td>'
                    f'<td class="muted">{e(b["subject"][:70])}</td>'
                    f'<td class="right muted">{when(b["date"])}</td><td class="right">{ahead}</td>'
                    f'<td class="right"><a href="{url(name, "commits", ref=b["name"])}">Commits</a> {cmp}</td></tr>')
    body = (f'<div class="bar"><h2 class="grow" style="margin:0">Branches <span class="count">{len(heads)}</span></h2>'
            f'<input type="search" id="filter" placeholder="Filtrer…"></div>')
    body += (f'<div class="box"><table class="list"><tbody>'
             + "".join(r.replace("<tr>", f'<tr data-name="{e(b["name"].lower())}">', 1) for r, b in zip(rows, heads))
             + "</tbody></table></div>") if rows else '<div class="box empty">Aucune branche.</div>'
    return page(f"Branches · {name}", body, repo_header(name, "branches"))


def page_tags(name, repo, q):
    tags = refs(repo, "tags")
    rows = "".join(
        f'<tr><td class="n">{ICON_TAG}<a class="mono" href="{url(name, "tree", ref=t["name"])}">{e(t["name"])}</a></td>'
        f'<td class="muted">{e(t["subject"][:80])}</td><td class="right muted">{when(t["date"])}</td>'
        f'<td class="right"><a class="sha" href="{url(name, "commit/" + t["sha"])}">{t["sha"][:8]}</a></td></tr>'
        for t in tags)
    body = f'<h2 style="margin-top:0">Tags <span class="count">{len(tags)}</span></h2>'
    body += f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>' if tags \
        else '<div class="box empty">Aucun tag.</div>'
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
            opts = '<option value="" selected>— choisir —</option>' + opts
        return f'<select name="{field}" onchange="this.form.submit()">{opts}</select>'

    form = (f'<form method="get" action="{url(name, "compare")}" class="bar">{ICON_BRANCH}'
            f'<span class="muted">base :</span>{sel("base", base)}<span>←</span>'
            f'<span class="muted">comparer :</span>{sel("head", head)}</form>')
    if not head:
        body = form + '<div class="box empty">Choisissez une branche à comparer avec la base.</div>'
        return page(f"Comparer · {name}", body, repo_header(name, "compare"))
    bsha, hsha = resolve(repo, base), resolve(repo, head)
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{bsha}..{hsha}"))
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{bsha}...{hsha}", limit=MAX_DIFF)
    files = parse_diff(diff)
    summary = (f'<div class="flash"><b>{len(commits)}</b> commit{"s" if len(commits) > 1 else ""} '
               f'dans <span class="mono">{e(head)}</span> absent{"s" if len(commits) > 1 else ""} de '
               f'<span class="mono">{e(base)}</span>.</div>')
    body = form + summary + commit_rows(name, commits) + '<h3>Fichiers modifiés</h3>' + render_diff(files, trunc)
    return page(f"{base}...{head} · {name}", body, repo_header(name, "compare", head))


def page_error(status, message):
    body = (f'<div class="box empty"><h2 style="margin-top:0">{status}</h2><p>{e(message)}</p>'
            f'<a class="btn" href="/">Retour aux dépôts</a></div>')
    return page(f"Erreur {status}", body)


def obj_exists(repo, sha):
    return bool(sha) and subprocess.run(["git", "--git-dir", repo, "cat-file", "-e", sha + "^{commit}"],
                                        capture_output=True, env=GIT_ENV, timeout=30).returncode == 0


# --------------------------------------------------------------------------- API appelée par les hooks

def repo_from_path(host_path):
    """Retrouve le dépôt à partir du chemin vu sur le NAS (/volume1/git/x.git)."""
    host_path = (host_path or "").rstrip("/")
    for force in (False, True):
        best = None
        for name, p in find_repos(force).items():
            rel = os.path.relpath(p, REPOS_DIR).replace(os.sep, "/")
            if host_path == rel or host_path.endswith("/" + rel):
                if best is None or len(rel) > best[2]:
                    best = (name, p, len(rel))
        if best:
            return best[0], best[1]
    return None, None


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
        elif k == "pr.draft":
            o["draft"], o["create"] = (not sep or v.lower() not in ("0", "false", "non", "no")), True
    return o


def api_push(form):
    name, repo = repo_from_path(form.get("path", [""])[0])
    if not repo:
        return "gitwebsyno : dépôt non reconnu, pull requests ignorées.\n"
    pusher = form.get("pusher", [""])[0] or "inconnu"
    opts = parse_push_options(form.get("opt", []))
    default = default_branch(repo)
    out = []
    for line in form.get("refs", [""])[0].splitlines():
        parts = line.split()
        if len(parts) != 3 or not parts[2].startswith("refs/heads/"):
            continue
        old, new, branch = parts[0], parts[1], parts[2][len("refs/heads/"):]
        if set(new) == {"0"}:
            for pr in pr_list(name, "open"):
                if pr["source"] == branch:
                    mark_closed(repo, pr, pusher, "branch_deleted", head=old)
                    out.append(f"PR #{pr['number']} fermée (branche {branch} supprimée).")
            continue
        # PR dont la cible vient de recevoir la branche source : fusionnées en dehors de gitwebsyno.
        for pr in pr_list(name, "open"):
            if pr["target"] == branch and pr["source"] != branch:
                ssha = branch_sha(repo, pr["source"])
                if ssha and is_ancestor(repo, ssha, new):
                    mark_merged(repo, pr, pusher, new, ssha, new)
                    pr_event(pr["id"], "merged", pusher, new)
                    out.append(f"PR #{pr['number']} marquée comme fusionnée dans {branch}.")
        existing = pr_open_for(name, branch)
        if existing:
            if set(old) != {"0"}:
                n = git(repo, "rev-list", "--count", f"{old}..{new}", check=False).strip() or "0"
                forced = not is_ancestor(repo, old, new)
                pr_event(existing["id"], "push", pusher, f"{n}|{old[:12]}|{new[:12]}|{1 if forced else 0}")
            out.append(f"PR #{existing['number']} mise à jour : {pr_url(name, existing['number'], True)}")
            continue
        if branch == default:
            continue
        if opts.get("create"):
            try:
                pr, created = pr_create(name, repo, branch, opts.get("target") or default, opts.get("title", ""),
                                        opts.get("body", ""), pusher, opts.get("draft", False))
                verb = "créée" if created else "existe déjà"
                out.append(f"PR #{pr['number']} {verb} ({branch} → {pr['target']}) : "
                           f"{pr_url(name, pr['number'], True)}")
            except PRError as ex:
                out.append(f"PR non créée : {ex}")
        elif default and branch_sha(repo, default) and not is_ancestor(repo, new, branch_sha(repo, default)):
            out.append(f"Créer une pull request pour {branch} :")
            out.append("  " + public_url() + url(name, "pulls/new", source=branch))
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
            out.append(f"ÉCHEC   {name} : {ex}")
    return "\n".join(out) + "\n" if out else "Aucun dépôt trouvé.\n"


def api_create_pr(form):
    name = form.get("repo", [""])[0]
    repos = find_repos(True)
    if name not in repos:
        return 404, {"error": f"Dépôt introuvable : {name}"}
    f = {k: v[0] for k, v in form.items()}
    try:
        pr, created = pr_create(name, repos[name], f.get("source"), f.get("target") or default_branch(repos[name]),
                                f.get("title", ""), f.get("description", ""), f.get("author", ""),
                                f.get("draft", "") not in ("", "0", "false"))
    except PRError as ex:
        return 400, {"error": str(ex)}
    return (201 if created else 200), {"number": pr["number"], "created": created,
                                       "url": pr_url(name, pr["number"], True)}


# --------------------------------------------------------------------------- pages : pull requests

REQ = threading.local()


def current_user():
    return getattr(REQ, "user", "")


ICON_PR = '<svg class="ico" viewBox="0 0 16 16"><path d="M1.5 3.25a2.25 2.25 0 1 1 3 2.12v5.26a2.25 2.25 0 1 1-1.5 0V5.37a2.25 2.25 0 0 1-1.5-2.12Zm5.68-.53L9.62.28a.25.25 0 0 1 .43.18V2h1.2A2.75 2.75 0 0 1 14 4.75v5.88a2.25 2.25 0 1 1-1.5 0V4.75c0-.69-.56-1.25-1.25-1.25h-1.2v1.54a.25.25 0 0 1-.43.18L7.18 2.78a.25.25 0 0 1 0-.36ZM3.75 2.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm0 9.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm8.25.75a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Z"/></svg>'
ICON_GEAR = '<svg class="ico" viewBox="0 0 16 16"><rect x="1" y="2.5" width="14" height="1.5" rx=".75"/><rect x="1" y="7.25" width="14" height="1.5" rx=".75"/><rect x="1" y="12" width="14" height="1.5" rx=".75"/><circle cx="10.5" cy="3.25" r="2"/><circle cx="5" cy="8" r="2"/><circle cx="11" cy="12.75" r="2"/></svg>'

STATE_LABEL = {"open": "Ouverte", "merged": "Fusionnée", "closed": "Fermée"}


def state_badge(pr):
    st = "draft" if pr["state"] == "open" and pr["draft"] else pr["state"]
    label = "Brouillon" if st == "draft" else STATE_LABEL.get(st, st)
    return f'<span class="state state-{st}">{ICON_PR} {label}</span>'


def flash_from(q):
    out = ""
    if q.get("msg"):
        out += f'<div class="flash">{e(q["msg"])}</div>'
    if q.get("err"):
        out += f'<div class="flash err">{e(q["err"])}</div>'
    return out


def name_input():
    return (f'<input type="text" name="author" class="who" placeholder="Votre nom" required maxlength="80" '
            f'value="{e(current_user())}">')


def pr_suggestions(name, repo, heads, default):
    """Branches poussées récemment, sans PR ouverte, en avance sur la branche par défaut."""
    if not default or is_archived(repo):
        return ""
    dsha = branch_sha(repo, default)
    limit = datetime.now(timezone.utc).timestamp() - 3 * 86400
    with_pr = {p["source"] for p in pr_list(name, "open")}
    out = []
    for b in heads:
        if b["name"] == default or b["name"] in with_pr:
            continue
        try:
            ts = datetime.fromisoformat(b["date"]).timestamp()
        except ValueError:
            continue
        if ts < limit:
            break
        if dsha and is_ancestor(repo, b["sha"], dsha):
            continue
        out.append(f'<div class="suggest">{ICON_BRANCH}<span>La branche <b class="mono">{e(b["name"])}</b> a été '
                   f'poussée {when(b["date"])}.</span><span class="grow"></span>'
                   f'<a class="btn green" href="{url(name, "pulls/new", source=b["name"])}">Ouvrir une pull request</a></div>')
        if len(out) == 3:
            break
    return "".join(out)


def page_pulls(name, repo, q):
    state = q.get("state", "open")
    if state not in ("open", "closed", "all"):
        state = "open"
    prs = pr_list(name, state)
    n_open, n_closed = pr_counts(name)
    heads = refs(repo)
    default = default_branch(repo, heads)
    cc = comment_counts([p["id"] for p in prs])
    rows = []
    for p in prs:
        info = (f'#{p["number"]} ouverte {when(p["created"])} par <b>{e(p["author"] or "?")}</b>'
                if p["state"] == "open" else
                f'#{p["number"]} {"fusionnée" if p["state"] == "merged" else "fermée"} {when(p["closed_at"] or p["updated"])}')
        com = f'<span class="muted">💬 {cc[p["id"]]}</span>' if cc.get(p["id"]) else ""
        rows.append(f'<tr data-name="{e(p["title"].lower())}"><td class="n pr-row">{state_badge(p)}'
                    f'<div><a class="t" href="{pr_url(name, p["number"])}">{e(p["title"])}</a>'
                    f'<div class="muted small">{info} · <span class="mono">{e(p["source"])}</span> → '
                    f'<span class="mono">{e(p["target"])}</span></div></div></td><td class="right">{com}</td></tr>')
    tabs = (f'<a class="{"on" if state == "open" else ""}" href="{url(name, "pulls")}">{ICON_PR} {n_open} ouverte{"s" if n_open > 1 else ""}</a>'
            f'<a class="{"on" if state == "closed" else ""}" href="{url(name, "pulls", state="closed")}">✓ {n_closed} fermée{"s" if n_closed > 1 else ""}</a>')
    new_btn = "" if is_archived(repo) else f'<a class="btn green" href="{url(name, "pulls/new")}">Nouvelle pull request</a>'
    body = (flash_from(q) + pr_suggestions(name, repo, heads, default)
            + f'<div class="bar"><input type="search" id="filter" placeholder="Filtrer les pull requests…">'
              f'<span class="grow"></span>{new_btn}</div>'
            + f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows else
               '<div class="empty">Aucune pull request ici.<br><span class="small">Depuis le Mac : '
               '<span class="mono">git push -o pr.title="Mon titre" origin ma-branche</span></span></div>')
            + "</div>")
    return page(f"Pull requests · {name}", body, repo_header(name, "pulls"))


def branch_select(field, heads, cur, placeholder=None, submit=True):
    opts = "".join(f'<option value="{e(b["name"])}"{" selected" if b["name"] == cur else ""}>{e(b["name"])}</option>'
                   for b in heads)
    if placeholder is not None:
        opts = f'<option value=""{" selected" if not cur else ""}>{e(placeholder)}</option>' + opts
    auto = ' onchange="this.form.submit()"' if submit else ""
    return f'<select name="{field}"{auto}>{opts}</select>'


def page_pull_new(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    if not default:
        return empty_repo(name)
    if is_archived(repo):
        return page(f"Nouvelle PR · {name}", '<div class="box empty">Ce dépôt est archivé.</div>', repo_header(name, "pulls"))
    target = q.get("target") or default
    source = q.get("source") or ""
    form = (f'<form method="get" action="{url(name, "pulls/new")}" class="bar">{ICON_BRANCH}'
            f'<span class="muted">cible :</span>{branch_select("target", heads, target)}<span>←</span>'
            f'<span class="muted">source :</span>{branch_select("source", heads, source, "— choisir —")}</form>')
    body = '<h2 style="margin-top:0">Nouvelle pull request</h2>' + flash_from(q) + form
    if not source:
        body += ('<div class="box empty">Choisissez la branche qui contient vos modifications.<br>'
                 '<span class="small">Astuce : <span class="mono">git push -o pr.title="Titre" origin ma-branche</span> '
                 'crée la PR directement depuis le terminal.</span></div>')
        return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))
    tsha, ssha = branch_sha(repo, target), branch_sha(repo, source)
    if not (tsha and ssha):
        raise NotFound("Branche introuvable")
    existing = pr_open_for(name, source, target)
    if existing:
        body += (f'<div class="flash">Une pull request est déjà ouverte pour ces branches : '
                 f'<a href="{pr_url(name, existing["number"])}">#{existing["number"]} {e(existing["title"])}</a></div>')
        return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))
    if source == target or is_ancestor(repo, ssha, tsha):
        body += (f'<div class="box empty"><span class="mono">{e(source)}</span> ne contient aucun commit absent de '
                 f'<span class="mono">{e(target)}</span>.</div>')
        return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{tsha}..{ssha}"))
    status, _ = merge_check(repo, tsha, ssha)
    if len(commits) == 1:
        title = commits[0]["subject"]
        desc = git(repo, "log", "-1", "--format=%b", ssha).strip()
    else:
        title = source.replace("-", " ").replace("_", " ").split("/")[-1].capitalize()
        desc = "\n".join(f"- {c['subject']}" for c in reversed(commits))
    hint = ('<span class="ok">✓ Fusion automatique possible.</span>' if status in ("clean", "ff") else
            '<span class="ko">⚠ Conflits avec la cible : la PR peut être créée, la fusion se fera en local.</span>'
            if status == "conflict" else "")
    body += (f'<form method="post" action="{url(name, "pulls/new")}" class="box prform">'
             f'<input type="hidden" name="source" value="{e(source)}"><input type="hidden" name="target" value="{e(target)}">'
             f'<div class="pad">{hint}'
             f'<input type="text" name="title" class="title" required maxlength="300" placeholder="Titre" value="{e(title)}">'
             f'<textarea name="body" rows="9" placeholder="Description (Markdown)">{e(desc)}</textarea>'
             f'<div class="bar" style="margin:0">{name_input()}<label><input type="checkbox" name="draft" value="1"> Brouillon</label>'
             f'<span class="grow"></span><button class="btn green" type="submit">Créer la pull request</button></div></div></form>')
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{tsha}...{ssha}", limit=MAX_DIFF)
    body += (f'<h3>{len(commits)} commit{"s" if len(commits) > 1 else ""}</h3>' + commit_rows(name, commits)
             + "<h3>Fichiers modifiés</h3>" + render_diff(parse_diff(diff), trunc))
    return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))


def timeline_item(ev, name):
    who = f'<b>{e(ev["author"] or "?")}</b>'
    t = when(ev["created"])
    k = ev["kind"]
    if k == "comment":
        return (f'<div class="comment" id="c{ev["id"]}"><div class="chead">{avatar(ev["author"] or "?")} {who} '
                f'<span class="muted">a commenté {t}</span></div>{md_block(ev["body"], "md" + str(ev["id"]))}</div>')
    if k == "push":
        n, old, new, forced = (ev["body"].split("|") + ["", "", "", "0"])[:4]
        txt = (f'a forcé la branche ({e(old[:7])} → {e(new[:7])})' if forced == "1"
               else f'a poussé {e(n)} commit{"s" if n not in ("0", "1") else ""}')
        return f'<div class="ev">{ICON_COMMIT} {who} {txt} {t}</div>'
    labels = {"merged": "a fusionné cette pull request", "closed": "a fermé cette pull request",
              "reopened": "a rouvert cette pull request", "ready": "a marqué la PR prête pour la revue",
              "draft": "a repassé la PR en brouillon", "branch_deleted": "a supprimé la branche source",
              "edited": "a modifié la pull request", "retarget": "a changé la branche cible"}
    extra = ""
    if k == "merged" and ev["body"]:
        extra = f' <a class="sha" href="{url(name, "commit/" + ev["body"])}">{e(ev["body"][:8])}</a>'
    elif k in ("retarget", "edited") and ev["body"]:
        extra = f' <span class="muted">{e(ev["body"])}</span>'
    return f'<div class="ev ev-{e(k)}">{ICON_PR} {who} {labels.get(k, e(k))}{extra} {t}</div>'


def merge_box(name, repo, pr):
    st = pr["state"]
    if st == "merged":
        sha = pr["merge_sha"] or ""
        return (f'<div class="mergebox merged">{ICON_PR}<div><b>Fusionnée</b> dans <span class="mono">{e(pr["target"])}</span>'
                + (f' par {e(pr["merged_by"])}' if pr["merged_by"] else "")
                + (f' · <a class="sha" href="{url(name, "commit/" + sha)}">{e(sha[:8])}</a>' if sha else "") + "</div></div>")
    if st == "closed":
        return f'<div class="mergebox closed">{ICON_PR}<div><b>Fermée</b> sans fusion.</div></div>'
    tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
    if not tsha or not ssha:
        missing = pr["target"] if not tsha else pr["source"]
        return f'<div class="mergebox conflict"><div><b>La branche {e(missing)} n\'existe plus.</b></div></div>'
    if pr["draft"]:
        btn = (f'<form method="post" action="{pr_url(name, pr["number"])}/state">'
               f'<input type="hidden" name="do" value="ready">{name_input()}'
               f'<button class="btn">Prête pour la revue</button></form>')
        return f'<div class="mergebox draft">{ICON_PR}<div><b>Brouillon.</b> Elle ne peut pas encore être fusionnée.</div>{btn}</div>'
    status, files = merge_check(repo, tsha, ssha)
    if status == "conflict":
        lst = "".join(f"<li class=mono>{e(f)}</li>" for f in files[:30])
        cmd = (f"git switch {pr['source']}\ngit pull\ngit merge origin/{pr['target']}\n"
               f"# résoudre les conflits, puis\ngit commit\ngit push")
        return (f'<div class="mergebox conflict"><div><b>Conflits avec {e(pr["target"])}</b> : à résoudre en local.'
                f'<ul>{lst}</ul><pre class="plain">{e(cmd)}</pre></div></div>')
    if status == "error":
        return f'<div class="mergebox conflict"><div><b>Vérification impossible :</b> {e(files[0] if files else "")}</div></div>'
    if not repo_writable(repo):
        return f'<div class="mergebox mok"><div><b>✓ Fusion possible.</b></div></div>' + read_only_notice()
    if is_archived(repo):
        return '<div class="mergebox draft"><div>Dépôt archivé : fusion désactivée.</div></div>'
    methods = [("merge", "Commit de fusion"), ("squash", "Squash (un seul commit)")]
    if status == "ff":
        methods.append(("ff", "Avance rapide (sans commit de fusion)"))
    opts = "".join(f'<option value="{k}">{e(v)}</option>' for k, v in methods)
    protected = [p.strip() for p in gconf(repo, "gitwebsyno.protected").split(",") if p.strip()]
    keep = pr["source"] in protected or pr["source"] == default_branch(repo)
    return (f'<form class="mergebox mok" method="post" action="{pr_url(name, pr["number"])}/merge">'
            f'<div><b>✓ Aucun conflit avec {e(pr["target"])}.</b><div class="bar" style="margin:8px 0 0">'
            f'<select name="method">{opts}</select>{name_input()}'
            + ("" if keep else '<label><input type="checkbox" name="delete_branch" value="1" checked> Supprimer la branche source</label>')
            + f'<button class="btn green" type="submit">Fusionner</button></div></div></form>')


def page_pull(name, repo, number, q):
    pr = pr_get(name, number)
    if pr["state"] == "open":
        tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
        if tsha and ssha and is_ancestor(repo, ssha, tsha):
            # Intégrée en dehors de gitwebsyno (merge local puis push).
            mark_merged(repo, pr, "", tsha, ssha, tsha)
            pr_event(pr["id"], "merged", "", tsha)
            pr = pr_get(name, number)
    tab = q.get("tab", "conversation")
    base, head = pr_shas(repo, pr)
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{base}..{head}")) \
        if base and head and obj_exists(repo, head) else []
    events = pr_events(pr["id"])
    ncom = sum(1 for ev in events if ev["kind"] == "comment")
    nfiles = len(git(repo, "diff", "--name-only", f"{base}...{head}", check=False).splitlines()) if commits else 0
    verb = {"open": "veut fusionner", "merged": "a fusionné", "closed": "voulait fusionner"}[pr["state"]]
    head_html = (f'<div class="prhead"><h1>{e(pr["title"])} <span class="muted">#{pr["number"]}</span></h1>'
                 f'<div class="bar">{state_badge(pr)}<span><b>{e(pr["author"] or "?")}</b> {verb} '
                 f'{len(commits)} commit{"s" if len(commits) > 1 else ""} de <a class="mono br" href="{url(name, "tree", ref=pr["source"])}">'
                 f'{e(pr["source"])}</a> dans <a class="mono br" href="{url(name, "tree", ref=pr["target"])}">{e(pr["target"])}</a></span>'
                 f'<span class="grow"></span>'
                 + (f'<a class="btn" href="{pr_url(name, number)}?edit=1">Modifier</a>' if pr["state"] == "open" else "")
                 + "</div></div>")
    pu = pr_url(name, number)
    tabs = (f'<nav class="tabs prtabs"><a class="{"on" if tab == "conversation" else ""}" href="{pu}">Conversation <span class="count">{ncom}</span></a>'
            f'<a class="{"on" if tab == "commits" else ""}" href="{pu}?tab=commits">Commits <span class="count">{len(commits)}</span></a>'
            f'<a class="{"on" if tab == "files" else ""}" href="{pu}?tab=files">Fichiers modifiés <span class="count">{nfiles}</span></a></nav>')
    body = head_html + flash_from(q) + tabs
    if q.get("edit") and pr["state"] == "open":
        heads = refs(repo)
        body += (f'<form method="post" action="{pu}/edit" class="box prform"><div class="pad">'
                 f'<input type="text" name="title" class="title" required maxlength="300" value="{e(pr["title"])}">'
                 f'<textarea name="body" rows="10">{e(pr["body"])}</textarea>'
                 f'<div class="bar" style="margin:0"><span class="muted">Cible :</span>'
                 f'{branch_select("target", heads, pr["target"], submit=False)}'
                 f'{name_input()}<span class="grow"></span><a class="btn" href="{pu}">Annuler</a>'
                 f'<button class="btn green">Enregistrer</button></div></div></form>')
    elif tab == "commits":
        body += commit_rows(name, commits) or '<div class="box empty">Aucun commit.</div>'
    elif tab == "files":
        if base and head and obj_exists(repo, head):
            diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{base}...{head}", limit=MAX_DIFF)
            body += render_diff(parse_diff(diff), trunc)
        else:
            body += '<div class="box empty">Les commits de cette pull request ne sont plus disponibles.</div>'
    else:
        desc = pr["body"].strip()
        body += (f'<div class="comment"><div class="chead">{avatar(pr["author"] or "?")} <b>{e(pr["author"] or "?")}</b> '
                 f'<span class="muted">a ouvert la PR {when(pr["created"])}</span></div>'
                 + (md_block(desc, "prbody") if desc else '<div class="pad muted"><i>Pas de description.</i></div>') + "</div>")
        body += '<div class="timeline">' + "".join(timeline_item(ev, name) for ev in events) + "</div>"
        body += merge_box(name, repo, pr)
        actions = ""
        if pr["state"] == "open":
            actions = '<button class="btn" name="do" value="close" formnovalidate>Fermer la PR</button>'
            if not pr["draft"]:
                actions += '<button class="btn" name="do" value="draft" formnovalidate>Repasser en brouillon</button>'
        elif pr["state"] == "closed" and branch_sha(repo, pr["source"]) and branch_sha(repo, pr["target"]):
            actions = '<button class="btn" name="do" value="reopen" formnovalidate>Rouvrir</button>'
        body += (f'<form method="post" action="{pu}/comment" class="box prform"><div class="pad">'
                 f'<textarea name="body" rows="5" placeholder="Laisser un commentaire (Markdown)"></textarea>'
                 f'<div class="bar" style="margin:0">{name_input()}<span class="grow"></span>{actions}'
                 f'<button class="btn green" name="do" value="comment">Commenter</button></div></div></form>')
    return page(f"{pr['title']} · PR #{number} · {name}", body, repo_header(name, "pulls"))


def post_pull_new(name, repo, f):
    try:
        pr, _ = pr_create(name, repo, f.get("source"), f.get("target"), f.get("title"), f.get("body", ""),
                          f.get("author", ""), bool(f.get("draft")))
    except PRError as ex:
        return redirect(url(name, "pulls/new", source=f.get("source"), target=f.get("target"), err=str(ex)))
    return redirect(pr_url(name, pr["number"]))


def post_pull_action(name, repo, number, action, f):
    pr = pr_get(name, number)
    who = f.get("author", "").strip()
    back = pr_url(name, number)
    if action == "comment":
        do = f.get("do", "comment")
        text = f.get("body", "").strip()
        if text:
            pr_event(pr["id"], "comment", who, text[:65000])
        if do in ("close", "reopen", "draft"):
            action = "state"
        elif not text:
            return redirect(back + "?" + urlencode({"err": "Le commentaire est vide."}))
        else:
            return redirect(back)
    if action == "state":
        do = f.get("do")
        if do == "close" and pr["state"] == "open":
            mark_closed(repo, pr, who)
        elif do == "reopen" and pr["state"] == "closed":
            if pr_open_for(name, pr["source"], pr["target"]):
                return redirect(back + "?" + urlencode({"err": "Une autre PR est déjà ouverte pour ces branches."}))
            pr_update(pr["id"], state="open", closed_at=None)
            pr_event(pr["id"], "reopened", who)
        elif do == "ready" and pr["draft"]:
            pr_update(pr["id"], draft=0)
            pr_event(pr["id"], "ready", who)
        elif do == "draft" and pr["state"] == "open" and not pr["draft"]:
            pr_update(pr["id"], draft=1)
            pr_event(pr["id"], "draft", who)
        return redirect(back)
    if action == "edit":
        if pr["state"] != "open":
            return redirect(back)
        title = f.get("title", "").strip()[:300] or pr["title"]
        target = f.get("target") or pr["target"]
        fields = dict(title=title, body=f.get("body", ""))
        if target != pr["target"]:
            if not branch_sha(repo, target) or target == pr["source"]:
                return redirect(back + "?" + urlencode({"err": "Branche cible invalide."}))
            fields["target"] = target
            pr_event(pr["id"], "retarget", who, f"{pr['target']} → {target}")
        if title != pr["title"] or fields["body"] != pr["body"]:
            pr_event(pr["id"], "edited", who)
        pr_update(pr["id"], **fields)
        return redirect(back)
    if action == "merge":
        try:
            do_merge(name, repo, pr, f.get("method", "merge"), who, bool(f.get("delete_branch")))
        except (PRError, GitError) as ex:
            return redirect(back + "?" + urlencode({"err": f"Fusion impossible : {ex}"}))
        return redirect(back + "?" + urlencode({"msg": "Pull request fusionnée."}))
    raise NotFound("Action inconnue")


def redirect(location, headers=None):
    return 303, "text/plain; charset=utf-8", b"", dict(Location=location, **(headers or {}))


# --------------------------------------------------------------------------- pages : paramètres du dépôt

VALID_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+){0,2}$")


def page_settings(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    writable = repo_writable(repo)
    dis = "" if writable else " disabled"
    hs = hook_status(repo)
    archived = is_archived(repo)
    protected = gconf(repo, "gitwebsyno.protected")
    noff = gconf(repo, "receive.denyNonFastForwards").lower() == "true"
    act = url(name, "settings")

    def section(sec, title, inner, danger=False):
        return (f'<form method="post" action="{act}" class="box setting{" danger" if danger else ""}">'
                f'<input type="hidden" name="section" value="{sec}"><div class="boxhead"><b>{title}</b></div>'
                f'<div class="pad">{inner}</div></form>')

    hooks_ok = hs["pre"] and hs["post"] and hs["options"]
    hook_line = ('<span class="ok">✓ Hooks installés</span> : création de PR au push, branches protégées et archivage actifs.'
                 if hooks_ok else
                 '<span class="ko">⚠ Hooks absents</span> : la protection des branches, l\'archivage et '
                 '<span class="mono">git push -o pr.title=…</span> ne fonctionneront pas.')
    body = '<h2 style="margin-top:0">Paramètres</h2>' + flash_from(q) + ("" if writable else read_only_notice())
    body += section("general", "Général",
                    f'<label class="lbl">Description</label><input type="text" name="description" class="wide" maxlength="300"'
                    f' value="{e(repo_description(repo))}"{dis}>'
                    f'<div class="bar"><span class="grow"></span><button class="btn green"{dis}>Enregistrer</button></div>')
    body += section("rename", "Renommer le dépôt",
                    f'<label class="lbl">Nouveau nom</label><input type="text" name="new_name" class="wide" required'
                    f' value="{e(name)}"{dis}><p class="muted small">Pensez ensuite à mettre à jour vos clones : '
                    f'<span class="mono">git remote set-url origin …/nouveau-nom.git</span>. Les PR suivent le dépôt.</p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn"{dis}>Renommer</button></div>')
    if heads:
        body += section("branches", "Branches",
                        f'<label class="lbl">Branche par défaut</label>{branch_select("default", heads, default, submit=False)}'
                        f'<label class="lbl">Branches protégées <span class="muted">(séparées par des virgules, motifs acceptés : release/*)</span></label>'
                        f'<input type="text" name="protected" class="wide" placeholder="{e(default or "main")}" value="{e(protected)}"{dis}>'
                        f'<p class="muted small">Les pushes directs sur ces branches sont refusés : on passe par une pull request.</p>'
                        f'<label><input type="checkbox" name="deny_ff" value="1"{" checked" if noff else ""}{dis}> '
                        f'Interdire les force-push (sur tout le dépôt)</label>'
                        f'<div class="bar"><span class="grow"></span><button class="btn green"{dis}>Enregistrer</button></div>')
    body += section("hooks", "Hooks Git",
                    f'<p>{hook_line}</p><p class="muted small">Les hooks sont placés dans <span class="mono">hooks/pre-receive</span> et '
                    f'<span class="mono">hooks/post-receive</span>. Un hook existant est conservé sous le nom '
                    f'<span class="mono">*.local</span> et reste appelé.</p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn"{dis}>'
                    f'{"Réinstaller" if hooks_ok else "Installer"} les hooks</button></div>')
    arch_txt = ("Ce dépôt est archivé : tous les pushes sont refusés et les PR ne peuvent plus être fusionnées."
                if archived else "Archiver rend le dépôt en lecture seule pour tout le monde (pushes refusés par le hook).")
    body += section("archive", "Zone danger · Archivage",
                    f'<p>{arch_txt}</p><input type="hidden" name="archived" value="{"0" if archived else "1"}">'
                    f'<div class="bar"><span class="grow"></span><button class="btn red"{dis}>'
                    f'{"Désarchiver" if archived else "Archiver le dépôt"}</button></div>', True)
    body += section("delete", "Zone danger · Suppression",
                    f'<p>Le dépôt est déplacé dans <span class="mono">#recycle/gitwebsyno/</span> du dossier partagé '
                    f'(récupérable depuis File Station). Tapez <b class="mono">{e(name)}</b> pour confirmer.</p>'
                    f'<input type="text" name="confirm" class="wide" autocomplete="off" required{dis}>'
                    f'<div class="bar"><span class="grow"></span><button class="btn red"{dis}>Supprimer le dépôt</button></div>', True)
    return page(f"Paramètres · {name}", body, repo_header(name, "settings"))


def post_settings(name, repo, f):
    back = url(name, "settings")

    def done(msg=None, err=None, to=None):
        return redirect((to or back) + "?" + urlencode({"err": err} if err else {"msg": msg}))

    if not repo_writable(repo):
        return done(err="Les dépôts sont montés en lecture seule.")
    sec = f.get("section")
    try:
        with repo_lock(repo):
            if sec == "general":
                desc = " ".join(f.get("description", "").split())[:300]
                with open(os.path.join(repo, "description"), "w", encoding="utf-8") as fh:
                    fh.write(desc + "\n" if desc else "Unnamed repository; edit this file 'description' to name the repository.\n")
                return done("Description enregistrée.")
            if sec == "branches":
                d = f.get("default", "")
                if d and branch_sha(repo, d):
                    git(repo, "symbolic-ref", "HEAD", f"refs/heads/{d}")
                pats = [p.strip() for p in f.get("protected", "").replace(" ", ",").split(",") if p.strip()]
                if any(not re.fullmatch(r"[A-Za-z0-9._/*-]+", p) for p in pats):
                    return done(err="Nom de branche protégée invalide.")
                if pats:
                    git(repo, "config", "gitwebsyno.protected", ",".join(pats))
                else:
                    git(repo, "config", "--unset", "gitwebsyno.protected", check=False)
                if f.get("deny_ff"):
                    git(repo, "config", "receive.denyNonFastForwards", "true")
                else:
                    git(repo, "config", "--unset", "receive.denyNonFastForwards", check=False)
                return done("Réglages des branches enregistrés.")
            if sec == "hooks":
                install_hooks(repo)
                return done("Hooks installés.")
            if sec == "archive":
                if f.get("archived") == "1":
                    git(repo, "config", "gitwebsyno.archived", "true")
                    return done("Dépôt archivé.")
                git(repo, "config", "--unset", "gitwebsyno.archived", check=False)
                return done("Dépôt désarchivé.")
            if sec == "rename":
                new = f.get("new_name", "").strip().strip("/")
                if new.endswith(".git"):
                    new = new[:-4]
                if new == name:
                    return done("Nom inchangé.")
                if not VALID_REPO_NAME.fullmatch(new) or ".." in new or new.startswith(("#", "@", ".")):
                    return done(err="Nom invalide : lettres, chiffres, . _ - et / uniquement.")
                if new in find_repos(True):
                    return done(err="Un dépôt porte déjà ce nom.")
                suffix = ".git" if repo.endswith(".git") else ""
                dest = os.path.join(REPOS_DIR, *new.split("/")) + suffix
                if os.path.exists(dest):
                    return done(err="Ce dossier existe déjà.")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                os.rename(repo, dest)
                with _db_write, db() as con:
                    con.execute("UPDATE prs SET repo=? WHERE repo=?", (new, name))
                find_repos(True)
                return done(f"Dépôt renommé en {new}.", to=url(new, "settings"))
            if sec == "delete":
                if f.get("confirm", "").strip() != name:
                    return done(err="Confirmation incorrecte : le dépôt n'a pas été supprimé.")
                trash = os.path.join(REPOS_DIR, "#recycle", "gitwebsyno")
                os.makedirs(trash, exist_ok=True)
                base = os.path.basename(repo)
                stem = base[:-4] if base.endswith(".git") else base
                dest = os.path.join(trash, f"{stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}" + (".git" if base.endswith(".git") else ""))
                os.rename(repo, dest)
                find_repos(True)
                return redirect("/?" + urlencode({"msg": f"Dépôt {name} déplacé dans #recycle/gitwebsyno."}))
    except (GitError, OSError) as ex:
        return done(err=f"Échec : {ex}")
    finally:
        if os.path.isdir(repo):
            fix_ownership(repo)
    raise NotFound("Section inconnue")


# --------------------------------------------------------------------------- routing

HTML = "text/html; charset=utf-8"


def split_repo_path(path):
    p = path.strip("/")
    if "/-/" in p:
        name, _, rest = p.partition("/-/")
    else:
        name, rest = p, "tree"
    repos = find_repos()
    if name not in repos:
        repos = find_repos(True)
    if name not in repos:
        raise NotFound(f"Dépôt introuvable : {name}")
    return name, repos[name], rest


def pr_number(arg):
    num = arg.split("/", 1)[0]
    if not num.isdigit():
        raise NotFound("Pull request introuvable")
    return int(num)


def route(raw_path):
    u = urlsplit(raw_path)
    path = unquote(u.path)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if path in ("", "/"):
        return 200, HTML, page_index(q), {}
    if path == "/favicon.ico":
        return 204, "text/plain", b"", {}
    if path == "/api/prs":
        name = q.get("repo", "")
        return 200, "application/json", json.dumps(
            [{k: p[k] for k in ("number", "title", "source", "target", "state", "draft", "author", "created")}
             | {"url": pr_url(name, p["number"], True)} for p in pr_list(name, q.get("state", "open"))],
            ensure_ascii=False), {}
    name, repo, rest = split_repo_path(path)
    action, _, arg = rest.partition("/")
    handlers = {"tree": page_tree, "blob": page_blob, "commits": page_commits,
                "branches": page_branches, "tags": page_tags, "compare": page_compare,
                "pulls": page_pulls, "settings": page_settings}
    if action == "raw":
        return page_raw(name, repo, q)
    if action == "commit" and arg:
        return 200, HTML, page_commit(name, repo, arg), {}
    if action == "pulls" and arg == "new":
        return 200, HTML, page_pull_new(name, repo, q), {}
    if action == "pull" and arg:
        return 200, HTML, page_pull(name, repo, pr_number(arg), q), {}
    if action in handlers and not arg:
        return 200, HTML, handlers[action](name, repo, q), {}
    raise NotFound("Page introuvable")


def route_post(raw_path, form):
    path = unquote(urlsplit(raw_path).path)
    if path == "/api/push":
        return 200, "text/plain; charset=utf-8", api_push(form), {}
    if path == "/api/install-hooks":
        return 200, "text/plain; charset=utf-8", api_install_hooks(form), {}
    if path == "/api/pr":
        status, data = api_create_pr(form)
        return status, "application/json", json.dumps(data, ensure_ascii=False), {}
    f = {k: v[0] for k, v in form.items()}
    name, repo, rest = split_repo_path(path)
    action, _, arg = rest.partition("/")
    if action == "pulls" and arg == "new":
        return post_pull_new(name, repo, f)
    if action == "pull" and "/" in arg:
        num, _, sub = arg.partition("/")
        return post_pull_action(name, repo, pr_number(num), sub, f)
    if action == "settings" and not arg:
        return post_settings(name, repo, f)
    raise NotFound("Page introuvable")


def parse_cookies(header):
    out = {}
    for part in (header or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep:
            out[k] = unquote(v)
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "gitwebsyno/2.0"

    def handle_request(self, fn):
        cookies = parse_cookies(self.headers.get("Cookie"))
        REQ.user = cookies.get("gws_name", "")[:80]
        REQ.diff = cookies.get("gws_diff", "")
        extra = {}
        try:
            status, ctype, body, headers = fn()
        except NotFound as ex:
            status, ctype, body, headers = 404, HTML, page_error(404, str(ex)), {}
        except GitError as ex:
            status, ctype, body, headers = 500, HTML, page_error(500, f"Erreur git : {ex}"), {}
        except PermissionError as ex:
            status, ctype, body, headers = 403, HTML, page_error(403, str(ex)), {}
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            status, ctype, body, headers = 500, HTML, page_error(500, "Erreur interne (voir les logs du conteneur)."), {}
        if getattr(REQ, "set_user", None):
            extra["Set-Cookie"] = (f"gws_name={quote(REQ.set_user)}; Path=/; Max-Age=31536000; SameSite=Lax")
            REQ.set_user = None
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in {**headers, **extra}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        try:
            remember_host(self.headers.get("Host", ""))
        except sqlite3.Error:
            pass
        self.handle_request(lambda: route(self.path))

    def do_POST(self):
        self.handle_request(self._post)

    def _post(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2_000_000:
            raise PermissionError("Requête trop volumineuse.")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        form = parse_qs(raw, keep_blank_values=True)
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            # En-tête personnalisé : un site tiers ne peut pas l'envoyer depuis un navigateur.
            if not self.headers.get("X-Gitwebsyno"):
                raise PermissionError("En-tête X-Gitwebsyno manquant.")
        else:
            # Protection CSRF : le formulaire doit venir de gitwebsyno lui-même.
            origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
            host = self.headers.get("Host", "")
            if self.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and urlsplit(origin).netloc != host):
                raise PermissionError("Requête refusée (origine différente).")
            who = (form.get("author") or [""])[0].strip()[:80]
            if who and who != REQ.user:
                REQ.set_user = who
                REQ.user = who
        return route_post(self.path, form)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main():
    print(f"Explorateur Git : http://0.0.0.0:{PORT}  (dépôts : {REPOS_DIR})", flush=True)
    db().close()
    print(f"Pull requests : {os.path.join(DATA_DIR, 'gitwebsyno.db')}", flush=True)
    print(f"{len(find_repos())} dépôt(s) trouvé(s)", flush=True)
    if AUTO_HOOKS:
        def rescan():
            while True:
                time.sleep(60)
                try:
                    find_repos(True)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        threading.Thread(target=rescan, daemon=True).start()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
