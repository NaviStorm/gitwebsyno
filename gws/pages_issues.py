"""Demandes (issues) : liste, création, conversation, étiquettes, assignation, fermeture, suppression.

Droits : Lecture = voir et commenter ; Demandes, Écriture = aussi créer, modifier, fermer, rouvrir ;
Propriétaire = aussi supprimer.
"""
import re
from urllib.parse import quote, urlencode

from .config import e, NotFound, redirect, REQ, url
from .db import _db_write, db, now_iso
from .gitrepo import is_archived
from .accounts import (
    acc, audit, ISSUES, me, need_repo, repo_access_list, team_label, team_url, teams_with_access)
from .mail import notify_issue
from .web import flash_from, ICON_ISSUE, ICON_TEAM, md_block, md_textarea, mini_form, page, repo_header, when, who_html

ICON_DONE = ('<svg class="ico" viewBox="0 0 16 16"><path d="M11.28 6.78a.75.75 0 0 0-1.06-1.06L7.25 8.69 5.78 7.22a.75.75 0 0 0'
             '-1.06 1.06l2 2a.75.75 0 0 0 1.06 0l3.5-3.5Z"/><path d="M16 8A8 8 0 1 1 0 8a8 8 0 0 1 16 0Zm-1.5 0a6.5 6.5 0 1 0'
             '-13 0 6.5 6.5 0 0 0 13 0Z"/></svg>')
LABEL_RE = re.compile(r"[^,\n]{1,40}")


# --------------------------------------------------------------------------- base

def issue_list(name, state="open", label=""):
    with db() as con:
        rows = con.execute("SELECT * FROM issues WHERE repo=? AND (?='all' OR state=?) ORDER BY "
                           + ("number DESC" if state == "open" else "updated DESC"), (name, state, state)).fetchall()
    out = [dict(r) for r in rows]
    if label:
        out = [i for i in out if label.lower() in (x.lower() for x in labels_of(i))]
    return out


def issue_counts(name):
    with db() as con:
        c = {r["state"]: r["n"] for r in con.execute(
            "SELECT state, COUNT(*) AS n FROM issues WHERE repo=? GROUP BY state", (name,))}
    return c.get("open", 0), c.get("closed", 0)


def issue_get(name, number):
    with db() as con:
        r = con.execute("SELECT * FROM issues WHERE repo=? AND number=?", (name, number)).fetchone()
    if not r:
        raise NotFound(f"Demande #{number} introuvable")
    return dict(r)


def issue_event(issue_id, kind, author="", body="", parent=None):
    t = now_iso()
    with _db_write, db() as con:
        con.execute("INSERT INTO issue_events(issue_id,kind,author,body,created,parent_id) VALUES(?,?,?,?,?,?)",
                    (issue_id, kind, author, body, t, parent))
        con.execute("UPDATE issues SET updated=? WHERE id=?", (t, issue_id))
    notify_issue(issue_id, kind, author, body)


