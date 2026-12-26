"""Sous-tâches et suivi du temps des demandes.

- Une sous-tâche est une demande ordinaire du même dépôt, rattachée à une autre (issues.parent_id), sur plusieurs niveaux.
  Une note privée n'a ni parente ni sous-tâche : son existence se verrait dans la demande publique.
- Le temps est noté en minutes : une estimation par demande, et des saisies (personne, jour, note) dans issue_times.
"""
import re
from datetime import date, timedelta
from urllib.parse import urlencode

from .i18n import T
from .config import e, NotFound, redirect, url
from .db import _db_write, db, now_iso
from .accounts import acc, GUEST, me, need_repo
from .pages_issues import (
    _vis, assignee_html, ICON_DONE, issue_create, issue_event, issue_update, issue_url, sidebar_section)
from .web import fdate, flash_from, ICON_ISSUE, mini_form, page, repo_header, who_html

ACTIONS = ("subtask", "subtask_link", "subtask_unlink", "estimate", "time", "time_delete")
MAX_MINUTES = 60_000     # 1 000 heures en une saisie
UNITS = {"m": 1, "min": 1, "mn": 1, "h": 60, "j": 480, "d": 480, "sem": 2400, "w": 2400}  # journée de 8 h, semaine de 5 jours


# --------------------------------------------------------------------------- durées

def parse_duration(text):
    """« 1h30 », « 1 h 30 min », « 45m », « 1,5h », « 2j » en minutes ; ValueError sinon."""
    s = re.sub(r"\s+", "", (text or "").lower()).replace(",", ".")
    m = re.fullmatch(r"(\d{1,4})h(\d{1,2})", s)
    if m:
        total = int(m[1]) * 60 + int(m[2])
    else:
        parts = re.findall(r"(\d{1,5}(?:\.\d{1,2})?)(sem|min|mn|[mhjdw])", s)
        if not parts or "".join(n + u for n, u in parts) != s:
            raise ValueError(T("Durée non comprise : écrivez par exemple 1h30, 45m ou 2j (une journée compte 8 h)."))
        total = round(sum(float(n) * UNITS[u] for n, u in parts))
    if not 0 < total <= MAX_MINUTES:
        raise ValueError(T("La durée doit être comprise entre 1 minute et {n} heures.", n=MAX_MINUTES // 60))
    return total


def duration(n):
    h, m = divmod(n, 60)
    return " ".join(x for x in (f"{h} h" if h else "", f"{m} min" if m or not h else "") if x)


# --------------------------------------------------------------------------- base

def children(issue_id):
    """Sous-tâches directes, avec le temps passé sur chacune."""
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT i.*, (SELECT COALESCE(SUM(minutes),0) FROM issue_times t WHERE t.issue_id=i.id) AS spent "
            "FROM issues i WHERE parent_id=? ORDER BY number", (issue_id,))]


def progress(ids):
    """{id: (sous-tâches fermées, total)} pour les demandes qui en ont."""
    out = {}
    with db() as con:
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            for r in con.execute(f"SELECT parent_id, SUM(state!='open') AS done, COUNT(*) AS n FROM issues WHERE parent_id IN ({','.join('?' * len(part))}) "
                                 "GROUP BY parent_id", part):
                out[r["parent_id"]] = (r["done"], r["n"])
    return out


TREE = ("WITH RECURSIVE tree(id) AS (SELECT id FROM issues WHERE parent_id=? UNION SELECT i.id FROM issues i JOIN tree ON i.parent_id=tree.id) ")


def spent(issue_id):
    """(minutes passées sur la demande, sur toutes ses sous-tâches, estimation des sous-tâches)."""
    with db() as con:
        own = con.execute("SELECT COALESCE(SUM(minutes),0) FROM issue_times WHERE issue_id=?", (issue_id,)).fetchone()[0]
        sub = con.execute(TREE + "SELECT COALESCE(SUM(minutes),0) FROM issue_times WHERE issue_id IN (SELECT id FROM tree)", (issue_id,)).fetchone()[0]
        est = con.execute(TREE + "SELECT COALESCE(SUM(estimate),0) FROM issues WHERE id IN (SELECT id FROM tree)", (issue_id,)).fetchone()[0]
    return own, sub, est


def parent_of(i):
    if not i.get("parent_id"):
        return None
    with db() as con:
        r = con.execute("SELECT * FROM issues WHERE id=?", (i["parent_id"],)).fetchone()
    return dict(r) if r else None


