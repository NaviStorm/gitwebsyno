"""Registre de paquets « générique » (comme les Generic packages de GitLab) : des fichiers versionnés par dépôt.

  envoyer      PUT    /api/packages/<dépôt>/generic/<paquet>/<version>/<fichier>   (rôle Développeur)
  télécharger  GET    /api/packages/<dépôt>/generic/<paquet>/<version>/<fichier>   (rôle Rapporteur)
  lister       GET    /api/packages/<dépôt>/generic                                (JSON)
  supprimer    DELETE /api/packages/<dépôt>/generic/<paquet>/<version>[/<fichier>] (rôle Mainteneur)

Les fichiers sont rangés dans le dépôt, packages/generic/<paquet>/<version>/<fichier> : ils suivent ses renommages
et sa suppression. Un fichier publié ne se remplace pas (409) : publiez une nouvelle version.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from urllib.parse import unquote, urlsplit

from .config import e, MAX_PUSH, REQ, url
from .db import _db_write, db, now_iso
from .i18n import T

API_RE = re.compile(r"^/api/packages/(.+?)/generic(?:/([^/]+)/([^/]+)(?:/([^/]+))?)?/?$")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,99}")


def pkg_dir(repo, pkg=None, version=None):
    p = os.path.join(repo, "packages", "generic")
    if pkg:
        p = os.path.join(p, pkg)
    if version:
        p = os.path.join(p, version)
    return p


def valid(*names):
    return all(n and NAME_RE.fullmatch(n) and ".." not in n for n in names)


def files_of(name, pkg=None):
    sql, args = "SELECT * FROM packages WHERE repo=?", [name]
    if pkg:
        sql += " AND name=?"
        args.append(pkg)
    with db() as con:
        return [dict(r) for r in con.execute(sql + " ORDER BY name, created DESC, filename", args)]


def count(name):
    with db() as con:
        return con.execute("SELECT COUNT(DISTINCT name) FROM packages WHERE repo=?", (name,)).fetchone()[0]


def api_url(name, pkg, version, fname):
    from urllib.parse import quote
    return f"/api/packages/{quote(name)}/generic/{quote(pkg)}/{quote(version)}/{quote(fname)}"


def _level(name):
    from .accounts import acc
    return min(acc().repo(name), REQ.cap)


def _repo(name):
    from .gitrepo import find_repos
    return find_repos().get(name) or find_repos(True).get(name)


def _json(status, obj):
    return status, "application/json", json.dumps(obj, ensure_ascii=False), {}


# --------------------------------------------------------------------------- API

def handle_get(path):
    """GET /api/packages/… (compte déjà authentifié). None si l'URL n'est pas pour nous."""
    from .accounts import READ
    m = API_RE.match(path)
    if not m:
        return None
    name, pkg, version, fname = m.groups()
    repo = _repo(name)
    if not repo or _level(name) < READ:
        return _json(404, {"message": T("dépôt introuvable ou accès refusé : {name}", name=name)})
    if not fname:
        rows = [r for r in files_of(name, pkg) if not version or r["version"] == version]
        return _json(200, [{"package": r["name"], "version": r["version"], "file": r["filename"], "size": r["size"],
                            "sha256": r["sha256"], "uploader": r["uploader"], "created": r["created"],
                            "url": api_url(name, r["name"], r["version"], r["filename"])} for r in rows])
    if not valid(pkg, version, fname):
        return _json(404, {"message": T("Fichier introuvable")})
    p = os.path.join(pkg_dir(repo, pkg, version), fname)
    try:
        fh = open(p, "rb")
    except OSError:
        return _json(404, {"message": T("Fichier introuvable")})
    return 200, "application/octet-stream", fh, {"Content-Disposition": f'attachment; filename="{fname}"',
                                                  "X-Content-Type-Options": "nosniff"}


class PackagesHTTP:
    """PUT et DELETE sur /api/packages/… (mélangé au serveur HTTP, qui fournit read_body)."""

    def try_packages(self):
        path = unquote(urlsplit(self.path).path)
        m = API_RE.match(path)
        if not m:
            return False
        self.setup_req()
        try:
            status, ctype, body, headers = self._packages(self.command, *m.groups())
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return True
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            status, ctype, body, headers = _json(500, {"message": T("erreur interne (voir les logs du conteneur).")})
        body = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
        return True

    def _packages(self, method, name, pkg, version, fname):
        from .accounts import audit, MAINTAIN, WRITE
        from .gitrepo import fix_ownership, repo_writable
        if not REQ.user:
            return 401, "application/json", '{"message": "authentication required"}', {"WWW-Authenticate": 'Basic realm="gitwebsyno"'}
        if not self.headers.get("Authorization") and not self.headers.get("X-Gitwebsyno"):
            return _json(403, {"message": "X-Gitwebsyno header required with a session cookie"})
        repo = _repo(name)
        lvl = _level(name) if repo else 0
        if lvl < 1:
            return _json(404, {"message": T("dépôt introuvable ou accès refusé : {name}", name=name)})
        if not valid(pkg, version) or (fname is not None and not valid(fname)):
            return _json(400, {"message": T("Nom de paquet, de version ou de fichier invalide : lettres, chiffres, . _ + - (100 caractères au plus).")})
        if not repo_writable(repo):
            return _json(403, {"message": T("les dépôts sont montés en lecture seule.")})
        if method == "PUT":
            if lvl < WRITE:
                return _json(403, {"message": T("Publier un paquet demande le rôle Développeur.")})
            if not fname:
                return _json(400, {"message": T("Indiquez le nom du fichier à la fin de l’URL.")})
            d = pkg_dir(repo, pkg, version)
            dst = os.path.join(d, fname)
            if os.path.exists(dst):
                return _json(409, {"message": T("Ce fichier existe déjà dans cette version : publiez une nouvelle version.")})
            if "100-continue" in (self.headers.get("Expect") or "").lower():
                self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                self.wfile.flush()
            os.makedirs(d, exist_ok=True)
            h = hashlib.sha256()
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".up-")
            try:
                with os.fdopen(fd, "wb") as fh:
                    class Tee:
                        def write(self, b):
                            h.update(b)
                            fh.write(b)
                    try:
                        size = self.read_body(Tee())
                    except PermissionError as ex:
                        return _json(413, {"message": str(ex)})
                try:
                    with _db_write, db() as con:
                        con.execute("INSERT INTO packages(repo,name,version,filename,size,sha256,uploader,created) "
                                    "VALUES(?,?,?,?,?,?,?,?)", (name, pkg, version, fname, size, h.hexdigest(),
                                                                 REQ.user["username"], now_iso()))
                        audit(con, "a publié {file} dans le paquet {pkg} {version} de {repo}", repo=name, file=fname,
                              pkg=pkg, version=version)
                except sqlite3.IntegrityError:
                    return _json(409, {"message": T("Ce fichier existe déjà dans cette version : publiez une nouvelle version.")})
                os.replace(tmp, dst)
                tmp = None
            finally:
                if tmp and os.path.exists(tmp):
                    os.unlink(tmp)
            fix_ownership(repo)
            return _json(201, {"package": pkg, "version": version, "file": fname, "size": size, "sha256": h.hexdigest(),
                               "url": api_url(name, pkg, version, fname)})
        if method == "DELETE":
            if lvl < MAINTAIN:
                return _json(403, {"message": T("Supprimer un paquet demande le rôle Mainteneur.")})
            n = delete(name, repo, pkg, version, fname)
            if not n:
                return _json(404, {"message": T("Fichier introuvable")})
            return _json(200, {"deleted": n})
        return _json(405, {"message": T("méthode non autorisée.")})


def delete(name, repo, pkg, version, fname=None):
    """Supprime un fichier ou toute une version. Renvoie le nombre de fichiers supprimés."""
    from .accounts import audit
    rows = [r for r in files_of(name, pkg) if r["version"] == version and (fname is None or r["filename"] == fname)]
    if not rows:
        return 0
    with _db_write, db() as con:
        for r in rows:
            con.execute("DELETE FROM packages WHERE id=?", (r["id"],))
        audit(con, "a supprimé {what} du paquet {pkg} {version} de {repo}", repo=name, pkg=pkg, version=version,
              what=fname or {"t": "tous les fichiers"})
    d = pkg_dir(repo, pkg, version)
    for r in rows:
        try:
            os.unlink(os.path.join(d, r["filename"]))
        except OSError:
            pass
    for p in (d, pkg_dir(repo, pkg)):
        try:
            os.rmdir(p)
        except OSError:
            pass
    return len(rows)


def backup_files(src_repo, dst_dir, prev_dir=None):
    """Sauvegarde de packages/ : liens durs vers la sauvegarde précédente pour les fichiers inchangés."""
    base = os.path.join(src_repo, "packages")
    n = 0
    for d, _dirs, files in os.walk(base):
        for f in files:
            if f.startswith(".up-"):
                continue
            rel = os.path.relpath(os.path.join(d, f), base)
            dst = os.path.join(dst_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            old = os.path.join(prev_dir, rel) if prev_dir else ""
            src = os.path.join(d, f)
            try:
                if old and os.path.isfile(old) and os.path.getsize(old) == os.path.getsize(src):
                    os.link(old, dst)
                else:
                    shutil.copy2(src, dst)
            except OSError:
                shutil.copy2(src, dst)
            n += 1
    return n


# --------------------------------------------------------------------------- interface

def link(name):
    n = count(name)
    return (f'<a class="muted" href="{url(name, "packages")}">📦 <b>{n}</b> {T("paquets") if n > 1 else T("paquet")}</a>'
            if n else "")


def page_packages(name, repo, q):
    from .accounts import acc, MAINTAIN, need_repo
    from .config import HTTP_CLONE_URL
    from .db import public_url
    from .web import flash_from, human_size, mini_form, page, repo_header, when
    need_repo(name, 1)
    can_del = acc().repo(name) >= MAINTAIN
    rows = files_of(name)
    groups = {}
    for r in rows:
        groups.setdefault(r["name"], {}).setdefault(r["version"], []).append(r)
    act = url(name, "packages")
    body = flash_from(q) + f'<div class="bar"><h2 style="margin:0">{T("Paquets")} <span class="count">{len(groups)}</span></h2></div>'
    for pkg, versions in groups.items():
        inner = ""
        for version, files in versions.items():
            flist = "".join(
                f'<div class="small"><a class="mono" href="{e(api_url(name, pkg, version, f["filename"]))}">{e(f["filename"])}</a> '
                f'<span class="muted">· {human_size(f["size"])} · sha256 <span class="mono" title="{f["sha256"]}">{f["sha256"][:12]}…</span>'
                f' · {e(f["uploader"])} · {when(f["created"])}</span></div>' for f in files)
            btn = mini_form(act, {"do": "delete", "pkg": pkg, "version": version}, "", T("Supprimer"), "btn small red",
                            T("Supprimer la version {version} de {pkg} ?", version=version, pkg=pkg)) if can_del else ""
            inner += (f'<tr><td class="n" style="vertical-align:top;width:9em"><b class="mono">{e(version)}</b></td>'
                      f'<td>{flist}</td><td class="right" style="vertical-align:top">{btn}</td></tr>')
        body += (f'<div class="box"><div class="boxhead"><b>📦 {e(pkg)}</b> <span class="muted small">'
                 f'{T("{n} versions", n=len(versions)) if len(versions) > 1 else T("1 version")}</span></div>'
                 f'<table class="list"><tbody>{inner}</tbody></table></div>')
    if not groups:
        body += f'<div class="box empty">{T("Aucun paquet publié dans ce dépôt.")}</div>'
    base = (HTTP_CLONE_URL or public_url()).rstrip("/")
    ex = api_url(name, "mon-outil", "1.0.0", "mon-outil-linux.tar.gz")
    body += (f'<div class="box"><div class="boxhead"><b>{T("Publier un paquet")}</b></div><div class="pad">'
             f'<p class="muted small">{T("Avec un jeton d’accès en écriture (Mon compte → Jetons) et le rôle Développeur :")}</p>'
             f'<pre class="mono small">curl --user {e(REQ.user["username"] if REQ.user else "moi")}:JETON --upload-file mon-outil-linux.tar.gz \\\n'
             f'  {e(base + ex)}\n\ncurl --user {e(REQ.user["username"] if REQ.user else "moi")}:JETON -O \\\n  {e(base + ex)}</pre>'
             f'<p class="muted small">{T("Une version publiée ne se modifie pas : un fichier déjà présent est refusé. Les noms acceptent lettres, chiffres, . _ + -.")}</p>'
             f'</div></div>')
    return page(f"{T('Paquets')} · {name}", body, repo_header(name, "code"))


def post_packages(name, repo, f):
    from .accounts import MAINTAIN, need_repo
    from .config import redirect
    from urllib.parse import urlencode
    need_repo(name, MAINTAIN)
    back = url(name, "packages")
    if f.get("do") == "delete" and valid(f.get("pkg", ""), f.get("version", "")):
        n = delete(name, repo, f["pkg"], f["version"])
        if n:
            return redirect(back + "?" + urlencode({"msg": T("Version {version} de {pkg} supprimée.", version=f["version"], pkg=f["pkg"])}))
    return redirect(back + "?" + urlencode({"err": T("Version introuvable.")}))
