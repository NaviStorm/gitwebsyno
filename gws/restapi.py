"""API REST v1 (JSON) : /api/v1/…, documentée sur /-/api et décrite en OpenAPI 3 sur /api/v1/openapi.json.

Authentification : jeton d'accès (Mon compte → Jetons) en « Authorization: Bearer gws_… » (ou Basic, comme git).
Un jeton en lecture seule n'autorise que GET. Depuis le navigateur (cookie de session), les POST doivent porter
l'en-tête X-Gitwebsyno (protection CSRF), comme le reste de /api/.
Les droits sont ceux de la personne, dépôt par dépôt, exactement comme dans l'interface : les écritures passent par
les mêmes fonctions (notifications, webhooks, règles des branches protégées…).
Le nom d'un dépôt peut contenir une organisation : /api/v1/repos/novaos/app/issues.
"""
import base64
import json
import re
from urllib.parse import parse_qs, urlsplit

from .i18n import T
from .config import AuthRequired, GitError, NotFound, PRError, REQ, url
from .db import db
from .gitrepo import (
    default_branch, find_repos, git, is_archived, log, ls_tree, refs, resolve)
from .accounts import acc, me, need_repo, READ, WRITE
from .db import public_url

JSON = "application/json; charset=utf-8"
MAX_FILE = 1_000_000


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _abs(u):
    return public_url().rstrip("/") + u


# --------------------------------------------------------------------------- sérialisation

def repo_json(name, path):
    try:
        with open(path + "/description", encoding="utf-8") as fh:
            desc = fh.read().strip()
    except OSError:
        desc = ""
    if desc.startswith("Unnamed repository"):
        desc = ""
    from .forks import parent_of
    return {"name": name, "description": desc, "default_branch": default_branch(path), "archived": is_archived(path),
            "fork_of": parent_of(name) or None, "permission": _role(acc().repo(name)),
            "html_url": _abs(url(name)), "clone_url": _abs("/" + name + ".git")}


def _role(lvl):
    for v, k in ((3, "owner"), (2.5, "maintainer"), (2, "developer"), (1, "reporter"), (0.75, "planner"), (0.5, "guest")):
        if lvl >= v:
            return k
    return None


def issue_json(name, i):
    from .pages_tasks import parent_of, spent
    parent = parent_of(i)
    return {"number": i["number"], "title": i["title"], "body": i["body"], "state": i["state"], "author": i["author"],
            "assignee": i["assignee"] or None, "labels": [x for x in (i["labels"] or "").split(",") if x],
            "private": bool(i.get("private")), "created": i["created"], "updated": i["updated"],
            "parent": parent["number"] if parent else None, "estimate_minutes": i["estimate"], "spent_minutes": spent(i["id"])[0],
            "closed_at": i.get("closed_at"), "html_url": _abs(url(name, f"issue/{i['number']}"))}


def pr_json(name, p):
    return {"number": p["number"], "title": p["title"], "body": p["body"], "state": p["state"], "draft": bool(p["draft"]),
            "source": p["source"], "target": p["target"], "author": p["author"], "created": p["created"],
            "updated": p["updated"], "closed_at": p["closed_at"], "merged_by": p["merged_by"],
            "merge_sha": p["merge_sha"], "html_url": _abs(url(name, f"pull/{p['number']}"))}


def commit_json(c):
    return {"sha": c["sha"], "author": c["author"], "email": c["email"], "date": c["date"], "subject": c["subject"],
            "parents": c["parents"]}


# --------------------------------------------------------------------------- outils

def _need_write():
    if REQ.cap < WRITE:
        raise ApiError(403, T("Ce jeton est en lecture seule."))


def _int(v, default, lo=1, hi=100):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _via(fn, *args):
    """Appelle un gestionnaire de formulaire de l'interface ; une redirection avec ?err=… devient une erreur 400."""
    status, _ctype, _body, headers = fn(*args)
    loc = headers.get("Location", "") if isinstance(headers, dict) else ""
    q = parse_qs(urlsplit(loc).query)
    if status >= 400:
        raise ApiError(status, T("Requête refusée."))
    if q.get("err"):
        raise ApiError(400, q["err"][0])
    return loc


