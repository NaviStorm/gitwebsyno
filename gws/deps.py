"""Alertes sur les dépendances vulnérables : analyse de la branche par défaut et pages.

Désactivé par défaut, car l'analyse envoie à OSV (osv.py) le nom et la version des dépendances du dépôt. Un mainteneur
l'active dépôt par dépôt : la ligne de dep_alerts existe tant que c'est activé, la supprimer efface les résultats.
L'analyse est refaite quand un fichier de dépendances change sur la branche par défaut, sinon une fois par jour pour les
failles publiées depuis. Une panne garde les derniers résultats et se retente au bout d'une heure.
"""
import hashlib
import json
import queue
import threading
import traceback
from datetime import datetime, timedelta, timezone

from . import depfiles, osv
from .accounts import acc, audit, MAINTAIN, me, need_repo, repo_access_list, WRITE
from .config import e, OSV_URL, redirect, REQ, trim_memory, url
from .db import _db_write, db, now_iso
from .gitrepo import branch_sha, default_branch, find_repos
from .i18n import T, TDict
from .web import flash_from, mini_form, page, repo_header, when, who_html

EVERY = timedelta(hours=24)
RETRY = timedelta(hours=1)
KEEP = timedelta(days=90)  # fiches de failles qui ne servent plus

LEVEL_LABEL = TDict({"critical": "Critique", "high": "Élevée", "moderate": "Modérée", "low": "Faible", "unknown": "Gravité inconnue"})
LEVEL_CLASS = {"critical": " red", "high": " red", "moderate": " pre"}
REASONS = TDict({"unused": "Code vulnérable non utilisé", "risk": "Risque accepté", "wrong": "Fausse alerte"})
FILE_ERRORS = TDict({"format": "fichier illisible", "size": "fichier trop gros, non lu", "many": "trop de fichiers, non lu"})

_q = queue.Queue()
_waiting = set()
_guard = threading.Lock()
_worker = {"t": None}


def _row(name):
    with db() as con:
        r = con.execute("SELECT * FROM dep_alerts WHERE repo=?", (name,)).fetchone()
    return dict(r, report=json.loads(r["report"]), alerts=json.loads(r["alerts"])) if r else None


def _ignored(con, name):
    """{(écosystème, paquet, identifiant): ligne}"""
    return {(r["eco"], r["package"], r["vuln"]): dict(r) for r in con.execute("SELECT * FROM dep_ignored WHERE repo=?", (name,))}


def _ignore_of(ignored, p, v):
    """Un autre identifiant de la même faille (GHSA, CVE…) compte aussi."""
    return next((ignored[k] for k in ((p["eco"], p["name"], i) for i in v["ids"]) if k in ignored), None)


def _open(alerts, ignored):
    return {(p["eco"], p["name"], v["id"]): p for p in alerts for v in p["vulns"] if not _ignore_of(ignored, p, v)}


def tab_count(name):
    """Alertes ouvertes, ou None si la fonction n'est pas activée sur ce dépôt."""
    with db() as con:
        r = con.execute("SELECT open FROM dep_alerts WHERE repo=?", (name,)).fetchone()
    return r["open"] if r else None


# --------------------------------------------------------------------------- analyse

def recover():
    """Au démarrage : une analyse interrompue par un arrêt est refaite."""
    with _db_write, db() as con:
        con.execute("UPDATE dep_alerts SET state='queued' WHERE state='running'")


def _older(iso, delay):
    return not iso or datetime.fromisoformat(iso) < datetime.now(timezone.utc) - delay


def tick():
    """Chaque minute : dépôts à analyser."""
    if not OSV_URL:
        return
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT id, repo, state, sha, checked, tried, error FROM dep_alerts")]
    repos = find_repos()
    for r in rows:
        repo = repos.get(r["repo"])
        if not repo:
            continue
        if r["error"]:
            due = _older(r["tried"], RETRY)
        else:
            due = _older(r["checked"], EVERY) or r["sha"] != _head(repo)
        if due or r["state"] == "queued":
            _enqueue(r["id"])


