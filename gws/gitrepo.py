"""Accès aux dépôts bare : commandes git, recherche des dépôts, hooks."""
import fnmatch
import os
import re
import subprocess
import threading
import time
from collections import Counter
from datetime import date, timedelta
from functools import lru_cache

from .i18n import T
from .config import AUTO_HOOKS, GIT_ENV, GitError, HOOK_URL, NotFound, PER_PAGE, REPOS_DIR
from .db import hook_secret


_auto_hooks = AUTO_HOOKS
SCAN_CALLBACKS = []   # fonctions appelées après chaque recherche des dépôts (ex. organisations)


def set_auto_hooks(on):
    global _auto_hooks
    _auto_hooks = on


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
    for cb in SCAN_CALLBACKS:
        cb(repos)
    if _auto_hooks:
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
        raise NotFound(T("Référence invalide"))
    sha = git(repo, "rev-parse", "--verify", "-q", ref + "^{commit}", check=False).strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise NotFound(T("Branche ou commit introuvable : {ref}", ref=ref))
    return sha


def clean_path(path):
    parts = [p for p in (path or "").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise NotFound(T("Chemin invalide"))
    return "/".join(parts)


LOG_FMT = "%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s%x1f%P%x1f%cI%x1e"


def parse_log(out):
    commits = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        f = rec.split("\x1f")
        commits.append(dict(sha=f[0], short=f[1], author=f[2], email=f[3],
                            date=f[4], subject=f[5], parents=f[6].split(), cdate=f[7]))
    return commits


def log(repo, rev, path="", skip=0, count=PER_PAGE + 1, author="", since="", until=""):
    """Commits de rev. author : nom exact de l'auteur ; since, until : jours AAAA-MM-JJ inclus (date de validation)."""
    page = [f"--skip={skip}", f"--max-count={count}"]
    sel = []
    if author:  # git compare le motif (expression régulière simple) à « Nom <e-mail> »
        sel += ["--no-mailmap", "--basic-regexp", "--author=^" + re.sub(r"([\\.*\[\]^$])", r"\\\1", author) + " <"]
    paths = ["--", path] if path else []
    if not (since or until):
        return parse_log(git(repo, "log", f"--format={LOG_FMT}", *page, *sel, rev, *paths))
    # Le jour est celui du fuseau du commit (comme à l'affichage), pas celui du serveur :
    # git présélectionne avec un jour de marge, puis on compare les jours.
    if since:
        sel.append(f"--since={_shift_day(since, -1)}T00:00:00Z")
    if until:
        sel.append(f"--until={_shift_day(until, 1)}T23:59:59Z")
    shas = []
    for line in git(repo, "log", "--format=%H %cI", *sel, rev, *paths).splitlines():
        sha, _, d = line.partition(" ")
        if (not since or d[:10] >= since) and (not until or d[:10] <= until):
            shas.append(sha)
    shas = shas[skip:skip + count]
    return parse_log(git(repo, "log", "--no-walk=unsorted", f"--format={LOG_FMT}", *shas)) if shas else []


def _shift_day(day, n):
    try:
        return (date.fromisoformat(day) + timedelta(days=n)).isoformat()
    except OverflowError:
        return day


@lru_cache(maxsize=64)
def authors(repo, sha, path=""):
    """Noms des auteurs des commits de sha (qui touchent path), du plus actif au moins actif."""
    out = git(repo, "log", "--no-mailmap", "--format=%an", sha, *(["--", path] if path else []))
    return [n for n, _ in Counter(n for n in out.splitlines() if n).most_common()]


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
    my_uid = os.geteuid()
    st = os.stat(repo)
    if st.st_uid == my_uid:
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
                        if est.st_uid == my_uid:
                            os.lchown(ent.path, uid, est.st_gid if est.st_gid != 0 else gid)
                        if ent.is_dir(follow_symlinks=False):
                            stack.append(ent.path)
                    except OSError:
                        pass
        except OSError:
            pass


def read_only_notice():
    return ('<div class="flash warn">' + T("Les dépôts sont montés en lecture seule : retirez {ro} du volume {vol} dans "
                                           "docker-compose.yml pour activer cette fonction.",
                                           ro='<span class="mono">:ro</span>', vol='<span class="mono">/repos</span>') + '</div>')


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
# gitwebsyno-hook v3 (pre-receive) : dépôt archivé, branches protégées et détection de secrets.
# Réglages dans gitwebsyno → Paramètres. Ne pas modifier : ce fichier est réécrit à la réinstallation.
input=$(cat)
if [ "$(git config --bool gitwebsyno.archived 2>/dev/null)" = "true" ]; then
  echo "gitwebsyno : ce dépôt est archivé, les pushes sont refusés." >&2
  exit 1
fi
protected=$(git config gitwebsyno.protected 2>/dev/null | tr ',' ' ')
# GWS_PROTECTED_PUSH=1 : gitwebsyno a vérifié que l'auteur du push (HTTPS ou SSH 2222) y est autorisé.
if [ -n "$protected" ] && [ "${GWS_PROTECTED_PUSH:-}" != "1" ]; then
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
# Secrets : gitwebsyno analyse les commits reçus. S'il ne répond pas, le push passe avec un avertissement.
set --
i=0
while [ "$i" -lt "${GIT_PUSH_OPTION_COUNT:-0}" ]; do
  eval "o=\${GIT_PUSH_OPTION_$i}"
  set -- "$@" --data-urlencode "opt=$o"
  i=$((i + 1))
done
if res=$(printf '%s\n' "$input" | curl -fsS -m 120 -H "X-Gitwebsyno: hook" -H "X-Gitwebsyno-Key: __HOOK_KEY__" \
    --data-urlencode "refs@-" \
    --data-urlencode "path=$(pwd)" \
    --data-urlencode "quarantine=${GIT_QUARANTINE_PATH##*/}" \
    --data-urlencode "pusher=${GWS_PUSHER:-${USER:-$(id -un 2>/dev/null)}}" \
    --data-urlencode "internal=${GWS_INTERNAL:-}" \
    "$@" "${GWS_HOOK_URL:-__HOOK_URL__}/api/secret-scan" 2>/dev/null); then
  printf '%s\n' "$res" | sed 1d >&2
  case "$res" in gws-block*) exit 1 ;; esac