def split_repo(rest):
    """« novaos/app/issues/3 » → ("novaos/app", chemin, ["issues", "3"]) ; dépôt invisible : 404."""
    parts = [p for p in rest.split("/") if p]
    repos = find_repos()
    for k in range(len(parts), 0, -1):
        name = "/".join(parts[:k])
        if name in repos and acc().repo(name) > 0:
            return name, repos[name], parts[k:]
    raise ApiError(404, T("Dépôt introuvable : {name}", name="/".join(parts[:2])))


# --------------------------------------------------------------------------- points d'accès

def ep_user(q, f):
    u = REQ.user
    return {"username": u["username"], "full_name": u["full_name"], "email": u["email"], "admin": bool(u["is_admin"]),
            "token_write": REQ.cap >= WRITE}


def ep_repos(q, f):
    a = acc()
    return [repo_json(n, p) for n, p in sorted(find_repos().items(), key=lambda x: x[0].lower()) if a.repo(n) > 0]


def ep_repo(name, repo, q, f):
    return repo_json(name, repo)


def ep_branches(name, repo, q, f):
    need_repo(name, READ)
    d = default_branch(repo)
    return [{"name": b["name"], "sha": b["sha"], "date": b["date"], "default": b["name"] == d} for b in refs(repo)]


def ep_tags(name, repo, q, f):
    need_repo(name, READ)
    return [{"name": t["name"], "sha": t["sha"], "date": t["date"]} for t in refs(repo, "tags")]


def ep_commits(name, repo, q, f):
    need_repo(name, READ)
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return []
    n, page = _int(q.get("per_page"), 30), _int(q.get("page"), 1, 1, 10000)
    return [commit_json(c) for c in log(repo, resolve(repo, ref), q.get("path", ""), (page - 1) * n, n)]


def ep_commit(name, repo, q, f, sha):
    need_repo(name, READ)
    full = resolve(repo, sha)
    c = log(repo, full, count=1)[0]
    stat = git(repo, "show", "--format=", "--numstat", full, check=False)
    files = []
    for ln in stat.splitlines():
        p = ln.split("\t")
        if len(p) == 3:
            files.append({"path": p[2], "additions": int(p[0]) if p[0].isdigit() else None,
                          "deletions": int(p[1]) if p[1].isdigit() else None})
    return commit_json(c) | {"body": git(repo, "log", "-1", "--format=%b", full).strip(), "files": files}


def ep_contents(name, repo, q, f):
    need_repo(name, READ)
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        raise ApiError(404, T("Ce dépôt est vide."))
    sha = resolve(repo, ref)
    path = "/".join(p for p in (q.get("path") or "").split("/") if p and p != ".")
    if ".." in path.split("/"):
        raise ApiError(400, T("Chemin invalide"))
    entries = ls_tree(repo, sha, path)
    if entries is not None:
        return {"type": "dir", "path": path, "ref": ref, "entries": [
            {"name": x["name"], "type": {"tree": "dir", "blob": "file", "commit": "submodule"}.get(x["type"], x["type"]),
             "size": int(x["size"]) if x["size"].isdigit() else None} for x in entries]}
    if git(repo, "cat-file", "-t", f"{sha}:{path}", check=False).strip() != "blob":
        raise ApiError(404, T("Fichier introuvable : {path}", path=path))
    size = int(git(repo, "cat-file", "-s", f"{sha}:{path}").strip())
    if size > MAX_FILE:
        raise ApiError(413, T("Fichier trop gros pour l’API ({n} octets) : utilisez /-/raw.", n=size))
    data = git(repo, "cat-file", "blob", f"{sha}:{path}", binary=True)
    out = {"type": "file", "path": path, "ref": ref, "size": size}
    try:
        out |= {"encoding": "utf-8", "content": data.decode("utf-8")}
    except UnicodeDecodeError:
        out |= {"encoding": "base64", "content": base64.b64encode(data).decode()}
    return out


def ep_issues(name, repo, q, f):
    from .pages_issues import issue_list
    need_repo(name, 0.5)
    state = q.get("state", "open")
    if state == "all":
        rows = issue_list(name, "open") + issue_list(name, "closed")
    else:
        rows = issue_list(name, "closed" if state == "closed" else "open")
    return [issue_json(name, i) for i in sorted(rows, key=lambda i: -i["number"])]


