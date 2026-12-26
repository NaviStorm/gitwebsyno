"""Exécuteurs de CI : programmes installés sur d'autres machines (tools/gitwebsyno-runner), qui viennent chercher du travail.

API de l'exécuteur, sous /api/ci/, avec son jeton (Authorization: Bearer gwr_…) :
  GET  whoami                      vérifie le jeton
  POST claim                       prend une tâche : {"job": {...}} ou {"job": null}
  GET  jobs/<id>/source            code du commit (tar.gz)
  GET  jobs/<id>/files/<fichier>   fichier produit par une tâche « après »
  POST jobs/<id>/log?offset=N      suite du journal (vide : signe de vie)
  PUT  jobs/<id>/files?path=…&x=1  fichier produit
  POST jobs/<id>/finish            {"exit_code", "timeout", "error"}
409 : la tâche n'est plus à cet exécuteur (annulée, abandonnée) ; il l'arrête.

Un exécuteur ne reçoit que les tâches des dépôts choisis par un administrateur, et n'a accès au code que de la tâche
en cours.
"""
import json
import os
import re
import secrets
import sqlite3
import subprocess
import tempfile
import traceback
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .i18n import T
from .config import e, GIT_ENV, HTML, NotFound, redirect, REQ, url
from .db import _db_write, db, now_iso, public_url, sha256
from .gitrepo import find_repos, is_archived
from . import ci, ci_files, ci_secrets
from .ci_config import LABEL_ALIASES, labels, NAS

ONLINE = 90  # secondes
TOOL_URL = "/-/tools/gitwebsyno-runner"


def _row(r, repos=()):
    d = dict(r)
    d["repos"] = set(repos)
    system, _, arch = d["system"].partition(" ")
    auto = [LABEL_ALIASES.get(w.lower(), w.lower()) for w in (system, arch) if w]
    d["auto"] = auto
    d["all"] = set(auto) | set(labels(d["labels"])) | {d["name"].lower()}
    try:
        d["online"] = (datetime.now(timezone.utc) - datetime.fromisoformat(d["last_seen"])).total_seconds() < ONLINE
    except (TypeError, ValueError):
        d["online"] = False
    return d


def runners():
    with db() as con:
        repos = {}
        for r in con.execute("SELECT runner_id, repo FROM ci_runner_repos"):
            repos.setdefault(r["runner_id"], []).append(r["repo"])
        return [_row(r, repos.get(r["id"], ())) for r in con.execute("SELECT * FROM ci_runners ORDER BY name")]


def waiting_for(name, machine):
    """Pourquoi une tâche en attente ne démarre pas, en une phrase."""
    want = set(machine.split(", "))
    fit = [r for r in runners() if name in r["repos"] and want <= r["all"]]
    if not fit:
        return T("Aucun exécuteur « {machine} » n'est ouvert à ce dépôt (Paramètres → Exécuteurs de CI, par un administrateur).", machine=machine)
    if not any(r["online"] for r in fit):
        return T("En attente de l'exécuteur {names}, qui n'est pas connecté.", names=", ".join(f"« {r['name']} »" for r in fit))
    return T("En attente d'un exécuteur « {machine} » libre.", machine=machine)


def _token():
    return "gwr_" + secrets.token_urlsafe(32)


# --------------------------------------------------------------------------- API

