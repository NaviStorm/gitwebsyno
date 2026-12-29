"""Accueil, pages des organisations, des équipes et des espaces personnels."""
import os
import shutil
import sqlite3
from datetime import datetime
from urllib.parse import quote, urlencode

from .i18n import site_title, T
from .config import e, FormError, NotFound, redirect, REPOS_DIR, url
from .db import _db_write, db
from .gitrepo import find_repos, is_archived, refs, repo_description
from .keys import write_authorized_keys
from .accounts import (
    acc, db_rename_ns, get_user, namespace_taken, namespaces, need_org, org_members, org_teams,
    audit, audit_rows, role_tr, ROLE_LABEL, ROLES, tr, team_base, team_maintainer, team_get, team_label, team_url, valid_name)
from .prs import open_counts
from .stars import star_button, stars
from .web import (
    admin_tabs, audit_box, flash_from, ICON_BRANCH, ICON_GEAR, ICON_ORG, ICON_PR, ICON_REPO, ICON_TEAM, ICON_USER, mini_form,
    page, role_select, user_select, when, who_html)


def repo_cards(items, prs, starred, back):
    """back : page où ramène l'étoile (« home » ou « ns », voir stars.star_button)."""
    if not items:
        return ""
    return '<div class="cards">' + "".join(
        f'<div class="card" data-name="{e(i["name"].lower())}">'
        f'<h3>{ICON_REPO}<a href="{url(i["name"])}">{e(i["name"])}</a>'
        + (f' <span class="badge">{T("Archivé")}</span>' if i["archived"] else "") + star_button(i["name"], i["name"] in starred, back) + '</h3>'
        f'<div class="muted">{e(i["desc"]) if i["desc"] else "&nbsp;"}</div>'
        f'<div class="meta"><span>{ICON_BRANCH} {T("{n} branches" if i["branches"] > 1 else "{n} branche", n=i["branches"])}</span>'
        + (f'<a href="{url(i["name"], "pulls")}">{ICON_PR} {prs.get(i["name"], 0)} PR</a>' if prs.get(i["name"]) else "")
        + (f'<span>{T("Mis à jour {when}", when=when(i["date"]))}</span>' if i["date"] else f'<span>{T("Vide")}</span>')
        + "</div></div>" for i in items) + "</div>"


def repo_items(names, repos):
    items = []
    for name in names:
        path = repos[name]
        heads = refs(path)
        items.append(dict(name=name, desc=repo_description(path), branches=len(heads),
                          date=heads[0]["date"] if heads else "", archived=is_archived(path)))
    items.sort(key=lambda x: x["date"], reverse=True)
    return items