def issue_update(issue_id, **fields):
    fields["updated"] = now_iso()
    with _db_write, db() as con:
        con.execute(f"UPDATE issues SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), issue_id))


def labels_of(issue):
    return [x.strip() for x in issue["labels"].split(",") if x.strip()]


def clean_labels(text):
    seen, out = set(), []
    for x in (text or "").split(","):
        x = " ".join(x.split())[:40]
        if x and x.lower() not in seen and LABEL_RE.fullmatch(x):
            seen.add(x.lower())
            out.append(x)
    return ",".join(out[:10])


def comment_counts(ids):
    if not ids:
        return {}
    with db() as con:
        q = ",".join("?" * len(ids))
        return {r["issue_id"]: r["n"] for r in con.execute(
            f"SELECT issue_id, COUNT(*) AS n FROM issue_events WHERE kind='comment' AND issue_id IN ({q}) GROUP BY issue_id", ids)}


def issue_url(name, number):
    return url(name, f"issue/{number}")


def can_manage(name, repo):
    """Créer, modifier, fermer, rouvrir : rôle Demandes ou plus, dépôt non archivé."""
    return acc().repo(name) >= ISSUES and not is_archived(repo)


def mentionable(name):
    """Proposés après « @ » : les personnes qui ont accès au dépôt, puis ses équipes ({v: libellé, t: 1})."""
    return ([p["username"] for p in repo_access_list(name)]
            + [{"v": team_label(t), "t": 1} for t in teams_with_access(name)])


def assignable(name):
    """[(valeur, libellé)] : personnes avec au moins le rôle Demandes, puis équipes qui ont accès au dépôt."""
    return ([(p["username"], p["username"]) for p in repo_access_list(name) if p["level"] >= ISSUES]
            + [(f"team:{t['id']}", f"Équipe {team_label(t)}") for t in teams_with_access(name)])


def assignee_html(value):
    """Personne ou équipe assignée, avec un lien."""
    if not value:
        return "personne"
    if value.startswith("team:") and value[5:].isdigit():
        with db() as con:
            t = con.execute("SELECT org, name FROM teams WHERE id=?", (int(value[5:]),)).fetchone()
        if not t:
            return "équipe supprimée"
        return f'{ICON_TEAM} <a href="{team_url(t)}"><b>{e(team_label(t))}</b></a>'
    return f'<a href="/{quote(value)}"><b>{e(value)}</b></a>'


# --------------------------------------------------------------------------- affichage

def issue_badge(i):
    if i["state"] == "open":
        return f'<span class="state state-open">{ICON_ISSUE} Ouverte</span>'
    return f'<span class="state state-merged">{ICON_DONE} Fermée</span>'


def label_chips(name, labels):
    return "".join(f'<a class="badge label" href="{url(name, "issues", label=x, state="all")}">{e(x)}</a>' for x in labels)


def assignee_select(name, cur=""):
    opts = '<option value="">— personne —</option>' + "".join(
        f'<option value="{e(v)}"{" selected" if v == cur else ""}>{e(lbl)}</option>' for v, lbl in assignable(name))
    return f'<select name="assignee">{opts}</select>'


def page_issues(name, repo, q):
    need_repo(name, 1)
    state = q.get("state", "open")
    if state not in ("open", "closed", "all"):
        state = "open"
    label = q.get("label", "")
    issues = issue_list(name, state, label)
    n_open, n_closed = issue_counts(name)
    cc = comment_counts([i["id"] for i in issues])
    rows = []
    for i in issues:
        info = (f'#{i["number"]} ouverte {when(i["created"])} par <b>{e(i["author"] or "?")}</b>' if i["state"] == "open"
                else f'#{i["number"]} fermée {when(i["closed_at"] or i["updated"])}')
        if i["assignee"]:
            info += f' · assignée à {assignee_html(i["assignee"])}'
        com = f'<span class="muted">💬 {cc[i["id"]]}</span>' if cc.get(i["id"]) else ""
        rows.append(f'<tr data-name="{e(i["title"].lower())}"><td class="n pr-row">{issue_badge(i)}'
                    f'<div><a class="t" href="{issue_url(name, i["number"])}">{e(i["title"])}</a> {label_chips(name, labels_of(i))}'
                    f'<div class="muted small">{info}</div></div></td><td class="right">{com}</td></tr>')
    lq = {"label": label} if label else {}
    tabs = (f'<a class="{"on" if state == "open" else ""}" href="{url(name, "issues", **lq)}">{ICON_ISSUE} {n_open} ouverte{"s" if n_open > 1 else ""}</a>'
            f'<a class="{"on" if state == "closed" else ""}" href="{url(name, "issues", state="closed", **lq)}">✓ {n_closed} fermée{"s" if n_closed > 1 else ""}</a>')
    new_btn = f'<a class="btn green" href="{url(name, "issues/new")}">Nouvelle demande</a>' if can_manage(name, repo) else ""
    filt = (f'<span class="muted">Étiquette : <span class="badge label">{e(label)}</span> '
            f'<a href="{url(name, "issues", state=state)}">retirer le filtre</a></span>' if label else "")
    body = (flash_from(q)
            + f'<div class="bar"><input type="search" id="filter" placeholder="Filtrer les demandes…">{filt}'
              f'<span class="grow"></span>{new_btn}</div>'
            + f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows else '<div class="empty">Aucune demande ici.</div>')
            + "</div>")
    return page(f"Demandes · {name}", body, repo_header(name, "issues"))


