"""Notifications dans l'interface : la cloche de l'en-tête et la page /-/notifications.

Elles sont créées pour les mêmes personnes que les e-mails (participants, mentions, assignation, revues,
abonnements), même sans serveur SMTP. Ouvrir la demande ou la PR les marque comme lues.
"""
from urllib.parse import urlencode

from .i18n import T
from .config import e, NotFound, redirect, REQ, url
from .db import _db_write, db
from .web import avatar, flash_from, ICON_DISCUSSION, ICON_ISSUE, ICON_PR, mini_form, page, when

ICON_BELL = ('<svg class="ico" viewBox="0 0 16 16"><path d="M8 16a2 2 0 0 0 1.985-1.75c.017-.137-.097-.25-.235-.25h-3.5c-.138 0'
             '-.252.113-.235.25A2 2 0 0 0 8 16ZM3 5a5 5 0 0 1 10 0v2.947c0 .05.015.098.042.139l1.703 2.555A1.519 1.519 0 0 1 13.482'
             ' 13H2.518a1.516 1.516 0 0 1-1.263-2.36l1.703-2.554A.255.255 0 0 0 3 7.947Zm5-3.5A3.5 3.5 0 0 0 4.5 5v2.947c0 .346-.102'
             '.683-.294.97l-1.703 2.556a.017.017 0 0 0-.003.01l.001.006c0 .002.002.004.004.006l.006.004.007.001h10.964l.007-.001.006'
             '-.004.004-.006.001-.007a.017.017 0 0 0-.003-.01l-1.703-2.554a1.745 1.745 0 0 1-.294-.97V5A3.5 3.5 0 0 0 8 1.5Z"/></svg>')


def unread_count(uid):
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read=0", (uid,)).fetchone()[0]


def bell_html():
    u = getattr(REQ, "user", None)
    if not u:
        return ""
    try:
        n = unread_count(u["id"])
    except Exception:  # noqa: BLE001 : base pas encore migrée
        n = 0
    badge = f'<span class="bellcount">{n if n < 100 else "99+"}</span>' if n else ""
    title = T("{n} notifications non lues", n=n) if n else T("Notifications")
    return f'<a href="/-/notifications" class="bell" title="{e(title)}">{ICON_BELL}{badge}</a>'


def mark_read(uid, repo, typ, number):
    """Appelé à l'ouverture d'une demande ou d'une PR."""
    with _db_write, db() as con:
        con.execute("UPDATE notifications SET read=1 WHERE user_id=? AND repo=? AND type=? AND number=? AND read=0",
                    (uid, repo, typ, number))


def _link(n):
    if n["type"] == "deps":
        return url(n["repo"], "deps")
    return url(n["repo"], {"issue": "issue", "discussion": "discussion"}.get(n["type"], "pull") + f"/{n['number']}")


def page_notifications(q):
    u = REQ.user
    if not u:
        return redirect("/-/login?" + urlencode({"next": "/-/notifications"}))
    show_all = q.get("all") == "1"
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM notifications WHERE user_id=?" + ("" if show_all else " AND read=0") + " ORDER BY id DESC LIMIT 300",
            (u["id"],))]
    unread = unread_count(u["id"])
    tabs = (f'<a class="{"" if show_all else "on"}" href="/-/notifications">{T("Non lues")} <span class="count">{unread}</span></a>'
            f'<a class="{"on" if show_all else ""}" href="/-/notifications?all=1">{T("Toutes")}</a>')
    items = []
    for n in rows:
        icon = {"issue": ICON_ISSUE, "discussion": ICON_DISCUSSION, "deps": ICON_BELL}.get(n["type"], ICON_PR)
        number = f' #{n["number"]}' if n["number"] else ""
        actor = f'{avatar(n["actor"])} <b>{e(n["actor"])}</b> ' if n["actor"] else ""
        items.append(
            f'<tr class="{"" if n["read"] else "unread"}"><td class="n">{icon}<div>'
            f'<a class="muted small" href="{url(n["repo"])}">{e(n["repo"])}{number}</a><br>'
            f'<a class="t" href="/-/notifications/open?id={n["id"]}">{e(n["title"])}</a>'
            f'<div class="muted small">{actor}{e(T(n["verb"]))} · {when(n["created"])}</div></div></td>'
            f'<td class="right">'
            + ("" if n["read"] else mini_form("/-/notifications", {"do": "read", "id": n["id"]}, "", "✓", "btn small"))
            + "</td></tr>")
    readall = (mini_form("/-/notifications", {"do": "readall"}, "", T("Tout marquer comme lu"), "btn") if unread else "")
    body = (flash_from(q) + f'<div class="bar"><h2 style="margin:0">{T("Notifications")}</h2><span class="grow"></span>{readall}</div>'
            + f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list notifs"><tbody>{"".join(items)}</tbody></table>' if items else
               f'<div class="empty">{T("Aucune notification.") if show_all else T("Aucune notification non lue.")}</div>')
            + "</div>")
    return page(T("Notifications"), body)


def open_notification(q):
    u = REQ.user
    if not u:
        return redirect("/-/login")
    try:
        nid = int(q.get("id") or 0)
    except ValueError:
        nid = 0
    with _db_write, db() as con:
        n = con.execute("SELECT * FROM notifications WHERE id=? AND user_id=?", (nid, u["id"])).fetchone()
        if not n:
            raise NotFound(T("Notification introuvable"))
        con.execute("UPDATE notifications SET read=1 WHERE user_id=? AND repo=? AND type=? AND number=?",
                    (u["id"], n["repo"], n["type"], n["number"]))
    return redirect(_link(dict(n)))


def post_notifications(f):
    u = REQ.user
    with _db_write, db() as con:
        if f.get("do") == "readall":
            con.execute("UPDATE notifications SET read=1 WHERE user_id=?", (u["id"],))
        elif f.get("do") == "read":
            con.execute("UPDATE notifications SET read=1 WHERE id=? AND user_id=?", (int(f.get("id") or 0), u["id"]))
    return redirect("/-/notifications")
