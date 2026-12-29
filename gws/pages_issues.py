"""Demandes (issues) : liste, création, conversation, étiquettes, assignation, fermeture, suppression.

Droits : Invité = voir, créer et commenter ; Planificateur et plus = aussi modifier, fermer, rouvrir,
étiqueter, assigner ; Propriétaire = aussi supprimer.
"""
import re
from urllib.parse import quote, urlencode

from .i18n import T, TDict
from .config import e, NotFound, redirect, REQ, url
from .db import _db_write, db, now_iso
from .gitrepo import is_archived
from .accounts import (
    acc, audit, GUEST, ISSUES, MAINTAIN, me, need_repo, repo_access_list, ROLE_LABEL, ROLE_NAMES, team_label, team_url,
    teams_with_access)
from .github_import import origin
from .mail import notify_issue
from .templates import template_get, templates_for
from .web import avatar, flash_from, ICON_COMMIT, ICON_ISSUE, ICON_TEAM, md_block, md_textarea, mini_form, page, repo_header, when, who_html

ICON_DONE = ('<svg class="ico" viewBox="0 0 16 16"><path d="M11.28 6.78a.75.75 0 0 0-1.06-1.06L7.25 8.69 5.78 7.22a.75.75 0 0 0'
             '-1.06 1.06l2 2a.75.75 0 0 0 1.06 0l3.5-3.5Z"/><path d="M16 8A8 8 0 1 1 0 8a8 8 0 0 1 16 0Zm-1.5 0a6.5 6.5 0 1 0'
             '-13 0 6.5 6.5 0 0 0 13 0Z"/></svg>')
LABEL_RE = re.compile(r"[^,\n]{1,40}")


# --------------------------------------------------------------------------- base

def _vis():
    """Condition SQL (et paramètres) : les notes privées ne sont visibles que par leur auteur et les administrateurs,
    pas par les propriétaires du dépôt."""
    return " AND (private=0 OR author=? OR ?)", (me() or "", 1 if acc().admin else 0)


def can_see(i):
    return not i.get("private") or (me() and i["author"] == me()) or acc().admin


def issue_list(name, state="open", label="", milestone=""):
    vs, vp = _vis()
    with db() as con:
        rows = con.execute("SELECT * FROM issues WHERE repo=? AND (?='all' OR state=?)" + vs + " ORDER BY "
                           + ("number DESC" if state == "open" else "updated DESC"), (name, state, state) + vp).fetchall()
    out = [dict(r) for r in rows]
    if label:
        out = [i for i in out if label.lower() in (x.lower() for x in labels_of(i))]
    if milestone:
        out = [i for i in out if (i.get("milestone") or "").lower() == milestone.lower()]
    return out


def issue_counts(name):
    with db() as con:
        c = {r["state"]: r["n"] for r in con.execute(
            "SELECT state, COUNT(*) AS n FROM issues WHERE repo=?" + _vis()[0] + " GROUP BY state", (name,) + _vis()[1])}
    return c.get("open", 0), c.get("closed", 0)


def issue_get(name, number):
    with db() as con:
        r = con.execute("SELECT * FROM issues WHERE repo=? AND number=?", (name, number)).fetchone()
    if not r or not can_see(dict(r)):
        raise NotFound(T("Demande #{n} introuvable", n=number))  # une note privée d'un autre : comme si elle n'existait pas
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


def can_create(name, repo):
    """Créer une demande : dès le rôle Invité, dépôt non archivé."""
    return not is_archived(repo) and acc().repo(name) >= GUEST


def can_manage(name, repo, i=None):
    """Modifier, fermer, rouvrir, étiquettes, assignation, jalons, tableau : Planificateur ou plus, dépôt non archivé.
    Une note privée (i) se gère par son auteur, ou un administrateur."""
    if is_archived(repo):
        return False
    if i and i.get("private"):
        return bool(me() and i["author"] == me()) or acc().admin
    return acc().repo(name) >= ISSUES


def mentionable(name):
    """Proposés après « @ » : les personnes qui ont accès au dépôt, puis ses équipes ({v: libellé, t: 1})."""
    return ([p["username"] for p in repo_access_list(name)]
            + [{"v": team_label(t), "t": 1} for t in teams_with_access(name)])


def assignable(name):
    """[(valeur, libellé)] : personnes avec au moins le rôle Planificateur, puis équipes qui ont accès au dépôt."""
    return ([(p["username"], p["username"]) for p in repo_access_list(name) if p["level"] >= ISSUES]
            + [(f"team:{tm['id']}", T("Équipe {team}", team=team_label(tm))) for tm in teams_with_access(name)])


def assignee_html(value):
    """Personne ou équipe assignée, avec un lien."""
    if not value:
        return T("personne")
    if value.startswith("team:") and value[5:].isdigit():
        with db() as con:
            t = con.execute("SELECT org, name FROM teams WHERE id=?", (int(value[5:]),)).fetchone()
        if not t:
            return T("équipe supprimée")
        return f'{ICON_TEAM} <a href="{team_url(t)}"><b>{e(team_label(t))}</b></a>'
    return f'<a href="/{quote(value)}"><b>{e(value)}</b></a>'


# --------------------------------------------------------------------------- affichage

ICON_LOCK = ('<svg class="ico" viewBox="0 0 16 16"><path d="M4 4a4 4 0 0 1 8 0v2h.25c.966 0 1.75.784 1.75 1.75v5.5A1.75 1.75 0 0 1'
             ' 12.25 15h-8.5A1.75 1.75 0 0 1 2 13.25v-5.5C2 6.784 2.784 6 3.75 6H4Zm8.25 3.5h-8.5a.25.25 0 0 0-.25.25v5.5c0 .138.112'
             '.25.25.25h8.5a.25.25 0 0 0 .25-.25v-5.5a.25.25 0 0 0-.25-.25ZM10.5 6V4a2.5 2.5 0 1 0-5 0v2Z"/></svg>')


def private_badge(i):
    return (f'<span class="badge private" title="{T('Visible seulement par son auteur et les administrateurs')}">{ICON_LOCK} {T('Privée')}</span>'
            if i.get("private") else "")


def issue_badge(i):
    if i["state"] == "open":
        return f'<span class="state state-open">{ICON_ISSUE} {T("Ouverte")}</span>'
    return f'<span class="state state-merged">{ICON_DONE} {T("Fermée")}</span>'