def page_issue_new(name, repo, q):
    if not can_manage(name, repo):
        raise PermissionError("Il faut le rôle Demandes (ou plus) pour créer une demande.")
    body = (flash_from(q) + f'<form method="post" action="{url(name, "issues/new")}" class="box prform"><div class="pad">'
            '<h2 style="margin-top:0">Nouvelle demande</h2>'
            f'<input type="text" name="title" class="title" required maxlength="300" placeholder="Titre" value="{e(q.get("title", ""))}">'
            + md_textarea("body", 12, "Description (Markdown)", users=mentionable(name)) +
            '<label class="lbl">Étiquettes <span class="muted">(séparées par des virgules : bug, idée, urgent…)</span></label>'
            '<input type="text" name="labels" class="wide">'
            f'<label class="lbl">Assignée à</label>{assignee_select(name)}'
            '<div class="bar" style="margin:12px 0 0"><span class="grow"></span>'
            '<button class="btn green">Créer la demande</button></div></div></form>')
    return page(f"Nouvelle demande · {name}", body, repo_header(name, "issues"))


EVENT_LABEL = {"closed": "a fermé la demande", "reopened": "a rouvert la demande", "edited": "a modifié la demande"}


def reply_button(thread_id, author=""):
    """Bouton « Répondre » : ouvre le formulaire de réponse du fil (et prépare @auteur pour une réponse à une réponse)."""
    return (f'<button type="button" class="btn small replybtn" data-reply="r{thread_id}" data-mention="{e(author)}">'
            '↩ Répondre</button>')


def comment_html(ev, verb="a commenté", inner="", reply_to=None):
    """Un commentaire. reply_to : identifiant du fil auquel le bouton Répondre ajoute une réponse (None : pas de bouton).
    L'auteur d'un commentaire peut le modifier (bouton Modifier, formulaire caché sous le texte)."""
    cid = ev["id"]
    btn = reply_button(reply_to, ev["author"] if reply_to != cid else "") if reply_to is not None else ""
    EDIT = getattr(REQ, "issue_edit", None) or {}  # posé par page_issue pour la requête en cours
    if ev.get("deleted"):
        # Commentaire supprimé mais gardé pour ses réponses.
        return (f'<div class="comment deleted" id="c{cid}"><div class="pad muted"><i>{e(ev["deleted"])}</i></div>{inner}</div>')
    edit_btn = edit_form = del_btn = ""
    if EDIT.get("who") and (ev["author"] == EDIT["who"] or EDIT.get("admin")):
        del_btn = mini_form(f'{EDIT["url"]}/comment_delete', {"id": cid}, "", "🗑 Supprimer", "btn small red",
                            "Supprimer ce commentaire ?")
    if EDIT.get("who") and ev["author"] == EDIT["who"]:
        edit_btn = f'<button type="button" class="btn small" data-edit="e{cid}">✎ Modifier</button>'
        edit_form = (f'<div class="editform pad" id="e{cid}" hidden><form method="post" action="{EDIT["url"]}/comment_edit">'
                     f'<input type="hidden" name="id" value="{cid}">'
                     + md_textarea("body", 4, value=ev["body"], users=EDIT["users"], required=True)
                     + '<div class="bar" style="margin:0"><span class="grow"></span>'
                       '<button type="button" class="btn editcancel">Annuler</button>'
                       '<button class="btn green">Enregistrer</button></div></form></div>')
    edited = (f' <span class="muted small" title="modifié {e(ev["edited"])}">(modifié)</span>' if ev.get("edited") else "")
    return (f'<div class="comment" id="c{cid}"><div class="chead">{who_html(ev["author"])} '
            f'<span class="muted">{verb} {when(ev["created"])}</span>{edited}'
            f'<span class="grow"></span>{edit_btn}{del_btn}{btn}<a class="muted small" href="#c{cid}">#</a></div>'
            f'<div class="cbody" id="b{cid}">{md_block(ev["body"], "md" + str(cid))}</div>{edit_form}{inner}</div>')