def ep_issue_create(name, repo, q, f):
    from .pages_issues import post_issue_new, issue_get
    need_repo(name, 0.5)
    _need_write()
    if not " ".join(f.get("title", "").split()):
        raise ApiError(400, T("Le titre est obligatoire."))
    before = _max_number("issues", name)
    _via(post_issue_new, name, repo, {"title": f.get("title", ""), "body": f.get("body", ""),
                                      "labels": f.get("labels", ""), "assignee": f.get("assignee", "")})
    return 201, issue_json(name, issue_get(name, before + 1))


def _max_number(table, name):
    with db() as con:
        return con.execute(f"SELECT COALESCE(MAX(number),0) FROM {table} WHERE repo=?", (name,)).fetchone()[0]


def ep_issue(name, repo, q, f, n):
    from .pages_issues import issue_get
    need_repo(name, 0.5)
    i = issue_get(name, int(n))
    with db() as con:
        evs = [dict(r) for r in con.execute(
            "SELECT id, kind, author, body, created FROM issue_events WHERE issue_id=? AND deleted IS NULL ORDER BY created, id",
            (i["id"],))]
    return issue_json(name, i) | {"comments": [{"id": x["id"], "author": x["author"], "body": x["body"], "created": x["created"]}
                                               for x in evs if x["kind"] == "comment"],
                                  "events": [{"kind": x["kind"], "author": x["author"], "created": x["created"]}
                                             for x in evs if x["kind"] != "comment"]}


def ep_issue_comment(name, repo, q, f, n):
    from .pages_issues import post_issue_action
    need_repo(name, 0.5)
    _need_write()
    if not f.get("body", "").strip():
        raise ApiError(400, T("Le commentaire est vide."))
    _via(post_issue_action, name, repo, int(n), "comment", {"do": "comment", "body": f["body"]})
    return 201, ep_issue(name, repo, q, f, n)


def ep_issue_state(name, repo, q, f, n):
    from .pages_issues import post_issue_action
    need_repo(name, 0.5)
    _need_write()
    st = f.get("state")
    if st not in ("open", "closed"):
        raise ApiError(400, T("state doit valoir open ou closed."))
    _via(post_issue_action, name, repo, int(n), "comment",
         {"do": "close" if st == "closed" else "reopen", "body": f.get("body", "")})
    return ep_issue(name, repo, q, f, n)


def _issue_task(action):
    def ep(name, repo, q, f, n):
        from .pages_issues import post_issue_action
        need_repo(name, 0.5)
        _need_write()
        act = "subtask_link" if action == "subtask" and f.get("number") else action
        _via(post_issue_action, name, repo, int(n), act, f)
        return 201, ep_issue(name, repo, q, f, n)
    return ep


def ep_pulls(name, repo, q, f):
    from .prs import pr_list
    need_repo(name, READ)
    return [pr_json(name, p) for p in pr_list(name, q.get("state", "open"))]


def ep_pull_create(name, repo, q, f):
    from .prs import pr_create
    need_repo(name, WRITE)
    _need_write()
    try:
        pr, created = pr_create(name, repo, f.get("source", ""), f.get("target", "") or default_branch(repo),
                                f.get("title", ""), f.get("body", ""), me(), str(f.get("draft", "")).lower() in ("1", "true"))
    except PRError as ex:
        raise ApiError(422, str(ex))
    return (201 if created else 200), pr_json(name, pr)


def ep_pull(name, repo, q, f, n):
    from .prs import pr_events, pr_get, pr_shas
    need_repo(name, READ)
    p = pr_get(name, int(n))
    evs = pr_events(p["id"])
    from .mergequeue import position
    return pr_json(name, p) | {"queue_position": position(name, p)[0] or None} | {"comments": [{"id": x["id"], "author": x["author"], "body": x["body"], "created": x["created"]}
                                            for x in evs if x["kind"] == "comment"]}


def ep_pull_comment(name, repo, q, f, n):
    from .pages_pulls import post_pull_action
    need_repo(name, READ)
    _need_write()
    if not f.get("body", "").strip():
        raise ApiError(400, T("Le commentaire est vide."))
    _via(post_pull_action, name, repo, int(n), "comment", {"do": "comment", "body": f["body"]})
    return 201, ep_pull(name, repo, q, f, n)