def link(i, child, who, log=True):
    """Rattache child à i ; ValueError si c'est impossible."""
    if i["private"] or child["private"]:
        raise ValueError(T("Une note privée ne peut ni avoir de sous-tâches, ni en être une."))
    with _db_write, db() as con:
        cur = con.execute("SELECT parent_id FROM issues WHERE id=?", (child["id"],)).fetchone()["parent_id"]
        if cur == i["id"]:
            return
        if cur:
            raise ValueError(T("La demande #{n} est déjà une sous-tâche d’une autre demande.", n=child["number"]))
        if child["id"] == i["id"] or con.execute(TREE + "SELECT 1 FROM tree WHERE id=?", (child["id"], i["id"])).fetchone():
            raise ValueError(T("Une demande ne peut pas être sa propre sous-tâche, même indirectement."))
        con.execute("UPDATE issues SET parent_id=? WHERE id=?", (i["id"], child["id"]))
    issue_event(i["id"], "child_added", who, f"{child['number']}|{child['title']}")
    if log:
        issue_event(child["id"], "parent_added", who, f"{i['number']}|{i['title']}")


# --------------------------------------------------------------------------- affichage

def meter(done, total):
    pct = min(100, round(100 * done / total)) if total else 0
    return f'<span class="meter{" over" if done > total else ""}"><i style="width:{pct}%"></i></span>'


def chips(i, prog):
    """Avancement et temps, dans la liste des demandes et sur le tableau. prog : résultat de progress()."""
    out = ""
    if i["id"] in prog:
        done, n = prog[i["id"]]
        out += f'<span class="muted small" title="{T("Sous-tâches terminées")}">☑ {done}/{n}</span> '
    if i.get("estimate"):
        out += f'<span class="muted small" title="{T("Temps estimé")}">⏱ {duration(i["estimate"])}</span> '
    return out


def parent_line(name, i):
    p = parent_of(i)
    return (f'<p class="muted small">{T("Sous-tâche de")} <a href="{issue_url(name, p["number"])}">{e(p["title"])}</a> #{p["number"]}</p>' if p else "")


def subtasks_box(name, i, manage):
    """Encadré des sous-tâches, sous la description."""
    if i["private"]:
        return ""
    kids = children(i["id"])
    if not kids and not manage:
        return ""
    iu = issue_url(name, i["number"])
    done = sum(k["state"] != "open" for k in kids)
    rows = ""
    for k in kids:
        closed = k["state"] != "open"
        info = [assignee_html(k["assignee"])] if k["assignee"] else []
        if k["spent"] or k["estimate"]:
            info.append("⏱ " + (f'{duration(k["spent"])} / {duration(k["estimate"])}' if k["estimate"] else duration(k["spent"])))
        rows += (f'<tr><td class="n"><span class="{"task-done" if closed else "task-open"}">{ICON_DONE if closed else ICON_ISSUE}</span>'
                 f'<div><a class="t" href="{issue_url(name, k["number"])}">{e(k["title"])}</a> <span class="muted">#{k["number"]}</span>'
                 + (f'<div class="muted small">{" · ".join(info)}</div>' if info else "") + '</div></td><td class="right">'
                 + (mini_form(iu + "/subtask_unlink", {"number": k["number"]}, "", T("Détacher"), "btn small") if manage else "") + "</td></tr>")
    forms = ""
    if manage:
        forms = ('<div class="pad taskforms">'
                 + mini_form(iu + "/subtask", {}, f'<input type="text" name="title" required maxlength="300" placeholder="{T("Titre de la nouvelle sous-tâche")}">',
                             T("Ajouter"), "btn small")
                 + mini_form(iu + "/subtask_link", {}, f'<input type="text" name="number" required pattern="#?[0-9]+" size="8" placeholder="{T("n° existant")}">',
                             T("Rattacher"), "btn small") + "</div>")
    count = f' <span class="count">{done}/{len(kids)}</span> {meter(done, len(kids))}' if kids else ""
    return (f'<div class="box" id="subtasks"><div class="boxhead"><b>{T("Sous-tâches")}</b>{count}</div>'
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "") + forms + "</div>")