else
  echo "gitwebsyno : recherche de secrets impossible (gitwebsyno ne répond pas), push non vérifié." >&2
fi
if [ -x hooks/pre-receive.local ]; then
  printf '%s\n' "$input" | hooks/pre-receive.local || exit $?
fi
exit 0
"""

POST_RECEIVE = r"""#!/bin/sh
# gitwebsyno-hook v2 (post-receive) : crée et met à jour les pull requests.
# Options : git push -o pr.title="Titre" -o pr.target=main -o pr.description="…" -o pr.draft origin ma-branche
input=$(cat)
GWS_URL="${GWS_HOOK_URL:-__HOOK_URL__}"
set --
i=0
while [ "$i" -lt "${GIT_PUSH_OPTION_COUNT:-0}" ]; do
  eval "o=\${GIT_PUSH_OPTION_$i}"
  set -- "$@" --data-urlencode "opt=$o"
  i=$((i + 1))
done
if command -v curl >/dev/null 2>&1; then
  curl -s -m 20 -H "X-Gitwebsyno: hook" -H "X-Gitwebsyno-Key: __HOOK_KEY__" \
    --data-urlencode "path=$(pwd)" \
    --data-urlencode "refs=$input" \
    --data-urlencode "pusher=${GWS_PUSHER:-${USER:-$(id -un 2>/dev/null)}}" \
    --data-urlencode "internal=${GWS_INTERNAL:-}" \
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
                txt = fh.read(8192)
            res[kind] = HOOK_MARK in txt and ("hook v3 (pre" if kind == "pre" else "hook v2 (post") in txt and hook_secret() in txt
        except OSError:
            res[kind] = False
    res["options"] = gconf(repo, "receive.advertisePushOptions").lower() == "true"
    return res


def install_hooks(repo):
    if not repo_writable(repo):
        raise GitError(T("dépôt en lecture seule"))
    hooks = os.path.join(repo, "hooks")
    os.makedirs(hooks, exist_ok=True)
    for kind, content in (("pre-receive", PRE_RECEIVE), ("post-receive", POST_RECEIVE)):
        content = content.replace("__HOOK_URL__", HOOK_URL).replace("__HOOK_KEY__", hook_secret())
        p = os.path.join(hooks, kind)
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="replace") as fh:
                ours = HOOK_MARK in fh.read(4096)
            if not ours:
                local = p + ".local"
                if os.path.exists(local):
                    raise GitError(T("{kind} existe déjà ainsi que {kind}.local", kind=kind))
                os.rename(p, local)
        tmp = p + ".gws-tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.chmod(tmp, 0o755)
        os.replace(tmp, p)
    git(repo, "config", "receive.advertisePushOptions", "true")
    fix_ownership(repo)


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


def merge_rule(repo):
    return gconf(repo, "gitwebsyno.mergers")


def push_rule(repo):
    """Qui peut pousser directement sur une branche protégée : "" (personne), "owners" ou "team:<id>"."""
    return gconf(repo, "gitwebsyno.pushers")


def review_required(repo):
    return gconf(repo, "gitwebsyno.requirereview").lower() == "true"


def ci_required(repo):
    return gconf(repo, "gitwebsyno.requireci").lower() == "true"


def is_protected(repo, branch):
    pats = [p.strip() for p in gconf(repo, "gitwebsyno.protected").split(",") if p.strip()]
    return any(fnmatch.fnmatchcase(branch, p) for p in pats)
