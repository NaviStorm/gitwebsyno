"""Routage, serveur HTTP et point d'entrée."""
import hmac
import html
import json
import os
import shutil
import re
import sqlite3
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .config import VERSION, AuthRequired, DATA_DIR, GitError, HTML, NotFound, PORT, redirect, REPOS_DIR, REQ, trim_memory, url
from .db import db, hook_secret, remember_host, write_hook_secret_file
from .gitrepo import find_repos, set_auto_hooks
from .keys import ssh_start
from .accounts import (
    acc, basic_auth, bootstrap_admin, need_admin, GUEST, READ, namespaces, need_repo, ns_kind, remember_browser_lang, reset_admin, session_user,
    user_count)
from .i18n import browser_lang, T, user_lang
from .prs import api_create_pr, api_install_hooks, api_push, pr_list, pr_url
from .web import page_error, safe_next
from .wiki import page_wiki, post_wiki
from .passkeys import post_login_passkey
from . import extauth, packages, pages_snippets, restapi, sitepages
from .mirrors import tick as mirrors_tick
from .stars import post_star
from .stats import page_stats
from .devicelogin import api_code as api_device_code, api_token as api_device_token, page_device, page_tool, post_device
from .magiclink import page_request as page_link_request, post_link
from .forks import page_fork, page_forks, post_fork, post_fork_sync
from .pages_edit import page_edit, post_edit
from .notifications import open_notification, page_notifications, post_notifications
from .pages_issues import page_issue, page_issue_new, page_issues, post_issue_action, post_issue_new
from .pages_discussions import page_discussion, page_discussion_new, page_discussions, post_discussion_action, post_discussion_new
from .pages_pulls import page_pull, page_pull_new, page_pulls, post_pull_action, post_pull_new
from .pages_code import (
    page_blame, page_blob, page_branches, page_commit, page_commits, page_merged_branches,
    page_raw, page_tags, page_tree, post_merged_branches)
from .pages_settings import page_settings, post_settings
from .pages_compare import page_compare
from .pages_search import page_search
from .pages_tasks import page_time
from .pages_board import page_board
from .pages_help import CI as HELP_CI, page_help_ci
from .pages_ci import get_ci, page_ci_list, post_ci, post_plan
from .pages_queue import page_queue
from . import mergequeue
from .ci import recover as ci_recover, tick as ci_tick
from . import runners
from .secretscan import api_secret_scan
from .pages_secrets import page_secrets, post_secrets, recover as secrets_recover
from .github_import import recover as import_recover
from .backup import tick as backup_tick
from .deps import page_deps, post_deps, recover as deps_recover, tick as deps_tick
from .pages_releases import page_archive, page_release_form, page_releases, post_release
from .pages_orgs import (
    page_index, page_ns, page_org_members, page_org_settings, page_org_teams, page_team, post_global_teams, post_org)
from .pages_account import (
    page_admin_audit, page_admin_backup, page_admin_mail, page_admin_orgs, page_admin_user, page_admin_users, page_login, page_new_repo, page_profile,
    page_setup, post_admin, post_login, post_logout, post_new_repo, post_profile, post_setup)
from .transport import GitHTTP, ssh_serve


def split_repo_path(path):
    """("repo", nom, chemin, reste) ou ("ns", espace, "org"|"user", reste)."""
    p = path.strip("/")
    if "/-/" in p:
        name, _, rest = p.partition("/-/")
    else:
        name, rest = p, ""
    repos = find_repos()
    if name not in repos:
        repos = find_repos(True)
    if name in repos:
        need_repo(name, GUEST)  # chaque page vérifie ensuite son niveau (code : Rapporteur, voir guest_gate)
        return "repo", name, repos[name], rest or "tree"
    if "/" not in name:
        kind = ns_kind(name)
        if kind == "org" and acc().sees_org(name) or kind == "user":
            return "ns", name, kind, rest
    raise NotFound(T("Introuvable : {name}", name=name))


