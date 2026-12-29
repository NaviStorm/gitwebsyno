"""Discussions d'un dépôt : questions, idées, annonces ; des échanges qui ne sont pas des tâches à fermer.

Droits : Invité = voir, ouvrir, répondre et réagir ; auteur d'une discussion = la modifier, la fermer et choisir la
réponse ; Planificateur et plus = le faire sur toutes, et verrouiller ; Mainteneur et plus = publier une annonce et
épingler ; Propriétaire = supprimer. Un réglage du dépôt les désactive (rien n'est effacé).
"""
from urllib.parse import quote, urlencode

from .i18n import T, TDict
from .config import e, NotFound, redirect, REQ, url
from .db import _db_write, db, now_iso
from .gitrepo import find_repos, gconf, is_archived
from .accounts import acc, audit, GUEST, ISSUES, MAINTAIN, me, need_repo, OWNER, repo_access_list, ROLE_LABEL, ROLE_NAMES
from .mail import notify_discussion
from .pages_issues import (
    comment_html, ICON_BELL, ICON_DONE, ICON_LINK, ICON_LOCK, ICON_TRASH, mentionable, reactions_html, REACTIONS, sidebar_section, thread_html)
from .web import avatar, flash_from, ICON_DISCUSSION, md_block, md_textarea, mini_form, page, repo_header, when, who_html

CATEGORIES = TDict({"general": "Général", "ideas": "Idées", "qa": "Questions et réponses", "announcements": "Annonces", "show": "Présentations"})
CATEGORY_ICON = {"general": "💬", "ideas": "💡", "qa": "🙏", "announcements": "📣", "show": "🙌"}
CATEGORY_HELP = TDict({"general": "Tout ce qui n’entre pas ailleurs", "ideas": "Proposer et débattre d’une évolution",
                       "qa": "Demander de l’aide ; une réponse peut être choisie", "announcements": "Nouvelles du projet (mainteneurs)",
                       "show": "Montrer ce que vous avez fait"})
MAX_TEXT = 65000


# --------------------------------------------------------------------------- base

def enabled(repo):
    return gconf(repo, "gitwebsyno.discussions", "true").lower() != "false"


def need_enabled(repo):
    if not enabled(repo):
        raise NotFound(T("Les discussions sont désactivées pour ce dépôt."))


def discussion_url(name, number):
    return url(name, f"discussion/{number}")


def discussion_get(name, number):
    with db() as con:
        r = con.execute("SELECT * FROM discussions WHERE repo=? AND number=?", (name, number)).fetchone()
    if not r:
        raise NotFound(T("Discussion #{n} introuvable", n=number))
    return dict(r)


def can_moderate(name):
    return acc().repo(name) >= ISSUES


def can_manage(name, d):
    """Modifier, fermer, rouvrir, choisir la réponse : l'auteur, ou Planificateur et plus."""
    return can_moderate(name) or bool(me() and d["author"] == me())


def allowed_categories(name, current=""):
    """Une annonce demande le rôle Mainteneur ; la catégorie actuelle reste toujours possible."""
    return [k for k in CATEGORIES if k != "announcements" or k == current or acc().repo(name) >= MAINTAIN]


def _title(f):
    return " ".join(f.get("title", "").split())[:300]


def _num(v):
    """Identifiant reçu d'un formulaire ; 0 s'il n'en est pas un."""
    return int(v) if v.isascii() and v.isdigit() and len(v) < 16 else 0


# --------------------------------------------------------------------------- affichage

def category_badge(name, cat):
    return (f'<a class="badge label" href="{url(name, "discussions", category=cat)}">{CATEGORY_ICON.get(cat, "")} '
            f'{e(CATEGORIES.get(cat, cat))}</a>')


def badges(d):
    out = ""
    if d["pinned"]:
        out += f'<span class="badge label">📌 {T("Épinglée")}</span>'
    if d["locked"]:
        out += f'<span class="badge label">🔒 {T("Verrouillée")}</span>'
    if d["answer_id"]:
        out += f' <span class="badge green">✓ {T("Répondue")}</span>'
    return out


def state_badge(d):
    if d["state"] == "open":
        return f'<span class="state state-open">{ICON_DISCUSSION} {T("Ouverte")}</span>'
    return f'<span class="state state-merged">{ICON_DONE} {T("Fermée")}</span>'