def label_chips(name, labels):
    return "".join(f'<a class="badge label" href="{url(name, "issues", label=x, state="all")}">{e(x)}</a>' for x in labels)


def assignee_select(name, cur=""):
    opts = f'<option value="">{T("— personne —")}</option>' + "".join(
        f'<option value="{e(v)}"{" selected" if v == cur else ""}>{e(lbl)}</option>' for v, lbl in assignable(name))
    return f'<select name="assignee">{opts}</select>'


def page_issues(name, repo, q):
    need_repo(name, GUEST)
    state = q.get("state", "open")
    if state not in ("open", "closed", "all"):
        state = "open"
    label, milestone = q.get("label", ""), q.get("milestone", "")
    issues = issue_list(name, state, label, milestone)
    n_open, n_closed = issue_counts(name)
    cc = comment_counts([i["id"] for i in issues])
    from . import pages_tasks as tasks
    prog = tasks.progress([i["id"] for i in issues])
    rows = []
    for i in issues:
        info = (T("#{n} ouverte {when} par {who}", n=i["number"], when=when(i["created"]), who=f'<b>{e(i["author"] or "?")}</b>')
                if i["state"] == "open" else T("#{n} fermée {when}", n=i["number"], when=when(i["closed_at"] or i["updated"])))
        if i["assignee"]:
            info += " · " + T("assignée à {who}", who=assignee_html(i["assignee"]))
        if i.get("milestone"):
            info += f' · {ICON_FLAG} <a href="{url(name, "issues", milestone=i["milestone"], state="all")}">{e(i["milestone"])}</a>'
        com = f'<span class="muted">💬 {cc[i["id"]]}</span>' if cc.get(i["id"]) else ""
        rows.append(f'<tr data-name="{e(i["title"].lower())}"><td class="n pr-row">{issue_badge(i)}'
                    f'<div><a class="t" href="{issue_url(name, i["number"])}">{e(i["title"])}</a> {private_badge(i)}{label_chips(name, labels_of(i))} {tasks.chips(i, prog)}'
                    f'<div class="muted small">{info}</div></div></td><td class="right">{com}</td></tr>')
    lq = {k: v for k, v in (("label", label), ("milestone", milestone)) if v}
    tabs = (f'<a class="{"on" if state == "open" else ""}" href="{url(name, "issues", **lq)}">{ICON_ISSUE} {T("{n} ouvertes" if n_open > 1 else "{n} ouverte", n=n_open)}</a>'
            f'<a class="{"on" if state == "closed" else ""}" href="{url(name, "issues", state="closed", **lq)}">✓ {T("{n} fermées" if n_closed > 1 else "{n} fermée", n=n_closed)}</a>')
    new_btn = f'<a class="btn green" href="{url(name, "issues/new")}">{T("Nouvelle demande")}</a>' if can_create(name, repo) else ""
    filt = ""
    if label or milestone:
        what = (f'{T("Étiquette :")} <span class="badge label">{e(label)}</span> ' if label else "") + (
            f'{T("Jalon :")} <b>{e(milestone)}</b> ' if milestone else "")
        filt = f'<span class="muted">{what}<a href="{url(name, "issues", state=state)}">{T("retirer le filtre")}</a></span>'
    body = (flash_from(q)
            + f'<div class="bar"><input type="search" id="gws-filter" placeholder="{T("Filtrer les demandes…")}">'
              f'<a class="btn" href="{url(name, "board", **lq)}">▦ {T("Tableau Kanban")}</a><a class="btn" href="{url(name, "time")}">⏱ {T("Temps passé")}</a>{filt}'
              f'<span class="grow"></span>{new_btn}</div>'
            + f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows else f'<div class="empty">{T("Aucune demande ici.")}</div>')
            + "</div>")
    return page(f"{T('Demandes')} · {name}", body, repo_header(name, "issues"))


def page_issue_new(name, repo, q):
    if not can_create(name, repo):
        raise PermissionError(T("Ce dépôt est archivé."))
    tpls = templates_for(name, repo)
    tpl = template_get(name, repo, q["template"]) if q.get("template") else None
    if tpls and not tpl and not q.get("blank") and not q.get("title"):
        # Choix du modèle, comme sur GitHub.
        cards = "".join(
            f'<tr><td><b>{e(t["name"])}</b><div class="muted small">{e(t["about"])}</div></td><td class="right">'
            f'<a class="btn green" href="{url(name, "issues/new", template=t["key"])}">{T("Commencer")}</a></td></tr>' for t in tpls)
        body = (flash_from(q) + f'<h2 style="margin-top:0">{T("Nouvelle demande")}</h2>'
                f'<div class="box"><div class="boxhead"><b>{T("Choisissez un modèle")}</b></div>'
                f'<table class="list"><tbody>{cards}</tbody></table></div>'
                f'<p class="muted">{T("Rien ne correspond ?")} <a href="{url(name, "issues/new", blank=1)}">{T("Ouvrir une demande vierge")}</a>'
                + (f' · <a href="{url(name, "settings/templates")}">{T("Gérer les modèles")}</a>' if acc().repo(name) >= MAINTAIN else "")
                + "</p>")
        return page(f"{T('Nouvelle demande')} · {name}", body, repo_header(name, "issues"))
    tpl = tpl or {}
    body = (flash_from(q) + f'<form method="post" action="{url(name, "issues/new")}" class="box prform"><div class="pad">'
            f'<h2 style="margin-top:0">{T("Nouvelle demande")}'
            + (f' <span class="badge">{e(tpl["name"])}</span>' if tpl else "") + '</h2>'
            f'<input type="text" name="title" class="title" required maxlength="300" placeholder="{T("Titre")}" '
            f'value="{e(q.get("title") or tpl.get("title", ""))}">'
            + md_textarea("body", 12, T("Description (Markdown)"), tpl.get("body", ""), users=mentionable(name)) +
            f'<label class="lbl">{T("Étiquettes")} <span class="muted">{T("(séparées par des virgules : bug, idée, urgent…)")}</span></label>'
            f'<input type="text" name="labels" class="wide" value="{e(tpl.get("labels", ""))}">'
            + (f'<label class="lbl">{T("Assignée à")}</label>{assignee_select(name)}' if can_manage(name, repo) else "")
            + '<label class="chk" style="display:block;margin-top:12px"><input type="checkbox" name="private" value="1"> '
            f'{ICON_LOCK} <b>{T("Note privée")}</b> <span class="muted">{T(": visible seulement par moi (et les administrateurs). Pas d’e-mail, pas d’assignation. Elle pourra être rendue publique plus tard.")}</span></label>'
            '<div class="bar" style="margin:12px 0 0"><span class="grow"></span>'
            f'<button class="btn green">{T("Créer la demande")}</button></div></div></form>')
    return page(f"{T('Nouvelle demande')} · {name}", body, repo_header(name, "issues"))