def pr_number(arg):
    num = arg.split("/", 1)[0]
    if not num.isdigit():
        raise NotFound(T("Pull request introuvable"))
    return int(num)


def html_ok(body):
    return body if isinstance(body, tuple) else (200, HTML, body, {})


# Icône du site : servie sans connexion (la page de connexion l'affiche aussi). Les adresses des pages portent ?v=VERSION.
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC = {"/favicon.ico": ("favicon.ico", "image/x-icon"),
          "/-/static/icon.svg": ("icon.svg", "image/svg+xml"),
          "/-/static/icon-180.png": ("icon-180.png", "image/png")}


def static_file(name, mime):
    with open(os.path.join(STATIC_DIR, name), "rb") as f:
        return 200, mime, f.read(), {"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"}


def route(raw_path):
    u = urlsplit(raw_path)
    path = unquote(u.path)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if path in STATIC:
        return static_file(*STATIC[path])
    if path == "/-/login":
        if REQ.user:
            return redirect(safe_next(q.get("next", "/")))
        if not user_count():
            return redirect("/-/setup")
        return 200, HTML, page_login(q), {}
    if path == "/-/setup":
        return page_setup(q)
    if path == "/-/login/link":
        return page_link_request(q)
    if path == "/-/tools/git-credential-gitwebsyno":
        return page_tool()
    if path == runners.TOOL_URL:
        return runners.page_tool()
    if path.startswith("/api/v1/"):
        return restapi.handle("GET", raw_path)
    if path.startswith("/-/oauth/callback/"):
        return extauth.callback(path.rsplit("/", 1)[-1], q)
    if path in ("/-/oauth/oidc", "/-/oauth/github"):
        if q.get("link"):
            if not REQ.user:
                return redirect("/-/login")
            return extauth.start(path.rsplit("/", 1)[-1], "/-/profile", REQ.user["id"])
        return extauth.start(path.rsplit("/", 1)[-1], q.get("next", "/"))
    if "/-/site/" in path:
        site = sitepages.serve(raw_path)
        if site:
            return site
    if not REQ.user:
        public = pages_snippets.public_get(path)
        if public:
            return public
        if path.startswith("/api/"):
            raise AuthRequired()
        if not user_count():
            return redirect("/-/setup")
        return redirect("/-/login" + ("?" + urlencode({"next": raw_path}) if path not in ("", "/") else ""))
    if path in ("", "/"):
        return 200, HTML, page_index(q), {}
    if path == HELP_CI:
        return 200, HTML, page_help_ci(q), {}
    if path.startswith("/api/packages/"):
        res = packages.handle_get(path)
        if res:
            return res
    if path == "/api/prs":
        name = q.get("repo", "")
        need_repo(name, 1)
        return 200, "application/json", json.dumps(
            [{k: p[k] for k in ("number", "title", "source", "target", "state", "draft", "author", "created")}
             | {"url": pr_url(name, p["number"], True)} for p in pr_list(name, q.get("state", "open"))],
            ensure_ascii=False), {}
    if path.startswith("/-/"):
        sub = path[3:].strip("/")
        pages = {"new": page_new_repo, "profile": page_profile, "admin": page_admin_users, "admin/orgs": page_admin_orgs,
                 "admin/audit": page_admin_audit, "admin/mail": page_admin_mail,
                 "admin/backup": page_admin_backup, "admin/runners": runners.page_admin_runners}
        if sub in pages:
            return html_ok(pages[sub](q))
        if sub == "snippets" or sub.startswith("snippets/"):
            return pages_snippets.route_get(sub[9:], q)
        if sub == "search":
            return html_ok(page_search(q))
        if sub == "notifications":
            return html_ok(page_notifications(q))
        if sub == "device":
            return html_ok(page_device(q))
        if sub == "api":
            return html_ok(restapi.page_api_docs(q))
        if sub == "admin/auth":
            need_admin()
            return html_ok(extauth.page_admin(q))
        if sub == "notifications/open":
            return open_notification(q)
        if sub.startswith("admin/users/"):
            return html_ok(page_admin_user(sub[12:], q))
        if sub == "teams":
            return html_ok(page_org_teams("", q))
        if sub.startswith("teams/"):
            return html_ok(page_team("", sub[6:], q))
        raise NotFound(T("Page introuvable"))
    kind, name, obj, rest = split_repo_path(path)
    if kind == "ns":
        if not rest:
            return html_ok(page_ns(name, obj, q))
        if obj == "org":
            if rest == "members":
                return html_ok(page_org_members(name, q))
            if rest == "teams":
                return html_ok(page_org_teams(name, q))
            if rest.startswith("teams/"):
                return html_ok(page_team(name, rest[6:], q))
            if rest == "settings":
                return html_ok(page_org_settings(name, q))
        raise NotFound(T("Page introuvable"))
    repo = obj
    action, _, arg = rest.partition("/")
    gate = guest_gate(name, action)
    if gate:
        return gate
    handlers = {"tree": page_tree, "blob": page_blob, "commits": page_commits,
                "branches": page_branches, "tags": page_tags, "compare": page_compare,
                "pulls": page_pulls, "issues": page_issues, "board": page_board,
                "discussions": page_discussions, "releases": page_releases, "blame": page_blame, "queue": page_queue, "time": page_time}
    if action == "settings":
        return html_ok(page_settings(name, repo, q, arg))
    if action == "ci":
        if not arg:
            return html_ok(page_ci_list(name, repo, q))
        return html_ok(get_ci(name, repo, arg, q))
    if action == "archive" and not arg:
        return page_archive(name, repo, q)
    if action == "releases" and arg in ("new", "edit"):
        return html_ok(page_release_form(name, repo, q, arg == "edit"))
    if action == "search" and not arg:
        return html_ok(page_search(q, name))
    if action == "raw":
        return page_raw(name, repo, q)
    if action == "wiki":
        return html_ok(page_wiki(name, repo, arg, q))
    if action == "pages":
        return sitepages.enter(name, repo, arg)
    if action == "packages" and not arg:
        return html_ok(packages.page_packages(name, repo, q))
    if action == "secrets" and not arg:
        return html_ok(page_secrets(name, repo, q))
    if action == "deps" and not arg:
        return html_ok(page_deps(name, repo, q))
    if action == "stats" and not arg:
        return html_ok(page_stats(name, repo, q))
    if action == "fork" and not arg:
        return html_ok(page_fork(name, repo, q))
    if action == "forks" and not arg:
        return html_ok(page_forks(name, repo, q))
    if action in ("edit", "new-file") and not arg:
        return html_ok(page_edit(name, repo, q, action == "new-file"))
    if action == "commit" and arg:
        return 200, HTML, page_commit(name, repo, arg), {}
    if action == "pulls" and arg == "new":
        return 200, HTML, page_pull_new(name, repo, q), {}
    if action == "issues" and arg == "new":
        return 200, HTML, page_issue_new(name, repo, q), {}
    if action == "issue" and arg:
        return 200, HTML, page_issue(name, repo, pr_number(arg), q), {}
    if action == "discussions" and arg == "new":
        return 200, HTML, page_discussion_new(name, repo, q), {}
    if action == "discussion" and arg:
        return 200, HTML, page_discussion(name, repo, pr_number(arg), q), {}
    if action == "pull" and arg:
        return 200, HTML, page_pull(name, repo, pr_number(arg), q), {}
    if action == "branches" and arg == "merged":
        return html_ok(page_merged_branches(name, repo, q))
    if action in handlers and not arg:
        return 200, HTML, handlers[action](name, repo, q), {}
    raise NotFound(T("Page introuvable"))


