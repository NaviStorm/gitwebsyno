"""Sauvegarde automatique des dépôts et de la base vers un autre volume du NAS.

Le dossier de destination se règle dans Administration → Sauvegarde ; par défaut BACKUP_DIR (/backup), par exemple
/volume2/sauvegardes/gitwebsyno:/backup dans docker-compose.yml. Chaque sauvegarde est un dossier
gitwebsyno-AAAAMMJJ-HHMMSS/ qui contient :
  data/gitwebsyno.db          copie cohérente de la base (API de sauvegarde de SQLite)
  data/hook-secret, data/ssh/      clé des hooks et clés d'hôte SSH
  repos/<nom>.bundle          chaque dépôt, toutes ses références (git bundle create --all)
  repos/<nom>.lfs/            ses fichiers Git LFS (liens durs vers la sauvegarde précédente quand ils n'ont pas changé)
  repos/<nom>.packages/       ses paquets (même principe)
  repos/<nom>.config          sa configuration (branches protégées, CI…) et repos/<nom>.description
  LISEZMOI.txt                comment restaurer
Les sauvegardes les plus anciennes au-delà du nombre gardé sont supprimées.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import traceback
from datetime import datetime

from .i18n import T
from .config import DATA_DIR, GIT_ENV
from .db import kv_get, kv_set, now_iso
from .lfs import backup_objects
from .packages import backup_files as backup_packages

BACKUP_DIR = os.path.abspath(os.environ.get("BACKUP_DIR", "/backup"))
PREFIX = "gitwebsyno-"
_running = threading.Lock()

README = """Sauvegarde gitwebsyno du {date}

Restaurer un dépôt :
  git clone --mirror repos/NOM.bundle /volume1/git/NOM.git
  cp repos/NOM.config /volume1/git/NOM.git/config            (réglages : branches protégées, CI…)
  cp repos/NOM.description /volume1/git/NOM.git/description
  cp -R repos/NOM.lfs /volume1/git/NOM.git/lfs/objects        (si le dépôt utilise Git LFS)
  cp -R repos/NOM.packages /volume1/git/NOM.git/packages       (si le dépôt a des paquets ; la liste est dans la base)
  puis, dans gitwebsyno : Paramètres du dépôt → Hooks Git → Réinstaller les hooks.

Restaurer la base (comptes, PR, demandes, releases…) : arrêter le conteneur, copier
data/gitwebsyno.db (et data/hook-secret) dans le dossier data de gitwebsyno, puis redémarrer.

Vérifier un bundle : git bundle verify repos/NOM.bundle
"""


def settings():
    try:
        s = json.loads(kv_get("backup", "{}") or "{}")
    except ValueError:
        s = {}
    return {"enabled": bool(s.get("enabled")), "hour": int(s.get("hour", 3)), "keep": int(s.get("keep", 7)),
            "dir": s.get("dir") or BACKUP_DIR}


def backup_dir():
    """Dossier de destination choisi dans Administration → Sauvegarde (BACKUP_DIR par défaut)."""
    return settings()["dir"]


def check_dir(path):
    """Vérifie le chemin saisi ; renvoie (chemin normalisé, None) ou (None, erreur). Vide = BACKUP_DIR."""
    path = (path or "").strip()
    if not path:
        return BACKUP_DIR, None
    if not path.startswith("/") or "\0" in path:
        return None, T("Le dossier de sauvegarde doit être un chemin absolu (commençant par /).")
    path = os.path.normpath(path)
    if path == "/":
        return None, T("Choisissez un dossier, pas la racine /.")
    return path, None


def save_settings(enabled, hour, keep, dest=None):
    kv_set("backup", json.dumps({"enabled": bool(enabled), "hour": max(0, min(23, hour)), "keep": max(1, min(90, keep)),
                                 "dir": dest or BACKUP_DIR}))


def status():
    try:
        return json.loads(kv_get("backup_status", "{}") or "{}")
    except ValueError:
        return {}


def dest_ok():
    """None si le dossier de sauvegarde est utilisable, sinon la raison."""
    bdir = backup_dir()
    if not os.path.isdir(bdir):
        return T("Le dossier {dir} n'existe pas : montez un dossier d'un autre volume dessus (voir le manuel).", dir=bdir)
    if not os.access(bdir, os.W_OK):
        return T("Le dossier {dir} n'est pas accessible en écriture.", dir=bdir)
    try:
        if os.stat(bdir).st_dev == os.stat(DATA_DIR).st_dev and os.path.realpath(bdir).startswith(os.path.realpath(DATA_DIR)):
            return T("Le dossier de sauvegarde est dans le dossier data : choisissez un autre volume.")
    except OSError:
        pass
    return None


def listing():
    """[(nom, taille en octets, date iso)] des sauvegardes, la plus récente d'abord."""
    out = []
    bdir = backup_dir()
    try:
        names = sorted((n for n in os.listdir(bdir) if n.startswith(PREFIX) and not n.endswith(".tmp")), reverse=True)
    except OSError:
        return []
    for n in names:
        p = os.path.join(bdir, n)
        size = 0
        for root, _dirs, files in os.walk(p):
            for f in files:
                try:
                    size += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        try:
            when = datetime.strptime(n[len(PREFIX):], "%Y%m%d-%H%M%S").isoformat()
        except ValueError:
            when = ""
        out.append((n, size, when))
    return out


def _copy_db(dest):
    src = sqlite3.connect(os.path.join(DATA_DIR, "gitwebsyno.db"), timeout=30)
    dst = sqlite3.connect(dest)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()