def _head(repo):
    branch = default_branch(repo)
    return branch and branch_sha(repo, branch) or ""


def _enqueue(rid):
    with _guard:
        if rid in _waiting:
            return
        _waiting.add(rid)
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_loop, name="gitwebsyno-deps", daemon=True)
            _worker["t"].start()
    _q.put(rid)


def _loop():
    while True:
        rid = _q.get()
        with _guard:
            _waiting.discard(rid)
        try:
            _run(rid)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            _save(rid, state="idle", tried=now_iso(), error="erreur interne")
        trim_memory()


def _save(rid, **cols):
    """Par id plutôt que par nom : le dépôt a pu être renommé, ou la fonction désactivée, pendant l'analyse."""
    with _db_write, db() as con:
        return con.execute(f"UPDATE dep_alerts SET {', '.join(c + '=?' for c in cols)} WHERE id=?", (*cols.values(), rid)).rowcount


def _run(rid):
    with db() as con:
        r = con.execute("SELECT * FROM dep_alerts WHERE id=?", (rid,)).fetchone()
    repo = r and find_repos().get(r["repo"])
    if not repo:
        return
    sha = _head(repo)
    files, bare = depfiles.listing(repo, sha) if sha else ([], [])
    key = hashlib.sha256(repr((files, bare)).encode()).hexdigest()
    if r["state"] != "queued" and key == r["files_key"] and not r["error"] and not _older(r["checked"], EVERY):
        _save(rid, sha=sha)  # aucun fichier de dépendances n'a changé
        return
    if not _save(rid, state="running", sha=sha, tried=now_iso()):
        return
    packages, report = depfiles.read(repo, files)
    report += [{"path": p, "count": 0, "loose": 0, "error": "lock"} for p in bare]
    try:
        alerts = _alerts(packages)
    except osv.OSVError as ex:
        _save(rid, state="idle", error=str(ex))
        return
    done = {"state": "idle", "error": "", "checked": now_iso(), "files_key": key, "packages": len(packages),
            "report": json.dumps(report, ensure_ascii=False), "alerts": json.dumps(alerts, ensure_ascii=False)}
    if not _save(rid, **done):
        return
    with _db_write, db() as con:
        now = con.execute("SELECT repo FROM dep_alerts WHERE id=?", (rid,)).fetchone()
        if not now:
            return
        name = now["repo"]
        ignored = _ignored(con, name)
        _recount(con, name)
    new = _open(alerts, ignored)
    for k in _open(json.loads(r["alerts"]), ignored):
        new.pop(k, None)
    if new:
        _notify(name, new, "" if r["checked"] else r["author"])


def _alerts(packages):
    found = osv.query(sorted(packages))
    want = {i: m for ids in found.values() for i, m in ids.items()}
    vulns = _vulns(want)
    out = []
    for p, ids in found.items():
        rows = osv.group(p, ids, vulns)
        if rows:
            out.append({"eco": p[0], "name": p[1], "version": p[2], "paths": sorted(packages[p]), "vulns": rows})
    return sorted(out, key=lambda a: (osv.LEVELS.index(a["vulns"][0]["severity"]), a["name"], a["version"]))


def _vulns(want):
    """Fiches des failles, gardées dans la base tant que leur date de modification ne change pas."""
    with db() as con:
        have = {r["id"]: json.loads(r["data"]) for r in con.execute("SELECT id, modified, data FROM osv_vulns") if want.get(r["id"]) == r["modified"]}
    new = osv.details([i for i in want if i not in have])
    now = datetime.now(timezone.utc)
    with _db_write, db() as con:
        con.executemany("INSERT OR REPLACE INTO osv_vulns(id,modified,data,used) VALUES(?,?,?,?)",
                        [(i, want[i], json.dumps(v, ensure_ascii=False), now.isoformat()) for i, v in new.items()])
        con.executemany("UPDATE osv_vulns SET used=? WHERE id=?", [(now.isoformat(), i) for i in have])
        con.execute("DELETE FROM osv_vulns WHERE used<?", ((now - KEEP).isoformat(),))
    return have | new