# Pages ouvertes aux rôles Invité et Planificateur (sans accès au code).
GUEST_GET = {"time", "issues", "issue", "board", "search", "discussions", "discussion"}
GUEST_POST = {"star", "issues", "issue", "discussions", "discussion"}


def guest_gate(name, action):
    """Invité / Planificateur : seulement les demandes, le tableau et les discussions ; la page Code renvoie vers les demandes."""
    if acc().repo(name) >= READ or action in GUEST_GET:
        return None
    if action == "tree":
        return redirect(url(name, "issues"))
    raise PermissionError(T("Vos droits sur ce dépôt ne permettent pas cette action."))


def route_post(raw_path, form):
    path = unquote(urlsplit(raw_path).path)
    f = {k: v[0] for k, v in form.items()}
    if path == "/api/push":
        return 200, "text/plain; charset=utf-8", api_push(form), {}
    if path == "/api/secret-scan":
        return 200, "text/plain; charset=utf-8", api_secret_scan(form), {}
    if path == "/api/install-hooks":
        return 200, "text/plain; charset=utf-8", api_install_hooks(form), {}
    if path == "/-/login":
        return post_login(f)
    if path == "/-/setup":
        return post_setup(f)
    if path == "/-/login/link":
        return post_link(f)
    if path == "/-/login/passkey":
        return post_login_passkey(f)
    if path == "/api/device/code":
        return api_device_code(f)
    if path == "/api/device/token":
        return api_device_token(f)
    if not REQ.user:
        if path.startswith("/api/"):
            raise AuthRequired()
        return redirect("/-/login")
    if path == "/-/logout":
        return post_logout(f)
    if path == "/api/pr":
        status, data = api_create_pr(form)
        return status, "application/json", json.dumps(data, ensure_ascii=False), {}
    if path.startswith("/-/"):
        sub = path[3:].strip("/")
        if sub == "new":
            return post_new_repo(f)
        if sub == "profile":
            return post_profile(f)
        if sub.startswith("snippets/"):
            return pages_snippets.route_post(sub[9:], form)
        if sub == "notifications":
            return post_notifications(f)
        if sub == "device":
            return post_device(f)
        if sub == "admin/auth":
            need_admin()
            return extauth.post_admin(f)
        if sub == "admin/runners":
            return runners.post_admin_runners(f)
        if sub.startswith("admin/"):
            return post_admin(sub[6:], f)
        if sub == "teams" or sub.startswith("teams/"):
            return post_global_teams(sub, f)
        raise NotFound(T("Page introuvable"))
    kind, name, obj, rest = split_repo_path(path)
    if kind == "ns":
        if obj == "org" and rest:
            return post_org(name, rest, f)
        raise NotFound(T("Page introuvable"))
    repo = obj
    action, _, arg = rest.partition("/")
    if action not in GUEST_POST and acc().repo(name) < READ:
        raise PermissionError(T("Vos droits sur ce dépôt ne permettent pas cette action."))
    if action == "pulls" and arg == "new":
        return post_pull_new(name, repo, f)
    if action == "pull" and "/" in arg:
        num, _, sub = arg.partition("/")
        return post_pull_action(name, repo, pr_number(num), sub, f)
    if action == "branches" and arg == "merged":
        return post_merged_branches(name, repo, form)
    if action == "star" and not arg:
        return post_star(name, f)
    if action == "settings" and not arg:
        return post_settings(name, repo, f)
    if action == "edit" and not arg:
        return post_edit(name, repo, f)
    if action == "wiki" and not arg:
        return post_wiki(name, repo, f)
    if action == "secrets" and not arg:
        return post_secrets(name, repo, f)
    if action == "deps" and not arg:
        return post_deps(name, repo, f)
    if action == "packages" and not arg:
        return packages.post_packages(name, repo, f)
    if action == "fork" and not arg:
        return post_fork(name, repo, f)
    if action == "fork-sync" and not arg:
        return post_fork_sync(name, repo, f)
    if action == "ci" and arg == "plan":
        return post_plan(name, repo, f)
    if action == "ci" and "/" in arg and arg.split("/")[0].isdigit():
        num, _, sub = arg.partition("/")
        return post_ci(name, repo, int(num), sub)
    if action == "releases" and arg in ("new", "edit", "delete"):
        return post_release(name, repo, arg, f)
    if action == "issues" and arg == "new":
        return post_issue_new(name, repo, f)
    if action == "issue" and "/" in arg:
        num, _, sub = arg.partition("/")
        return post_issue_action(name, repo, pr_number(num), sub, f)
    if action == "discussions" and arg == "new":
        return post_discussion_new(name, repo, f)
    if action == "discussion" and "/" in arg:
        num, _, sub = arg.partition("/")
        return post_discussion_action(name, repo, pr_number(num), sub, f)
    raise NotFound(T("Page introuvable"))