class RunnersHTTP:
    """Requêtes /api/ci/… (mélangé au serveur HTTP, qui fournit rfile et wfile)."""

    def try_runner(self):
        u = urlsplit(self.path)
        if not u.path.startswith("/api/ci/"):
            return False
        REQ.user, REQ.lang, REQ.ip = None, "fr", self.client_address[0]
        self.close_connection = True
        try:
            status, body = self._runner(self.command, unquote(u.path)[8:], {k: v[0] for k, v in parse_qs(u.query).items()})
        except (BrokenPipeError, ConnectionResetError):
            return True
        except NotFound as ex:
            status, body = 404, {"message": str(ex)}
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            status, body = 500, {"message": T("erreur interne (voir les logs du conteneur).")}
        is_file = hasattr(body, "read")
        raw = None if is_file else json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream" if is_file else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(os.fstat(body.fileno()).st_size if is_file else len(raw)))
            self.end_headers()
            if is_file:
                while chunk := body.read(1 << 16):
                    self.wfile.write(chunk)
            else:
                self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if is_file:
                body.close()
        return True

    def _small_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if 0 <= n <= 2_000_000 else None

    def _runner(self, method, path, q):
        # Le corps d'un envoi refusé est lu quand il est petit : sinon l'exécuteur verrait une coupure, pas la réponse.
        body = self._small_body() if method == "POST" else b""
        scheme, _, tok = (self.headers.get("Authorization") or "").partition(" ")
        r = None
        if scheme.lower() == "bearer" and tok.startswith("gwr_"):
            with db() as con:
                r = con.execute("SELECT * FROM ci_runners WHERE token=?", (sha256(tok.strip()),)).fetchone()
                repos = [x["repo"] for x in con.execute("SELECT repo FROM ci_runner_repos WHERE runner_id=?", (r["id"],))] if r else []
        if not r:
            return 401, {"message": T("jeton d'exécuteur inconnu ou remplacé")}
        if body is None:
            return 413, {"message": T("Requête trop volumineuse.")}
        r = _row(r, repos)
        self._touch(r)
        if (method, path) == ("GET", "whoami"):
            return 200, {"name": r["name"]}
        if (method, path) == ("POST", "claim"):
            return 200, {"job": self._claim(r, json.loads(body or b"{}"))}
        m = re.fullmatch(r"jobs/(\d+)/(source|log|finish|files)(?:/(\d+))?", path)
        job = ci.job_get(int(m.group(1))) if m else None
        if not job or job["runner_id"] != r["id"]:
            return 404, {"message": T("tâche introuvable")}
        if job["state"] != "running":
            return 409, {"message": T("cette tâche n'est plus en cours")}
        what = (method, m.group(2), bool(m.group(3)))
        if what == ("GET", "source", False):
            return 200, _source(job)
        if what == ("GET", "files", True):
            f = next((f for f in ci.inputs(job) if f["id"] == int(m.group(3))), None)
            return (200, ci_files.open_file(f)) if f else (404, {"message": T("Fichier introuvable")})
        if what == ("POST", "log", False):
            ok = ci.append_log(job["id"], body.decode("utf-8", "replace"), int(q.get("offset", 0)), len(body))
            return (200, {}) if ok else (409, {"message": T("cette tâche n'est plus en cours")})
        if what == ("PUT", "files", False):
            size = int(self.headers.get("Content-Length") or -1)
            if size < 0:
                return 411, {"message": "Content-Length"}
            try:
                ci_files.save(job, q.get("path", ""), self.rfile, size, q.get("x") == "1")
            except ValueError as ex:
                return 422, {"message": str(ex)}
            return 201, {}
        if what == ("POST", "finish", False):
            res = json.loads(body or b"{}")
            rc = res.get("exit_code")
            rc = rc if isinstance(rc, int) else None
            note = str(res.get("error") or "")[:5000]
            state = "error" if note or rc is None else "success" if rc == 0 else "failure"
            if res.get("timeout"):
                state, note = "failure", T("Délai dépassé ({n} min) : script arrêté.", n=job["timeout"])
            ci.finish(job["id"], state, rc, note)
            return 200, {}
        return 405, {"message": T("méthode non autorisée.")}

    def _touch(self, r):
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(r["last_seen"])).total_seconds()
        except (TypeError, ValueError):
            age = ONLINE
        if age > 20:
            with _db_write, db() as con:
                con.execute("UPDATE ci_runners SET last_seen=? WHERE id=?", (now_iso(), r["id"]))

    def _claim(self, r, info):
        system = " ".join(re.sub(r"[^\w.-]", "", str(info.get(k, "")))[:20] for k in ("system", "machine"))
        seen = (system, str(info.get("host", ""))[:80], str(info.get("version", ""))[:20])
        if seen != (r["system"], r["host"], r["version"]):
            with _db_write, db() as con:
                con.execute("UPDATE ci_runners SET system=?, host=?, version=? WHERE id=?", (*seen, r["id"]))
            r = _row({**r, "system": system}, r["repos"])
        with db() as con:
            mine = [(x["id"], x["log_bytes"]) for x in con.execute(
                "SELECT id, log_bytes FROM ci_jobs WHERE state='running' AND runner_id=?", (r["id"],))]
        for job_id, sent in mine:
            if not sent:  # la réponse précédente s'est perdue : la tâche n'a pas commencé
                return _payload(ci.job_get(job_id), r)
            ci.finish(job_id, "error", note=T("L'exécuteur « {name} » a redémarré pendant la tâche.", name=r["name"]))
        ok = {}
        for job_id, name, want in ci.ready_jobs(nas=False):
            if name not in r["repos"] or not want <= r["all"]:
                continue
            if name not in ok:
                repo = find_repos().get(name)
                ok[name] = bool(repo) and ci.enabled(repo) and not is_archived(repo)
            if ok[name] and ci.claim(job_id, r["id"], r["name"]):
                return _payload(ci.job_get(job_id), r)
        return None