def time_section(name, i, manage):
    """Colonne latérale : estimation, temps passé, saisies."""
    iu = issue_url(name, i["number"])
    own, sub, sub_est = spent(i["id"])
    est = i["estimate"]
    out = ""
    if est:
        out += f'{meter(own, est)}<div>{T("{spent} sur {estimate} estimées", spent=f"<b>{duration(own)}</b>", estimate=duration(est))}</div>'
    elif own:
        out += f'<div>{T("{spent} passées", spent=f"<b>{duration(own)}</b>")}</div>'
    if sub or sub_est:
        out += ('<div class="muted small">' + (T("Avec les sous-tâches : {spent} sur {estimate}", spent=duration(own + sub), estimate=duration(est + sub_est))
                                               if est + sub_est else T("Avec les sous-tâches : {spent}", spent=duration(own + sub))) + "</div>")
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM issue_times WHERE issue_id=? ORDER BY day DESC, id DESC", (i["id"],))]
    if rows:
        lines = "".join(
            f'<li><b>{duration(r["minutes"])}</b> · {e(r["user"])} · {fdate(r["day"])}'
            + (f'<div class="muted">{e(r["note"])}</div>' if r["note"] else "")
            + (" " + mini_form(iu + "/time_delete", {"id": r["id"]}, "", T("Supprimer"), "linkbtn", T("Supprimer cette saisie de temps ?"))
               if manage and (r["user"] == me() or acc().admin) else "") + "</li>" for r in rows)
        out += f'<details class="small"><summary>{T("Saisies ({n})", n=len(rows))}</summary><ul class="times">{lines}</ul></details>'
    if manage:
        out += (f'<details class="small"><summary>{T("Ajouter du temps")}</summary>'
                f'<form method="post" action="{iu}/time" class="timeform"><input type="text" name="duration" required placeholder="1h30" aria-label="{T("Durée")}">'
                f'<input type="date" name="day" value="{date.today().isoformat()}" aria-label="{T("Jour")}">'
                f'<input type="text" name="note" maxlength="200" placeholder="{T("Note (facultatif)")}">'
                f'<button class="btn small">{T("Ajouter")}</button></form></details>')
    return sidebar_section("time", T("Temps"), out or f'<span class="muted">{T("Aucun")}</span>',
                           mini_form(iu + "/estimate", {}, f'<input type="text" name="estimate" value="{duration(est) if est else ""}" '
                                                           f'placeholder="{T("Estimation : 4h, 2j…")}">', T("Enregistrer"), "btn small"), manage)


def event_text(name, ev):
    """Texte d'un événement du fil, ou None si ce n'est pas un des nôtres."""
    k, (first, _, rest) = ev["kind"], ev["body"].partition("|")
    if k in ("child_added", "child_removed", "parent_added", "parent_removed"):
        ref = f'<a href="{issue_url(name, first)}"><b>{e(rest)}</b></a> #{e(first)}'
        return T({"child_added": "a ajouté la sous-tâche {issue}", "child_removed": "a détaché la sous-tâche {issue}",
                  "parent_added": "a fait de cette demande une sous-tâche de {issue}",
                  "parent_removed": "a détaché cette demande de {issue}"}[k], issue=ref)
    if k == "estimated":
        return T("a estimé le temps à {time}", time=f"<b>{duration(int(first))}</b>") if first != "0" else T("a retiré l’estimation du temps")
    if k in ("time_added", "time_removed"):
        return T("a ajouté {time} de travail" if k == "time_added" else "a retiré {time} de travail", time=f"<b>{duration(int(first))}</b>") + (
            f' <span class="muted">{e(rest)}</span>' if rest else "")
    return None


# --------------------------------------------------------------------------- actions (droits déjà vérifiés : can_manage)

def post_action(name, i, action, f):
    who, back = me(), issue_url(name, i["number"])
    try:
        msg, anchor = _act(name, i, action, f, who)
    except ValueError as ex:
        return redirect(back + "?" + urlencode({"err": str(ex)}))
    return redirect(back + (f"?{urlencode({'msg': msg})}" if msg else "") + anchor)


