"""Git LFS : API « batch », transfert « basic », verrous, et git-lfs-authenticate par SSH.

Les fichiers sont rangés dans le dépôt lui-même, lfs/objects/aa/bb/<sha256> (même disposition que git-lfs en local) :
ils suivent les renommages, les suppressions et les forks du dépôt. git les ignore.
Spécification : https://github.com/git-lfs/git-lfs/blob/main/docs/api/
"""
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from urllib.parse import parse_qs, unquote, urlsplit

from .config import HTTP_CLONE_URL, MAX_PUSH, PUBLIC_URL, REQ
from .db import _db_write, db, hook_secret, now_iso, public_url
from .i18n import T, browser_lang, user_lang

LFS_RE = re.compile(r"^/(?!-/)(.+?)(?:\.git)?/info/lfs/(objects/batch|objects/[0-9a-f]{64}|verify|locks|locks/verify|"
                    r"locks/\d+/unlock)$")
OID_RE = re.compile(r"[0-9a-f]{64}")
POINTER_RE = re.compile(rb"version https://git-lfs\.github\.com/spec/v1\n(?:[a-z0-9.\-]+ [^\n]*\n)*?"
                        rb"oid sha256:([0-9a-f]{64})\n(?:[a-z0-9.\-]+ [^\n]*\n)*?size (\d+)\n")
JSON = "application/vnd.git-lfs+json"
TOKEN_TTL = 3600


# --------------------------------------------------------------------------- stockage

def obj_path(repo, oid):
    return os.path.join(repo, "lfs", "objects", oid[:2], oid[2:4], oid)


def has_obj(repo, oid, size=None):
    try:
        st = os.stat(obj_path(repo, oid))
    except OSError:
        return False
    return size is None or st.st_size == size


def parse_pointer(data):
    """Contenu d'un fichier pointeur LFS (moins de 1 Kio) → (oid, taille), sinon None."""
    if not data or len(data) > 1024 or not data.startswith(b"version https://git-lfs"):
        return None
    m = POINTER_RE.match(data)
    return (m.group(1).decode(), int(m.group(2))) if m else None


def usage(repo):
    n = size = 0
    base = os.path.join(repo, "lfs", "objects")
    for d, _dirs, files in os.walk(base):
        for f in files:
            if OID_RE.fullmatch(f):
                n += 1
                try:
                    size += os.path.getsize(os.path.join(d, f))
                except OSError:
                    pass
    return n, size


def copy_objects(src_repo, dst_repo):
    """Fork : les objets LFS du parent sont liés (ou copiés) dans le nouveau dépôt."""
    base = os.path.join(src_repo, "lfs", "objects")
    for d, _dirs, files in os.walk(base):
        for f in files:
            if not OID_RE.fullmatch(f):
                continue
            dst = obj_path(dst_repo, f)
            if os.path.exists(dst):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.link(os.path.join(d, f), dst)
            except OSError:
                shutil.copy2(os.path.join(d, f), dst)