def _recount(con, name):
    r = con.execute("SELECT alerts FROM dep_alerts WHERE repo=?", (name,)).fetchone()
    if r:
        con.execute("UPDATE dep_alerts SET open=? WHERE repo=?", (len(_open(json.loads(r["alerts"]), _ignored(con, name))), name))


def _notify(name, new, but):
    """Une seule notification par analyse, pour les mainteneurs et les propriétaires ; pas pour qui vient d'activer la fonction."""
    names = list(dict.fromkeys(p["name"] for p in new.values()))
    title = ", ".join(names[:5]) + (", …" if len(names) > 5 else "")
    people = [p["username"] for p in repo_access_list(name) if p["level"] >= MAINTAIN and p["username"] != but]
    with _db_write, db() as con:
        con.executemany("INSERT INTO notifications(user_id,repo,type,number,title,verb,created) SELECT id,?,'deps',0,?,?,? FROM users WHERE username=?",
                        [(name, title, "nouvelles failles connues dans les dépendances", now_iso(), u) for u in people])


# --------------------------------------------------------------------------- page des alertes

def page_deps(name, repo, q):
    need_repo(name, WRITE)
    from .notifications import mark_read
    r = _row(name)
    settings = url(name, "settings/deps")
    if not r:
        more = (f'<a class="btn" href="{settings}">{T("Ouvrir le réglage")}</a>' if acc().repo(name) >= MAINTAIN
                else T("Un mainteneur du dépôt peut les activer dans les paramètres."))
        body = f'<div class="box empty"><p>{T("Les alertes sur les dépendances ne sont pas activées pour ce dépôt.")}</p>{more}</div>'
        return page(f"{T('Dépendances')} · {name}", flash_from(q) + body, repo_header(name, "deps"))
    mark_read(REQ.user["id"], name, "deps", 0)
    act = url(name, "deps")
    busy = r["state"] != "idle"
    body = '<meta http-equiv="refresh" content="4">' if busy else ""
    body += (f'<div class="bar"><h2 style="margin:0">{T("Dépendances vulnérables")}</h2><span class="grow"></span>'
             + (f'<span class="muted">{T("Analyse en cours…")}</span>' if busy else mini_form(act, {"do": "scan"}, "", T("Analyser maintenant"), "btn"))
             + "</div>")
    if r["error"]:
        body += (f'<div class="flash err">{T("La dernière analyse a échoué : {err}.", err=e(T(r["error"])))} '
                 f'{T("Elle sera retentée dans l’heure.")}{" " + T("Les résultats ci-dessous datent de l’analyse précédente.") if r["checked"] else ""}</div>')
    if r["checked"]:
        body += _results(name, r, act)
    elif not r["error"]:
        body += f'<div class="box empty">{T("Première analyse en cours : les résultats arrivent dans la minute.")}</div>'
    return page(f"{T('Dépendances')} · {name}", flash_from(q) + body, repo_header(name, "deps"))


def _results(name, r, act):
    with db() as con:
        ignored = _ignored(con, name)
    body = (f'<p class="muted">{T("{n} dépendances vérifiées {when} sur la branche par défaut.", n=r["packages"], when=when(r["checked"]))} '
            + T("Source : {link}.", link='<a href="https://osv.dev" rel="noreferrer">OSV</a>') + "</p>")
    hidden, boxes = "", ""
    for p in r["alerts"]:
        shown = []
        for v in p["vulns"]:
            ig = _ignore_of(ignored, p, v)
            if ig:
                hidden += (f'<tr><td>{_vuln(v)}<div class="muted small"><b>{e(p["name"])}</b> {e(p["version"])} · {e(REASONS.get(ig["reason"], ""))} · '
                           f'{who_html(ig["author"])} {when(ig["created"])}</div></td><td class="right">'
                           + mini_form(act, {"do": "restore", "eco": p["eco"], "package": p["name"], "vuln": ig["vuln"]}, "", T("Rétablir"), "btn small")
                           + "</td></tr>")
            else:
                shown.append(v)
        if shown:
            boxes += _package(name, r["sha"], p, shown, act)
    if boxes:
        body += boxes
    elif r["packages"]:
        body += f'<div class="box empty">✓ {T("Aucune faille connue à traiter dans les dépendances vérifiées.")}</div>'
    else:
        body += f'<div class="box empty">{T("Aucune dépendance avec une version exacte n’a été trouvée : rien n’a été vérifié.")}</div>'
    if hidden:
        body += (f'<details class="box pad"><summary>{T("Alertes ignorées")} <span class="count">{hidden.count("<tr>")}</span></summary>'
                 f'<table class="list deps"><tbody>{hidden}</tbody></table></details>')
    return body + _files(name, r)


