"""Accès git : SSH (commande forcée) et HTTP(S) (git http-backend)."""
import os
import re
import subprocess
import sys
import tempfile
import traceback
from urllib.parse import parse_qs, unquote, urlsplit

from .i18n import browser_lang, T, user_lang
from .config import GIT_ENV, MAX_PUSH, PORT, REPOS_DIR, REQ, trim_memory
from .db import _db_write, db, now_iso
from .gitrepo import find_repos, set_auto_hooks, fix_ownership, repo_writable
from .accounts import Access, basic_auth, get_user, protected_push_ok, throttled
from .lfs import LFSHTTP, ssh_authenticate


LFS_SSH_RE = re.compile(r"^git-lfs-authenticate +'?(/?[^'\\ ]+?)'? +(download|upload)$")
SSH_CMD_RE = re.compile(r"^(git[ -](?:upload-pack|receive-pack|upload-archive)) +'?(/?[^'\\]+?)'?$")


def ssh_serve(key_id):
    """Commande forcée de chaque clé : vérifie les droits puis lance git upload-pack / receive-pack."""
    set_auto_hooks(False)

    def die(msg):
        sys.stderr.write(f"gitwebsyno : {msg}\n")
        sys.exit(1)

    with db() as con:
        k = con.execute("SELECT * FROM ssh_keys WHERE id=?", (key_id,)).fetchone()
    if not k:
        die(T("clé inconnue."))
    user = get_user(uid=k["user_id"]) if k["user_id"] else None
    if k["user_id"] and not (user and user["active"]):
        die(T("compte désactivé."))
    if user:
        REQ.lang = user_lang(user)
    who = user["username"] if user else T("clé de déploiement « {title} »", title=k["title"])
    cmd = os.environ.get("SSH_ORIGINAL_COMMAND", "").strip()
    if not cmd:
        sys.stderr.write(T("Bonjour {who} ! L'accès SSH à gitwebsyno fonctionne, mais sans shell.", who=who) + "\n")
        sys.exit(0)
    lm = LFS_SSH_RE.fullmatch(cmd)
    if lm:
        cmd = ("git-receive-pack " if lm.group(2) == "upload" else "git-upload-pack ") + lm.group(1)
    m = SSH_CMD_RE.fullmatch(cmd)
    if not m:
        die(T("commande non autorisée (seuls git clone, fetch, pull et push sont acceptés)."))
    service = m.group(1).replace(" ", "-")
    rpath = m.group(2).strip("/")
    if rpath.endswith(".git"):
        rpath = rpath[:-4]
    repos = find_repos(True)
    repo = repos.get(rpath)
    if user:
        lvl = Access(user).repo(rpath) if repo else 0
    else:
        lvl = (2 if k["write"] else 1) if (repo and k["repo"] == rpath) else 0
    if not repo or lvl < 1:  # Invité et Planificateur : pas d'accès au code
        die(T("dépôt introuvable ou accès refusé : {name}", name=rpath))
    write = service == "git-receive-pack"
    if write and lvl < 2:
        die(T("accès en lecture seule à ce dépôt : push refusé."))
    if write and not repo_writable(repo):
        die(T("les dépôts sont montés en lecture seule."))
    with _db_write, db() as con:
        con.execute("UPDATE ssh_keys SET last_used=? WHERE id=?", (now_iso(), key_id))
    if lm:  # git-lfs : jeton d'une heure pour l'API LFS en HTTP(S)
        sys.stdout.write(ssh_authenticate(rpath, lm.group(2), f"u{user['id']}" if user else f"k{key_id}") + "\n")
        sys.exit(0)
    env = dict(GIT_ENV, GWS_PUSHER=user["username"] if user else f"deploy:{k['title']}",
               GWS_HOOK_URL=f"http://127.0.0.1:{PORT}", GWS_INTERNAL="1")
    if write and user and protected_push_ok(Access(user), rpath, repo):
        env["GWS_PROTECTED_PUSH"] = "1"
    if os.environ.get("GIT_PROTOCOL"):
        env["GIT_PROTOCOL"] = os.environ["GIT_PROTOCOL"]
    rc = subprocess.call(["git", service[4:], repo], env=env)
    if write:
        fix_ownership(repo)
    sys.exit(rc)


# --------------------------------------------------------------------------- git en HTTP(S)

GIT_HTTP_RE = re.compile(r"^/(?!-/)(.+?)(?:\.git)?/(info/refs|git-upload-pack|git-receive-pack)$")