EVENT_LABEL = TDict({"closed": "a fermé la demande", "reopened": "a rouvert la demande", "edited": "a modifié la demande",
                    "published": "a rendu publique cette note privée"})


def reply_button(thread_id, author=""):
    """Bouton « Répondre » : ouvre le formulaire de réponse du fil (et prépare @auteur pour une réponse à une réponse)."""
    return (f'<button type="button" class="btn small replybtn" data-reply="r{thread_id}" data-mention="{e(author)}">'
            f'↩ {T("Répondre")}</button>')


REACTIONS = ["👍", "👎", "😄", "🎉", "😕", "❤️", "🚀", "👀"]


def reactions_of(issue_id):
    """{event_id: {emoji: [pseudos]}} (event_id 0 = description de la demande)."""
    out = {}
    with db() as con:
        for r in con.execute("SELECT r.event_id, r.emoji, u.username FROM reactions r JOIN users u ON u.id=r.user_id "
                             "WHERE r.issue_id=? ORDER BY r.id", (issue_id,)):
            out.setdefault(r["event_id"], {}).setdefault(r["emoji"], []).append(r["username"])
    return out


def reactions_html(eid):
    """Réactions d'un message, et le sélecteur pour en ajouter (posé par page_issue dans REQ.issue_edit)."""
    EDIT = getattr(REQ, "issue_edit", None) or {}
    mine = EDIT.get("me") or ""
    have = (EDIT.get("reactions") or {}).get(eid, {})
    act = f'{EDIT.get("url", "")}/react'
    can = bool(EDIT.get("react"))
    chips = ""
    for emo in REACTIONS:
        users = have.get(emo)
        if not users:
            continue
        on = mine in users
        label = f'{emo} <span>{len(users)}</span>'
        tip = e(", ".join(users))
        chips += (mini_form(act, {"eid": eid, "emoji": emo}, "", label, "react" + (" on" if on else ""))
                  .replace("<button ", f'<button title="{tip}" ', 1) if can else
                  f'<span class="react{" on" if on else ""}" title="{tip}">{label}</span>')
    pick = ""
    if can:
        pick = ('<details class="reactpick"><summary title="' + T("Ajouter une réaction") + '">☺<sup>+</sup></summary><div>'
                + "".join(mini_form(act, {"eid": eid, "emoji": emo}, "", emo, "react") for emo in REACTIONS) + "</div></details>")
    if not chips and not pick:
        return ""
    return f'<div class="reactions">{chips}{pick}</div>'


def comment_html(ev, verb="a commenté", inner="", reply_to=None):
    """Un commentaire. reply_to : identifiant du fil auquel le bouton Répondre ajoute une réponse (None : pas de bouton).
    L'auteur d'un commentaire peut le modifier (bouton Modifier, formulaire caché sous le texte)."""
    cid = ev["id"]
    btn = reply_button(reply_to, ev["author"] if reply_to != cid else "") if reply_to is not None else ""
    EDIT = getattr(REQ, "issue_edit", None) or {}  # posé par page_issue pour la requête en cours
    if ev.get("deleted"):
        # Commentaire supprimé mais gardé pour ses réponses.
        return (f'<div class="comment deleted" id="c{cid}"><div class="pad muted"><i>{e(T(ev["deleted"]))}</i></div>{inner}</div>')
    edit_btn = edit_form = del_btn = ""
    if EDIT.get("who") and (ev["author"] == EDIT["who"] or EDIT.get("admin")) and EDIT.get("url"):
        del_btn = mini_form(f'{EDIT["url"]}/comment_delete', {"id": cid}, "", "🗑 " + T("Supprimer"), "btn small red",
                            T("Supprimer ce commentaire ?"))
    if EDIT.get("who") and ev["author"] == EDIT["who"]:
        edit_btn = f'<button type="button" class="btn small" data-edit="e{cid}">✎ {T("Modifier")}</button>'
        edit_form = (f'<div class="editform pad" id="e{cid}" hidden><form method="post" action="{EDIT["url"]}/comment_edit">'
                     f'<input type="hidden" name="id" value="{cid}">'
                     + md_textarea("body", 4, value=ev["body"], users=EDIT["users"], required=True)
                     + '<div class="bar" style="margin:0"><span class="grow"></span>'
                       f'<button type="button" class="btn editcancel">{T("Annuler")}</button>'
                       f'<button class="btn green">{T("Enregistrer")}</button></div></form></div>')
    edited = (f' <span class="muted small" title="{T("modifié {when}", when=e(ev["edited"]))}">{T("(modifié)")}</span>' if ev.get("edited") else "")
    role = (EDIT.get("roles") or {}).get(ev["author"])
    badge = f'<span class="badge">{e(role)}</span>' if role else ""
    cls = "comment opener" if ev["author"] and ev["author"] == EDIT.get("author") else "comment"
    return (f'<div class="{cls}" id="c{cid}"><div class="chead">{who_html(ev["author"])} '
            f'<span class="muted">{T(verb)} {when(ev["created"])}</span>{edited}'
            f'<span class="grow"></span>{badge}{edit_btn}{del_btn}{btn}<a class="muted small" href="#c{cid}">#</a></div>'
            f'<div class="cbody" id="b{cid}">{md_block(ev["body"], "md" + str(cid))}</div>{reactions_html(cid)}{edit_form}{inner}</div>')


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
    icon = ICON_ISSUE
    if k == "assigned":
        icon = ICON_PERSON
        if ev["body"] and ev["body"] == ev["author"]:
            txt = T("s'est assigné(e) la demande")
        else:
            txt = T("a assigné la demande à {who}", who=assignee_html(ev["body"])) if ev["body"] else T("a retiré l'assignation")
    elif k == "milestone":
        icon = ICON_FLAG
        txt = (T("a ajouté la demande au jalon {name}", name=f'<a href="{url(name, "issues", milestone=ev["body"], state="all")}"><b>'
                 f'{e(ev["body"])}</b></a>') if ev["body"] else T("a retiré le jalon"))
    elif k == "labels":
        icon = ICON_TAGS
        txt = T("a changé les étiquettes : {labels}", labels=label_chips(name, ev["body"].split(",")) if ev["body"] else T("aucune"))
    elif k in ("referenced", "commit_closed", "pr_referenced", "pr_closed"):
        sha, _, subject = ev["body"].partition("|")
        icon = ICON_DONE if k.endswith("closed") else ICON_COMMIT
        if k.startswith("pr_"):
            num = subject.split(" ", 1)[0].lstrip("#")
            link = f'<a href="{url(name, "pull/" + num)}"><b>{e(subject)}</b></a>' if num.isdigit() else f"<b>{e(subject)}</b>"
            txt = (T("a fermé la demande en fusionnant la pull request {pr}", pr=link) if k == "pr_closed"
                   else T("a mentionné cette demande dans la pull request {pr}", pr=link))
        else:
            link = (f'<a class="sha" href="{url(name, "commit/" + sha)}">{e(sha[:8])}</a> '
                    f'<span class="muted">{e(subject)}</span>')
            txt = (T("a fermé la demande avec le commit {commit}", commit=link) if k == "commit_closed"
                   else T("a mentionné cette demande dans le commit {commit}", commit=link))
    elif k == "moved":
        icon = ICON_ISSUE
        col = {"doing": T("En cours"), "todo": T("À faire")}.get(ev["body"], ev["body"])
        txt = T("a déplacé la demande dans « {col} »", col=f'<a href="{url(name, "board")}"><b>{e(col)}</b></a>')
    elif k == "retitled":
        icon = ICON_PENCIL
        txt = T("a changé le titre : {title}", title=f'<span class="muted">{e(ev["body"])}</span>')
    else:
        from .pages_tasks import event_text
        txt = event_text(name, ev) or EVENT_LABEL.get(k, e(k))
    if k == "closed":
        icon = ICON_DONE
    return (f'<div class="ev ev-{e(k)}"><span class="evi">{icon}</span>{avatar(ev["author"] or "?")} {who} {txt} '
            f'<span class="muted">{t}</span></div>')


