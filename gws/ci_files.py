"""Fichiers produits par la CI : gardés dans DATA_DIR/ci-files/<id>, effacés à leur date d'expiration."""
import hashlib
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from .i18n import T
from .config import DATA_DIR, NotFound
from .db import _db_write, db, now_iso

DIR = os.path.join(DATA_DIR, "ci-files")
MAX_TOTAL = int(os.environ.get("CI_FILES_MAX_MB", "2048") or 2048) * 1024 * 1024  # par tâche
MAX_COUNT = 500


def _path(file_id):
    return os.path.join(DIR, str(int(file_id)))


def valid_path(p):
    return (0 < len(p) <= 500 and not p.startswith("/") and p.isprintable()
            and all(x not in ("", ".", "..") for x in p.split("/")))


def files_of(job_ids):
    job_ids = list(job_ids)
    if not job_ids:
        return []
    with db() as con:
        return [dict(r) for r in con.execute(
            f"SELECT * FROM ci_files WHERE job_id IN ({','.join('?' * len(job_ids))}) ORDER BY job_id, path", job_ids)]


def save(job, path, src, size, executable):
    """Range un fichier lu dans src. ValueError (message à montrer) s'il est refusé."""
    from .ci import keep_days
    from .gitrepo import find_repos
    if not valid_path(path):
        raise ValueError(T("Nom de fichier refusé : {path}", path=path[:200]))
    others = [f for f in files_of([job["id"]]) if f["path"] != path]
    if len(others) >= MAX_COUNT:
        raise ValueError(T("Trop de fichiers produits : {n} au plus par tâche (faites-en une archive).", n=MAX_COUNT))
    if size + sum(f["size"] for f in others) > MAX_TOTAL:
        raise ValueError(T("Fichiers produits trop gros : {n} Mo au plus par tâche (CI_FILES_MAX_MB).", n=MAX_TOTAL >> 20))
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    h = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(dir=DIR, prefix=".up-")
    try:
        with os.fdopen(fd, "wb") as fh:
            left = size
            while left:
                b = src.read(min(left, 1 << 16))
                if not b:
                    raise ConnectionResetError
                h.update(b)
                fh.write(b)
                left -= len(b)
        expires = (datetime.now(timezone.utc) + timedelta(days=keep_days(find_repos()[job["repo"]]))).isoformat(timespec="seconds")
        with _db_write, db() as con:
            old = [r["id"] for r in con.execute("SELECT id FROM ci_files WHERE job_id=? AND path=?", (job["id"], path))]
            con.execute("DELETE FROM ci_files WHERE job_id=? AND path=?", (job["id"], path))
            fid = con.execute("INSERT INTO ci_files(job_id,path,size,sha256,executable,created,expires) VALUES(?,?,?,?,?,?,?)",
                              (job["id"], path, size, h.hexdigest(), int(executable), now_iso(), expires)).lastrowid
            os.replace(tmp, _path(fid))  # avant la validation : une ligne a toujours son fichier
        _unlink([i for i in old if i != fid])
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _unlink(ids):
    for i in ids:
        try:
            os.unlink(_path(i))
        except OSError:
            pass


def place(f, work):
    """Copie un fichier produit à sa place dans une copie du code, sans suivre de lien qui en sortirait."""
    dst = os.path.join(work, f["path"])
    root = os.path.realpath(work)
    if os.path.commonpath([root, os.path.realpath(os.path.dirname(dst))]) != root:
        raise ValueError(T("Nom de fichier refusé : {path}", path=f["path"]))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        os.unlink(dst)
    shutil.copyfile(_path(f["id"]), dst)
    os.chmod(dst, 0o755 if f["executable"] else 0o644)


def open_file(f):
    try:
        return open(_path(f["id"]), "rb")
    except OSError:
        raise NotFound(T("Fichier introuvable")) from None


def download(name, run_id, file_id):
    """Téléchargement depuis la page de l'exécution (droits déjà vérifiés sur le dépôt)."""
    with db() as con:
        r = con.execute("SELECT f.* FROM ci_files f JOIN ci_jobs j ON j.id=f.job_id JOIN ci_runs r ON r.id=j.run_id "
                        "WHERE f.id=? AND r.id=? AND r.repo=?", (file_id, run_id, name)).fetchone()
    if not r:
        raise NotFound(T("Fichier introuvable"))
    return 200, "application/octet-stream", open_file(r), {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(r['path'].rsplit('/', 1)[-1], safe='')}",
        "X-Content-Type-Options": "nosniff"}


def purge():
    """Efface les fichiers expirés, et ceux dont la ligne a disparu (dépôt supprimé)."""
    if not os.path.isdir(DIR):
        return
    with _db_write, db() as con:
        con.execute("DELETE FROM ci_files WHERE expires<?", (now_iso(),))
        known = {str(r["id"]) for r in con.execute("SELECT id FROM ci_files")}
        gone = [n for n in os.listdir(DIR) if n.isdigit() and n not in known]
    _unlink(gone)