def backup_objects(src_repo, dst_dir, prev_dir=None):
    """Sauvegarde : copie lfs/objects ; un objet déjà présent dans la sauvegarde précédente y est lié (lien dur),
    puisqu'un objet LFS ne change jamais. Renvoie le nombre d'objets."""
    n = 0
    base = os.path.join(src_repo, "lfs", "objects")
    for d, _dirs, files in os.walk(base):
        for f in files:
            if not OID_RE.fullmatch(f):
                continue
            rel = os.path.join(f[:2], f[2:4], f)
            dst = os.path.join(dst_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            old = os.path.join(prev_dir, rel) if prev_dir else ""
            try:
                if old and os.path.isfile(old):
                    os.link(old, dst)
                else:
                    shutil.copy2(os.path.join(d, f), dst)
            except OSError:
                shutil.copy2(os.path.join(d, f), dst)
            n += 1
    return n


# --------------------------------------------------------------------------- jetons courts (git-lfs-authenticate)

def _sign(payload):
    return hmac.new(hook_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_token(subject, name, op, ttl=TOKEN_TTL):
    """subject : « u<id> » (compte) ou « k<id> » (clé de déploiement)."""
    exp = int(time.time()) + ttl
    payload = f"{subject}|{name}|{op}|{exp}"
    return "gwslfs." + payload + "|" + _sign(payload)


def check_token(tok, name):
    """Renvoie (subject, op) si le jeton est valide pour ce dépôt, sinon None."""
    if not tok.startswith("gwslfs."):
        return None
    payload, _, sig = tok[7:].rpartition("|")
    parts = payload.split("|")
    if len(parts) != 4 or not hmac.compare_digest(sig, _sign(payload)):
        return None
    subject, tname, op, exp = parts
    if tname != name or not exp.isdigit() or int(exp) < time.time():
        return None
    return subject, op


def base_url(headers=None):
    """Début des URL renvoyées au client git-lfs."""
    if headers is not None and headers.get("Host"):
        host = headers["Host"]
        proto = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto not in ("http", "https"):
            proto = "http"
            for u in (HTTP_CLONE_URL, PUBLIC_URL):
                if u and urlsplit(u).netloc == host:
                    proto = urlsplit(u).scheme or "http"
                    break
        return f"{proto}://{host}"
    return (HTTP_CLONE_URL or public_url()).rstrip("/")


def ssh_authenticate(name, op, subject):
    """Réponse JSON de « git-lfs-authenticate <dépôt> download|upload » par SSH."""
    tok = make_token(subject, name, "upload" if op == "upload" else "download")
    return json.dumps({"href": f"{base_url()}/{name}.git/info/lfs", "header": {"Authorization": "Bearer " + tok},
                       "expires_in": TOKEN_TTL - 60})


# --------------------------------------------------------------------------- verrous

def _lock_json(r):
    return {"id": str(r["id"]), "path": r["path"], "locked_at": r["locked_at"], "owner": {"name": r["username"]}}


def locks_of(name, path=None, lid=None):
    sql = ("SELECT l.*, COALESCE(u.username, '?') AS username FROM lfs_locks l LEFT JOIN users u ON u.id=l.user_id "
           "WHERE l.repo=?")
    args = [name]
    if path:
        sql += " AND l.path=?"
        args.append(path)
    if lid:
        sql += " AND l.id=?"
        args.append(lid)
    with db() as con:
        return [dict(r) for r in con.execute(sql + " ORDER BY l.path", args)]


def unlock(name, lid, user, force):
    """Supprime un verrou. Renvoie (verrou, erreur, statut HTTP)."""
    from .accounts import audit
    rows = locks_of(name, lid=lid)
    if not rows:
        return None, T("Verrou introuvable."), 404
    r = rows[0]
    if r["user_id"] != user["id"] and not force:
        return None, T("Ce fichier est verrouillé par {user} : déverrouillage forcé nécessaire.", user=r["username"]), 403
    with _db_write, db() as con:
        con.execute("DELETE FROM lfs_locks WHERE id=?", (lid,))
        if r["user_id"] != user["id"]:
            audit(con, "a forcé le déverrouillage de {path} ({user}) dans {repo}", repo=name, path=r["path"],
                  user=r["username"])
    return r, None, 200


# --------------------------------------------------------------------------- serveur HTTP

class LFSHTTP:
    """Méthodes du serveur HTTP pour l'API Git LFS (mélangées à GitHTTP)."""

    def try_lfs(self):
        u = urlsplit(self.path)
        m = LFS_RE.match(unquote(u.path))
        if not m:
            return False
        try:
            self.serve_lfs(m.group(1), m.group(2), u.query)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            try:
                self.lfs_reply(500, {"message": T("erreur interne (voir les logs du conteneur).")})
            except OSError:
                pass
        self.close_connection = True
        return True

    def lfs_reply(self, status, obj, headers=None):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", JSON)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _lfs_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            raise ValueError("too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def _lfs_auth(self, name, repo):
        """→ (utilisateur ou None, sujet, niveau). Niveau 0 : pas d'accès."""
        from .accounts import Access, basic_auth, get_user
        hdr = (self.headers.get("Authorization") or "").strip()
        scheme, _, val = hdr.partition(" ")
        if scheme.lower() == "bearer" and val.startswith("gwslfs."):
            ok = check_token(val.strip(), name)
            if not ok:
                return None, None, -1
            subject, op = ok
            cap = 3 if op == "upload" else 1
            if subject.startswith("u"):
                u = get_user(uid=int(subject[1:]))
                if not (u and u["active"]):
                    return None, None, -1
                return u, subject, min(Access(u).repo(name), cap) if repo else 0
            with db() as con:
                k = con.execute("SELECT * FROM ssh_keys WHERE id=?", (int(subject[1:]),)).fetchone()
            if not k or k["repo"] != name:
                return None, None, -1
            return None, subject, min(2 if k["write"] else 1, cap)
        user, cap = basic_auth(hdr, REQ.ip)
        if not user:
            return None, None, -1
        return user, f"u{user['id']}", min(Access(user).repo(name), cap) if repo else 0

    def serve_lfs(self, name, sub, query):
        from .accounts import MAINTAIN, throttled
        from .gitrepo import find_repos, repo_writable
        REQ.ip = self.client_address[0]
        REQ.lang = browser_lang(self.headers.get("Accept-Language", ""))
        if throttled(REQ.ip):
            return self.lfs_reply(429, {"message": T("trop d'échecs d'authentification, réessayez dans quelques minutes.")})
        repos = find_repos()
        if name not in repos:
            repos = find_repos(True)
        repo = repos.get(name)
        user, subject, lvl = self._lfs_auth(name, repo)
        if lvl < 0:
            return self.lfs_reply(401, {"message": T("identifiant et mot de passe (ou jeton) requis.")},
                                  {"WWW-Authenticate": 'Basic realm="gitwebsyno"', "LFS-Authenticate": 'Basic realm="gitwebsyno"'})
        if user:
            REQ.lang = user_lang(user, self.headers.get("Accept-Language", ""))
        if lvl < 1:
            return self.lfs_reply(404, {"message": T("dépôt introuvable ou accès refusé : {name}", name=name)})
        auth = {"Authorization": self.headers["Authorization"]}
        href = f"{base_url(self.headers)}/{name}.git/info/lfs"

        def need_write():
            if lvl < 2:
                return self.lfs_reply(403, {"message": T("accès en lecture seule à ce dépôt : push refusé.")}) or True
            if not repo_writable(repo):
                return self.lfs_reply(403, {"message": T("les dépôts sont montés en lecture seule.")}) or True
            return False

        if sub.startswith("objects/") and sub != "objects/batch":
            oid = sub[8:]
            if self.command == "GET":
                return self._lfs_send(repo, oid)
            if self.command == "PUT":
                return need_write() or self._lfs_receive(repo, oid)
            return self.lfs_reply(405, {"message": T("méthode non autorisée.")})
        if sub == "locks" and self.command == "GET":
            q = parse_qs(query)
            path, lid = q.get("path", [""])[0], q.get("id", [""])[0]
            rows = locks_of(name, path=path or None, lid=int(lid) if lid.isdigit() else None)
            return self.lfs_reply(200, {"locks": [_lock_json(r) for r in rows]})
        if self.command != "POST":
            return self.lfs_reply(405, {"message": T("méthode non autorisée.")})
        try:
            req = self._lfs_json()
        except ValueError:
            return self.lfs_reply(422, {"message": "invalid JSON"})
        if not isinstance(req, dict):
            return self.lfs_reply(422, {"message": "invalid JSON"})
        if sub == "objects/batch":
            return self._lfs_batch(name, repo, req, lvl, href, auth, need_write)
        if sub == "verify":
            oid, size = str(req.get("oid", "")), req.get("size")
            if OID_RE.fullmatch(oid) and isinstance(size, int) and has_obj(repo, oid, size):
                return self.lfs_reply(200, {})
            return self.lfs_reply(404, {"message": T("Objet LFS absent ou de taille différente.")})
        # Verrous : réservés à ceux qui peuvent pousser.
        if lvl < 2 or not user:
            return self.lfs_reply(403, {"message": T("accès en lecture seule à ce dépôt : push refusé.")})
        if sub == "locks":
            path = str(req.get("path") or "").strip().lstrip("/")
            if not path or len(path) > 1024 or "\0" in path:
                return self.lfs_reply(422, {"message": T("Chemin invalide.")})
            with _db_write, db() as con:
                try:
                    con.execute("INSERT INTO lfs_locks(repo,path,user_id,locked_at) VALUES(?,?,?,?)",
                                (name, path, user["id"], now_iso()))
                    created = True
                except sqlite3.IntegrityError:  # verrou déjà posé (contrainte UNIQUE)
                    created = False
            row = locks_of(name, path=path)[0]
            if not created:
                return self.lfs_reply(409, {"lock": _lock_json(row), "message": T("Ce fichier est déjà verrouillé par {user}.",
                                                                                   user=row["username"])})
            return self.lfs_reply(201, {"lock": _lock_json(row)})
        if sub == "locks/verify":
            ours, theirs = [], []
            for r in locks_of(name):
                (ours if r["user_id"] == user["id"] else theirs).append(_lock_json(r))
            return self.lfs_reply(200, {"ours": ours, "theirs": theirs})
        lid = int(sub.split("/")[1])
        force = bool(req.get("force"))
        if force and lvl < MAINTAIN:
            return self.lfs_reply(403, {"message": T("Seul un mainteneur peut forcer le déverrouillage.")})
        r, err, code = unlock(name, lid, user, force)
        if err:
            return self.lfs_reply(code, {"message": err})
        return self.lfs_reply(200, {"lock": _lock_json(r)})

    def _lfs_batch(self, name, repo, req, lvl, href, auth, need_write):
        op = req.get("operation")
        objs = req.get("objects")
        if op not in ("download", "upload") or not isinstance(objs, list) or len(objs) > 1000:
            return self.lfs_reply(422, {"message": "invalid batch request"})
        transfers = req.get("transfers") or ["basic"]
        if "basic" not in transfers:
            return self.lfs_reply(422, {"message": "only the basic transfer adapter is supported"})
        if op == "upload" and need_write():
            return None
        out = []
        for o in objs:
            oid = str((o or {}).get("oid", "")) if isinstance(o, dict) else ""
            size = o.get("size") if isinstance(o, dict) else None
            if not OID_RE.fullmatch(oid) or not isinstance(size, int) or size < 0:
                out.append({"oid": oid, "size": size, "error": {"code": 422, "message": "invalid object"}})
                continue
            item = {"oid": oid, "size": size, "authenticated": True}
            if op == "download":
                if has_obj(repo, oid, size):
                    item["actions"] = {"download": {"href": f"{href}/objects/{oid}", "header": auth, "expires_in": 3600}}
                else:
                    item["error"] = {"code": 404, "message": T("Objet LFS absent du serveur.")}
            elif size > MAX_PUSH:
                item["error"] = {"code": 422, "message": T("Fichier trop volumineux (MAX_PUSH_MB).")}
            elif not has_obj(repo, oid, size):
                item["actions"] = {"upload": {"href": f"{href}/objects/{oid}", "header": auth, "expires_in": 3600},
                                   "verify": {"href": f"{href}/verify", "header": auth, "expires_in": 3600}}
            out.append(item)
        return self.lfs_reply(200, {"transfer": "basic", "objects": out, "hash_algo": "sha256"})

    def _lfs_send(self, repo, oid):
        p = obj_path(repo, oid)
        try:
            fh = open(p, "rb")
        except OSError:
            return self.lfs_reply(404, {"message": T("Objet LFS absent du serveur.")})
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.fstat(fh.fileno()).st_size))
            self.end_headers()
            shutil.copyfileobj(fh, self.wfile, 1 << 16)
        return None

    def _lfs_receive(self, repo, oid):
        from .gitrepo import fix_ownership
        if "100-continue" in (self.headers.get("Expect") or "").lower():
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            self.wfile.flush()
        tmpdir = os.path.join(repo, "lfs", "tmp")
        os.makedirs(tmpdir, exist_ok=True)
        h = hashlib.sha256()
        fd, tmp = tempfile.mkstemp(dir=tmpdir)
        try:
            with os.fdopen(fd, "wb") as fh:
                class Tee:
                    def write(self, b):
                        h.update(b)
                        fh.write(b)
                try:
                    self.read_body(Tee())
                except PermissionError as ex:
                    return self.lfs_reply(413, {"message": str(ex)})
            if h.hexdigest() != oid:
                return self.lfs_reply(422, {"message": T("Le contenu ne correspond pas à l’empreinte annoncée.")})
            dst = obj_path(repo, oid)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(tmp, dst)
            tmp = None
            fix_ownership(repo)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)