ICON_GEAR_SM = ('<svg class="ico" viewBox="0 0 16 16"><path d="M8 0a8.2 8.2 0 0 1 .701.031C9.444.095 9.99.645 10.16 1.29l.288 1.107'
                'c.018.066.079.158.212.224.231.114.454.243.668.386.123.082.233.09.299.071l1.103-.303c.644-.176 1.392.021 1.82.63.27.385'
                '.506.792.704 1.218.315.675.111 1.422-.364 1.891l-.814.806c-.049.048-.098.147-.088.294.016.257.016.515 0 .772-.01.147.038'
                '.246.088.294l.814.806c.475.469.679 1.216.364 1.891a7.977 7.977 0 0 1-.704 1.217c-.428.61-1.176.807-1.82.63l-1.102-.302'
                'c-.067-.019-.177-.011-.3.071a5.909 5.909 0 0 1-.668.386c-.133.066-.194.158-.211.224l-.29 1.106c-.168.646-.715 1.196-1.458'
                ' 1.26a8.006 8.006 0 0 1-1.402 0c-.743-.064-1.289-.614-1.458-1.26l-.289-1.106c-.018-.066-.079-.158-.212-.224a5.738 5.738'
                ' 0 0 1-.668-.386c-.123-.082-.233-.09-.299-.071l-1.103.303c-.644.176-1.392-.021-1.82-.63a8.12 8.12 0 0 1-.704-1.218c-.315'
                '-.675-.111-1.422.363-1.891l.815-.806c.05-.048.098-.147.088-.294a6.214 6.214 0 0 1 0-.772c.01-.147-.038-.246-.088-.294l-'
                '.815-.806C.635 6.045.431 5.298.746 4.623a7.92 7.92 0 0 1 .704-1.217c.428-.61 1.176-.807 1.82-.63l1.102.302c.067.019.177'
                '.011.3-.071.214-.143.437-.272.668-.386.133-.066.194-.158.211-.224l.29-1.106C6.009.645 6.556.095 7.299.03 7.53.01 7.764 0 8'
                ' 0Zm0 5a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z"/></svg>')
ICON_PENCIL = ('<svg class="ico" viewBox="0 0 16 16"><path d="M11.013 1.427a1.75 1.75 0 0 1 2.474 0l1.086 1.086a1.75 1.75 0 0 1 0 '
               '2.474l-8.61 8.61c-.21.21-.47.364-.756.445l-3.251.93a.75.75 0 0 1-.927-.928l.929-3.25c.081-.286.235-.547.445-.758l8.61'
               '-8.61Zm1.414 1.06a.25.25 0 0 0-.354 0L10.811 3.75l1.439 1.44 1.263-1.263a.25.25 0 0 0 0-.354Zm-2.677 2.323L3.49 11.07a'
               '.25.25 0 0 0-.064.108l-.558 1.953 1.953-.558a.25.25 0 0 0 .108-.064l6.261-6.26Z"/></svg>')
ICON_PERSON = ('<svg class="ico" viewBox="0 0 16 16"><path d="M10.561 8.073a6.005 6.005 0 0 1 3.432 5.142.75.75 0 1 1-1.498.07 4.5 4.5'
               ' 0 0 0-8.99 0 .75.75 0 0 1-1.498-.07 6.004 6.004 0 0 1 3.431-5.142 3.999 3.999 0 1 1 5.123 0ZM10.5 5a2.5 2.5 0 1 0-5 0'
               ' 2.5 2.5 0 0 0 5 0Z"/></svg>')
ICON_TAGS = ('<svg class="ico" viewBox="0 0 16 16"><path d="M1 7.775V2.75C1 1.784 1.784 1 2.75 1h5.025c.464 0 .91.184 1.238.513l6.25'
             ' 6.25a1.75 1.75 0 0 1 0 2.474l-5.026 5.026a1.75 1.75 0 0 1-2.474 0l-6.25-6.25A1.752 1.752 0 0 1 1 7.775Zm1.5 0c0 .066.026'
             '.13.073.177l6.25 6.25a.25.25 0 0 0 .354 0l5.025-5.025a.25.25 0 0 0 0-.354l-6.25-6.25a.25.25 0 0 0-.177-.073H2.75a.25.25'
             ' 0 0 0-.25.25ZM6 5a1 1 0 1 1 0 2 1 1 0 0 1 0-2Z"/></svg>')
