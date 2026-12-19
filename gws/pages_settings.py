"""Paramètres d'un dépôt : général, branches, accès, clés de déploiement, transfert."""
import os
import re
from datetime import datetime
from urllib.parse import quote, urlencode

from .config import e, FormError, GitError, NotFound, redirect, REPOS_DIR, url
from .db import _db_write, db
from .gitrepo import (
    branch_sha, default_branch, find_repos, fix_ownership, gconf, git, hook_status, install_hooks,
    is_archived, merge_rule, push_rule, read_only_notice, review_required, refs, repo_description, repo_lock, repo_writable)
from .keys import add_ssh_key, write_authorized_keys
from .accounts import (
    acc, db_forget_repo, get_user, move_repo, need_repo, ns_kind, repo_ns, ROLE_LABEL, ROLES,
    audit, audit_rows, repo_access_list, rule_labels, team_label, team_url, teams_for_repo)
from .web import (
    branch_select, flash_from, ICON_KEY, ICON_TEAM, mini_form, page, repo_header, role_select,
    audit_box, user_select, when, who_html)


# --------------------------------------------------------------------------- pages : paramètres du dépôt

VALID_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+){0,2}$")


def page_settings(name, repo, q):
    need_repo(name, 3)
    heads = refs(repo)
    default = default_branch(repo, heads)
    writable = repo_writable(repo)
    dis = "" if writable else " disabled"
    hs = hook_status(repo)
    archived = is_archived(repo)
    protected = gconf(repo, "gitwebsyno.protected")
    noff = gconf(repo, "receive.denyNonFastForwards").lower() == "true"
    act = url(name, "settings")
    ns = repo_ns(name)
    kind = ns_kind(ns) if ns else None

    def section(sec, title, inner, danger=False):
        return (f'<form method="post" action="{act}" class="box setting{" danger" if danger else ""}">'
                f'<input type="hidden" name="section" value="{sec}"><div class="boxhead"><b>{title}</b></div>'
                f'<div class="pad">{inner}</div></form>')

    hooks_ok = hs["pre"] and hs["post"] and hs["options"]
    hook_line = ('<span class="ok">✓ Hooks installés</span> : création de PR au push, branches protégées et archivage actifs.'
                 if hooks_ok else
                 '<span class="ko">⚠ Hooks absents ou anciens</span> : la protection des branches, l\'archivage et '
                 '<span class="mono">git push -o pr.title=…</span> ne fonctionneront pas.')
    body = '<h2 style="margin-top:0">Paramètres</h2>' + flash_from(q) + ("" if writable else read_only_notice())
    body += section("general", "Général",
                    f'<label class="lbl">Description</label><input type="text" name="description" class="wide" maxlength="300"'
                    f' value="{e(repo_description(repo))}"{dis}>'
                    f'<div class="bar"><span class="grow"></span><button class="btn green"{dis}>Enregistrer</button></div>')
    where = f"l'organisation {e(ns)}" if kind == "org" else (f"l'espace de {e(ns)}" if ns else "la racine")
    body += section("rename", "Renommer le dépôt",
                    f'<label class="lbl">Nouveau nom</label><input type="text" name="new_name" class="wide" required'
                    f' value="{e(name.split("/")[-1])}"{dis}><p class="muted small">Le dépôt reste dans {where} '
                    '(pour en changer : Transférer, plus bas). Les PR, droits et clés suivent. Mettez ensuite à jour vos clones : '
                    '<span class="mono">git remote set-url origin …/nouveau-nom.git</span>.</p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn"{dis}>Renommer</button></div>')
    if heads:
        labels = rule_labels(name)
        rule, prule = merge_rule(repo), push_rule(repo)
        msel = "".join(f'<option value="{e(k)}"{" selected" if k == rule else ""}>{e(v)}</option>' for k, v in labels.items())
        popts = [("", "Personne : pull request obligatoire")] + [(k, v) for k, v in labels.items() if k]
        psel = "".join(f'<option value="{e(k)}"{" selected" if k == prule else ""}>{e(v)}</option>' for k, v in popts)
        body += section("branches", "Branches",
                        f'<label class="lbl">Branche par défaut</label>{branch_select("default", heads, default, submit=False)}'
                        f'<label class="lbl">Branches protégées <span class="muted">(séparées par des virgules, motifs acceptés : release/*)</span></label>'
                        f'<input type="text" name="protected" class="wide" placeholder="{e(default or "main")}" value="{e(protected)}"{dis}>'
                        f'<label class="lbl">Qui peut fusionner une PR dans une branche protégée</label><select name="mergers"{dis}>{msel}</select>'
                        f'<label class="lbl">Qui peut pousser directement sur une branche protégée</label><select name="pushers"{dis}>{psel}</select>'
                        f'<p class="muted small" style="margin-top:4px">Vaut pour les pushes HTTPS et SSH (port 2222) de gitwebsyno. '
                        f'Les pushes par le SSH de DSM restent refusés : passez par une pull request.</p>'
                        f'<label><input type="checkbox" name="require_review" value="1"{" checked" if review_required(repo) else ""}{dis}> '
                        f'Exiger une revue approuvée (et aucune demande de modifications) pour fusionner dans une branche protégée</label><br>'
                        f'<p></p><label><input type="checkbox" name="deny_ff" value="1"{" checked" if noff else ""}{dis}> '
                        f'Interdire les force-push (sur tout le dépôt)</label>'
                        f'<div class="bar"><span class="grow"></span><button class="btn green"{dis}>Enregistrer</button></div>')
    # Accès : utilisateurs et équipes ajoutés directement au dépôt.
    with db() as con:
        rusers = [dict(r) for r in con.execute(
            "SELECT u.username, r.role FROM repo_users r JOIN users u ON u.id=r.user_id WHERE r.repo=? "
            "ORDER BY u.username COLLATE NOCASE", (name,))]
        rteams = [dict(r) for r in con.execute(
            "SELECT t.id, t.org, t.name, r.role FROM repo_teams r JOIN teams t ON t.id=r.team_id WHERE r.repo=? "
            "ORDER BY t.org, t.name", (name,))]
    rows = ""
    for u in rusers:
        rows += (f'<tr><td class="n">{who_html(u["username"])}</td><td class="right">'
                 + mini_form(act, {"section": "access", "do": "set_user", "user": u["username"]}, role_select("role", u["role"], submit=True), "Changer", "btn hidden-js")
                 + mini_form(act, {"section": "access", "do": "del_user", "user": u["username"]}, "", "Retirer", "btn red")
                 + "</td></tr>")
    for t in rteams:
        rows += (f'<tr><td class="n">{ICON_TEAM}<a href="{team_url(t)}"><b>{e(team_label(t))}</b></a>'
                 '<span class="badge">équipe</span></td><td class="right">'
                 + mini_form(act, {"section": "access", "do": "set_team", "team": t["id"]}, role_select("role", t["role"], submit=True), "Changer", "btn hidden-js")
                 + mini_form(act, {"section": "access", "do": "del_team", "team": t["id"]}, "", "Retirer", "btn red")
                 + "</td></tr>")
    inherit = {"org": f"Les membres et les équipes de l'organisation <a href=\"/{quote(ns)}\">{e(ns)}</a> ont aussi accès selon leur rôle.",
               "user": f"{e(ns)} est propriétaire de ce dépôt personnel."}.get(kind, "Les administrateurs ont accès à tout.")
    usel = user_select("user", [u["username"] for u in rusers])
    have_t = {t["id"] for t in rteams}
    no_team = ('Aucune équipe pour l\'instant : un administrateur peut en créer dans <a href="/-/teams">Équipes</a>'
               + (f', et les propriétaires de {e(ns)} dans l\'onglet <a href="{url(ns, "teams")}">Équipes</a> de l\'organisation.'
                  if kind == "org" else "."))
    if teams_for_repo(name) and not [t for t in teams_for_repo(name) if t["id"] not in have_t]:
        no_team = "Toutes les équipes disponibles ont déjà accès à ce dépôt."
    topts = "".join(f'<option value="{t["id"]}">{e(team_label(t))}</option>' for t in teams_for_repo(name) if t["id"] not in have_t)
    body += ('<div class="box setting"><div class="boxhead"><b>Accès</b></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else '<div class="empty">Aucun utilisateur ni équipe ajouté directement.</div>')
             + f'<div class="pad" style="border-top:1px solid var(--border)"><p class="muted small" style="margin-top:0">{inherit} '
             'Quand plusieurs droits s\'appliquent, c\'est le plus élevé qui compte.</p><div class="bar" style="margin:0">'
             + (mini_form(act, {"section": "access", "do": "add_user"}, usel + role_select("role", "write"), "Ajouter l'utilisateur", "btn green") if usel else "")
             + (mini_form(act, {"section": "access", "do": "add_team"},
                          f'<select name="team" required><option value="">— équipe —</option>{topts}</select>' + role_select("role", "write"),
                          "Ajouter l'équipe", "btn green") if topts else "")
             + "</div>" + ("" if topts else f'<p class="muted small" style="margin-bottom:0">{no_team}</p>') + "</div></div>")
    people = repo_access_list(name)
    lvl_label = {1: "Lecture", 2: "Écriture", 3: "Propriétaire"}
    rows = "".join(f'<tr><td class="n">{who_html(p["username"])}</td><td><span class="badge">{lvl_label[p["level"]]}</span></td>'
                   f'<td class="muted small">{"<br>".join(e(s) for s in p["sources"])}</td></tr>' for p in people)
    body += ('<div class="box setting"><div class="boxhead"><b>Qui a accès</b> <span class="muted small">'
             '(rôle effectif de chacun, et d\'où il vient)</span></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else '<div class="empty">Personne.</div>') + "</div>")
    body += audit_box(audit_rows(repo=name), "Historique des accès")
    # Clés de déploiement.
    with db() as con:
        dkeys = [dict(r) for r in con.execute("SELECT * FROM ssh_keys WHERE repo=? ORDER BY id", (name,))]
    rows = "".join(f'<tr><td class="n">{ICON_KEY}<div><b>{e(k["title"])}</b> <span class="badge">{"lecture et écriture" if k["write"] else "lecture seule"}</span>'
                   f'<div class="mono muted">{e(k["fingerprint"])}</div></div></td><td class="right muted small">'
                   + (f'utilisée {when(k["last_used"])} ' if k["last_used"] else "jamais utilisée ")
                   + mini_form(act, {"section": "deploy", "do": "del", "id": k["id"]}, "", "Supprimer", "btn red", "Supprimer cette clé ?")
                   + "</td></tr>" for k in dkeys)
    body += ('<div class="box setting"><div class="boxhead"><b>Clés de déploiement</b> <span class="muted small">'
             '(accès SSH à ce seul dépôt, pour un serveur ou une CI)</span></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "")
             + f'<form method="post" action="{act}" class="pad"><input type="hidden" name="section" value="deploy"><input type="hidden" name="do" value="add">'
               '<label class="lbl">Titre</label><input type="text" name="title" class="wide" placeholder="Serveur de prod">'
               '<label class="lbl">Clé publique</label><textarea name="key" rows="2" required placeholder="ssh-ed25519 AAAA…"></textarea>'
               '<div class="bar" style="margin:0"><label><input type="checkbox" name="write" value="1"> Autoriser le push</label>'
               '<span class="grow"></span><button class="btn green">Ajouter la clé</button></div></form></div>')
    body += section("hooks", "Hooks Git",
                    f'<p>{hook_line}</p><p class="muted small">Les hooks sont placés dans <span class="mono">hooks/pre-receive</span> et '
                    f'<span class="mono">hooks/post-receive</span>. Un hook existant est conservé sous le nom '
                    f'<span class="mono">*.local</span> et reste appelé.</p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn"{dis}>'
                    f'{"Réinstaller" if hooks_ok else "Installer"} les hooks</button></div>')
    dests = [t for t in acc().create_targets() if t != ns]
    if dests:
        dopts = "".join(f'<option value="{e(t)}">' + (e(t) if t else "(racine, sans organisation)") + "</option>" for t in dests)
        body += section("transfer", "Transférer",
                        f'<p>Déplace le dépôt dans une autre organisation ou un autre espace. Les PR et les clés de déploiement suivent ; '
                        f'les équipes de l\'ancienne organisation perdent leur accès.</p><select name="dest"{dis}>{dopts}</select>'
                        f'<div class="bar"><span class="grow"></span><button class="btn"{dis}>Transférer</button></div>')
    arch_txt = ("Ce dépôt est archivé : tous les pushes sont refusés et les PR ne peuvent plus être fusionnées."
                if archived else "Archiver rend le dépôt en lecture seule pour tout le monde (pushes refusés par le hook).")
    body += section("archive", "Zone danger · Archivage",
                    f'<p>{arch_txt}</p><input type="hidden" name="archived" value="{"0" if archived else "1"}">'
                    f'<div class="bar"><span class="grow"></span><button class="btn red"{dis}>'
                    f'{"Désarchiver" if archived else "Archiver le dépôt"}</button></div>', True)
    body += section("delete", "Zone danger · Suppression",
                    f'<p>Le dépôt est déplacé dans <span class="mono">#recycle/gitwebsyno/</span> du dossier partagé '
                    f'(récupérable depuis File Station). Tapez <b class="mono">{e(name)}</b> pour confirmer.</p>'
                    f'<input type="text" name="confirm" class="wide" autocomplete="off" required{dis}>'
                    f'<div class="bar"><span class="grow"></span><button class="btn red"{dis}>Supprimer le dépôt</button></div>', True)
    return page(f"Paramètres · {name}", body, repo_header(name, "settings"))


def post_settings(name, repo, f):
    need_repo(name, 3)
    back = url(name, "settings")

    def done(msg=None, err=None, to=None):
        return redirect((to or back) + "?" + urlencode({"err": err} if err else {"msg": msg}))

    sec = f.get("section")
    do = f.get("do", "")
    if sec == "access":
        role = f.get("role", "read")
        if do in ("add_user", "set_user", "add_team", "set_team") and role not in ROLES:
            return done(err="Rôle invalide.")
        with _db_write, db() as con:
            if do in ("add_user", "set_user", "del_user"):
                u = get_user(f.get("user", ""))
                if not u:
                    return done(err="Utilisateur introuvable.")
                if do == "del_user":
                    con.execute("DELETE FROM repo_users WHERE repo=? AND user_id=?", (name, u["id"]))
                    audit(con, f"a retiré l'accès direct de {u['username']} à {name}", repo=name)
                    return done(f"{u['username']} retiré du dépôt.")
                con.execute("INSERT OR REPLACE INTO repo_users(repo,user_id,role) VALUES(?,?,?)", (name, u["id"], role))
                audit(con, f"a donné à {u['username']} le rôle {ROLE_LABEL[role]} sur {name}", repo=name)
                return done(f"{u['username']} : {ROLE_LABEL[role]}.")
            if do in ("add_team", "set_team", "del_team"):
                try:
                    tid = int(f.get("team") or 0)
                except ValueError:
                    tid = 0
                t = con.execute("SELECT * FROM teams WHERE id=?", (tid,)).fetchone()
                if do == "del_team":
                    con.execute("DELETE FROM repo_teams WHERE repo=? AND team_id=?", (name, tid))
                    if t:
                        audit(con, f"a retiré l'accès de l'équipe {team_label(t)} à {name}", repo=name, team_id=tid)
                    return done("Équipe retirée du dépôt.")
                if not t or tid not in {x["id"] for x in teams_for_repo(name)}:
                    return done(err="Équipe invalide pour ce dépôt.")
                con.execute("INSERT OR REPLACE INTO repo_teams(repo,team_id,role) VALUES(?,?,?)", (name, tid, role))
                audit(con, f"a donné à l'équipe {team_label(t)} le rôle {ROLE_LABEL[role]} sur {name}", repo=name, team_id=tid)
                return done(f"Équipe {team_label(t)} : {ROLE_LABEL[role]}.")
        return done(err="Action inconnue.")
    if sec == "deploy":
        try:
            if do == "add":
                fp = add_ssh_key(f.get("key", ""), f.get("title", ""), repo=name, write=bool(f.get("write")))
                with _db_write, db() as con:
                    audit(con, f"a ajouté une clé de déploiement {'en écriture' if f.get('write') else 'en lecture'} "
                               f"« {f.get('title', '').strip() or fp} » sur {name}", repo=name)
                return done(f"Clé de déploiement ajoutée : {fp}")
            if do == "del":
                with _db_write, db() as con:
                    k = con.execute("SELECT title FROM ssh_keys WHERE id=? AND repo=?", (int(f.get("id") or 0), name)).fetchone()
                    con.execute("DELETE FROM ssh_keys WHERE id=? AND repo=?", (int(f.get("id") or 0), name))
                    if k:
                        audit(con, f"a supprimé la clé de déploiement « {k['title']} » de {name}", repo=name)
                write_authorized_keys()
                return done("Clé de déploiement supprimée.")
        except (FormError, ValueError) as ex:
            return done(err=str(ex))
        return done(err="Action inconnue.")
    if not repo_writable(repo):
        return done(err="Les dépôts sont montés en lecture seule.")
    try:
        with repo_lock(repo):
            if sec == "general":
                desc = " ".join(f.get("description", "").split())[:300]
                with open(os.path.join(repo, "description"), "w", encoding="utf-8") as fh:
                    fh.write(desc + "\n" if desc else "Unnamed repository; edit this file 'description' to name the repository.\n")
                return done("Description enregistrée.")
            if sec == "branches":
                d = f.get("default", "")
                if d and branch_sha(repo, d):
                    git(repo, "symbolic-ref", "HEAD", f"refs/heads/{d}")
                pats = [p.strip() for p in f.get("protected", "").replace(" ", ",").split(",") if p.strip()]
                if any(not re.fullmatch(r"[A-Za-z0-9._/*-]+", p) for p in pats):
                    return done(err="Nom de branche protégée invalide.")
                if pats:
                    git(repo, "config", "gitwebsyno.protected", ",".join(pats))
                else:
                    git(repo, "config", "--unset", "gitwebsyno.protected", check=False)
                old = (gconf(repo, "gitwebsyno.protected"), merge_rule(repo), push_rule(repo), review_required(repo))
                for key, field in (("gitwebsyno.mergers", "mergers"), ("gitwebsyno.pushers", "pushers")):
                    rule = f.get(field, "")
                    if rule in ("owners",) or re.fullmatch(r"team:\d+", rule):
                        git(repo, "config", key, rule)
                    else:
                        git(repo, "config", "--unset", key, check=False)
                if f.get("require_review"):
                    git(repo, "config", "gitwebsyno.requirereview", "true")
                else:
                    git(repo, "config", "--unset", "gitwebsyno.requirereview", check=False)
                new = (gconf(repo, "gitwebsyno.protected"), merge_rule(repo), push_rule(repo), review_required(repo))
                if new != old:
                    labels = rule_labels(name)
                    with _db_write, db() as con:
                        audit(con, f"a changé les branches protégées de {name} : « {new[0] or 'aucune'} », "
                                   f"fusion : {labels.get(new[1], new[1])}, push direct : "
                                   f"{labels.get(new[2], new[2]) if new[2] else 'personne'}, "
                                   f"revue approuvée {'exigée' if new[3] else 'facultative'}", repo=name)
                if f.get("deny_ff"):
                    git(repo, "config", "receive.denyNonFastForwards", "true")
                else:
                    git(repo, "config", "--unset", "receive.denyNonFastForwards", check=False)
                return done("Réglages des branches enregistrés.")
            if sec == "hooks":
                install_hooks(repo)
                return done("Hooks installés.")
            if sec == "archive":
                if f.get("archived") == "1":
                    git(repo, "config", "gitwebsyno.archived", "true")
                    return done("Dépôt archivé.")
                git(repo, "config", "--unset", "gitwebsyno.archived", check=False)
                return done("Dépôt désarchivé.")
            if sec == "rename":
                new_short = f.get("new_name", "").strip().strip("/")
                if new_short.endswith(".git"):
                    new_short = new_short[:-4]
                new = move_repo(name, repo, repo_ns(name), new_short)
                return done("Nom inchangé." if new == name else f"Dépôt renommé en {new}.", to=url(new, "settings"))
            if sec == "transfer":
                dest = f.get("dest", "")
                err = acc().can_create(dest)
                if err:
                    return done(err=err)
                new = move_repo(name, repo, dest)
                return done(f"Dépôt transféré : {new}.", to=url(new, "settings"))
            if sec == "delete":
                if f.get("confirm", "").strip() != name:
                    return done(err="Confirmation incorrecte : le dépôt n'a pas été supprimé.")
                trash = os.path.join(REPOS_DIR, "#recycle", "gitwebsyno")
                os.makedirs(trash, exist_ok=True)
                base = os.path.basename(repo)
                stem = base[:-4] if base.endswith(".git") else base
                dest = os.path.join(trash, f"{stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}" + (".git" if base.endswith(".git") else ""))
                os.rename(repo, dest)
                db_forget_repo(name)
                find_repos(True)
                return redirect("/?" + urlencode({"msg": f"Dépôt {name} déplacé dans #recycle/gitwebsyno."}))
    except (GitError, OSError, FormError) as ex:
        return done(err=f"Échec : {ex}")
    finally:
        if os.path.isdir(repo):
            fix_ownership(repo)
    raise NotFound("Section inconnue")