class GitHTTP(LFSHTTP):
    """Méthodes du serveur HTTP pour git clone/fetch/push en HTTP(S), et Git LFS."""

    def try_git(self):
        if self.try_lfs():
            return True
        u = urlsplit(self.path)
        m = GIT_HTTP_RE.match(unquote(u.path))
        if not m:
            return False
        try:
            self.serve_git(m.group(1), m.group(2), u.query)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except PermissionError as ex:
            self.git_reply(413, f"gitwebsyno : {ex}")
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self.git_reply(500, "gitwebsyno : " + T("erreur interne (voir les logs du conteneur)."))
            except OSError:
                pass
        self.close_connection = True
        return True

    def git_reply(self, status, text, headers=None):
        body = (text + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_body(self, fh):
        total = 0
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            while True:
                line = self.rfile.readline(1024)
                if not line:
                    raise ConnectionResetError
                size = int(line.split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline(1024).strip():
                        pass
                    return total
                total += size
                if total > MAX_PUSH:
                    raise PermissionError("push trop volumineux (MAX_PUSH_MB).")
                left = size
                while left:
                    b = self.rfile.read(min(left, 1 << 16))
                    if not b:
                        raise ConnectionResetError
                    fh.write(b)
                    left -= len(b)
                self.rfile.readline(8)
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_PUSH:
            raise PermissionError("push trop volumineux (MAX_PUSH_MB).")
        left = n
        while left:
            b = self.rfile.read(min(left, 1 << 16))
            if not b:
                raise ConnectionResetError
            fh.write(b)
            left -= len(b)
        return n

    def serve_git(self, name, sub, query):
        REQ.ip = self.client_address[0]
        REQ.lang = browser_lang(self.headers.get("Accept-Language", ""))
        service = parse_qs(query).get("service", [""])[0] if sub == "info/refs" else sub
        if service not in ("git-upload-pack", "git-receive-pack"):
            return self.git_reply(403, "gitwebsyno : " + T("seul le protocole git « smart HTTP » est pris en charge."))
        if (self.command == "GET") != (sub == "info/refs"):
            return self.git_reply(405, "gitwebsyno : " + T("méthode non autorisée."))
        if throttled(REQ.ip):
            return self.git_reply(429, "gitwebsyno : " + T("trop d'échecs d'authentification, réessayez dans quelques minutes."))
        user, cap = basic_auth(self.headers.get("Authorization"), REQ.ip)
        if not user:
            return self.git_reply(401, "gitwebsyno : " + T("identifiant et mot de passe (ou jeton) requis."),
                                  {"WWW-Authenticate": 'Basic realm="gitwebsyno"'})
        REQ.lang = user_lang(user, self.headers.get("Accept-Language", ""))
        repos = find_repos()
        if name not in repos:
            repos = find_repos(True)
        repo = repos.get(name)
        lvl = min(Access(user).repo(name), cap) if repo else 0
        if lvl < 1:  # Invité et Planificateur : pas d'accès au code
            return self.git_reply(404, "gitwebsyno : " + T("dépôt introuvable ou accès refusé : {name}", name=name))
        write = service == "git-receive-pack"
        if write and lvl < 2:
            return self.git_reply(403, "gitwebsyno : " + T("accès en lecture seule à ce dépôt : push refusé."))
        if write and not repo_writable(repo):
            return self.git_reply(403, "gitwebsyno : " + T("les dépôts sont montés en lecture seule."))
        rel = os.path.relpath(repo, REPOS_DIR).replace(os.sep, "/")
        env = dict(GIT_ENV, GIT_PROJECT_ROOT=REPOS_DIR, GIT_HTTP_EXPORT_ALL="1", PATH_INFO=f"/{rel}/{sub}",
                   REQUEST_METHOD=self.command, QUERY_STRING=query, REMOTE_USER=user["username"], REMOTE_ADDR=REQ.ip,
                   CONTENT_TYPE=self.headers.get("Content-Type", ""), GWS_PUSHER=user["username"],
                   GWS_HOOK_URL=f"http://127.0.0.1:{PORT}", GWS_INTERNAL="1")
        if write and protected_push_ok(Access(user), name, repo):
            env["GWS_PROTECTED_PUSH"] = "1"
        for h, k in (("Git-Protocol", "GIT_PROTOCOL"), ("Content-Encoding", "HTTP_CONTENT_ENCODING")):
            if self.headers.get(h):
                env[k] = self.headers[h]
        with tempfile.TemporaryFile() as body:
            if self.command == "POST":
                if "100-continue" in (self.headers.get("Expect") or "").lower():
                    self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                    self.wfile.flush()
                env["CONTENT_LENGTH"] = str(self.read_body(body))
                body.seek(0)
            p = subprocess.Popen(["git", "http-backend"], stdin=body, stdout=subprocess.PIPE, env=env)
            try:
                status, headers = 200, []
                while True:
                    line = p.stdout.readline()
                    if not line or line in (b"\r\n", b"\n"):
                        break
                    k, _, v = line.decode("latin-1").rstrip("\r\n").partition(":")
                    if k.lower() == "status":
                        status = int(v.strip().split()[0])
                    else:
                        headers.append((k.strip(), v.strip()))
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = p.stdout.read1(1 << 16)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            finally:
                p.stdout.close()
                p.wait()
                if write:
                    fix_ownership(repo)
                trim_memory()