ICON_FLAG = ('<svg class="ico" viewBox="0 0 16 16"><path d="M7.75 0a.75.75 0 0 1 .75.75V3h3.634c.414 0 .814.147 1.13.414l2.07 1.75a1.75'
             ' 1.75 0 0 1 0 2.672l-2.07 1.75a1.75 1.75 0 0 1-1.13.414H8.5v5.25a.75.75 0 0 1-1.5 0V10H2.75A1.75 1.75 0 0 1 1 8.25v-3.5C1'
             ' 3.784 1.784 3 2.75 3H7V.75A.75.75 0 0 1 7.75 0Zm4.384 8.5a.25.25 0 0 0 .161-.06l2.07-1.75a.25.25 0 0 0 0-.38l-2.07-1.75'
             'a.25.25 0 0 0-.161-.06H2.75a.25.25 0 0 0-.25.25v3.5c0 .138.112.25.25.25h9.384Z"/></svg>')
ICON_LINK = ('<svg class="ico" viewBox="0 0 16 16"><path d="m7.775 3.275 1.25-1.25a3.5 3.5 0 1 1 4.95 4.95l-2.5 2.5a3.5 3.5 0 0 1-4.95'
             ' 0 .751.751 0 0 1 .018-1.042.751.751 0 0 1 1.042-.018 1.998 1.998 0 0 0 2.83 0l2.5-2.5a2.002 2.002 0 0 0-2.83-2.83l-1.25'
             ' 1.25a.751.751 0 0 1-1.042-.018.751.751 0 0 1-.018-1.042Zm-4.69 9.64a1.998 1.998 0 0 0 2.83 0l1.25-1.25a.751.751 0 0 1'
             ' 1.042.018.751.751 0 0 1 .018 1.042l-1.25 1.25a3.5 3.5 0 1 1-4.95-4.95l2.5-2.5a3.5 3.5 0 0 1 4.95 0 .751.751 0 0 1-.018'
             ' 1.042.751.751 0 0 1-1.042.018 1.998 1.998 0 0 0-2.83 0l-2.5 2.5a1.998 1.998 0 0 0 0 2.83Z"/></svg>')
ICON_TRASH = ('<svg class="ico" viewBox="0 0 16 16"><path d="M11 1.75V3h2.25a.75.75 0 0 1 0 1.5H2.75a.75.75 0 0 1 0-1.5H5V1.75C5 .784'
              ' 5.784 0 6.75 0h2.5C10.216 0 11 .784 11 1.75ZM4.496 6.675l.66 6.6a.25.25 0 0 0 .249.225h5.19a.25.25 0 0 0 .249-.225l.66'
              '-6.6a.75.75 0 0 1 1.492.149l-.66 6.6A1.748 1.748 0 0 1 10.595 15h-5.19a1.75 1.75 0 0 1-1.741-1.575l-.66-6.6a.75.75 0 1'
              ' 1 1.492-.15ZM6.5 1.75V3h3V1.75a.25.25 0 0 0-.25-.25h-2.5a.25.25 0 0 0-.25.25Z"/></svg>')
ICON_BELL = ('<svg class="ico" viewBox="0 0 16 16"><path d="M8 16a2 2 0 0 0 1.985-1.75c.017-.137-.097-.25-.235-.25h-3.5c-.138 0-.252.113'
             '-.235.25A2 2 0 0 0 8 16ZM3 5a5 5 0 0 1 10 0v2.947c0 .05.015.098.042.139l1.703 2.555A1.519 1.519 0 0 1 13.482 13H2.518a1'
             '.516 1.516 0 0 1-1.263-2.36l1.703-2.554A.255.255 0 0 0 3 7.947Zm5-3.5A3.5 3.5 0 0 0 4.5 5v2.947c0 .346-.102.683-.294.97'
             'l-1.703 2.556a.017.017 0 0 0-.003.01l.001.006c0 .002.002.004.004.006l.006.004.007.001h10.964l.007-.001.006-.004.004-.006'
             '.001-.007a.017.017 0 0 0-.003-.01l-1.703-2.554a1.745 1.745 0 0 1-.294-.97V5A3.5 3.5 0 0 0 8 1.5Z"/></svg>')


def milestones_of(name):
    with db() as con:
        return [r[0] for r in con.execute(
            "SELECT DISTINCT milestone FROM issues WHERE repo=? AND milestone!=''" + _vis()[0]
            + " ORDER BY milestone COLLATE NOCASE", (name,) + _vis()[1])]


def subscription(issue_id, user):
    """État d'abonnement de l'utilisateur : True (abonné), False (désabonné) ou None (selon sa participation)."""
    if not user:
        return None
    with db() as con:
        r = con.execute("SELECT sub FROM issue_subs WHERE issue_id=? AND user_id=?", (issue_id, user["id"])).fetchone()
    return None if r is None else bool(r["sub"])


def participants(i, events):
    seen, out = set(), []
    for u in [i["author"]] + [ev["author"] for ev in events if ev["kind"] == "comment" and not ev.get("deleted")] + (
            [i["assignee"]] if i["assignee"] and not i["assignee"].startswith("team:") else []):
        if u and u.lower() not in seen:
            seen.add(u.lower())
            out.append(u)
    return out


def sidebar_section(sid, title, content, editor="", manage=False):
    gear = (f'<button type="button" class="sbgear" data-toggle="sbe-{sid}" title="{T("Modifier")}">{ICON_GEAR_SM}</button>'
            if manage and editor else "")
    ed = f'<div class="sbedit" id="sbe-{sid}" hidden>{editor}</div>' if manage and editor else ""
    return f'<div class="sb"><div class="sbh"><span>{title}</span>{gear}</div>{ed}<div class="sbc">{content}</div></div>'