def page_index(q):
    a = acc()
    repos = find_repos()
    orgs = namespaces()[0]
    prs = open_counts()
    vis = [n for n in repos if a.repo(n)]
    starred = stars()
    favs = sorted(repo_items([n for n in vis if n in starred], repos), key=lambda i: i["name"].lower())
    fav_html = (f'<h2>{T("Favoris")} <span class="count">{len(favs)}</span></h2><div style="margin-bottom:24px">'
                f'{repo_cards(favs, prs, starred, "home")}</div>') if favs else ""
    org_html = ""
    shown_orgs = [o for o in sorted(orgs, key=str.lower) if a.sees_org(o)]
    if shown_orgs:
        cards = []
        for o in shown_orgs:
            n = sum(1 for r in vis if r.startswith(o + "/"))
            cards.append(f'<div class="card" data-name="{e(o.lower())}"><h3>{ICON_ORG}<a href="/{quote(o)}">{e(o)}</a></h3>'
                         f'<div class="muted">{e(orgs[o]["description"]) or "&nbsp;"}</div>'
                         f'<div class="meta"><span>{ICON_REPO} {T("{n} dépôts" if n > 1 else "{n} dépôt", n=n)}</span></div></div>')
        org_html = (f'<h2>{T("Organisations")} <span class="count">{len(shown_orgs)}</span></h2>'
                    f'<div class="cards" style="margin-bottom:24px">{"".join(cards)}</div>')
    loose = [n for n in vis if "/" not in n or n.split("/", 1)[0] not in orgs]
    items = repo_items(loose, repos)
    if items:
        cards = repo_cards(items, prs, starred, "home")
    elif not vis and not repos and a.admin:
        cards = ('<div class="box empty">' + T("Aucun dépôt trouvé dans {dir}.", dir=f'<span class="mono">{e(REPOS_DIR)}</span>')
                 + f'<br>{T("Vérifiez le volume monté et les droits d'accès.")}</div>')
    else:
        cards = f'<div class="box empty">{T("Aucun dépôt hors organisation.")}</div>'
    new_btn = f'<a class="btn green" href="/-/new">{T("Nouveau dépôt")}</a>' if a.create_targets() else ""
    body = (f'{fav_html}{org_html}<div class="bar"><h2 style="margin:0" class="grow">{T("Dépôts")} <span class="count">{len(items)}</span></h2>'
            f'<input type="search" id="gws-filter" placeholder="{T("Rechercher…")}">{new_btn}</div>{cards}')
    return page(site_title(), flash_from(q) + body)


def ns_header(ns, kind, tab):
    if kind == "org":
        tabs = [("repos", T("Dépôts"), f"/{quote(ns)}", ICON_REPO), ("teams", T("Équipes"), url(ns, "teams"), ICON_TEAM),
                ("members", T("Membres"), url(ns, "members"), ICON_USER)]
        if acc().org(ns) >= 3:
            tabs.append(("settings", T("Paramètres"), url(ns, "settings"), ICON_GEAR))
        icon = ICON_ORG
    else:
        tabs, icon = [("repos", T("Dépôts"), f"/{quote(ns)}", ICON_REPO)], ICON_USER
    t = "".join(f'<a class="{"on" if k == tab else ""}" href="{h}">{i}{lbl}</a>' for k, lbl, h, i in tabs)
    return f'<div class="repohead"><h1>{icon} <b><a href="/{quote(ns)}">{e(ns)}</a></b></h1><nav class="tabs">{t}</nav></div>'


def page_ns(ns, kind, q):
    a = acc()
    repos = find_repos()
    prs = open_counts()
    if kind == "org":
        need_org(ns, 0)
        org = namespaces()[0][ns]
        intro = f'<p class="muted">{e(org["description"])}</p>' if org["description"] else ""
    else:
        u = get_user(ns)
        intro = f'<p class="muted">{e(u["full_name"])}</p>' if u and u["full_name"] else ""
    names = [n for n in repos if n.startswith(ns + "/") and a.repo(n)]
    items = repo_items(names, repos)
    new_btn = (f'<a class="btn green" href="/-/new?{urlencode({"owner": ns})}">{T("Nouveau dépôt")}</a>'
               if a.can_create(ns) is None else "")
    if kind == "user" and get_user(ns):
        from .stats import contrib_box
        intro += contrib_box(ns)
    body = (flash_from(q) + intro + f'<div class="bar"><h2 style="margin:0" class="grow">{T("Dépôts")} <span class="count">{len(items)}</span></h2>'
            f'<input type="search" id="gws-filter" placeholder="{T("Rechercher un dépôt…")}">{new_btn}</div>'
            + (repo_cards(items, prs, stars(), "ns") or f'<div class="box empty">{T("Aucun dépôt visible ici.")}</div>'))
    return page(ns, body, ns_header(ns, kind, "repos"))


def page_org_members(org, q):
    need_org(org, 0)
    owner = acc().org(org) >= 3
    act = url(org, "members")
    rows = []
    for m in org_members(org):
        if owner:
            ctl = (mini_form(act, {"do": "set", "user": m["username"]}, role_select("role", m["role"], submit=True), T("Changer"), "btn hidden-js")
                   + mini_form(act, {"do": "remove", "user": m["username"]}, "", T("Retirer"), "btn red",
                               T("Retirer {user} de {org} ?", user=m["username"], org=org)))
        else:
            ctl = f'<span class="badge">{ROLE_LABEL.get(m["role"], m["role"])}</span>'
        rows.append(f'<tr><td class="n">{who_html(m["username"])}</td><td class="right">{ctl}</td></tr>')
    body = flash_from(q) + f'<div class="box"><div class="boxhead"><b>{T("Membres de l'organisation")}</b></div>'
    body += (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows
             else f'<div class="empty">{T("Aucun membre direct. Les équipes et les accès par dépôt donnent aussi des droits.")}</div>')
    body += "</div>"
    if owner:
        sel = user_select("user", [m["username"] for m in org_members(org)])
        body += (f'<div class="box"><div class="boxhead"><b>{T("Ajouter un membre")}</b></div><div class="pad">'
                 + (mini_form(act, {"do": "add"}, sel + role_select("role", "developer"), T("Ajouter"), "btn green") if sel
                    else f'<span class="muted">{T("Tous les utilisateurs sont déjà membres. Créez des comptes dans Administration.")}</span>')
                 + f'<p class="muted small">{T("Invité : demandes et tableau. Planificateur : gérer les demandes. Rapporteur : lire et cloner le code. Développeur : pousser, ouvrir et fusionner des PR. Mainteneur : paramètres des dépôts. Propriétaire : tout, dont membres, équipes, création et suppression de dépôts.")}</p></div></div>')
    return page(f"{T('Membres')} · {org}", body, ns_header(org, "org", "members"))


def team_ctx(org):
    """(gestionnaire ?, en-tête) : équipes d'une organisation, ou équipes globales si org == ""."""
    if org:
        need_org(org, 0)
        return acc().org(org) >= 3, ns_header(org, "org", "teams")
    if not acc().user:
        raise PermissionError(T("Connexion requise."))
    if acc().admin:
        # Mêmes onglets que les autres pages d'administration.
        return True, admin_tabs("teams")
    head = f'<div class="repohead"><h1>{ICON_TEAM} <b><a href="/-/teams">{T("Équipes")}</a></b></h1></div>'
    return False, head


def page_org_teams(org, q):
    owner, head = team_ctx(org)
    rows = []
    for tm in org_teams(org):
        scope = (T("{role} sur toute l'organisation", role=ROLE_LABEL[tm["role"]]) if tm["role"] else T("Accès par dépôt"))
        rows.append(f'<tr><td class="n">{ICON_TEAM}<div><a class="t" href="{team_url(tm)}"><b>{e(tm["name"])}</b></a>'
                    f'<div class="muted small">{e(tm["description"])}</div></div></td>'
                    f'<td class="right muted small">{T("{n} membres" if tm["nmembers"] > 1 else "{n} membre", n=tm["nmembers"])} · '
                    f'{T("{n} dépôts" if tm["nrepos"] > 1 else "{n} dépôt", n=tm["nrepos"])} · {scope}</td></tr>')
    body = flash_from(q)
    if not org:
        body += ('<p class="muted">' + T("Groupes d'utilisateurs indépendants des organisations. Le propriétaire d'un dépôt "
                                         "peut ajouter une équipe dans Paramètres → Accès, comme un utilisateur : tous ses membres reçoivent "
                                         "alors le rôle choisi.") + ("" if owner else " " + T("Seuls les administrateurs créent et modifient les équipes.")) + '</p>')
    body += f'<div class="box"><div class="boxhead"><b>{T("Équipes")}</b></div>'
    body += (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows else f'<div class="empty">{T("Aucune équipe.")}</div>') + "</div>"
    if owner:
        role = (f'<label class="lbl">{T("Rôle sur toute l'organisation")}</label>{role_select("role", "", T("Aucun (accès dépôt par dépôt)"))}'
                if org else "")
        body += (f'<form method="post" action="{team_base(org)}" class="box"><input type="hidden" name="do" value="create">'
                 f'<div class="boxhead"><b>{T("Nouvelle équipe")}</b></div><div class="pad">'
                 f'<label class="lbl">{T("Nom")}</label><input type="text" name="name" class="wide" required placeholder="dev">'
                 f'<label class="lbl">{T("Description")}</label><input type="text" name="description" class="wide">{role}'
                 f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Créer l'équipe")}</button></div></div></form>')
    return page(f"{T('Équipes')} · {org}" if org else T("Équipes"), body, head)


def page_team(org, tname, q):
    owner, head = team_ctx(org)
    t = team_get(org, tname)
    maint = owner or team_maintainer(t["id"])
    act = team_url(t)
    with db() as con:
        members = [dict(r) for r in con.execute(
            "SELECT u.username, m.maintainer FROM team_members m JOIN users u ON u.id=m.user_id WHERE m.team_id=? "
            "ORDER BY u.username COLLATE NOCASE", (t["id"],))]
        trepos = [dict(r) for r in con.execute("SELECT repo, role FROM repo_teams WHERE team_id=? ORDER BY repo", (t["id"],))]
    if not org:
        scope = T("Équipe globale : elle a accès aux dépôts listés ci-dessous, avec le rôle indiqué pour chacun.")
    elif t["role"]:
        scope = T("Rôle {role} sur tous les dépôts de {org}.", role=f'<b>{ROLE_LABEL[t["role"]]}</b>', org=e(org))
    else:
        scope = T("Pas de rôle sur toute l'organisation : seulement les dépôts listés ci-dessous.")
    body = (flash_from(q) + f'<h2 style="margin-top:0">{ICON_TEAM} {e(team_label(t)).replace("/", " / ")}</h2>'
            + (f'<p class="muted">{e(t["description"])}</p>' if t["description"] else "") + f"<p>{scope}</p>")
    rows = "".join(f'<tr><td class="n">{who_html(m["username"])}'
                   + (f' <span class="badge">{T("mainteneur")}</span>' if m["maintainer"] else "") + '</td><td class="right">'
                   + (mini_form(act, {"do": "maintainer", "user": m["username"], "on": "0" if m["maintainer"] else "1"}, "",
                                T("Retirer mainteneur") if m["maintainer"] else T("Nommer mainteneur"), "btn")
                      + mini_form(act, {"do": "remove_member", "user": m["username"]}, "", T("Retirer"), "btn red") if maint else "")
                   + "</td></tr>" for m in members)
    body += (f'<div class="box"><div class="boxhead"><b>{T("Membres")}</b> <span class="muted small">{T("(un mainteneur gère les membres et la description de l'équipe)")}'
             '</span></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucun membre.")}</div>'))
    if maint:
        sel = user_select("user", [m["username"] for m in members])
        if sel:
            body += f'<div class="pad">{mini_form(act, {"do": "add_member"}, sel, T("Ajouter"), "btn green")}</div>'
    body += "</div>"
    rows = ""
    for r in trepos:
        ctl = (mini_form(act, {"do": "set_repo", "repo": r["repo"]}, role_select("role", r["role"], submit=True), T("Changer"), "btn hidden-js")
               + mini_form(act, {"do": "remove_repo", "repo": r["repo"]}, "", T("Retirer"), "btn red")) if owner \
            else f'<span class="badge">{ROLE_LABEL.get(r["role"], r["role"])}</span>'
        rows += f'<tr><td class="n">{ICON_REPO}<a href="{url(r["repo"])}">{e(r["repo"])}</a></td><td class="right">{ctl}</td></tr>'
    body += (f'<div class="box"><div class="boxhead"><b>{T("Dépôts")}</b></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucun dépôt ajouté individuellement.")}</div>'))
    if owner:
        have = {r["repo"] for r in trepos}
        opts = "".join(f'<option value="{e(n)}">{e(n)}</option>' for n in sorted(find_repos())
                       if (not org or n.startswith(org + "/")) and n not in have)
        if opts:
            body += (f'<div class="pad">' + mini_form(act, {"do": "add_repo"},
                     f'<select name="repo" required><option value="">{T("— dépôt —")}</option>{opts}</select>' + role_select("role", "developer"),
                     T("Ajouter"), "btn green") + "</div>")
    body += "</div>"
    if maint:
        role = (f'<label class="lbl">{T("Rôle sur toute l'organisation")}</label>{role_select("role", t["role"], T("Aucun (accès dépôt par dépôt)"))}'
                if org and owner else "")
        body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="do" value="edit">'
                 f'<div class="boxhead"><b>{T("Modifier l'équipe")}</b></div><div class="pad">'
                 f'<label class="lbl">{T("Nom")}</label><input type="text" name="name" class="wide" required value="{e(t["name"])}">'
                 f'<label class="lbl">{T("Description")}</label><input type="text" name="description" class="wide" value="{e(t["description"])}">{role}'
                 f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></div></form>')
        body += audit_box(audit_rows(team_id=t["id"]), T("Historique de l'équipe"))
    if owner:
        body += (f'<div class="box setting danger"><div class="boxhead"><b>{T("Zone danger")}</b></div><div class="pad bar" style="margin:0">'
                 f'<span class="grow">{T("Supprimer l'équipe retire ses droits à ses membres.")}</span>'
                 + mini_form(act, {"do": "delete"}, "", T("Supprimer l'équipe"), "btn red", T("Supprimer l'équipe {name} ?", name=t["name"]))
                 + "</div></div>")
    return page(f"{t['name']} · {org}" if org else f"{t['name']} · {T('Équipes')}", body, head)


