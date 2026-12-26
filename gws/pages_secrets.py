"""Analyse de l'historique d'un dépôt à la recherche de secrets (administrateurs seulement)."""
import json
import threading
import traceback
from urllib.parse import urlencode

from .i18n import T
from .config import e, redirect, trim_memory, url
from .db import _db_write, db, now_iso
from .gitrepo import branch_sha, default_branch
from .accounts import audit, me, need_admin
from .secretscan import IGNORE_FILE, ignore_patterns, scan_commits, split_levels
from .settings_menu import settings_page
from .web import mini_form, when, who_html

_one = threading.Semaphore(1)  # une seule analyse à la fois, pour ménager le NAS


def last_scan(name):
    with db() as con:
        r = con.execute("SELECT * FROM secret_scans WHERE repo=?", (name,)).fetchone()
    return dict(r, findings=json.loads(r["findings"])) if r else None


def recover():
    """Au démarrage : une analyse interrompue par un arrêt est à relancer."""
    with _db_write, db() as con:
        con.execute("UPDATE secret_scans SET state='error', finished=? WHERE state='running'", (now_iso(),))


def _run(rowid, repo):
    state, findings, commits, full = "error", [], 0, False
    try:
        with _one:
            branch = default_branch(repo)
            findings, commits, full = scan_commits(repo, ["--all"], ignore_patterns(repo, branch and branch_sha(repo, branch)))
        state = "done"
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    # rowid plutôt que le nom : le dépôt a pu être renommé pendant l'analyse.
    with _db_write, db() as con:
        con.execute("UPDATE secret_scans SET state=?, finished=?, commits=?, complete=?, findings=? WHERE rowid=?",
                    (state, now_iso(), commits, int(full), json.dumps(findings, ensure_ascii=False), rowid))
    trim_memory()


def page_secrets(name, repo, q):
    need_admin()
    s = last_scan(name)
    running = bool(s) and s["state"] == "running"
    btn = "" if running else mini_form(url(name, "secrets"), {}, "", T("Relancer l'analyse") if s else T("Analyser l'historique"), "btn green")
    body = ('<meta http-equiv="refresh" content="3">' if running else "")
    body += (f'<div class="boxhead"><b>{T("Détection de secrets")}</b><span class="grow"></span>{btn}</div>'
             f'<p>{T("Chaque push est analysé. Les secrets déjà présents dans l'historique se cherchent ici.")}</p><p class="muted small">{T("Page réservée aux administrateurs. L'analyse lit toutes les branches et tous les tags.")}</p>')
    if not s:
        body += f'<div class="box empty">{T("Aucune analyse pour l'instant.")}</div>'
    elif running:
        body += f'<div class="box empty">{T("Analyse en cours…")}</div>'
    elif s["state"] == "error":
        body += f'<div class="flash err">{T("L'analyse a échoué ou a été interrompue. Relancez-la.")}</div>'
    else:
        block, warn = split_levels(s["findings"])
        body += (f'<p>{T("{n} commit(s) analysé(s)", n=s["commits"])} · {who_html(s["author"])} · {when(s["finished"])}</p>')
        if not s["complete"]:
            body += f'<div class="flash warn">{T("Analyse incomplète : seuls les premiers résultats sont affichés.")}</div>'
        if block:
            body += ('<div class="flash err">' + T("Un secret trouvé ici doit être révoqué et remplacé là où il a été créé : "
                                                  "l'effacer du dépôt ne suffit pas, il a pu être copié.") + '</div>')
        for title, items in ((T("Secrets"), block), (T("À vérifier"), warn)):
            rows = "".join(
                f'<tr><td><a class="mono" href="{url(name, "blob", ref=f["sha"], path=f["path"])}#L{f["line"]}">{e(f["path"])}:{f["line"]}</a>'
                f'<div class="muted small">{e(T(f["rule"]))} · <span class="mono">{e(f["sample"])}</span></div></td>'
                f'<td class="right muted small">{e(f["author"])} · {when(f["date"])} '
                f'<a class="sha" href="{url(name, "commit/" + f["sha"])}">{f["sha"][:7]}</a></td></tr>' for f in items)
            body += (f'<div class="box setting"><div class="boxhead"><b>{title}</b> <span class="count">{len(items)}</span></div>'
                     + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Rien trouvé.")}</div>')
                     + "</div>")
        body += '<p class="muted small">' + T("Fausses alertes : ajoutez leurs chemins dans {file}, à la racine de la branche par défaut.",
                                              file=f'<span class="mono">{IGNORE_FILE}</span>') + '</p>'
    return settings_page(name, "scan", body, q)


def post_secrets(name, repo, f):
    need_admin()
    s = last_scan(name)
    if s and s["state"] == "running":
        return redirect(url(name, "secrets") + "?" + urlencode({"err": T("Une analyse est déjà en cours.")}))
    with _db_write, db() as con:
        rowid = con.execute("INSERT OR REPLACE INTO secret_scans(repo,state,author,started) VALUES(?,?,?,?)",
                            (name, "running", me(), now_iso())).lastrowid
        audit(con, "a lancé une recherche de secrets dans l'historique de {repo}", repo=name)
    threading.Thread(target=_run, args=(rowid, repo), daemon=True).start()
    return redirect(url(name, "secrets"))