def ep_pull_merge(name, repo, q, f, n):
    from .pages_pulls import post_pull_action
    from .branches import delete_after_merge
    from .prs import pr_get
    need_repo(name, WRITE)
    _need_write()
    if pr_get(name, int(n))["state"] != "open":
        raise ApiError(409, T("Cette pull request n’est pas ouverte."))
    method = f.get("method", "merge")
    if method not in ("merge", "squash", "rebase"):
        raise ApiError(400, T("method doit valoir merge, squash ou rebase."))
    delete = str(f.get("delete_branch", "")).lower()
    delete = delete in ("1", "true") if delete else delete_after_merge(repo, unset=False)
    _via(post_pull_action, name, repo, int(n), "merge", {"method": method, "delete_branch": "1" if delete else ""})
    return ep_pull(name, repo, q, f, n)


def ep_pull_queue(name, repo, q, f, n):
    from .branches import delete_after_merge
    from .pages_pulls import post_pull_action
    need_repo(name, WRITE)
    _need_write()
    leave = str(f.get("remove", "")).lower() in ("1", "true")
    delete = str(f.get("delete_branch", "")).lower()
    delete = delete in ("1", "true") if delete else delete_after_merge(repo, unset=False)
    _via(post_pull_action, name, repo, int(n), "queue",
         {"do": "remove" if leave else "add", "method": f.get("method", "merge"), "delete_branch": "1" if delete else ""})
    return ep_pull(name, repo, q, f, n)


def ep_releases(name, repo, q, f):
    from .pages_releases import release_list
    need_repo(name, READ)
    rels = sorted(release_list(name).values(), key=lambda r: r["created"], reverse=True)
    return [{"tag": r["tag"], "title": r.get("title") or r["tag"], "body": r.get("body", ""),
             "prerelease": bool(r.get("prerelease")), "created": r["created"], "author": r.get("author", "")}
            for r in rels]


def ep_forks(name, repo, q, f):
    from .forks import forks_of
    need_repo(name, READ)
    return [{"name": x["repo"], "author": x["author"], "created": x["created"]} for x in forks_of(name)]


# (méthode, chemin, fonction, résumé FR, résumé EN, champs du corps)
ENDPOINTS = [
    ("GET", "/user", ep_user, "Compte authentifié", "Authenticated account", ()),
    ("GET", "/repos", ep_repos, "Dépôts visibles", "Visible repositories", ()),
    ("GET", "/repos/{repo}", ep_repo, "Un dépôt", "One repository", ()),
    ("GET", "/repos/{repo}/branches", ep_branches, "Branches", "Branches", ()),
    ("GET", "/repos/{repo}/tags", ep_tags, "Tags", "Tags", ()),
    ("GET", "/repos/{repo}/commits", ep_commits, "Commits (?ref=, ?path=, ?page=, ?per_page=)", "Commits (?ref=, ?path=, ?page=, ?per_page=)", ()),
    ("GET", "/repos/{repo}/commits/{sha}", ep_commit, "Un commit, avec ses fichiers", "One commit, with its files", ()),
    ("GET", "/repos/{repo}/contents", ep_contents, "Dossier ou fichier (?path=, ?ref=)", "Folder or file (?path=, ?ref=)", ()),
    ("GET", "/repos/{repo}/issues", ep_issues, "Demandes (?state=open|closed|all)", "Issues (?state=open|closed|all)", ()),
    ("POST", "/repos/{repo}/issues", ep_issue_create, "Créer une demande", "Create an issue", ("title", "body", "labels", "assignee")),
    ("GET", "/repos/{repo}/issues/{number}", ep_issue, "Une demande, avec ses commentaires", "One issue, with its comments", ()),
    ("POST", "/repos/{repo}/issues/{number}/comments", ep_issue_comment, "Commenter une demande", "Comment on an issue", ("body",)),
    ("POST", "/repos/{repo}/issues/{number}/state", ep_issue_state, "Fermer ou rouvrir (state=closed|open)", "Close or reopen (state=closed|open)", ("state", "body")),
    ("POST", "/repos/{repo}/issues/{number}/subtasks", _issue_task("subtask"), "Ajouter une sous-tâche : nouvelle (title) ou existante (number)",
     "Add a sub-task: new (title) or existing (number)", ("title", "number")),
    ("POST", "/repos/{repo}/issues/{number}/time", _issue_task("time"), "Ajouter du temps passé (duration=1h30, day=AAAA-MM-JJ)",
     "Add time spent (duration=1h30, day=YYYY-MM-DD)", ("duration", "day", "note")),
    ("POST", "/repos/{repo}/issues/{number}/estimate", _issue_task("estimate"), "Estimer le temps (estimate=4h, vide pour retirer)",
     "Estimate the time (estimate=4h, empty to remove)", ("estimate",)),
    ("GET", "/repos/{repo}/pulls", ep_pulls, "Pull requests (?state=open|closed|all)", "Pull requests (?state=open|closed|all)", ()),
    ("POST", "/repos/{repo}/pulls", ep_pull_create, "Créer une pull request", "Create a pull request", ("source", "target", "title", "body", "draft")),
    ("GET", "/repos/{repo}/pulls/{number}", ep_pull, "Une pull request, avec ses commentaires", "One pull request, with its comments", ()),
    ("POST", "/repos/{repo}/pulls/{number}/comments", ep_pull_comment, "Commenter une pull request", "Comment on a pull request", ("body",)),
    ("POST", "/repos/{repo}/pulls/{number}/merge", ep_pull_merge, "Fusionner (method=merge|squash|rebase)", "Merge (method=merge|squash|rebase)", ("method", "delete_branch")),
    ("POST", "/repos/{repo}/pulls/{number}/queue", ep_pull_queue, "Mettre dans la file de fusion (remove=true : retirer)",
     "Add to the merge queue (remove=true: take out)", ("method", "delete_branch", "remove")),
    ("GET", "/repos/{repo}/releases", ep_releases, "Releases", "Releases", ()),
    ("GET", "/repos/{repo}/forks", ep_forks, "Forks", "Forks", ()),
]