def page_issue(name, repo, number, q):
    need_repo(name, GUEST)
    i = issue_get(name, number)
    if REQ.user:
        from .notifications import mark_read
        mark_read(REQ.user["id"], name, "issue", number)
    a = acc()
    who = me()
    manage = can_manage(name, repo, i)
    private = bool(i.get("private"))
    archived = is_archived(repo)
    iu = issue_url(name, number)
    with db() as con:
        events = [dict(r) for r in con.execute("SELECT * FROM issue_events WHERE issue_id=? ORDER BY created, id", (i["id"],))]
    ncom = sum(1 for ev in events if ev["kind"] == "comment" and not ev.get("deleted"))
    access = repo_access_list(name)
    roles = {p["username"]: ROLE_LABEL[ROLE_NAMES[p["level"]]] for p in access}
    users = [] if private else mentionable(name)  # note privée : personne à mentionner
    REQ.issue_edit = dict(url=iu, users=users, who=None if archived else who, admin=a.admin, roles=roles,
                          author=i["author"], me=who, react=bool(who) and not archived, reactions=reactions_of(i["id"]))
    # En-tête : titre, crayon (modifier), Nouvelle demande ; état et résumé.
    pencil = (f'<a class="iconbtn" href="{iu}?edit=1" title="{T("Modifier le titre et la description")}">{ICON_PENCIL}</a>'
              if manage and not archived else "")
    newbtn = f'<a class="btn green" href="{url(name, "issues/new")}">{T("Nouvelle demande")}</a>' if can_create(name, repo) else ""
    editbtn = f'<a class="btn" href="{iu}?edit=1">{T("Modifier")}</a>' if manage and not archived else ""
    head = (f'<div class="ihead"><h1>{e(i["title"])} <span class="muted">#{i["number"]}</span>{pencil}</h1>'
            f'<span class="ibtns">{editbtn}{newbtn}</span></div>'
            f'<div class="bar isub">{issue_badge(i)}{private_badge(i)}{origin("issue", i["id"])}<span class="muted">'
            + T("{who} a ouvert cette demande {when}", who=f'<b>{e(i["author"] or "?")}</b>', when=when(i["created"]))
            + " · " + T("{n} commentaires" if ncom > 1 else "{n} commentaire", n=ncom) + '</span></div>')
    from . import pages_tasks as tasks
    body = head + tasks.parent_line(name, i) + flash_from(q)
    if q.get("edit") and manage:
        body += (f'<form method="post" action="{iu}/edit" class="box prform"><div class="pad">'
                 f'<input type="text" name="title" class="title" required maxlength="300" value="{e(i["title"])}">'
                 + md_textarea("body", 12, value=i["body"], users=users) +
                 f'<div class="bar" style="margin:0"><span class="grow"></span><a class="btn" href="{iu}">{T("Annuler")}</a>'
                 f'<button class="btn green">{T("Enregistrer")}</button></div></div></form>')
        return page(f"{i['title']} · {T('Demande #{n}', n=number)} · {name}", body, repo_header(name, "issues"))
    can_reply = not archived
    replies = {}  # fil -> réponses ; le fil 0 est la description de la demande
    for ev in events:
        if ev["kind"] == "comment" and ev.get("parent_id") is not None:
            replies.setdefault(ev["parent_id"], []).append(ev)

    def reply_form(thread_id, author):
        if not can_reply:
            return ""
        return (f'<div class="replyform" id="r{thread_id}" hidden>'
                f'<form method="post" action="{iu}/comment"><input type="hidden" name="parent" value="{thread_id}">'
                + md_textarea("body", 3, T("Répondre à {who} (Markdown, @pseudo)", who=author or "?"), users=users, required=True)
                + '<div class="bar" style="margin:0"><span class="grow"></span>'
                  f'<button type="button" class="btn replycancel">{T("Annuler")}</button>'
                  f'<button class="btn green" name="do" value="comment">{T("Répondre")}</button></div></form></div>')

    # Colonne principale : description, fil, ajout d'un commentaire.
    desc = i["body"].strip()
    head_btn = reply_button(0) if can_reply else ""
    if manage and not archived:  # modifier la description (et le titre) depuis l'en-tête de la description
        head_btn = f'<a class="btn small" href="{iu}?edit=1">✎ {T("Modifier")}</a>' + head_btn
    role = roles.get(i["author"])
    main = (f'<div class="comment opener" id="c0"><div class="chead">{who_html(i["author"])} '
            f'<span class="muted">{T("a ouvert la demande")} {when(i["created"])}</span><span class="grow"></span>'
            + (f'<span class="badge">{e(role)}</span>' if role else "") + f'{head_btn}</div>'
            + (md_block(desc, "issuebody") if desc else f'<div class="pad muted"><i>{T("Pas de description.")}</i></div>')
            + reactions_html(0)
            + thread_html(replies.get(0, ()), reply_form(0, i["author"]), 0, can_reply) + "</div>")
    main += tasks.subtasks_box(name, i, manage)
    main += '<div class="timeline">' + "".join(
        issue_timeline_item(name, ev, replies.get(ev["id"], ()),
                            reply_form(ev["id"], ev["author"]) if ev["kind"] == "comment" else "", can_reply)
        for ev in events if ev.get("parent_id") is None) + "</div>"
    if archived:
        main += f'<div class="box pad muted">{T("Dépôt archivé : les demandes sont en lecture seule.")}</div>'
    else:
        state_btn = ""
        if manage:
            state_btn = (f'<button class="btn" name="do" value="close" formnovalidate>{ICON_DONE} {T("Fermer la demande")}</button>'
                         if i["state"] == "open" else
                         f'<button class="btn" name="do" value="reopen" formnovalidate>{ICON_ISSUE} {T("Rouvrir la demande")}</button>')
        main += (f'<h3 class="addc">{T("Ajouter un commentaire")}</h3><form method="post" action="{iu}/comment" class="newcomment">'
                 '<div class="box"><div class="pad">'
                 + md_textarea("body", 5, T("Utilisez Markdown pour mettre en forme votre commentaire (@ pour mentionner)"),
                               users=users)
                 + f'</div></div><div class="bar cbtns"><span class="grow"></span>{state_btn}'
                   f'<button class="btn green" name="do" value="comment">{T("Commenter")}</button></div></form>')
    # Colonne latérale.
    side = ""
    if private:
        side += sidebar_section(
            "vis", T("Visibilité"),
            f'{ICON_LOCK} <b>{T("Note privée")}</b><p class="muted small">'
            + T("Visible seulement par {who} et les administrateurs, pas par les propriétaires du dépôt. Aucun e-mail n’est envoyé.",
                who=e(i["author"] or "?")) + '</p>'
            + (mini_form(iu + "/publish", {}, "", T("Rendre publique"), "btn wide",
                         T("Rendre cette note visible par tous ceux qui ont accès au dépôt ? On ne pourra pas revenir en arrière."))
               if manage else ""))
    me_assignable = who and who in {v for v, _ in assignable(name)}
    assigned = assignee_html(i["assignee"]) if i["assignee"] else f'<span class="muted">{T("Personne")}</span>'
    if manage and not i["assignee"] and me_assignable:
        assigned += " — " + mini_form(iu + "/assign", {"assignee": who}, "", T("s'assigner"), "linkbtn")
    if not private:
        side += sidebar_section("assign", T("Assignée à"), assigned,
                                mini_form(iu + "/assign", {}, assignee_select(name, i["assignee"]), T("Enregistrer"), "btn small"),
                                manage)
    labels = labels_of(i)
    side += sidebar_section("labels", T("Étiquettes"), label_chips(name, labels) or f'<span class="muted">{T("Aucune")}</span>',
                            mini_form(iu + "/labels", {}, f'<input type="text" name="labels" value="{e(", ".join(labels))}" '
                                                          f'placeholder="{T("bug, idée…")}">', T("Enregistrer"), "btn small"), manage)
    ms = i.get("milestone") or ""
    dl = "".join(f'<option value="{e(m)}">' for m in milestones_of(name))
    side += sidebar_section(
        "milestone", T("Jalon"),
        (f'{ICON_FLAG} <a href="{url(name, "issues", milestone=ms, state="all")}">{e(ms)}</a>' if ms
         else f'<span class="muted">{T("Aucun jalon")}</span>'),
        mini_form(iu + "/milestone", {}, f'<input type="text" name="milestone" list="ms-list" value="{e(ms)}" '
                                         f'placeholder="{T("v1.0, Sprint 3…")}"><datalist id="ms-list">{dl}</datalist>',
                  T("Enregistrer"), "btn small"), manage)
    side += tasks.time_section(name, i, manage)
    sub = subscription(i["id"], REQ.user) if not private else None
    involved = who and (who.lower() in {p.lower() for p in participants(i, events)})
    receiving = sub if sub is not None else bool(involved)
    note = ((T("Vous recevez les notifications de cette demande car vous y participez.") if sub is None and involved
             else T("Vous recevez les notifications de cette demande car vous êtes abonné(e).")) if receiving
            else T("Vous ne recevez pas les notifications de cette demande."))
    side += "" if private else sidebar_section(
        "notif", T("Notifications"),
        mini_form(iu + "/subscribe", {"sub": "0" if receiving else "1"}, "",
                  f'{ICON_BELL} {T("Se désabonner") if receiving else T("S’abonner")}', "btn wide")
        + f'<p class="muted small">{note}</p>')
    people = participants(i, events)
    side += sidebar_section("people", T("Participants ({n})", n=len(people)),
                            "".join(avatar(p) + " " if "@" in p else  # personne de GitHub sans compte ici
                                    f'<a href="/{quote(p)}" title="{e(p)}">{avatar(p)}</a> ' for p in people))
    acts = (f'<a href="#" class="act" data-copylink="{e(iu)}">{ICON_LINK} {T("Copier le lien")}</a>')
    if can_create(name, repo):
        acts += f'<a href="{url(name, "issues/new")}" class="act">{ICON_ISSUE} {T("Nouvelle demande")}</a>'
    if (manage if private else a.repo(name) >= 3):
        acts += mini_form(iu + "/delete", {}, "", f"{ICON_TRASH} {T('Supprimer la demande')}", "act red",
                          T("Supprimer la demande #{n} et tous ses commentaires ?", n=number))
    side += f'<div class="sb actions">{acts}</div>'
    body += f'<div class="issue-grid"><div class="imain">{main}</div><aside class="iside">{side}</aside></div>'
    return page(f"{i['title']} · {T('Demande #{n}', n=number)} · {name}", body, repo_header(name, "issues"))