def thread_html(replies, form, thread_id, can_reply):
    """Réponses en retrait sous un commentaire, puis le formulaire (caché) et un bouton Répondre en bas du fil."""
    out = ""
    if replies:
        out += '<div class="replies">' + "".join(
            comment_html(r, "a répondu", reply_to=thread_id if can_reply else None) for r in replies) + "</div>"
    if can_reply:
        out += form + f'<div class="replyfoot">{reply_button(thread_id)}</div>'
    return out


def issue_timeline_item(name, ev, replies=(), reply_form="", can_reply=False):
    who = f'<b>{e(ev["author"] or "?")}</b>'
    t = when(ev["created"])
    k = ev["kind"]
    if k == "comment":
        return comment_html(ev, "a commenté", thread_html(replies, reply_form, ev["id"], can_reply),
                            reply_to=ev["id"] if can_reply else None)
    if k == "assigned":
        txt = f'a assigné la demande à {assignee_html(ev["body"])}' if ev["body"] else "a retiré l'assignation"
    elif k == "labels":
        txt = f'a changé les étiquettes : {label_chips(name, ev["body"].split(",")) if ev["body"] else "aucune"}'
    elif k == "retitled":
        txt = f'a changé le titre : <span class="muted">{e(ev["body"])}</span>'
    else:
        txt = EVENT_LABEL.get(k, e(k))
    icon = ICON_DONE if k == "closed" else ICON_ISSUE
    return f'<div class="ev ev-{e(k)}">{icon} {who} {txt} {t}</div>'