def category_select(name, cur="general"):
    return '<select name="category">' + "".join(
        f'<option value="{k}"{" selected" if k == cur else ""}>{CATEGORY_ICON[k]} {e(CATEGORIES[k])}</option>'
        for k in allowed_categories(name, cur)) + "</select>"


def page_discussions(name, repo, q):
    need_repo(name, GUEST)
    need_enabled(repo)
    state = q.get("state") if q.get("state") in ("open", "closed", "unanswered") else "open"
    cat = q.get("category") if q.get("category") in CATEGORIES else ""
    where = {"open": "state='open'", "closed": "state='closed'",
             "unanswered": "state='open' AND category='qa' AND answer_id IS NULL"}[state]
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT d.*, (SELECT COUNT(*) FROM discussion_comments c WHERE c.discussion_id=d.id AND c.deleted IS NULL) AS n "
            f"FROM discussions d WHERE repo=? AND {where} AND (?='' OR category=?) ORDER BY pinned DESC, updated DESC, id DESC",
            (name, cat, cat))]
        counts = con.execute("SELECT COALESCE(SUM(state='open'),0), COALESCE(SUM(state='closed'),0), "
                             "COALESCE(SUM(state='open' AND category='qa' AND answer_id IS NULL),0) FROM discussions "
                             "WHERE repo=? AND (?='' OR category=?)", (name, cat, cat)).fetchone()
        per_cat = {r["category"]: r["n"] for r in con.execute(
            f"SELECT category, COUNT(*) AS n FROM discussions WHERE repo=? AND {where} GROUP BY category", (name,))}
    items = ""
    for d in rows:
        info = T("#{n} ouverte {when} par {who}", n=d["number"], when=when(d["created"]), who=f'<b>{e(d["author"] or "?")}</b>')
        com = f'<span class="muted">💬 {d["n"]}</span>' if d["n"] else ""
        items += (f'<tr data-name="{e(d["title"].lower())}"><td class="n pr-row"><span class="dcat" title="{e(CATEGORIES.get(d["category"], ""))}">'
                  f'{CATEGORY_ICON.get(d["category"], "")}</span><div><a class="t" href="{discussion_url(name, d["number"])}">{e(d["title"])}</a> '
                  f'{badges(d)}<div class="muted small">{info} · {T("activité {when}", when=when(d["updated"]))}</div></div></td>'
                  f'<td class="right">{com}</td></tr>')
    tabs = "".join(
        f'<a class="{"on" if k == state else ""}" href="{url(name, "discussions", state=k if k != "open" else "", category=cat)}">{lbl} '
        f'<span class="count">{n}</span></a>'
        for k, lbl, n in (("open", T("Ouvertes"), counts[0]), ("closed", T("Fermées"), counts[1]), ("unanswered", T("Sans réponse"), counts[2])))
    st = state if state != "open" else ""
    nav = (f'<li{"" if cat else " class=on"}><a href="{url(name, "discussions", state=st)}">{T("Toutes les catégories")}</a></li>'
           + "".join(f'<li{" class=on" if k == cat else ""}><a href="{url(name, "discussions", category=k, state=st)}" title="{e(CATEGORY_HELP[k])}">'
                     f'{CATEGORY_ICON[k]} {e(lbl)} <span class="count">{per_cat.get(k, 0)}</span></a></li>' for k, lbl in CATEGORIES.items()))
    new_btn = ("" if is_archived(repo) else
               f'<a class="btn green" href="{url(name, "discussions/new", category=cat)}">{T("Nouvelle discussion")}</a>')
    body = (flash_from(q) + f'<div class="bar"><input type="search" id="gws-filter" placeholder="{T("Filtrer les discussions…")}">'
            f'<span class="grow"></span>{new_btn}</div><div class="dgrid"><nav class="box wikiside"><ul>{nav}</ul></nav>'
            f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{items}</tbody></table>' if items else f'<div class="empty">{T("Aucune discussion ici.")}</div>')
            + "</div></div>")
    return page(f"{T('Discussions')} · {name}", body, repo_header(name, "discussions"))