# --------------------------------------------------------------------------- interface web

def settings_box(name, repo, act):
    from .config import e
    from .web import human_size, mini_form, when
    n, size = usage(repo)
    rows = ""
    for r in locks_of(name):
        btn = mini_form(act, {"section": "lfs", "do": "unlock", "id": r["id"]}, "", T("Déverrouiller"), "btn small red",
                        T("Déverrouiller {path} ?", path=r["path"]))
        rows += (f'<tr><td class="n"><span class="mono">{e(r["path"])}</span> <span class="muted small">· '
                 f'{e(r["username"])} · {when(r["locked_at"])}</span></td><td class="right">{btn}</td></tr>')
    locks = (f'<table class="list"><tbody>{rows}</tbody></table>' if rows
             else f'<p class="muted small">{T("Aucun fichier verrouillé.")}</p>')
    return (f'<div class="box setting" id="lfs"><div class="boxhead"><b>Git LFS</b> <span class="muted small">'
            f'{T("(gros fichiers stockés à part : vidéos, images, archives…)")}</span></div><div class="pad">'
            f'<p>{T("{n} fichiers LFS sur le serveur, {size}.", n=n, size=human_size(size)) if n else T("Aucun fichier LFS sur le serveur pour l’instant.")}</p>'
            f'<p class="muted small">{T("Sur votre poste : git lfs install, puis git lfs track \"*.psd\" et git add .gitattributes. Les fichiers suivis sont envoyés à gitwebsyno au push, en HTTPS comme en SSH.")}</p>'
            f'<label class="lbl">{T("Fichiers verrouillés")}</label>{locks}</div></div>')


def post_settings(name, f, done):
    if f.get("do") != "unlock" or not str(f.get("id", "")).isdigit():
        return done(err=T("Action inconnue."))
    r, err, _code = unlock(name, int(f["id"]), REQ.user, True)
    if err:
        return done(err=err)
    return done(T("{path} déverrouillé.", path=r["path"]))


def blob_info(repo, spec, size):
    """Pour la page d'un fichier : (oid, taille réelle, présent) si le blob est un pointeur LFS."""
    if size > 1024:
        return None
    from .gitrepo import git
    p = parse_pointer(git(repo, "cat-file", "blob", spec, binary=True))
    if not p:
        return None
    return p[0], p[1], has_obj(repo, p[0], p[1])