def _payload(job, r):
    return {"id": job["id"], "run": job["run_id"], "name": job["name"], "repo": job["repo"], "script": job["script"],
            "timeout": job["timeout"], "files": job["files"], "env": {**ci_secrets.give(job, find_repos()[job["repo"]]), **ci.job_env(job)}, "runner": r["name"],
            "inputs": [{k: f[k] for k in ("id", "path", "executable")} for f in ci.inputs(job)]}


def _source(job):
    fh = tempfile.TemporaryFile()
    try:
        subprocess.run(["git", "--git-dir", find_repos()[job["repo"]], "archive", "--format=tar.gz", job["sha"]],
                       stdout=fh, stderr=subprocess.DEVNULL, env=GIT_ENV, check=True, timeout=600)
    except BaseException:
        fh.close()
        raise
    fh.seek(0)
    return fh


# --------------------------------------------------------------------------- administration

def _repo_boxes(checked=()):
    return '<div class="cirepos">' + "".join(
        f'<label><input type="checkbox" name="repo:{e(n)}" value="1"{" checked" if n in checked else ""}> <span class="mono">{e(n)}</span></label>'
        for n in sorted(find_repos())) + "</div>"


def _install_box(token):
    base = public_url().rstrip("/")
    cmd = (f"mkdir -p ~/.local/bin\ncurl -fsSL {base}{TOOL_URL} -o ~/.local/bin/gitwebsyno-runner\nchmod +x ~/.local/bin/gitwebsyno-runner\n"
           f"~/.local/bin/gitwebsyno-runner setup {base}\n~/.local/bin/gitwebsyno-runner run")
    return (f'<div class="box setting"><div class="boxhead"><b>{T("Installer l’exécuteur « {name} »", name=e(token[0]))}</b></div><div class="pad">'
             f'<p>{T("Jeton, affiché une seule fois :")}</p><pre class="plain mono">{e(token[1])}</pre>'
             f'<p>{T("Sur la machine (Python 3 requis) ; « setup » demande le jeton :")}</p><pre class="plain mono">{e(cmd)}</pre>'
             f'<p class="muted small">{T("Pour isoler les tâches, ajoutez {opt} à « setup » : chacune tourne alors dans un conteneur Docker de cette image. « gitwebsyno-runner service » prépare le démarrage automatique.", opt="<span class=mono>--docker IMAGE</span>")}</p>'
             f'<p class="muted small">{T("Ou dans Docker, sans rien installer d’autre : copiez le dossier runner/ de gitwebsyno sur la machine et mettez ce jeton dans son docker-compose.yml (voir le manuel, CI).")}</p>'
             "</div></div>")