# --------------------------------------------------------------------------- actions

def post_issue_new(name, repo, f):
    if not can_create(name, repo):
        raise PermissionError(T("Ce dépôt est archivé."))
    title = " ".join(f.get("title", "").split())[:300]
    if not title:
        return redirect(url(name, "issues/new", blank=1, err=T("Le titre est obligatoire.")))
    private = 1 if f.get("private") == "1" else 0
    assignee = f.get("assignee", "")
    labels = f.get("labels")
    if not can_manage(name, repo):  # Invité : pas d'assignation (comme GitLab)
        assignee = ""
    if private or assignee not in {v for v, _ in assignable(name)}:
        assignee = ""
    n = issue_create(name, title, f.get("body", ""), me(), assignee, labels, private)
    return redirect(issue_url(name, n))


def issue_create(name, title, body, author, assignee="", labels="", private=0):
    """Crée la demande et prévient les personnes concernées ; renvoie son numéro."""
    t = now_iso()
    body = (body or "")[:65000]
    with _db_write, db() as con:
        n = con.execute("SELECT COALESCE(MAX(number),0)+1 FROM issues WHERE repo=?", (name,)).fetchone()[0]
        con.execute("INSERT INTO issues(repo,number,title,body,author,assignee,labels,created,updated,private)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (name, n, title, body, author, assignee, clean_labels(labels), t, t, private))
        iid = con.execute("SELECT id FROM issues WHERE repo=? AND number=?", (name, n)).fetchone()[0]
    notify_issue(iid, "opened", author, body)
    return n


def post_issue_action(name, repo, number, action, f):
    i = issue_get(name, number)
    who = me()
    back = issue_url(name, number)
    private = bool(i.get("private"))
    if action == "delete":
        if private:  # l'auteur de la note (ou un administrateur) ; rien dans l'historique, qui est lu par les propriétaires
            if not can_manage(name, repo, i):
                raise PermissionError(T("Seul l'auteur de la note (ou un administrateur) peut la supprimer."))
            with _db_write, db() as con:
                con.execute("DELETE FROM issues WHERE id=?", (i["id"],))
            return redirect(url(name, "issues") + "?" + urlencode({"msg": T("Note privée #{n} supprimée.", n=number)}))
        need_repo(name, 3)
        with _db_write, db() as con:
            con.execute("DELETE FROM issues WHERE id=?", (i["id"],))
            audit(con, "a supprimé la demande #{n} « {title} » de {repo}", repo=name, n=number, title=i["title"])
        return redirect(url(name, "issues") + "?" + urlencode({"msg": T("Demande #{n} supprimée.", n=number)}))
    if action == "subscribe":
        need_repo(name, GUEST)
        with _db_write, db() as con:
            con.execute("INSERT OR REPLACE INTO issue_subs(issue_id,user_id,sub) VALUES(?,?,?)",
                        (i["id"], REQ.user["id"], 1 if f.get("sub") == "1" else 0))
        return redirect(back + "?" + urlencode({"msg": T("Vous êtes abonné(e) à cette demande.") if f.get("sub") == "1"
                                                else T("Vous ne recevrez plus les notifications de cette demande.")}))
    if is_archived(repo):
        raise PermissionError(T("Ce dépôt est archivé."))
    need_repo(name, GUEST)
    manage = can_manage(name, repo, i)
    do = f.get("do", "comment")
    if action == "comment":
        if do in ("close", "reopen") and not manage:
            raise PermissionError(T("Il faut le rôle Planificateur (ou plus) pour fermer ou rouvrir une demande."))
        text = f.get("body", "").strip()
        parent = None
        if f.get("parent") == "0":
            parent = 0  # réponse à la description de la demande
        elif f.get("parent", "").isdigit():
            with db() as con:
                p = con.execute("SELECT id, parent_id FROM issue_events WHERE id=? AND issue_id=? AND kind='comment'",
                                (int(f["parent"]), i["id"])).fetchone()
            if not p:
                return redirect(back + "?" + urlencode({"err": T("Commentaire introuvable.")}))
            parent = p["id"] if p["parent_id"] is None else p["parent_id"]  # une réponse à une réponse rejoint le même fil
        if text:
            issue_event(i["id"], "comment", who, text[:65000], parent)
            if parent is not None:
                return redirect(f"{back}#c{parent}")
        elif do == "comment":
            return redirect(back + "?" + urlencode({"err": T("Le commentaire est vide.")}))
        if do == "close" and i["state"] == "open":
            issue_update(i["id"], state="closed", closed_at=now_iso(), closed_by=who)
            issue_event(i["id"], "closed", who)
        elif do == "reopen" and i["state"] == "closed":
            issue_update(i["id"], state="open", closed_at=None, closed_by=None)
            issue_event(i["id"], "reopened", who)
        return redirect(back)
    if action == "react":
        emoji = f.get("emoji", "")
        try:
            eid = int(f.get("eid") or 0)
        except ValueError:
            eid = -1
        if emoji not in REACTIONS:
            raise NotFound(T("Réaction inconnue"))
        with _db_write, db() as con:
            if eid and not con.execute("SELECT 1 FROM issue_events WHERE id=? AND issue_id=? AND kind='comment' AND deleted IS NULL",
                                       (eid, i["id"])).fetchone():
                raise NotFound(T("Commentaire introuvable"))
            args = (i["id"], eid, REQ.user["id"], emoji)
            if con.execute("SELECT 1 FROM reactions WHERE issue_id=? AND event_id=? AND user_id=? AND emoji=?", args).fetchone():
                con.execute("DELETE FROM reactions WHERE issue_id=? AND event_id=? AND user_id=? AND emoji=?", args)
            else:
                con.execute("INSERT INTO reactions(issue_id,event_id,user_id,emoji,created) VALUES(?,?,?,?,?)", (*args, now_iso()))
        return redirect(f"{back}#c{eid}")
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
                raise NotFound(T("Commentaire introuvable"))
            if c["author"] != who and not admin:
                raise PermissionError(T("Seul l'auteur d'un commentaire ou un administrateur peut le supprimer."))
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
            if c["author"] != who and not private:  # pas de trace d'une note privée dans l'historique
                audit(con, "a supprimé un commentaire de {user} dans la demande #{n} de {repo}", repo=name,
                      user=c["author"], n=number)
        anchor = f"#c{c['parent_id']}" if c["parent_id"] is not None else ""
        return redirect(back + "?" + urlencode({"msg": T("Commentaire supprimé.")}) + anchor)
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
                raise NotFound(T("Commentaire introuvable"))
            if c["author"] != who:
                raise PermissionError(T("Seul l'auteur d'un commentaire peut le modifier."))
            if not text:
                return redirect(back + "?" + urlencode({"err": T("Le commentaire est vide.")}))
            if text != c["body"]:
                con.execute("UPDATE issue_events SET body=?, edited=? WHERE id=?", (text, now_iso(), cid))
        return redirect(f"{back}#c{cid}")
    if not manage:
        raise PermissionError(T("Il faut le rôle Planificateur (ou plus) pour modifier une demande."))
    from . import pages_tasks as tasks
    if action in tasks.ACTIONS:
        return tasks.post_action(name, i, action, f)
    if action == "status":
        # Tableau : colonne « todo », « doing » ou « done » (fermée).
        col = f.get("col", "")
        if col not in ("todo", "doing", "done"):
            raise NotFound(T("Colonne inconnue"))
        if col == "done":
            if i["state"] == "open":
                issue_update(i["id"], state="closed", closed_at=now_iso(), closed_by=who)
                issue_event(i["id"], "closed", who)
        else:
            status = "doing" if col == "doing" else ""
            if i["state"] != "open":
                issue_update(i["id"], state="open", closed_at=None, closed_by=None, status=status)
                issue_event(i["id"], "reopened", who)
            elif status != (i.get("status") or ""):
                issue_update(i["id"], status=status)
                issue_event(i["id"], "moved", who, col)
        if f.get("ajax"):
            return 200, "text/plain; charset=utf-8", "ok", {}
        return redirect(url(name, "board"))
    if action == "publish":
        if private:
            issue_update(i["id"], private=0)
            issue_event(i["id"], "published", who)
        return redirect(back + "?" + urlencode({"msg": T("La demande est maintenant visible par tous ceux qui ont accès au dépôt.")}))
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
        if private:
            return redirect(back + "?" + urlencode({"err": T("Une note privée ne peut pas être assignée.")}))
        assignee = f.get("assignee", "")
        if assignee and assignee not in {v for v, _ in assignable(name)}:
            return redirect(back + "?" + urlencode({"err": T("Cette personne ne peut pas recevoir de demande sur ce dépôt.")}))
        if assignee != i["assignee"]:
            issue_update(i["id"], assignee=assignee)
            issue_event(i["id"], "assigned", who, assignee)
            if i["assignee"]:
                notify_issue(i["id"], "unassigned", who, i["assignee"])  # l'ancien assigné (personne ou équipe) est prévenu
        return redirect(back)
    if action == "milestone":
        ms = " ".join(f.get("milestone", "").split())[:60]
        if ms != (i.get("milestone") or ""):
            issue_update(i["id"], milestone=ms)
            issue_event(i["id"], "milestone", who, ms)
        return redirect(back)
    if action == "labels":
        labels = clean_labels(f.get("labels"))
        if labels != i["labels"]:
            issue_update(i["id"], labels=labels)
            issue_event(i["id"], "labels", who, labels)
        return redirect(back)
    raise NotFound(T("Action inconnue"))