def run(trigger="auto"):
    """Fait une sauvegarde complète. Renvoie (ok, message). Une seule à la fois."""
    if not _running.acquire(blocking=False):
        return False, T("Une sauvegarde est déjà en cours.")
    t0 = time.time()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = backup_dir()
    final = os.path.join(bdir, PREFIX + stamp)
    tmp = final + ".tmp"
    errors = []
    try:
        why = dest_ok()
        if why:
            raise RuntimeError(why)
        from .gitrepo import find_repos
        os.makedirs(os.path.join(tmp, "data"))
        os.makedirs(os.path.join(tmp, "repos"))
        _copy_db(os.path.join(tmp, "data", "gitwebsyno.db"))
        if os.path.isfile(os.path.join(DATA_DIR, "hook-secret")):
            shutil.copy2(os.path.join(DATA_DIR, "hook-secret"), os.path.join(tmp, "data", "hook-secret"))
        if os.path.isdir(os.path.join(DATA_DIR, "ssh")):
            shutil.copytree(os.path.join(DATA_DIR, "ssh"), os.path.join(tmp, "data", "ssh"))
        repos = find_repos(True)
        prev = listing()
        prev = os.path.join(bdir, prev[0][0], "repos") if prev else None
        for name, path in sorted(repos.items()):
            base = os.path.join(tmp, "repos", name)
            os.makedirs(os.path.dirname(base), exist_ok=True)
            has_refs = subprocess.run(["git", "--git-dir", path, "for-each-ref", "--count=1"], capture_output=True,
                                      env=GIT_ENV, timeout=60).stdout.strip()
            if has_refs:
                p = subprocess.run(["git", "--git-dir", path, "bundle", "create", base + ".bundle", "--all"],
                                   capture_output=True, env=GIT_ENV, timeout=3600)
                if p.returncode != 0:
                    errors.append(f"{name} : {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
            if os.path.isdir(os.path.join(path, "lfs", "objects")):
                try:
                    backup_objects(path, base + ".lfs", os.path.join(prev, name + ".lfs") if prev else None)
                except OSError as ex:
                    errors.append(f"{name} (LFS) : {ex}")
            if os.path.isdir(os.path.join(path, "packages")):
                try:
                    backup_packages(path, base + ".packages", os.path.join(prev, name + ".packages") if prev else None)
                except OSError as ex:
                    errors.append(f"{name} (paquets) : {ex}")
            for extra in ("config", "description"):
                src = os.path.join(path, extra)
                if os.path.isfile(src):
                    shutil.copy2(src, f"{base}.{extra}")
        with open(os.path.join(tmp, "LISEZMOI.txt"), "w", encoding="utf-8") as fh:
            fh.write(README.format(date=datetime.now().strftime("%d/%m/%Y %H:%M")))
        os.rename(tmp, final)
        _prune(settings()["keep"])
        size = sum(s for n, s, _ in listing() if n == PREFIX + stamp)
        ok = not errors
        msg = (T("{n} dépôts sauvegardés", n=len(repos)) if ok else T("Sauvegarde incomplète : {err}", err="; ".join(errors)))
        _set_status(ok, msg, trigger, PREFIX + stamp, size, time.time() - t0)
        return ok, msg
    except Exception as ex:  # noqa: BLE001
        traceback.print_exc()
        shutil.rmtree(tmp, ignore_errors=True)
        msg = str(ex)
        _set_status(False, msg, trigger, "", 0, time.time() - t0)
        _alert(msg)
        return False, msg
    finally:
        _running.release()


def _prune(keep):
    bdir = backup_dir()
    for n, _size, _when in listing()[keep:]:
        shutil.rmtree(os.path.join(bdir, n), ignore_errors=True)
    # Restes d'une sauvegarde interrompue.
    try:
        for n in os.listdir(bdir):
            if n.startswith(PREFIX) and n.endswith(".tmp"):
                shutil.rmtree(os.path.join(bdir, n), ignore_errors=True)
    except OSError:
        pass


def _set_status(ok, msg, trigger, name, size, secs):
    kv_set("backup_status", json.dumps({"ok": ok, "msg": msg, "at": now_iso(), "trigger": trigger, "name": name,
                                        "size": size, "secs": round(secs, 1), "day": datetime.now().strftime("%Y-%m-%d")},
                                       ensure_ascii=False))


def _alert(msg):
    """E-mail aux administrateurs quand une sauvegarde échoue (si l'envoi d'e-mails est configuré)."""
    try:
        from .mail import mail_ready, send_now
        from .db import db
        if not mail_ready():
            return
        with db() as con:
            to = [r["email"] for r in con.execute("SELECT email FROM users WHERE is_admin=1 AND active=1 AND email!=''")]
        if to:
            send_now(to, "gitwebsyno : " + T("échec de la sauvegarde"), T("La sauvegarde automatique a échoué :") + "\n\n" + msg)
    except Exception:  # noqa: BLE001
        traceback.print_exc()


def tick():
    """Appelé chaque minute : lance la sauvegarde du jour à l'heure choisie (heure locale du conteneur, variable TZ)."""
    s = settings()
    if not s["enabled"]:
        return
    now = datetime.now()
    if now.hour != s["hour"]:
        return
    if status().get("day") == now.strftime("%Y-%m-%d") and status().get("trigger") == "auto":
        return
    threading.Thread(target=run, args=("auto",), name="gitwebsyno-backup", daemon=True).start()