def page_discussion_new(name, repo, q):
    need_repo(name, GUEST)
    need_enabled(repo)
    if is_archived(repo):
        raise PermissionError(T("Ce dépôt est archivé."))
    cat = q.get("category") if q.get("category") in allowed_categories(name) else "general"
    hint = "".join(f'<li>{CATEGORY_ICON[k]} <b>{e(CATEGORIES[k])}</b> : {e(CATEGORY_HELP[k])}</li>' for k in allowed_categories(name))
    body = (flash_from(q) + f'<form method="post" action="{url(name, "discussions/new")}" class="box prform"><div class="pad">'
            f'<h2 style="margin-top:0">{T("Nouvelle discussion")}</h2>'
            f'<input type="text" name="title" class="title" required maxlength="300" placeholder="{T("Titre")}" value="{e(q.get("title", ""))}">'
            f'<label class="lbl">{T("Catégorie")}</label>{category_select(name, cat)}<ul class="muted small">{hint}</ul>'
            + md_textarea("body", 10, T("Description (Markdown)"), users=mentionable(name))
            + f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Ouvrir la discussion")}</button></div></div></form>')
    return page(f"{T('Nouvelle discussion')} · {name}", body, repo_header(name, "discussions"))


def _participants(d, comments):
    out = []
    for u in [d["author"]] + [c["author"] for c in comments if not c["deleted"]]:
        if u and u not in out:
            out.append(u)
    return out


def _reactions(did):
    out = {}
    with db() as con:
        for r in con.execute("SELECT r.comment_id, r.emoji, u.username FROM discussion_reactions r JOIN users u ON u.id=r.user_id "
                             "WHERE r.discussion_id=? ORDER BY r.id", (did,)):
            out.setdefault(r["comment_id"], {}).setdefault(r["emoji"], []).append(r["username"])
    return out


def _comment(d, c, replies, du, users, can_write, manage):
    """Un commentaire, ses réponses et, dans une question, le bouton qui en fait la réponse choisie."""
    form = ""
    if can_write:
        form = (f'<div class="replyform" id="r{c["id"]}" hidden><form method="post" action="{du}/comment">'
                f'<input type="hidden" name="parent" value="{c["id"]}">'
                + md_textarea("body", 3, T("Répondre à {who} (Markdown, @pseudo)", who=c["author"] or "?"), users=users, required=True)
                + f'<div class="bar" style="margin:0"><span class="grow"></span><button type="button" class="btn replycancel">{T("Annuler")}</button>'
                  f'<button class="btn green">{T("Répondre")}</button></div></form></div>')
    chosen = d["answer_id"] == c["id"]
    bar = f'<span class="ok">✓ {T("Réponse choisie")}</span>' if chosen else ""
    if d["category"] == "qa" and manage and not c["deleted"]:
        bar += (mini_form(du + "/unanswer", {}, "", T("Retirer ce choix"), "btn small") if chosen else
                mini_form(du + "/answer", {"id": c["id"]}, "", "✓ " + T("Choisir comme réponse"), "btn small"))
    inner = (f'<div class="answerbar">{bar}</div>' if bar else "") + thread_html(replies, form, c["id"], can_write)
    out = comment_html(c, "a commenté", inner, reply_to=c["id"] if can_write else None)
    return f'<div class="answer">{out}</div>' if chosen else out


def page_discussion(name, repo, number, q):
    need_repo(name, GUEST)
    need_enabled(repo)
    d = discussion_get(name, number)
    who, a = me(), acc()
    from .notifications import mark_read
    mark_read(REQ.user["id"], name, "discussion", number)
    archived = is_archived(repo)
    moderate = can_moderate(name) and not archived
    manage = can_manage(name, d) and not archived
    can_write = not archived and (moderate or not d["locked"])
    du = discussion_url(name, number)
    users = mentionable(name)
    title = f"{d['title']} · {T('Discussion #{n}', n=number)} · {name}"
    head = (f'<div class="ihead"><h1>{e(d["title"])} <span class="muted">#{number}</span></h1><span class="ibtns">'
            + (f'<a class="btn" href="{du}?edit=1">{T("Modifier")}</a>' if manage else "")
            + ("" if archived else f'<a class="btn green" href="{url(name, "discussions/new")}">{T("Nouvelle discussion")}</a>')
            + f'</span></div><div class="bar isub">{state_badge(d)}{category_badge(name, d["category"])}{badges(d)}<span class="muted">'
            + T("{who} a ouvert cette discussion {when}", who=f'<b>{e(d["author"] or "?")}</b>', when=when(d["created"])) + "</span></div>")
    if q.get("edit") and manage:
        body = (head + flash_from(q) + f'<form method="post" action="{du}/edit" class="box prform"><div class="pad">'
                f'<input type="text" name="title" class="title" required maxlength="300" value="{e(d["title"])}">'
                f'<label class="lbl">{T("Catégorie")}</label>{category_select(name, d["category"])}'
                + md_textarea("body", 12, value=d["body"], users=users)
                + f'<div class="bar" style="margin:0"><span class="grow"></span><a class="btn" href="{du}">{T("Annuler")}</a>'
                  f'<button class="btn green">{T("Enregistrer")}</button></div></div></form>')
        return page(title, body, repo_header(name, "discussions"))
    with db() as con:
        comments = [dict(r) for r in con.execute("SELECT * FROM discussion_comments WHERE discussion_id=? ORDER BY id", (d["id"],))]
        sub = con.execute("SELECT sub FROM discussion_subs WHERE discussion_id=? AND user_id=?", (d["id"], REQ.user["id"])).fetchone()
    roles = {p["username"]: ROLE_LABEL[ROLE_NAMES[p["level"]]] for p in repo_access_list(name)}
    # Lu par comment_html et reactions_html, communs avec les demandes.
    REQ.issue_edit = dict(url=du, users=users, who=who if can_write else None, admin=a.admin, roles=roles, author=d["author"], me=who,
                          react=not archived, reactions=_reactions(d["id"]))
    replies = {}
    for c in comments:
        if c["parent_id"]:
            replies.setdefault(c["parent_id"], []).append(c)
    top = [c for c in comments if not c["parent_id"]]
    n = sum(1 for c in comments if not c["deleted"])
    text = d["body"].strip()
    edited = f' <span class="muted small" title="{e(d["edited"])}">{T("(modifié)")}</span>' if d["edited"] else ""
    role = roles.get(d["author"])
    main = (f'<div class="comment opener" id="c0"><div class="chead">{who_html(d["author"])} '
            f'<span class="muted">{T("a ouvert la discussion")} {when(d["created"])}</span>{edited}<span class="grow"></span>'
            + (f'<span class="badge">{e(role)}</span>' if role else "") + "</div>"
            + (md_block(text, "discussionbody") if text else f'<div class="pad muted"><i>{T("Pas de description.")}</i></div>')
            + reactions_html(0) + "</div>")
    answer = next((c for c in top if c["id"] == d["answer_id"]), None)
    if answer:
        main += (f'<div class="flash"><a href="#c{answer["id"]}">✓ '
                 + T("Voir la réponse choisie, de {who}", who=e(answer["author"] or "?")) + "</a></div>")
    main += f'<h3 class="addc">{T("{n} commentaires" if n > 1 else "{n} commentaire", n=n)}</h3>'
    main += "".join(_comment(d, c, replies.get(c["id"], ()), du, users, can_write, manage) for c in top)
    if archived:
        main += f'<div class="box pad muted">{T("Dépôt archivé : les discussions sont en lecture seule.")}</div>'
    elif not can_write:
        main += f'<div class="box pad muted">{ICON_LOCK} {T("Cette discussion est verrouillée : on ne peut plus y répondre.")}</div>'
    if can_write or manage:
        # Verrouillée : l'auteur ne peut plus écrire, mais garde le droit de la fermer.
        state_btn = ""
        if manage:
            state_btn = (f'<button class="btn" name="do" value="close" formnovalidate>{ICON_DONE} {T("Fermer la discussion")}</button>'
                         if d["state"] == "open" else
                         f'<button class="btn" name="do" value="reopen" formnovalidate>{ICON_DISCUSSION} {T("Rouvrir la discussion")}</button>')
        box = send = ""
        if can_write:
            box = (f'<h3 class="addc">{T("Ajouter un commentaire")}</h3><div class="box"><div class="pad">'
                   + md_textarea("body", 5, T("Utilisez Markdown pour mettre en forme votre commentaire (@ pour mentionner)"), users=users)
                   + "</div></div>")
            send = f'<button class="btn green" name="do" value="comment">{T("Commenter")}</button>'
        main += (f'<form method="post" action="{du}/comment" class="newcomment">{box}'
                 f'<div class="bar cbtns"><span class="grow"></span>{state_btn}{send}</div></form>')
    # Colonne latérale.
    side = sidebar_section("cat", T("Catégorie"), category_badge(name, d["category"]))
    people = _participants(d, comments)
    receiving = bool(sub["sub"]) if sub else who in people
    side += sidebar_section(
        "notif", T("Notifications"),
        mini_form(du + "/subscribe", {"sub": "0" if receiving else "1"}, "",
                  f'{ICON_BELL} {T("Se désabonner") if receiving else T("S’abonner")}', "btn wide")
        + f'<p class="muted small">{T("Vous recevez les notifications de cette discussion.") if receiving else T("Vous ne recevez pas les notifications de cette discussion.")}</p>')
    side += sidebar_section("people", T("Participants ({n})", n=len(people)),
                            "".join(f'<a href="/{quote(p)}" title="{e(p)}">{avatar(p)}</a> ' for p in people))
    acts = f'<a href="#" class="act" data-copylink="{e(du)}">{ICON_LINK} {T("Copier le lien")}</a>'
    if a.repo(name) >= MAINTAIN and not archived:
        acts += mini_form(du + "/pin", {"on": "0" if d["pinned"] else "1"}, "", "📌 " + (T("Désépingler") if d["pinned"] else T("Épingler")), "act")
    if moderate:
        acts += mini_form(du + "/lock", {"on": "0" if d["locked"] else "1"}, "",
                          f'{ICON_LOCK} {T("Déverrouiller") if d["locked"] else T("Verrouiller")}', "act")
    if a.repo(name) >= OWNER:
        acts += mini_form(du + "/delete", {}, "", f"{ICON_TRASH} {T('Supprimer la discussion')}", "act red",
                          T("Supprimer la discussion #{n} et tous ses commentaires ?", n=number))
    side += f'<div class="sb actions">{acts}</div>'
    body = head + flash_from(q) + f'<div class="issue-grid"><div class="imain">{main}</div><aside class="iside">{side}</aside></div>'
    return page(title, body, repo_header(name, "discussions"))


# --------------------------------------------------------------------------- actions

def post_discussion_new(name, repo, f):
    need_repo(name, GUEST)
    need_enabled(repo)
    if is_archived(repo):
        raise PermissionError(T("Ce dépôt est archivé."))
    title, cat = _title(f), f.get("category", "general")
    if cat not in CATEGORIES:
        cat = "general"
    if not title:
        return redirect(url(name, "discussions/new", category=cat, err=T("Le titre est obligatoire.")))
    if cat not in allowed_categories(name):
        raise PermissionError(T("Il faut le rôle Mainteneur (ou plus) pour publier une annonce."))
    t, body = now_iso(), f.get("body", "")[:MAX_TEXT]
    with _db_write, db() as con:
        n = con.execute("SELECT COALESCE(MAX(number),0)+1 FROM discussions WHERE repo=?", (name,)).fetchone()[0]
        did = con.execute("INSERT INTO discussions(repo,number,title,body,category,author,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                          (name, n, title, body, cat, me(), t, t)).lastrowid
    notify_discussion(did, "opened", me(), body)
    return redirect(discussion_url(name, n))


def _update(did, **fields):
    with _db_write, db() as con:
        con.execute(f"UPDATE discussions SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), did))


def post_discussion_action(name, repo, number, action, f):
    need_repo(name, GUEST)
    need_enabled(repo)
    d = discussion_get(name, number)
    back, who, did = discussion_url(name, number), me(), d["id"]

    def done(msg="", err="", anchor=""):
        p = {"err": err} if err else {"msg": msg} if msg else {}
        return redirect(back + ("?" + urlencode(p) if p else "") + anchor)

    if action == "subscribe":
        on = f.get("sub") == "1"
        with _db_write, db() as con:
            con.execute("INSERT OR REPLACE INTO discussion_subs(discussion_id,user_id,sub) VALUES(?,?,?)", (did, REQ.user["id"], int(on)))
        return done(T("Vous êtes abonné(e) à cette discussion.") if on else T("Vous ne recevrez plus les notifications de cette discussion."))
    if action == "delete":
        need_repo(name, OWNER)
        with _db_write, db() as con:
            con.execute("DELETE FROM discussions WHERE id=?", (did,))
            con.execute("DELETE FROM notifications WHERE repo=? AND type='discussion' AND number=?", (name, number))
            audit(con, "a supprimé la discussion #{n} « {title} » de {repo}", repo=name, n=number, title=d["title"])
        return redirect(url(name, "discussions", msg=T("Discussion #{n} supprimée.", n=number)))
    if is_archived(repo):
        raise PermissionError(T("Ce dépôt est archivé."))
    moderate, manage = can_moderate(name), can_manage(name, d)
    if action in ("comment", "comment_edit") and d["locked"] and not moderate and f.get("body", "").strip():
        raise PermissionError(T("Cette discussion est verrouillée : on ne peut plus y répondre."))
    if action == "comment":
        return _post_comment(d, f, manage, done)
    if action == "react":
        return _post_react(did, f, done)
    if action == "comment_edit":
        text = f.get("body", "").strip()[:MAX_TEXT]
        with _db_write, db() as con:
            c = _comment_row(con, did, _num(f.get("id", "")))
            if c["author"] != who:
                raise PermissionError(T("Seul l'auteur d'un commentaire peut le modifier."))
            if not text:
                return done(err=T("Le commentaire est vide."))
            if text != c["body"]:
                con.execute("UPDATE discussion_comments SET body=?, edited=? WHERE id=?", (text, now_iso(), c["id"]))
        return done(anchor=f"#c{c['id']}")
    if action == "comment_delete":
        return _post_comment_delete(name, d, _num(f.get("id", "")), done)
    if action == "pin":
        need_repo(name, MAINTAIN)
        _update(did, pinned=int(f.get("on") == "1"))
        return done()
    if action == "lock":
        if not moderate:
            raise PermissionError(T("Il faut le rôle Planificateur (ou plus) pour verrouiller une discussion."))
        _update(did, locked=int(f.get("on") == "1"))
        return done()
    if not manage:
        raise PermissionError(T("Seul l'auteur de la discussion, ou un Planificateur (ou plus), peut la modifier."))
    if action == "edit":
        title, cat, body = _title(f) or d["title"], f.get("category", d["category"]), f.get("body", "")[:MAX_TEXT]
        if cat not in allowed_categories(name, d["category"]):
            raise PermissionError(T("Il faut le rôle Mainteneur (ou plus) pour publier une annonce."))
        fields = dict(title=title, body=body, category=cat)
        if body != d["body"]:
            fields["edited"] = now_iso()
        if cat != "qa":
            fields["answer_id"] = None
        _update(did, **fields)
        return done()
    if action == "answer":
        if d["category"] != "qa":
            return done(err=T("On ne choisit une réponse que dans « Questions et réponses »."))
        with _db_write, db() as con:
            c = _comment_row(con, did, _num(f.get("id", "")))
            if c["parent_id"]:
                raise NotFound(T("Commentaire introuvable"))
            con.execute("UPDATE discussions SET answer_id=?, updated=? WHERE id=?", (c["id"], now_iso(), did))
        if d["answer_id"] != c["id"]:
            notify_discussion(did, "answered", who, c["body"], c["author"])
        return done(anchor=f"#c{c['id']}")
    if action == "unanswer":
        _update(did, answer_id=None)
        return done()
    raise NotFound(T("Action inconnue"))


def _comment_row(con, did, cid):
    c = con.execute("SELECT * FROM discussion_comments WHERE id=? AND discussion_id=? AND deleted IS NULL", (cid, did)).fetchone()
    if not c:
        raise NotFound(T("Commentaire introuvable"))
    return dict(c)


def _post_comment(d, f, manage, done):
    do, text, who = f.get("do", "comment"), f.get("body", "").strip()[:MAX_TEXT], me()
    if do in ("close", "reopen") and not manage:
        raise PermissionError(T("Seul l'auteur de la discussion, ou un Planificateur (ou plus), peut la modifier."))
    if do == "comment" and not text:
        return done(err=T("Le commentaire est vide."))
    cid = parent = None
    if text:
        t = now_iso()
        with _db_write, db() as con:
            if f.get("parent"):
                p = con.execute("SELECT id, parent_id FROM discussion_comments WHERE id=? AND discussion_id=?",
                                (_num(f["parent"]), d["id"])).fetchone()
                if not p:
                    raise NotFound(T("Commentaire introuvable"))
                parent = p["parent_id"] or p["id"]  # une réponse à une réponse rejoint le même fil
            cid = con.execute("INSERT INTO discussion_comments(discussion_id,author,body,created,parent_id) VALUES(?,?,?,?,?)",
                              (d["id"], who, text, t, parent)).lastrowid
            con.execute("UPDATE discussions SET updated=? WHERE id=?", (t, d["id"]))
        notify_discussion(d["id"], "comment", who, text)
    state = {"close": "closed", "reopen": "open"}.get(do)
    if state and state != d["state"]:
        _update(d["id"], state=state, updated=now_iso())
        notify_discussion(d["id"], "closed" if do == "close" else "reopened", who)
    return done(anchor=f"#c{cid}" if cid else "")


def _post_react(did, f, done):
    emoji, eid = f.get("emoji", ""), _num(f.get("eid", ""))
    if emoji not in REACTIONS:
        raise NotFound(T("Réaction inconnue"))
    with _db_write, db() as con:
        if eid:
            _comment_row(con, did, eid)
        args = (did, eid, REQ.user["id"], emoji)
        if not con.execute("DELETE FROM discussion_reactions WHERE discussion_id=? AND comment_id=? AND user_id=? AND emoji=?", args).rowcount:
            con.execute("INSERT INTO discussion_reactions(discussion_id,comment_id,user_id,emoji) VALUES(?,?,?,?)", args)
    return done(anchor=f"#c{eid}")


def _post_comment_delete(name, d, cid, done):
    """Son auteur ou un administrateur. Un commentaire qui a des réponses laisse une mention, pour garder le fil."""
    who = me()
    with _db_write, db() as con:
        c = _comment_row(con, d["id"], cid)
        if c["author"] != who and not acc().admin:
            raise PermissionError(T("Seul l'auteur d'un commentaire ou un administrateur peut le supprimer."))
        if con.execute("SELECT 1 FROM discussion_comments WHERE parent_id=?", (cid,)).fetchone():
            note = "Commentaire supprimé par son auteur." if c["author"] == who else "Commentaire supprimé par un administrateur."
            con.execute("UPDATE discussion_comments SET body='', deleted=? WHERE id=?", (note, cid))
        else:
            con.execute("DELETE FROM discussion_comments WHERE id=?", (cid,))
            con.execute("DELETE FROM discussion_comments WHERE id=? AND deleted IS NOT NULL AND NOT EXISTS "
                        "(SELECT 1 FROM discussion_comments r WHERE r.parent_id=?)", (c["parent_id"], c["parent_id"]))
        con.execute("DELETE FROM discussion_reactions WHERE discussion_id=? AND comment_id=?", (d["id"], cid))
        con.execute("UPDATE discussions SET answer_id=NULL WHERE id=? AND answer_id=?", (d["id"], cid))
        if c["author"] != who:
            audit(con, "a supprimé un commentaire de {user} dans la discussion #{n} de {repo}", repo=name, user=c["author"], n=d["number"])
    return done(T("Commentaire supprimé."))


def search_discussions(names, query, limit):
    """Discussions des dépôts names (où elles sont activées) dont le titre, le texte ou un commentaire contient query."""
    repos = find_repos()
    names = [n for n in names if n in repos and enabled(repos[n])]
    if not names:
        return [], False
    like = f"%{query}%"
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT d.*, (SELECT body FROM discussion_comments c WHERE c.discussion_id=d.id AND c.body LIKE ? LIMIT 1) AS hitc "
            f"FROM discussions d WHERE repo IN ({','.join('?' * len(names))}) AND (title LIKE ? OR body LIKE ? OR hitc IS NOT NULL) "
            f"ORDER BY updated DESC LIMIT {limit + 1}", (like, *names, like, like))]
    return rows[:limit], len(rows) > limit