def parse_cookies(header):
    out = {}
    for part in (header or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep:
            out[k] = unquote(v)
    return out


class Handler(GitHTTP, packages.PackagesHTTP, runners.RunnersHTTP, BaseHTTPRequestHandler):
    server_version = "gitwebsyno/" + VERSION

    def setup_req(self):
        REQ.ip = self.client_address[0]
        REQ.host = self.headers.get("Host", "")
        REQ.cookies = parse_cookies(self.headers.get("Cookie"))
        REQ.diff = REQ.cookies.get("gws_diff", "")
        REQ.user, REQ.cap, REQ.access = None, 0, None
        REQ.search_q = ""
        accept = self.headers.get("Accept-Language", "")
        REQ.lang, REQ.headers_lang = browser_lang(accept), accept
        try:
            REQ.user = session_user(REQ.cookies.get("gws_session"))
            REQ.cap = 3 if REQ.user else 0
            if not REQ.user and self.headers.get("Authorization") and urlsplit(self.path).path.startswith("/api/"):
                REQ.user, REQ.cap = basic_auth(self.headers.get("Authorization"), REQ.ip)
            if REQ.user:
                REQ.lang = user_lang(REQ.user, accept)
                if accept and not REQ.user.get("lang") and REQ.user.get("browser_lang") != REQ.lang:
                    remember_browser_lang(REQ.user["id"], REQ.lang)
        except sqlite3.Error:
            traceback.print_exc()

    def handle_request(self, fn):
        self.setup_req()
        api = urlsplit(self.path).path.startswith("/api/")
        try:
            status, ctype, body, headers = fn()
        except AuthRequired:
            status, ctype, body, headers = 401, "text/plain; charset=utf-8", T("gitwebsyno : authentification requise.") + "\n", \
                {"WWW-Authenticate": 'Basic realm="gitwebsyno"'}
        except NotFound as ex:
            status, ctype, body, headers = 404, HTML, page_error(404, str(ex)), {}
        except GitError as ex:
            status, ctype, body, headers = 500, HTML, page_error(500, T("Erreur git : {ex}", ex=ex)), {}
        except PermissionError as ex:
            status, ctype, body, headers = 403, HTML, page_error(403, str(ex)), {}
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            status, ctype, body, headers = 500, HTML, page_error(500, T("Erreur interne (voir les logs du conteneur).")), {}
        if api and ctype == HTML and status >= 400:
            msg = re.sub(r"<[^>]+>", " ", body if isinstance(body, str) else "")
            m = re.search(r"<p>(.*?)</p>", body) if isinstance(body, str) else None
            ctype, body = "text/plain; charset=utf-8", f"gitwebsyno : {html.unescape(m.group(1)) if m else msg.strip()}\n"
        if isinstance(body, str):
            body = body.encode("utf-8")
        stream = None
        if hasattr(body, "read"):  # fichier ouvert (Git LFS) : envoyé par morceaux
            stream, body = body, b""
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size if stream else len(body)))
            if "Cache-Control" not in headers:
                self.send_header("Cache-Control", "no-store")
            if ctype == HTML:
                self.send_header("X-Frame-Options", "DENY")
                if "Referrer-Policy" not in headers:
                    self.send_header("Referrer-Policy", "same-origin")
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                if stream:
                    shutil.copyfileobj(stream, self.wfile, 1 << 16)
                else:
                    self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if stream:
                stream.close()
        if len(body) > 256_000:
            body = None
            trim_memory()

    def do_GET(self):
        try:
            remember_host(self.headers.get("Host", ""))
        except sqlite3.Error:
            pass
        if self.try_runner() or self.try_git():
            return
        self.handle_request(lambda: route(self.path))

    def do_PUT(self):
        if self.try_runner() or self.try_lfs() or self.try_packages():
            return
        self.send_error(405)

    def do_DELETE(self):
        if self.try_packages():
            return
        self.send_error(405)

    def do_POST(self):
        if self.try_runner() or self.try_git():
            return
        self.handle_request(self._post)

    def _post(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2_000_000:
            raise PermissionError(T("Requête trop volumineuse."))
        raw = self.rfile.read(length).decode("utf-8", "replace")
        path = urlsplit(self.path).path
        if path.startswith("/api/v1/"):
            # Jeton dans Authorization : pas de risque CSRF. Cookie de session : en-tête X-Gitwebsyno exigé.
            if not self.headers.get("Authorization") and not self.headers.get("X-Gitwebsyno"):
                return 403, "application/json", '{"message": "X-Gitwebsyno header required with a session cookie"}', {}
            return restapi.handle("POST", self.path, raw, self.headers.get("Content-Type", ""))
        form = parse_qs(raw, keep_blank_values=True)
        if path.startswith("/api/"):
            # En-tête personnalisé : un site tiers ne peut pas l'envoyer depuis un navigateur.
            if not self.headers.get("X-Gitwebsyno"):
                raise PermissionError(T("En-tête X-Gitwebsyno manquant."))
            if path in ("/api/push", "/api/secret-scan", "/api/install-hooks"):
                key = self.headers.get("X-Gitwebsyno-Key", "")
                if not (key and hmac.compare_digest(key, hook_secret())) and \
                        not (path == "/api/install-hooks" and REQ.user and REQ.user["is_admin"]):
                    raise PermissionError(T("clé des hooks absente ou invalide : réinstallez les hooks "
                                            "(Paramètres → Hooks Git, ou sudo sh install-hooks.sh)."))
            elif path == "/api/pr" and REQ.user and REQ.cap < 2:
                raise PermissionError(T("Ce jeton est en lecture seule."))
        else:
            # Protection CSRF : le formulaire doit venir de gitwebsyno lui-même.
            origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
            host = self.headers.get("Host", "")
            if self.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and urlsplit(origin).netloc != host):
                raise PermissionError(T("Requête refusée (origine différente)."))
        return route_post(self.path, form)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main():
    print(f"Explorateur Git : http://0.0.0.0:{PORT}  (dépôts : {REPOS_DIR})", flush=True)
    db().close()
    print(f"Base : {os.path.join(DATA_DIR, 'gitwebsyno.db')}", flush=True)
    bootstrap_admin()
    mergequeue.recover()  # avant la CI : elle passe en erreur les tâches interrompues
    ci_recover()
    secrets_recover()
    deps_recover()
    import_recover()
    write_hook_secret_file()
    print(f"{len(find_repos(True))} dépôt(s) trouvé(s), {len(namespaces(True)[0])} organisation(s)", flush=True)
    if not user_count():
        print("Aucun compte : ouvrez /-/setup depuis le réseau local, ou définissez ADMIN_USER et ADMIN_PASSWORD.", flush=True)
    sshd = {"p": ssh_start()}

    def rescan():
        while True:
            time.sleep(60)
            try:
                find_repos(True)
                backup_tick()
                mirrors_tick()
                ci_tick()
                deps_tick()
                trim_memory()
                if sshd["p"] is not None and sshd["p"].poll() is not None:
                    print("SSH intégré arrêté : redémarrage.", flush=True)
                    sshd["p"] = ssh_start()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
    threading.Thread(target=rescan, daemon=True).start()
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


def cli():
    if len(sys.argv) > 2 and sys.argv[1] == "ssh-serve":
        ssh_serve(int(sys.argv[2]) if sys.argv[2].isdigit() else 0)
    elif len(sys.argv) > 1 and sys.argv[1] == "reset-admin":
        set_auto_hooks(False)
        reset_admin(sys.argv[2] if len(sys.argv) > 2 else None)
    else:
        main()