def page_issue(name, repo, number, q):
    need_repo(name, 1)
    i = issue_get(name, number)
    a = acc()
    manage = can_manage(name, repo)
    iu = issue_url(name, number)
    with db() as con:
        events = [dict(r) for r in con.execute("SELECT * FROM issue_events WHERE issue_id=? ORDER BY id", (i["id"],))]
    ncom = sum(1 for ev in events if ev["kind"] == "comment" and not ev.get("deleted"))
    REQ.issue_edit = {} if is_archived(repo) else dict(url=iu, users=mentionable(name), who=me(), admin=a.admin)
    head = (f'<div class="prhead"><h1>{e(i["title"])} <span class="muted">#{i["number"]}</span></h1>'
            f'<div class="bar">{issue_badge(i)}<span><b>{e(i["author"] or "?")}</b> a ouvert cette demande {when(i["created"])} · '
            f'{ncom} commentaire{"s" if ncom > 1 else ""}</span><span class="grow"></span>'
            + (f'<a class="btn" href="{iu}?edit=1">Modifier</a>' if manage else "") + "</div></div>")
    body = head + flash_from(q)
    if q.get("edit") and manage:
        body += (f'<form method="post" action="{iu}/edit" class="box prform"><div class="pad">'
                 f'<input type="text" name="title" class="title" required maxlength="300" value="{e(i["title"])}">'
                 + md_textarea("body", 12, value=i["body"], users=mentionable(name)) +
                 f'<div class="bar" style="margin:0"><span class="grow"></span><a class="btn" href="{iu}">Annuler</a>'
                 '<button class="btn green">Enregistrer</button></div></div></form>')
        return page(f"{i['title']} · Demande #{number} · {name}", body, repo_header(name, "issues"))
    # Encadré : assignation et étiquettes.
    labels = labels_of(i)
    side = (f'<div class="box"><div class="pad bar" style="margin:0;flex-wrap:wrap;gap:16px">'
            f'<span><span class="muted">Assignée à :</span> {assignee_html(i["assignee"])}</span>'
            f'<span><span class="muted">Étiquettes :</span> {label_chips(name, labels) or "aucune"}</span></div>')
    if manage:
        side += ('<div class="pad bar" style="margin:0;border-top:1px solid var(--border);flex-wrap:wrap">'
                 + mini_form(iu + "/assign", {}, assignee_select(name, i["assignee"]), "Assigner", "btn")
                 + mini_form(iu + "/labels", {}, f'<input type="text" name="labels" value="{e(", ".join(labels))}" '
                                                  'placeholder="bug, idée…">', "Changer les étiquettes", "btn")
                 + "</div>")
    side += "</div>"
    users = mentionable(name)
    can_reply = not is_archived(repo)
    replies = {}  # fil -> réponses ; le fil 0 est la description de la demande
    for ev in events:
        if ev["kind"] == "comment" and ev.get("parent_id") is not None:
            replies.setdefault(ev["parent_id"], []).append(ev)

    def reply_form(thread_id, author):
        if not can_reply:
            return ""
        return (f'<div class="replyform" id="r{thread_id}" hidden>'
                f'<form method="post" action="{iu}/comment"><input type="hidden" name="parent" value="{thread_id}">'
                + md_textarea("body", 3, f"Répondre à {author or '?'} (Markdown, @pseudo)", users=users, required=True)
                + '<div class="bar" style="margin:0"><span class="grow"></span>'
                  '<button type="button" class="btn replycancel">Annuler</button>'
                  '<button class="btn green" name="do" value="comment">Répondre</button></div></form></div>')

    desc = i["body"].strip()
    head_btn = reply_button(0) if can_reply else ""
    body += side + (f'<div class="comment" id="c0"><div class="chead">{who_html(i["author"])} '
                    f'<span class="muted">a ouvert la demande {when(i["created"])}</span><span class="grow"></span>{head_btn}</div>'
                    + (md_block(desc, "issuebody") if desc else '<div class="pad muted"><i>Pas de description.</i></div>')
                    + thread_html(replies.get(0, ()), reply_form(0, i["author"]), 0, can_reply) + "</div>")
    body += '<div class="timeline">' + "".join(
        issue_timeline_item(name, ev, replies.get(ev["id"], ()),
                            reply_form(ev["id"], ev["author"]) if ev["kind"] == "comment" else "", can_reply)
        for ev in events if ev.get("parent_id") is None) + "</div>"
    actions = ""
    if manage:
        actions = ('<button class="btn" name="do" value="close" formnovalidate>Fermer la demande</button>' if i["state"] == "open"
                   else '<button class="btn" name="do" value="reopen" formnovalidate>Rouvrir</button>')
    if is_archived(repo):
        body += '<div class="box pad muted">Dépôt archivé : les demandes sont en lecture seule.</div>'
    else:
        body += (f'<form method="post" action="{iu}/comment" class="box prform"><div class="pad">'
                 + md_textarea("body", 5, "Laisser un commentaire (Markdown, @pseudo pour mentionner)", users=users) +
                 f'<div class="bar" style="margin:0"><span class="grow"></span>{actions}'
                 '<button class="btn green" name="do" value="comment">Commenter</button></div></div></form>')
    if a.repo(name) >= 3:
        body += ('<div class="box setting danger"><div class="boxhead"><b>Zone danger</b></div><div class="pad bar" style="margin:0">'
                 '<span class="grow">Supprimer la demande efface aussi ses commentaires. Réservé aux propriétaires du dépôt.</span>'
                 + mini_form(iu + "/delete", {}, "", "Supprimer la demande", "btn red", f"Supprimer la demande #{number} ?")
                 + "</div></div>")
    return page(f"{i['title']} · Demande #{number} · {name}", body, repo_header(name, "issues"))