def _vuln(v, note=""):
    ids = " · ".join(e(x) for x in dict.fromkeys((v["cve"], v["id"])) if x)
    return (f'<span class="badge{LEVEL_CLASS.get(v["severity"], "")}">{LEVEL_LABEL[v["severity"]]}</span> '
            f'<a href="https://osv.dev/vulnerability/{e(v["id"])}" rel="noreferrer"><b>{e(v["summary"] or v["id"])}</b></a>'
            f'<div class="muted small"><span class="mono">{ids}</span>{" · " + note if note else ""}</div>')


def _package(name, sha, p, shown, act):
    fixes = [v["fixed"] for v in shown]
    goal = (f'<span class="ok">{T("Mettre à jour en {version} ou plus", version=e(max(fixes, key=osv.version_key)))}</span>' if all(fixes)
            else f'<span class="muted">{T("Certaines failles n’ont pas de version corrigée connue") if any(fixes) else T("Pas de version corrigée connue")}</span>')
    paths = ", ".join(f'<a class="mono" href="{url(name, "blob", ref=sha, path=x)}">{e(x)}</a>' for x in p["paths"])
    options = "".join(f'<option value="{k}">{e(t)}</option>' for k, t in REASONS.items())
    rows = ""
    for v in shown:
        fixed = T("corrigée en {version}", version=e(v["fixed"])) if v["fixed"] else T("pas de correction connue")
        rows += (f'<tr><td>{_vuln(v, fixed)}</td><td class="right">'
                 + mini_form(act, {"do": "ignore", "eco": p["eco"], "package": p["name"], "vuln": v["id"]},
                             f'<select name="reason" required aria-label="{T("Raison")}"><option value="">{T("— raison —")}</option>{options}</select>',
                             T("Ignorer"), "btn small") + "</td></tr>")
    return (f'<div class="box"><div class="boxhead"><b>{e(p["name"])}</b> <span class="mono">{e(p["version"])}</span> <span class="badge">{e(p["eco"])}</span>'
            f'<span class="grow"></span>{goal}</div><div class="pad muted small" style="padding-bottom:0">{T("Dans {files}", files=paths)}</div>'
            f'<table class="list deps"><tbody>{rows}</tbody></table></div>')


def _files(name, r):
    rows = ""
    for f in r["report"]:
        if f["error"] == "lock":
            text = f'<span class="ko">{T("versions installées inconnues : ajoutez au dépôt son fichier de verrouillage")}</span>'
        elif f["error"]:
            text = f'<span class="ko">{e(FILE_ERRORS[f["error"]])}</span>'
        else:
            text = T("{n} vérifiée(s)", n=f["count"])
            if f["loose"]:
                text += f' · <span class="ko">{T("{n} sans version exacte, non vérifiée(s)", n=f["loose"])}</span>'
        rows += (f'<tr><td><a class="mono" href="{url(name, "blob", ref=r["sha"], path=f["path"])}">{e(f["path"])}</a></td>'
                 f'<td class="right small">{text}</td></tr>')
    return (f'<div class="box"><div class="boxhead"><b>{T("Fichiers de dépendances")}</b> <span class="count">{len(r["report"])}</span></div>'
            + (f'<table class="list deps"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucun fichier de dépendances reconnu.")}</div>') + "</div>")