def page_admin_runners(q, token=None):
    from .accounts import need_admin
    from .pages_help import help_link
    from .web import admin_tabs, flash_from, mini_form, page, when
    need_admin()
    act = "/-/admin/runners"
    body = flash_from(q) + (
        f'<p class="muted">{T("Un exécuteur est un petit programme installé sur une autre machine (Mac ou PC Linux). Il vient chercher les tâches de CI ici, les lance chez lui et renvoie le journal et les fichiers produits. Aucun port n’est à ouvrir sur cette machine.")} {help_link("runners")}</p>')
    if token:
        body += _install_box(token)
    with db() as con:
        busy = {r["runner_id"]: r for r in con.execute(
            "SELECT j.runner_id, j.id, j.name, j.run_id, r.repo FROM ci_jobs j JOIN ci_runs r ON r.id=j.run_id "
            "WHERE j.state='running' AND j.runner_id IS NOT NULL")}
    for r in runners():
        j = busy.get(r["id"])
        state = (f'<span class="badge green">{T("connecté")}</span>' if r["online"] else f'<span class="badge">{T("déconnecté")}</span>')
        seen = T("vu {when}", when=when(r["last_seen"])) if r["last_seen"] else T("jamais connecté")
        auto = " ".join(f'<span class="badge">{e(x)}</span>' for x in r["auto"])
        doing = (f' · <a href="{url(j["repo"], f"ci/{j["run_id"]}", job=j["id"])}">{e(j["repo"])} · {e(j["name"])}</a>' if j else "")
        body += (f'<div class="box setting"><div class="boxhead"><b>{e(r["name"])}</b> {state} {auto} '
                 f'<span class="muted small">{e(r["host"])} · {seen}{doing}</span></div><div class="pad">'
                 f'<form method="post" action="{act}"><input type="hidden" name="id" value="{r["id"]}">'
                 f'<label class="lbl">{T("Dépôts servis")}</label>{_repo_boxes(r["repos"])}'
                 f'<label class="lbl">{T("Étiquettes supplémentaires")}</label>'
                 f'<input type="text" name="labels" class="wide" value="{e(r["labels"])}" placeholder="qemu, gros-disque">'
                 f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green" name="do" value="save">{T("Enregistrer")}</button></div></form>'
                 f'<div class="bar" style="margin:12px 0 0">'
                 + mini_form(act, {"id": r["id"], "do": "token"}, "", T("Nouveau jeton"), "btn small",
                             T("Remplacer le jeton de « {name} » ? L'ancien cesse de fonctionner.", name=r["name"]))
                 + mini_form(act, {"id": r["id"], "do": "delete"}, "", T("Supprimer"), "btn small red",
                             T("Supprimer l'exécuteur « {name} » ?", name=r["name"])) + "</div></div></div>")
    body += (f'<form method="post" action="{act}" class="box setting"><div class="boxhead"><b>{T("Ajouter un exécuteur")}</b></div><div class="pad">'
             f'<label class="lbl">{T("Nom")}</label><input type="text" name="name" class="wide" required maxlength="40" placeholder="mac-theo">'
             f'<label class="lbl">{T("Dépôts servis")}</label>{_repo_boxes()}'
             f'<label class="lbl">{T("Étiquettes supplémentaires")}</label><input type="text" name="labels" class="wide" placeholder="qemu, gros-disque">'
             f'<p class="muted small">{T("Le système (linux, macos), le processeur (x86_64, arm64) et le nom de l’exécuteur servent d’étiquettes sans rien saisir.")}</p>'
             f'<div class="flash warn">{T("Un exécuteur lance le code des dépôts servis avec les droits du compte qui le démarre : toute personne qui peut y pousser peut donc agir sur cette machine. Ne cochez que des dépôts de confiance.")}</div>'
             f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green" name="do" value="add">{T("Ajouter")}</button></div></div></form>')
    return page(T("Administration · Exécuteurs"), body, admin_tabs("runners"))


def _create(text, lab, repos):
    """Nouvel exécuteur : ((nom, jeton), None) ou (None, erreur)."""
    from .accounts import audit
    try:
        name = (labels(text) or [""])[0]
    except ValueError:
        name = ""
    if not name or name == NAS or name != text.strip().lower():
        return None, T("Nom invalide : lettres sans accent, chiffres, . _ - (40 caractères au plus), et pas « nas ».")
    tok = _token()
    try:
        with _db_write, db() as con:
            rid = con.execute("INSERT INTO ci_runners(name,token,labels,created) VALUES(?,?,?,?)",
                              (name, sha256(tok), lab, now_iso())).lastrowid
            con.executemany("INSERT INTO ci_runner_repos VALUES(?,?)", [(rid, x) for x in repos])
            audit(con, "a ajouté l'exécuteur de CI « {name} » (dépôts : {repos})", name=name, repos=repos)
    except sqlite3.IntegrityError:
        return None, T("Un exécuteur porte déjà ce nom.")
    return (name, tok), None


def post_admin_runners(f):
    from .accounts import audit, need_admin
    need_admin()

    def back(**kw):
        return redirect("/-/admin/runners?" + urlencode(kw))
    do = f.get("do")
    rid = int(f["id"]) if f.get("id", "").isdigit() else 0
    known = find_repos()
    repos = [k[5:] for k in f if k.startswith("repo:") and k[5:] in known]
    try:
        lab = ", ".join(labels(f.get("labels")))
    except ValueError as ex:
        return back(err=T("Étiquette invalide : {name}", name=ex))
    shown = None
    with db() as con:
        r = con.execute("SELECT name FROM ci_runners WHERE id=?", (rid,)).fetchone()
    name = r["name"] if r else ""
    if do == "add":
        shown, err = _create(f.get("name", ""), lab, repos)
        if err:
            return back(err=err)
    elif not r:
        raise NotFound(T("Page introuvable"))
    elif do == "save":
        with _db_write, db() as con:
            con.execute("UPDATE ci_runners SET labels=? WHERE id=?", (lab, rid))
            con.execute("DELETE FROM ci_runner_repos WHERE runner_id=?", (rid,))
            con.executemany("INSERT INTO ci_runner_repos VALUES(?,?)", [(rid, x) for x in repos])
            audit(con, "a réglé l'exécuteur de CI « {name} » (dépôts : {repos})", name=name, repos=repos)
    elif do == "token":
        tok = _token()
        with _db_write, db() as con:
            con.execute("UPDATE ci_runners SET token=? WHERE id=?", (sha256(tok), rid))
            audit(con, "a remplacé le jeton de l'exécuteur de CI « {name} »", name=name)
        shown = (name, tok)
    elif do == "delete":
        with _db_write, db() as con:
            jobs = [x["id"] for x in con.execute("SELECT id FROM ci_jobs WHERE state='running' AND runner_id=?", (rid,))]
            con.execute("DELETE FROM ci_runners WHERE id=?", (rid,))
            audit(con, "a supprimé l'exécuteur de CI « {name} »", name=name)
        for i in jobs:
            ci.finish(i, "error", note=T("L'exécuteur « {name} » a été supprimé.", name=name))
    else:
        raise NotFound(T("Page introuvable"))
    if shown:
        return 200, HTML, page_admin_runners({}, shown), {}
    return back(msg=T("Exécuteur « {name} » supprimé.", name=name) if do == "delete" else T("Exécuteur « {name} » enregistré.", name=name))


# --------------------------------------------------------------------------- paramètres d'un dépôt (administrateurs)

def repo_box(name, act):
    """Exécuteurs dans les paramètres du dépôt. Vide si l'on n'est pas administrateur de gitwebsyno."""
    from .accounts import acc
    from .pages_help import help_link
    from .web import when
    if not acc().admin:
        return ""
    rows = ""
    for r in runners():
        badge = f'<span class="badge green">{T("connecté")}</span>' if r["online"] else f'<span class="badge">{T("déconnecté")}</span>'
        seen = T("vu {when}", when=when(r["last_seen"])) if r["last_seen"] else T("jamais connecté")
        rows += (f'<label><input type="checkbox" name="runner:{r["id"]}" value="1"{" checked" if name in r["repos"] else ""}> '
                 f'<b>{e(r["name"])}</b> {badge} <span class="muted small">{e(", ".join([*r["auto"], *labels(r["labels"])]))} · {seen}</span></label>')
    save = (f'<form method="post" action="{act}"><input type="hidden" name="section" value="runners">'
            f'<label class="lbl">{T("Machines qui lancent les tâches de ce dépôt")}</label><div class="cirepos">{rows}</div>'
            f'<div class="bar" style="margin:0 0 12px"><a class="small" href="/-/admin/runners">{T("Tous les exécuteurs")}</a><span class="grow"></span>'
            f'<button class="btn green">{T("Enregistrer")}</button></div></form>') if rows else ""
    return (f'<div class="box setting" id="runners"><div class="boxhead"><b>{T("Exécuteurs de CI")}</b> '
            f'<span class="muted small">{T("(visible par les administrateurs seulement)")}</span></div><div class="pad">{save}'
            f'<form method="post" action="{act}"><input type="hidden" name="section" value="runners"><input type="hidden" name="do" value="add">'
            f'<div class="grid2"><div><label class="lbl">{T("Ajouter un exécuteur")}</label>'
            f'<input type="text" name="name" class="wide" required maxlength="40" placeholder="pc-docker"></div>'
            f'<div><label class="lbl">{T("Étiquettes supplémentaires")}</label><input type="text" name="labels" class="wide" placeholder="qemu, gros-disque"></div></div>'
            f'<p class="muted small">{T("L’exécuteur lance le code du dépôt sur sa machine : toute personne qui peut pousser ici peut donc agir dessus.")} {help_link("runners")}</p>'
            f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Ajouter")}</button></div></form></div></div>')


def post_repo(name, f, done):
    """Section « runners » des paramètres du dépôt. done(msg, err=…) revient à la page. Ces changements vont dans le
    journal d'administration, pas dans l'historique du dépôt, que ses propriétaires voient."""
    from .accounts import audit, need_admin
    from .web import page, repo_header
    need_admin()
    if f.get("do") == "add":
        try:
            lab = ", ".join(labels(f.get("labels")))
        except ValueError as ex:
            return done(err=T("Étiquette invalide : {name}", name=ex))
        shown, err = _create(f.get("name", ""), lab, [name])
        if err:
            return done(err=err)
        back = f'<a class="btn" href="{url(name, "settings")}#runners">{T("Retour aux paramètres")}</a>'
        return 200, HTML, page(f"{T('Exécuteurs')} · {name}", _install_box(shown) + back, repo_header(name, "settings")), {}
    on, off = [], []
    for r in runners():
        want = bool(f.get(f"runner:{r['id']}"))
        if want != (name in r["repos"]):
            (on if want else off).append(r)
    with _db_write, db() as con:
        for r in on:
            con.execute("INSERT OR IGNORE INTO ci_runner_repos SELECT id, ? FROM ci_runners WHERE id=?", (name, r["id"]))
            audit(con, "a ouvert {target} à l'exécuteur de CI « {name} »", target=name, name=r["name"])
        for r in off:
            con.execute("DELETE FROM ci_runner_repos WHERE runner_id=? AND repo=?", (r["id"], name))
            audit(con, "a retiré {target} de l'exécuteur de CI « {name} »", target=name, name=r["name"])
    return done(T("Exécuteurs enregistrés."))


def page_tool():
    with open(ci.RUNNER_TOOL, "rb") as fh:
        return 200, "text/x-python; charset=utf-8", fh.read(), {"Content-Disposition": 'attachment; filename="gitwebsyno-runner"'}