def page_org_settings(org, q):
    need_org(org, 3)
    o = namespaces(True)[0][org]
    act = url(org, "settings")
    n_repos = sum(1 for r in find_repos(True) if r.startswith(org + "/"))
    body = f'<h2 style="margin-top:0">{T("Paramètres de l'organisation")}</h2>' + flash_from(q)
    body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="section" value="general">'
             f'<div class="boxhead"><b>{T("Général")}</b></div><div class="pad">'
             f'<label class="lbl">{T("Description")}</label><input type="text" name="description" class="wide" maxlength="300" value="{e(o["description"])}">'
             f'<label><input type="checkbox" name="members_create" value="1"{" checked" if o["members_create"] else ""}> '
             f'{T("Les membres en écriture peuvent créer des dépôts")}</label>'
             f'<div class="bar"><span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    body += (f'<form method="post" action="{act}" class="box setting"><input type="hidden" name="section" value="rename">'
             f'<div class="boxhead"><b>{T("Renommer l'organisation")}</b></div><div class="pad">'
             f'<label class="lbl">{T("Nouveau nom")}</label><input type="text" name="new_name" class="wide" required value="{e(org)}">'
             '<p class="muted small">' + T("Le dossier {dir} est renommé sur le NAS. Les PR, équipes et droits suivent.",
                                           dir=f'<span class="mono">{e(org)}/</span>') + ' '
             f'{T("Mettez ensuite à jour vos clones :")} <span class="mono">git remote set-url origin …</span></p>'
             f'<div class="bar"><span class="grow"></span><button class="btn">{T("Renommer")}</button></div></div></form>')
    if acc().admin:
        body += (f'<form method="post" action="{act}" class="box setting danger"><input type="hidden" name="section" value="delete">'
                 f'<div class="boxhead"><b>{T("Zone danger · Suppression")}</b></div><div class="pad">'
                 + (f'<p>{T("L'organisation contient encore {n} dépôt(s) : déplacez-les ou supprimez-les d'abord.", n=n_repos)}</p>' if n_repos else
                    '<p>' + T("Tapez {name} pour confirmer. Les équipes et les membres sont supprimés.", name=f'<b class="mono">{e(org)}</b>') + '</p>'
                    '<input type="text" name="confirm" class="wide" autocomplete="off" required>'
                    f'<div class="bar"><span class="grow"></span><button class="btn red">{T("Supprimer l'organisation")}</button></div>')
                 + "</div></form>")
    return page(f"{T('Paramètres')} · {org}", body, ns_header(org, "org", "settings"))


def post_team(org, rest, f, done, full):
    """Création et gestion d'une équipe (org == "" : équipe globale). rest = "teams" ou "teams/<nom>".
    full : droits complets (administrateur, ou propriétaire de l'organisation) ; sinon, seuls les mainteneurs gèrent les membres."""
    do = f.get("do", "")
    base = team_base(org)
    if rest == "teams":
        if do != "create":
            return done(err=T("Action inconnue."), to=base)
        if not full:
            raise PermissionError(T("Vos droits ne permettent pas de créer une équipe."))
        tname = f.get("name", "").strip()
        role = f.get("role", "") if org else ""
        if not valid_name(tname):
            return done(err=T("Nom d'équipe invalide : lettres, chiffres, . _ -"), to=base)
        if role and role not in ROLES:
            return done(err=T("Rôle invalide."), to=base)
        with _db_write, db() as con:
            if con.execute("SELECT 1 FROM teams WHERE org=? AND name=? COLLATE NOCASE", (org, tname)).fetchone():
                return done(err=T("Une équipe porte déjà ce nom."), to=base)
            cur = con.execute("INSERT INTO teams(org,name,description,role) VALUES(?,?,?,?)",
                              (org, tname, f.get("description", "").strip()[:300], role))
            label = team_label({"org": org, "name": tname})
            if role:
                audit(con, "a créé l'équipe {team} ({role} sur toute l'organisation)", team_id=cur.lastrowid,
                      team=label, role=role_tr(role))
            else:
                audit(con, "a créé l'équipe {team}", team_id=cur.lastrowid, team=label)
        return done(T("Équipe {name} créée.", name=tname), to=base + "/" + quote(tname))
    t = team_get(org, rest[6:])
    label = team_label(t)
    here = team_url(t)
    if not (full or team_maintainer(t["id"])):
        raise PermissionError(T("Seuls les mainteneurs de l'équipe et les administrateurs peuvent la modifier."))
    with _db_write, db() as con:
        if do in ("add_member", "remove_member", "maintainer"):
            u = get_user(f.get("user", ""))
            if not u:
                return done(err=T("Utilisateur introuvable."), to=here)
            if do == "add_member":
                con.execute("INSERT OR IGNORE INTO team_members(team_id,user_id) VALUES(?,?)", (t["id"], u["id"]))
                audit(con, "a ajouté {user} à l'équipe {team}", team_id=t["id"], user=u["username"], team=label)
            elif do == "remove_member":
                con.execute("DELETE FROM team_members WHERE team_id=? AND user_id=?", (t["id"], u["id"]))
                audit(con, "a retiré {user} de l'équipe {team}", team_id=t["id"], user=u["username"], team=label)
            else:
                on = 1 if f.get("on") == "1" else 0
                con.execute("UPDATE team_members SET maintainer=? WHERE team_id=? AND user_id=?", (on, t["id"], u["id"]))
                audit(con, "a nommé {user} mainteneur de l'équipe {team}" if on
                      else "a retiré {user} des mainteneurs de l'équipe {team}", team_id=t["id"], user=u["username"], team=label)
            return done(T("Membres de l'équipe mis à jour."), to=here)
        if do in ("add_repo", "set_repo", "remove_repo"):
            if not full:
                raise PermissionError(T("Les droits sur les dépôts se donnent dans Paramètres → Accès de chaque dépôt."))
            rname = f.get("repo", "")
            if (org and not rname.startswith(org + "/")) or rname not in find_repos():
                return done(err=T("Dépôt invalide."), to=here)
            if do == "remove_repo":
                con.execute("DELETE FROM repo_teams WHERE repo=? AND team_id=?", (rname, t["id"]))
                audit(con, "a retiré l'accès de l'équipe {team} à {repo}", repo=rname, team_id=t["id"], team=label)
            else:
                role = f.get("role", "reporter")
                if role not in ROLES:
                    return done(err=T("Rôle invalide."), to=here)
                con.execute("INSERT OR REPLACE INTO repo_teams(repo,team_id,role) VALUES(?,?,?)", (rname, t["id"], role))
                audit(con, "a donné à l'équipe {team} le rôle {role} sur {repo}", repo=rname, team_id=t["id"],
                      team=label, role=role_tr(role))
            return done(T("Dépôts de l'équipe mis à jour."), to=here)
        if do == "edit":
            tname = f.get("name", "").strip()
            role = f.get("role", "") if (org and full) else t["role"]
            if not valid_name(tname) or (role and role not in ROLES):
                return done(err=T("Nom ou rôle invalide."), to=here)
            if tname.lower() != t["name"].lower() and con.execute(
                    "SELECT 1 FROM teams WHERE org=? AND name=? COLLATE NOCASE", (org, tname)).fetchone():
                return done(err=T("Une équipe porte déjà ce nom."), to=here)
            con.execute("UPDATE teams SET name=?, description=?, role=? WHERE id=?",
                        (tname, f.get("description", "").strip()[:300], role, t["id"]))
            changes = []
            if tname != t["name"]:
                changes.append(tr("renommée en {name}", name=tname))
            if role != t["role"]:
                changes.append(tr("rôle sur l'organisation : {role}", role=role_tr(role) if role else tr("aucun")))
            if changes:
                audit(con, "a modifié l'équipe {team} : {changes}", team_id=t["id"], team=label, changes=changes)
            return done(T("Équipe enregistrée."), to=base + "/" + quote(tname))
        if do == "delete":
            if not full:
                raise PermissionError(T("Seuls les administrateurs (ou propriétaires de l'organisation) suppriment une équipe."))
            con.execute("DELETE FROM teams WHERE id=?", (t["id"],))
            audit(con, "a supprimé l'équipe {team}", team_id=t["id"], team=label)
            return done(T("Équipe {name} supprimée.", name=t["name"]), to=base)
    return done(err=T("Action inconnue."), to=here)


def post_global_teams(rest, f):
    """POST /-/teams et /-/teams/<nom> : équipes globales, gérées par les administrateurs."""
    if not acc().user:
        raise PermissionError(T("Connexion requise."))

    def done(msg=None, err=None, to=None):
        return redirect((to or "/-/teams") + "?" + urlencode({"err": err} if err else {"msg": msg}))

    try:
        return post_team("", rest, f, done, acc().admin)
    except (FormError, sqlite3.Error) as ex:
        return done(err=str(ex))


def post_org(org, rest, f):
    teams = rest == "teams" or rest.startswith("teams/")
    need_org(org, 3 if rest != "leave" and not teams else 0)
    back = url(org, rest.split("/")[0] if rest else None)

    def done(msg=None, err=None, to=None):
        return redirect((to or back) + "?" + urlencode({"err": err} if err else {"msg": msg}))

    do = f.get("do", "")
    try:
        if rest == "members":
            u = get_user(f.get("user", ""))
            if not u:
                return done(err=T("Utilisateur introuvable."))
            with _db_write, db() as con:
                if do in ("add", "set"):
                    role = f.get("role", "reporter")
                    if role not in ROLES:
                        return done(err=T("Rôle invalide."))
                    con.execute("INSERT OR REPLACE INTO org_members(org,user_id,role) VALUES(?,?,?)", (org, u["id"], role))
                    msg = f"{u['username']} : {ROLE_LABEL[role]}."  # rôle traduit par ROLE_LABEL
                    audit(con, "a donné à {user} le rôle {role} sur l'organisation {org}", user=u["username"],
                          role=role_tr(role), org=org)
                elif do == "remove":
                    con.execute("DELETE FROM org_members WHERE org=? AND user_id=?", (org, u["id"]))
                    msg = T("{user} retiré de l'organisation.", user=u["username"])
                    audit(con, "a retiré {user} de l'organisation {org}", user=u["username"], org=org)
                else:
                    return done(err=T("Action inconnue."))
            return done(msg)
        if rest == "teams" or rest.startswith("teams/"):
            return post_team(org, rest, f, done, acc().org(org) >= 3)
        if rest == "settings":
            sec = f.get("section")
            if sec == "general":
                with _db_write, db() as con:
                    con.execute("UPDATE orgs SET description=?, members_create=? WHERE name=?",
                                (" ".join(f.get("description", "").split())[:300], 1 if f.get("members_create") else 0, org))
                namespaces(True)
                return done(T("Paramètres enregistrés."))
            if sec == "rename":
                new = f.get("new_name", "").strip()
                if new == org:
                    return done(T("Nom inchangé."))
                if not valid_name(new):
                    return done(err=T("Nom invalide : lettres, chiffres, . _ -"))
                taken = namespace_taken(new, ignore=org)
                if taken:
                    return done(err=T("Ce nom est déjà utilisé par {taken}.", taken=taken))
                src, dst = os.path.join(REPOS_DIR, org), os.path.join(REPOS_DIR, new)
                if os.path.exists(dst) and os.path.realpath(dst) != os.path.realpath(src):
                    return done(err=T("Ce dossier existe déjà sur le NAS."))
                if os.path.isdir(src):
                    os.rename(src, dst)
                with _db_write, db() as con:
                    con.execute("UPDATE orgs SET name=? WHERE name=?", (new, org))
                    con.execute("UPDATE org_members SET org=? WHERE org=?", (new, org))
                    con.execute("UPDATE teams SET org=? WHERE org=?", (new, org))
                db_rename_ns(org, new)
                namespaces(True)
                find_repos(True)
                write_authorized_keys()
                return done(T("Organisation renommée en {name}.", name=new), to=url(new, "settings"))
            if sec == "delete":
                if not acc().admin:
                    raise PermissionError(T("Réservé aux administrateurs."))
                if any(r.startswith(org + "/") for r in find_repos(True)):
                    return done(err=T("L'organisation contient encore des dépôts."))
                if f.get("confirm", "").strip() != org:
                    return done(err=T("Confirmation incorrecte."))
                p = os.path.join(REPOS_DIR, org)
                if os.path.isdir(p):
                    shutil.rmtree(os.path.join(p, "@eaDir"), ignore_errors=True)
                    try:
                        os.rmdir(p)
                    except OSError:
                        trash = os.path.join(REPOS_DIR, "#recycle", "gitwebsyno")
                        os.makedirs(trash, exist_ok=True)
                        os.rename(p, os.path.join(trash, f"{org}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"))
                with _db_write, db() as con:
                    con.execute("DELETE FROM org_members WHERE org=?", (org,))
                    con.execute("DELETE FROM teams WHERE org=?", (org,))
                    con.execute("DELETE FROM orgs WHERE name=?", (org,))
                namespaces(True)
                return redirect("/?" + urlencode({"msg": T("Organisation {name} supprimée.", name=org)}))
    except (FormError, OSError, sqlite3.Error) as ex:
        return done(err=T("Échec : {err}", err=ex))
    raise NotFound(T("Action inconnue"))