def post_deps(name, repo, f):
    need_repo(name, WRITE)
    do, key = f.get("do"), (f.get("eco", ""), f.get("package", ""), f.get("vuln", ""))

    def done(**msg):
        return redirect(url(name, "deps", **msg))
    r = _row(name)
    if not r:
        return done(err=T("Les alertes sur les dépendances ne sont pas activées pour ce dépôt."))
    if do == "scan":
        if r["state"] == "idle":
            _save(r["id"], state="queued")
            _enqueue(r["id"])
        return done()
    if do == "ignore":
        if f.get("reason") not in REASONS or key not in _open(r["alerts"], {}):
            return done(err=T("Choisissez une raison."))
        with _db_write, db() as con:
            con.execute("INSERT OR REPLACE INTO dep_ignored(repo,eco,package,vuln,reason,author,created) VALUES(?,?,?,?,?,?,?)",
                        (name, *key, f["reason"], me(), now_iso()))
            _recount(con, name)
            audit(con, "a ignoré l'alerte {vuln} ({package}) de {repo} : {reason}", repo=name, vuln=key[2], package=key[1],
                  reason={"t": dict.__getitem__(REASONS, f["reason"])})
        return done(msg=T("Alerte ignorée."))
    if do == "restore":
        with _db_write, db() as con:
            if con.execute("DELETE FROM dep_ignored WHERE repo=? AND eco=? AND package=? AND vuln=?", (name, *key)).rowcount:
                _recount(con, name)
                audit(con, "a rétabli l'alerte {vuln} ({package}) de {repo}", repo=name, vuln=key[2], package=key[1])
        return done(msg=T("Alerte rétablie."))
    return done(err=T("Action inconnue."))


# --------------------------------------------------------------------------- Paramètres → Alertes sur les dépendances

def settings_inner(name):
    r = _row(name)
    if not OSV_URL:
        return f'<p>{T("Fonction désactivée sur ce serveur (OSV_URL est vide).")}</p>'
    host = e(OSV_URL.partition("://")[2])
    body = (f'<p>{T("gitwebsyno lit les fichiers de dépendances de la branche par défaut et signale les versions qui ont une faille connue.")}</p>'
            f'<div class="flash warn"><b>{T("Des informations sortent de votre serveur.")}</b> '
            + T("Le nom et la version de chaque dépendance sont envoyés à {host}, la base publique de failles de Google, même si le dépôt est privé. "
                "Les noms de vos paquets internes partent aussi s’ils figurent dans ces fichiers. Le code, le nom du dépôt et les comptes ne sont pas envoyés.",
                host=f'<span class="mono">{host}</span>') + "</div>"
            f'<label><input type="checkbox" name="enabled" value="1"{" checked" if r else ""}> <b>{T("Signaler les dépendances vulnérables de ce dépôt")}</b></label>'
            f'<p class="muted small">{T("Analyse à chaque changement de ces fichiers, puis une fois par jour. Alertes visibles à partir du rôle Développeur, dans l’onglet Dépendances ; les mainteneurs sont prévenus par la cloche.")}</p>'
            f'<p class="muted small">{T("Fichiers lus")} : <span class="mono">requirements*.txt, {", ".join(depfiles.READERS)}</span></p>'
            f'<div class="bar"><span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div>')
    return body + (f'<p><a href="{url(name, "deps")}">{T("Voir les alertes")}</a></p>' if r else "")


def post_settings(name, f, done):
    on = bool(f.get("enabled"))
    if on and not OSV_URL:
        return done(err=T("Fonction désactivée sur ce serveur (OSV_URL est vide)."))
    r = _row(name)
    if on == bool(r):
        return done(T("Réglage enregistré."))
    with _db_write, db() as con:
        if on:
            rid = con.execute("INSERT INTO dep_alerts(repo,author,created) VALUES(?,?,?)", (name, me(), now_iso())).lastrowid
        else:
            con.execute("DELETE FROM dep_alerts WHERE repo=?", (name,))
        audit(con, "a activé les alertes sur les dépendances de {repo}" if on else "a désactivé les alertes sur les dépendances de {repo}", repo=name)
    if on:
        _enqueue(rid)
        return done(T("Alertes activées : première analyse en cours."))
    return done(T("Alertes désactivées, résultats effacés."))