# --------------------------------------------------------------------------- actions

def post_issue_new(name, repo, f):
    if not can_manage(name, repo):
        raise PermissionError("Il faut le rôle Demandes (ou plus) pour créer une demande.")
    title = " ".join(f.get("title", "").split())[:300]
    if not title:
        return redirect(url(name, "issues/new", err="Le titre est obligatoire."))
    assignee = f.get("assignee", "")
    if assignee not in {v for v, _ in assignable(name)}:
        assignee = ""
    t = now_iso()
    with _db_write, db() as con:
        n = con.execute("SELECT COALESCE(MAX(number),0)+1 FROM issues WHERE repo=?", (name,)).fetchone()[0]
        con.execute("INSERT INTO issues(repo,number,title,body,author,assignee,labels,created,updated) VALUES(?,?,?,?,?,?,?,?,?)",
                    (name, n, title, f.get("body", "")[:65000], me(), assignee, clean_labels(f.get("labels")), t, t))
        iid = con.execute("SELECT id FROM issues WHERE repo=? AND number=?", (name, n)).fetchone()[0]
    notify_issue(iid, "opened", me(), f.get("body", "")[:65000])
    return redirect(issue_url(name, n))


def post_issue_action(name, repo, number, action, f):
    i = issue_get(name, number)
    who = me()
    back = issue_url(name, number)
    if action == "delete":
        need_repo(name, 3)
        with _db_write, db() as con:
            con.execute("DELETE FROM issues WHERE id=?", (i["id"],))
            audit(con, f"a supprimé la demande #{number} « {i['title']} » de {name}", repo=name)
        return redirect(url(name, "issues") + "?" + urlencode({"msg": f"Demande #{number} supprimée."}))
    if is_archived(repo):
        raise PermissionError("Ce dépôt est archivé.")
    need_repo(name, 1)
    manage = can_manage(name, repo)
    do = f.get("do", "comment")
    if action == "comment":
        if do in ("close", "reopen") and not manage:
            raise PermissionError("Il faut le rôle Demandes (ou plus) pour fermer ou rouvrir une demande.")
        text = f.get("body", "").strip()
        parent = None
        if f.get("parent") == "0":
            parent = 0  # réponse à la description de la demande
        elif f.get("parent", "").isdigit():
            with db() as con:
                p = con.execute("SELECT id, parent_id FROM issue_events WHERE id=? AND issue_id=? AND kind='comment'",
                                (int(f["parent"]), i["id"])).fetchone()
            if not p:
                return redirect(back + "?" + urlencode({"err": "Commentaire introuvable."}))
            parent = p["id"] if p["parent_id"] is None else p["parent_id"]  # une réponse à une réponse rejoint le même fil
        if text:
            issue_event(i["id"], "comment", who, text[:65000], parent)
            if parent is not None:
                return redirect(f"{back}#c{parent}")
        elif do == "comment":
            return redirect(back + "?" + urlencode({"err": "Le commentaire est vide."}))
        if do == "close" and i["state"] == "open":
            issue_update(i["id"], state="closed", closed_at=now_iso(), closed_by=who)
            issue_event(i["id"], "closed", who)
        elif do == "reopen" and i["state"] == "closed":
            issue_update(i["id"], state="open", closed_at=None, closed_by=None)
            issue_event(i["id"], "reopened", who)
        return redirect(back)
    if action == "comment_delete":
        # L'auteur du commentaire ou un administrateur. Un commentaire qui a des réponses est remplacé par une mention,
        # pour garder le fil ; sinon il disparaît (et son fil parent aussi s'il n'était plus qu'une mention).
        try:
            cid = int(f.get("id") or 0)
        except ValueError:
            cid = 0
        admin = acc().admin
        with _db_write, db() as con:
            c = con.execute("SELECT * FROM issue_events WHERE id=? AND issue_id=? AND kind='comment'", (cid, i["id"])).fetchone()
            if not c or c["deleted"]:
                raise NotFound("Commentaire introuvable")
            if c["author"] != who and not admin:
                raise PermissionError("Seul l'auteur d'un commentaire ou un administrateur peut le supprimer.")
            has_replies = con.execute("SELECT 1 FROM issue_events WHERE parent_id=? AND issue_id=?", (cid, i["id"])).fetchone()
            if has_replies:
                note = "Commentaire supprimé par son auteur." if c["author"] == who else "Commentaire supprimé par un administrateur."
                con.execute("UPDATE issue_events SET body='', deleted=? WHERE id=?", (note, cid))
            else:
                con.execute("DELETE FROM issue_events WHERE id=?", (cid,))
                pid = c["parent_id"]
                if pid:
                    con.execute("DELETE FROM issue_events WHERE id=? AND deleted IS NOT NULL AND NOT EXISTS "
                                "(SELECT 1 FROM issue_events r WHERE r.parent_id=?)", (pid, pid))
            if c["author"] != who:
                audit(con, f"a supprimé un commentaire de {c['author']} dans la demande #{number} de {name}", repo=name)
        anchor = f"#c{c['parent_id']}" if c["parent_id"] is not None else ""
        return redirect(back + "?" + urlencode({"msg": "Commentaire supprimé."}) + anchor)
    if action == "comment_edit":
        # Son propre commentaire (ou réponse), quel que soit son rôle.
        text = f.get("body", "").strip()[:65000]
        try:
            cid = int(f.get("id") or 0)
        except ValueError:
            cid = 0
        with _db_write, db() as con:
            c = con.execute("SELECT * FROM issue_events WHERE id=? AND issue_id=? AND kind='comment'", (cid, i["id"])).fetchone()
            if not c:
                raise NotFound("Commentaire introuvable")
            if c["author"] != who:
                raise PermissionError("Seul l'auteur d'un commentaire peut le modifier.")
            if not text:
                return redirect(back + "?" + urlencode({"err": "Le commentaire est vide."}))
            if text != c["body"]:
                con.execute("UPDATE issue_events SET body=?, edited=? WHERE id=?", (text, now_iso(), cid))
        return redirect(f"{back}#c{cid}")
    if not manage:
        raise PermissionError("Il faut le rôle Demandes (ou plus) pour modifier une demande.")
    if action == "edit":
        title = " ".join(f.get("title", "").split())[:300] or i["title"]
        text = f.get("body", "")[:65000]
        if title != i["title"]:
            issue_event(i["id"], "retitled", who, f"{i['title']} → {title}")
        if text != i["body"]:
            issue_event(i["id"], "edited", who)
        issue_update(i["id"], title=title, body=text)
        return redirect(back)
    if action == "assign":
        assignee = f.get("assignee", "")
        if assignee and assignee not in {v for v, _ in assignable(name)}:
            return redirect(back + "?" + urlencode({"err": "Cette personne ne peut pas recevoir de demande sur ce dépôt."}))
        if assignee != i["assignee"]:
            issue_update(i["id"], assignee=assignee)
            issue_event(i["id"], "assigned", who, assignee)
            if i["assignee"]:
                notify_issue(i["id"], "unassigned", who, i["assignee"])  # l'ancien assigné (personne ou équipe) est prévenu
        return redirect(back)
    if action == "labels":
        labels = clean_labels(f.get("labels"))
        if labels != i["labels"]:
            issue_update(i["id"], labels=labels)
            issue_event(i["id"], "labels", who, labels)
        return redirect(back)
    raise NotFound("Action inconnue")