def _match(method, path):
    if path == "/user" and method == "GET":
        return ep_user, None, ()
    if path == "/repos" and method == "GET":
        return ep_repos, None, ()
    if not path.startswith("/repos/"):
        return None, None, ()
    name, repo, rest = split_repo(path[len("/repos/"):])
    for m, pat, fn, *_ in ENDPOINTS:
        if m != method or not pat.startswith("/repos/{repo}"):
            continue
        tail = [p for p in pat[len("/repos/{repo}"):].split("/") if p]
        if len(tail) != len(rest):
            continue
        args = []
        for t, r in zip(tail, rest):
            if t in ("{number}", "{sha}"):
                if t == "{number}" and not r.isdigit():
                    break
                args.append(r)
            elif t != r:
                break
        else:
            return fn, (name, repo), tuple(args)
    raise ApiError(404, T("Point d’accès inconnu : {method} {path}", method=method, path="/api/v1" + path))


def handle(method, raw_path, body=None, ctype=""):
    """Point d'entrée : renvoie (statut, type, corps, en-têtes)."""
    u = urlsplit(raw_path)
    path = u.path[len("/api/v1"):] or "/"
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if path == "/openapi.json":
        return 200, JSON, json.dumps(openapi(), ensure_ascii=False, indent=1), {"Access-Control-Allow-Origin": "*"}
    try:
        if not REQ.user:
            raise AuthRequired()
        f = {}
        if body:
            if "json" in (ctype or ""):
                try:
                    data = json.loads(body)
                except ValueError:
                    raise ApiError(400, T("Corps JSON invalide."))
                if not isinstance(data, dict):
                    raise ApiError(400, T("Corps JSON invalide."))
                f = {k: (v if isinstance(v, str) else json.dumps(v) if isinstance(v, (list, dict)) else str(v).lower()
                         if isinstance(v, bool) else str(v)) for k, v in data.items()}
                if isinstance(data.get("labels"), list):
                    f["labels"] = ",".join(map(str, data["labels"]))
            else:
                f = {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}
        fn, ctx, args = _match(method, path.rstrip("/") or "/")
        if fn is None:
            raise ApiError(404, T("Point d’accès inconnu : {method} {path}", method=method, path=u.path))
        res = fn(q, f) if ctx is None else fn(*ctx, q, f, *args)
        status = 200
        if isinstance(res, tuple):
            status, res = res
        return status, JSON, json.dumps(res, ensure_ascii=False), {}
    except AuthRequired:
        return 401, JSON, json.dumps({"message": T("Authentification requise : Authorization: Bearer <jeton>.")}), \
            {"WWW-Authenticate": 'Bearer realm="gitwebsyno"'}
    except ApiError as ex:
        return ex.status, JSON, json.dumps({"message": str(ex)}, ensure_ascii=False), {}
    except NotFound as ex:
        return 404, JSON, json.dumps({"message": str(ex)}, ensure_ascii=False), {}
    except PermissionError as ex:
        return 403, JSON, json.dumps({"message": str(ex)}, ensure_ascii=False), {}
    except GitError as ex:
        return 422, JSON, json.dumps({"message": str(ex)}, ensure_ascii=False), {}