def _act(name, i, action, f, who):
    if action == "subtask":
        title = " ".join(f.get("title", "").split())[:300]
        if not title:
            raise ValueError(T("Le titre est obligatoire."))
        if i["private"]:
            raise ValueError(T("Une note privée ne peut ni avoir de sous-tâches, ni en être une."))
        link(i, _by_number(name, issue_create(name, title, "", who)), who, log=False)
        return "", "#subtasks"
    if action in ("subtask_link", "subtask_unlink"):
        child = _by_number(name, f.get("number", "").strip().lstrip("#"))
        if action == "subtask_link":
            link(i, child, who)
        elif child["parent_id"] == i["id"]:
            issue_update(child["id"], parent_id=None)
            issue_event(i["id"], "child_removed", who, f"{child['number']}|{child['title']}")
            issue_event(child["id"], "parent_removed", who, f"{i['number']}|{i['title']}")
        return "", "#subtasks"
    if action == "estimate":
        text = f.get("estimate", "").strip()
        n = parse_duration(text) if text not in ("", "0") else 0
        if n != i["estimate"]:
            issue_update(i["id"], estimate=n)
            issue_event(i["id"], "estimated", who, str(n))
        return T("Estimation enregistrée."), ""
    if action == "time":
        n = parse_duration(f.get("duration"))
        try:
            day = date.fromisoformat(f.get("day") or date.today().isoformat())
        except ValueError:
            raise ValueError(T("Date invalide.")) from None
        if not date(2000, 1, 1) <= day <= date.today() + timedelta(days=1):  # un jour de marge pour les fuseaux horaires
            raise ValueError(T("Le jour ne peut pas être dans le futur."))
        note = " ".join(f.get("note", "").split())[:200]
        with _db_write, db() as con:
            con.execute("INSERT INTO issue_times(issue_id,user,minutes,day,note,created) VALUES(?,?,?,?,?,?)",
                        (i["id"], who, n, day.isoformat(), note, now_iso()))
        issue_event(i["id"], "time_added", who, f"{n}|{note}")
        return T("Temps ajouté."), ""
    if action == "time_delete":
        with _db_write, db() as con:
            r = con.execute("SELECT * FROM issue_times WHERE id=? AND issue_id=?", (int(f["id"]) if f.get("id", "").isdigit() else 0, i["id"])).fetchone()
            if not r:
                raise ValueError(T("Saisie introuvable."))
            if r["user"] != who and not acc().admin:
                raise PermissionError(T("Seul l’auteur d’une saisie ou un administrateur peut la supprimer."))
            con.execute("DELETE FROM issue_times WHERE id=?", (r["id"],))
        issue_event(i["id"], "time_removed", who, f"{r['minutes']}|{r['note']}")
        return T("Saisie supprimée."), ""
    raise NotFound(T("Action inconnue"))


def _by_number(name, number):
    """Demande publique du dépôt : une note privée, même la sienne, ne peut pas être rattachée."""
    with db() as con:
        r = con.execute("SELECT * FROM issues WHERE repo=? AND number=? AND private=0", (name, int(number) if str(number).isdigit() else 0)).fetchone()
    if not r:
        raise ValueError(T("Demande #{n} introuvable", n=number))
    return dict(r)


# --------------------------------------------------------------------------- page « Temps passé »

def _day(text, default):
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return default


def page_time(name, repo, q):
    need_repo(name, GUEST)
    today = date.today()
    start, end = _day(q.get("from"), today.replace(day=1)), _day(q.get("to"), today)
    vis, args = _vis()
    where = f"FROM issue_times t JOIN issues i ON i.id=t.issue_id WHERE i.repo=? AND t.day BETWEEN ? AND ?{vis} "
    args = (name, start.isoformat(), end.isoformat(), *args)
    with db() as con:
        people = con.execute(f"SELECT t.user, SUM(t.minutes) AS n {where}GROUP BY t.user ORDER BY n DESC", args).fetchall()
        issues = con.execute(f"SELECT i.number, i.title, i.estimate, SUM(t.minutes) AS n {where}GROUP BY i.id ORDER BY n DESC", args).fetchall()
    total = sum(r["n"] for r in people)
    form = (f'<form method="get" class="bar"><label>{T("Du")} <input type="date" name="from" value="{start}"></label>'
            f'<label>{T("au")} <input type="date" name="to" value="{end}"></label><button class="btn">{T("Afficher")}</button>'
            f'<span class="grow"></span><a class="btn" href="{url(name, "issues")}">{T("Demandes")}</a></form>')
    body = flash_from(q) + f'<h2 style="margin-top:0">{T("Temps passé")}</h2>' + form
    if not total:
        body += f'<div class="box empty">{T("Aucun temps saisi sur cette période.")}</div>'
    else:
        def box(title, rows):
            return f'<div class="box"><div class="boxhead"><b>{title}</b></div><table class="list"><tbody>{rows}</tbody></table></div>'
        body += (f'<p>{T("Total : {time}", time=f"<b>{duration(total)}</b>")}</p>'
                 + box(T("Par personne"), "".join(f'<tr><td class="n">{who_html(r["user"])}</td><td class="right">{duration(r["n"])}</td></tr>' for r in people))
                 + box(T("Par demande"), "".join(
                     f'<tr><td class="n"><div><a class="t" href="{issue_url(name, r["number"])}">{e(r["title"])}</a> <span class="muted">#{r["number"]}</span></div></td>'
                     f'<td class="right">{duration(r["n"])}</td></tr>' for r in issues)))
    return page(f"{T('Temps passé')} · {name}", body, repo_header(name, "issues"))