# --------------------------------------------------------------------------- documentation

def openapi():
    en = getattr(REQ, "lang", "fr") == "en"
    paths = {}
    for m, pat, fn, fr_sum, en_sum, fields in ENDPOINTS:
        op = {"summary": en_sum if en else fr_sum, "responses": {"200": {"description": "OK"}}}
        params = []
        if "{repo}" in pat:
            params.append({"name": "repo", "in": "path", "required": True, "schema": {"type": "string"},
                           "description": "org/name (non encodé, peut contenir /)" if not en else "org/name (not encoded, may contain /)"})
        if "{number}" in pat:
            params.append({"name": "number", "in": "path", "required": True, "schema": {"type": "integer"}})
        if "{sha}" in pat:
            params.append({"name": "sha", "in": "path", "required": True, "schema": {"type": "string"}})
        if params:
            op["parameters"] = params
        if fields:
            op["requestBody"] = {"content": {"application/json": {"schema": {
                "type": "object", "properties": {k: {"type": "string"} for k in fields}}}}}
            op["responses"]["201"] = {"description": "Created"}
        paths.setdefault(pat, {})[m.lower()] = op
    return {"openapi": "3.0.3", "info": {"title": "gitwebsyno API", "version": "1"},
            "servers": [{"url": public_url().rstrip("/") + "/api/v1"}],
            "components": {"securitySchemes": {"token": {"type": "http", "scheme": "bearer"}}},
            "security": [{"token": []}], "paths": paths}


def page_api_docs(q):
    from .config import e
    from .web import page
    en = getattr(REQ, "lang", "fr") == "en"
    base = public_url().rstrip("/") + "/api/v1"
    rows = "".join(f'<tr><td class="n"><span class="badge{" green" if m == "POST" else ""}">{m}</span> '
                   f'<span class="mono">{e(pat)}</span></td><td>{e(en_sum if en else fr_sum)}'
                   + (f' <span class="muted small mono">{e(", ".join(fields))}</span>' if fields else "") + "</td></tr>"
                   for m, pat, fn, fr_sum, en_sum, fields in ENDPOINTS)
    ex = (f'curl -H "Authorization: Bearer gws_…" {base}/repos\n'
          f'curl -H "Authorization: Bearer gws_…" "{base}/repos/novaos/app/issues?state=all"\n'
          f'curl -H "Authorization: Bearer gws_…" -H "Content-Type: application/json" \\\n'
          f'     -d \'{{"title": "Bug", "body": "…", "labels": ["bug"]}}\' {base}/repos/novaos/app/issues\n'
          f'curl -H "Authorization: Bearer gws_…" -d method=squash {base}/repos/novaos/app/pulls/12/merge')
    body = (f'<h2 style="margin-top:0">API REST v1</h2>'
            f'<p>{T("Une API JSON pour vos scripts et outils. Authentification par jeton d’accès (Mon compte → Jetons) : en-tête {h}. Un jeton en lecture seule ne permet que les GET. Les droits sont les vôtres, dépôt par dépôt.", h="<span class=mono>Authorization: Bearer gws_…</span>")}</p>'
            f'<p class="muted small">{T("Base : {base}. Corps des POST : JSON ou formulaire. Erreurs : code HTTP et {msg}. Description OpenAPI 3 : {link}.", base=f"<span class=mono>{e(base)}</span>", msg="<span class=mono>{&quot;message&quot;: …}</span>", link=f"<a href=/api/v1/openapi.json>openapi.json</a>")}</p>'
            f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>'
            f'<h3>{T("Exemples")}</h3><pre class="plain mono box pad">{e(ex)}</pre>')
    return page("API", body)
