"""Paramètres d'un dépôt : général, branches, accès, clés de déploiement, transfert."""
import os
import re
from datetime import datetime
from urllib.parse import quote, urlencode, urlsplit

from .i18n import LANGS, T
from .config import e, FormError, GitError, NotFound, redirect, REPOS_DIR, url
from .db import _db_write, db, now_iso
from .gitrepo import (
    branch_sha, default_branch, find_repos, fix_ownership, gconf, git, hook_status, install_hooks,
    ci_required, is_archived, merge_rule, push_rule, read_only_notice, review_required, refs, repo_description, repo_lock, repo_writable)
from .branches import delete_after_merge, pull_mirror
from .ci import CONFIG as CI_CONFIG, enabled as ci_enabled, keep_days as ci_keep, MAX_TIMEOUT as CI_MAX, SCRIPT as CI_SCRIPT, timeout_min as ci_timeout
from .templates import COMMITS, db_templates, defaults_disabled, file_templates, pull_file_templates
from .pages_issues import clean_labels
from .webhooks import EVENTS as WH_EVENTS, hooks_of, KINDS as WH_KINDS, test_hook, URL_RE as WH_URL, valid_lang as wh_lang
from .keys import add_ssh_key, write_authorized_keys
from .accounts import (
    acc, db_forget_repo, get_user, MAINTAIN, me, move_repo, need_admin, need_repo, ns_kind, OWNER, repo_ns, ROLE_LABEL, ROLES,
    audit, audit_rows, repo_access_list, role_tr, rule_labels, rule_ref, tr, team_label, team_url, teams_for_repo)
from .mergequeue import switched_on as queue_on
from .codeowners import required as codeowners_required
from .pages_help import help_link
from .ci_secrets import post_settings as post_secrets, settings_box as secrets_box
from .runners import post_repo as post_runners, repo_box as runners_box
from .pages_discussions import enabled as discussions_enabled
from .wiki import enabled as wiki_enabled
from .mirrors import post_settings as post_mirrors, settings_box as mirrors_box
from .github_import import post_settings as post_import, settings_box as import_box
from .lfs import post_settings as post_lfs, settings_box as lfs_box
from .deps import post_settings as post_deps, settings_inner as deps_inner
from .sitepages import post_settings as post_pages, settings_inner as pages_inner
from .settings_menu import ADMIN_PAGES, section_url, settings_page
from .web import (
    branch_select, ICON_KEY, ICON_TEAM, mini_form, role_select,
    audit_box, user_select, when, who_html)


# --------------------------------------------------------------------------- pages : paramètres du dépôt

VALID_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+){0,2}$")


OWNER_SECTIONS = ("rename", "transfer", "archive", "delete")  # réservées au rôle Propriétaire


class _Page:
    """Ce que les rubriques ont en commun : droits, adresse des formulaires, dépôt en lecture seule."""

    def __init__(self, name, repo, is_owner):
        self.is_owner = is_owner
        # Un mainteneur ne donne pas le rôle Propriétaire et ne touche pas aux accès Propriétaire.
        self.grant = None if is_owner else [k for k in ROLES if k != "owner"]
        self.dis = "" if repo_writable(repo) else " disabled"
        self.act = url(name, "settings")
        self.ns = repo_ns(name)
        self.kind = ns_kind(self.ns) if self.ns else None

    def form(self, sec, inner):
        if sec in OWNER_SECTIONS and not self.is_owner:
            return ""
        return f'<form method="post" action="{self.act}" id="{sec}"><input type="hidden" name="section" value="{sec}">{inner}</form>'

    def section(self, sec, title, inner):
        return f'<div class="box setting"><div class="boxhead"><b>{title}</b></div><div class="pad">{self.form(sec, inner)}</div></div>'


def page_settings(name, repo, q, key=""):
    is_owner = need_repo(name, MAINTAIN) >= OWNER
    if key in ADMIN_PAGES:
        need_admin()
    build = PAGES.get(key or "general")
    if not build:
        raise NotFound(T("Page introuvable"))
    c = _Page(name, repo, is_owner)
    return settings_page(name, key or "general", (read_only_notice() if c.dis else "") + build(name, repo, c), q)


def _general(name, repo, c):
    where = (T("l'organisation {name}", name=e(c.ns)) if c.kind == "org" else (T("l'espace de {name}", name=e(c.ns)) if c.ns else T("la racine")))
    rename = c.form("rename",
                    f'<label class="lbl" for="new_name">{T("Nom du dépôt")}</label><div class="bar"><input type="text" id="new_name" name="new_name" required'
                    f' value="{e(name.split("/")[-1])}"{c.dis}><button class="btn"{c.dis}>{T("Renommer")}</button></div><p class="muted small">'
                    + T("Le dépôt reste dans {where} (pour en changer : Transférer, plus bas). Les PR, droits et clés suivent. "
                        "Mettez ensuite à jour vos clones :", where=where)
                    + f' <span class="mono">git remote set-url origin …/{T("nouveau-nom")}.git</span>.</p>')
    about = c.form("general",
                   f'<label class="lbl" for="description">{T("Description")}</label><input type="text" id="description" name="description" class="wide"'
                   f' maxlength="300" value="{e(repo_description(repo))}"{c.dis}><div class="bar"><button class="btn green"{c.dis}>{T("Enregistrer")}</button></div>')
    body = f'<div class="box setting"><div class="boxhead"><b>{T("Général")}</b></div><div class="pad">{rename}{about}</div></div>'
    heads = refs(repo)
    if heads:
        body += c.section("default", T("Branche par défaut"),
                          f'<p>{T("La branche affichée à l’ouverture du dépôt, et celle que visent les nouvelles pull requests.")}</p>'
                          f'<div class="bar">{branch_select("default", heads, default_branch(repo, heads), submit=False)}'
                          f'<button class="btn"{c.dis}>{T("Changer")}</button></div>')
    body += c.section("wiki", T("Fonctionnalités"),
                      f'<div class="box pad"><label><input type="checkbox" name="enabled" value="1"{" checked" if wiki_enabled(repo) else ""}{c.dis}> '
                      f'<b>Wiki</b></label><p class="muted small">{T("Activer le wiki (onglet Wiki : pages Markdown avec historique)")}. '
                      f'{T("Désactiver le wiki masque l’onglet sans effacer les pages.")}</p>'
                      f'<button class="btn green"{c.dis}>{T("Enregistrer")}</button></div>')
    body += c.section("discussions", T("Discussions"),
                      f'<label><input type="checkbox" name="enabled" value="1"{" checked" if discussions_enabled(repo) else ""}{c.dis}> '
                      f'<b>{T("Activer les discussions")}</b></label><p class="muted small">{T("Questions, idées et annonces, ouvertes à toute personne qui a accès au dépôt. Les désactiver masque l’onglet sans effacer les échanges.")}</p>'
                      f'<button class="btn green"{c.dis}>{T("Enregistrer")}</button>')
    return body + _danger(name, repo, c)


def _danger(name, repo, c):
    """Transfert, archivage et suppression, réservés au rôle Propriétaire."""
    if not c.is_owner:
        return ""
    rows = ""
    dests = [d for d in acc().create_targets() if d != c.ns]
    if dests:
        dopts = "".join(f'<option value="{e(d)}">' + (e(d) if d else T("(racine, sans organisation)")) + "</option>" for d in dests)
        rows += c.form("transfer",
                       f'<b>{T("Transférer")}</b><p>{T("Déplace le dépôt dans une autre organisation ou un autre espace. Les PR et les clés de déploiement suivent ; les équipes de l'ancienne organisation perdent leur accès.")}'
                       f'</p><div class="bar"><select name="dest"{c.dis}>{dopts}</select><button class="btn red"{c.dis}>{T("Transférer")}</button></div>')
    archived = is_archived(repo)
    arch_txt = (T("Ce dépôt est archivé : tous les pushes sont refusés et les PR ne peuvent plus être fusionnées.")
                if archived else T("Archiver rend le dépôt en lecture seule pour tout le monde (pushes refusés par le hook)."))
    arch_btn = T("Désarchiver") if archived else T("Archiver le dépôt")
    rows += c.form("archive",
                   f'<b>{arch_btn}</b><p>{arch_txt}</p><input type="hidden" name="archived" value="{"0" if archived else "1"}">'
                   f'<div class="bar"><button class="btn red"{c.dis}>{arch_btn}</button></div>')
    rows += c.form("delete",
                   f'<b>{T("Supprimer le dépôt")}</b><p>'
                   + T("Le dépôt est déplacé dans {dir} du dossier partagé (récupérable depuis File Station). "
                       "Tapez {name} pour confirmer.", dir='<span class="mono">#recycle/gitwebsyno/</span>',
                       name=f'<b class="mono">{e(name)}</b>') + '</p>'
                   f'<div class="bar"><input type="text" name="confirm" autocomplete="off" required{c.dis}>'
                   f'<button class="btn red"{c.dis}>{T("Supprimer le dépôt")}</button></div>')
    return f'<div class="box setting danger"><div class="boxhead"><b>{T("Zone danger")}</b></div><div class="box rows">{rows}</div></div>'


def _branches(name, repo, c):
    default = default_branch(repo, refs(repo))
    protected = gconf(repo, "gitwebsyno.protected")
    noff = gconf(repo, "receive.denyNonFastForwards").lower() == "true"
    labels = rule_labels(name)
    rule, prule = merge_rule(repo), push_rule(repo)
    msel = "".join(f'<option value="{e(k)}"{" selected" if k == rule else ""}>{e(v)}</option>' for k, v in labels.items())
    popts = [("", T("Personne : pull request obligatoire"))] + [(k, v) for k, v in labels.items() if k]
    psel = "".join(f'<option value="{e(k)}"{" selected" if k == prule else ""}>{e(v)}</option>' for k, v in popts)
    return c.section("branches", T("Branches"),
                    f'<label class="lbl">{T("Branches protégées")} <span class="muted">{T("(séparées par des virgules, motifs acceptés : release/*)")}</span></label>'
                    f'<input type="text" name="protected" class="wide" placeholder="{e(default or "main")}" value="{e(protected)}"{c.dis}>'
                    f'<label class="lbl">{T("Qui peut fusionner une PR dans une branche protégée")}</label><select name="mergers"{c.dis}>{msel}</select>'
                    f'<label class="lbl">{T("Qui peut pousser directement sur une branche protégée")}</label><select name="pushers"{c.dis}>{psel}</select>'
                    f'<p class="muted small" style="margin-top:4px">{T("Vaut pour les pushes HTTPS et SSH (port 2222) de gitwebsyno.")} '
                    f'{T("Les pushes par le SSH de DSM restent refusés : passez par une pull request.")}</p>'
                    f'<label><input type="checkbox" name="require_review" value="1"{" checked" if review_required(repo) else ""}{c.dis}> '
                    f'{T("Exiger une revue approuvée (et aucune demande de modifications) pour fusionner dans une branche protégée")}</label><br>'
                    f'<label><input type="checkbox" name="require_codeowners" value="1"{" checked" if codeowners_required(repo) else ""}{c.dis}> '
                    f'{T("Exiger l’approbation d’un propriétaire du code (fichier CODEOWNERS) pour fusionner dans une branche protégée")}</label><br>'
                    f'<label><input type="checkbox" name="require_ci" value="1"{" checked" if ci_required(repo) else ""}{c.dis}> '
                    f'{T("Exiger que la CI réussisse sur le dernier commit pour fusionner dans une branche protégée")}</label><br>'
                    f'<label><input type="checkbox" name="merge_queue" value="1"{" checked" if queue_on(repo) else ""}{c.dis}> '
                    f'{T("File de fusion : tester chaque PR avec la CI sur le résultat de sa fusion, puis la fusionner si la CI réussit")}</label>'
                    + (f' <span class="ko small">{T("(sans effet : la CI de ce dépôt est désactivée)")}</span>' if queue_on(repo) and not ci_enabled(repo) else "")
                    + f'<p></p><label><input type="checkbox" name="deny_ff" value="1"{" checked" if noff else ""}{c.dis}> '
                    f'{T("Interdire les force-push (sur tout le dépôt)")}</label>'
                    f'<p></p><label><input type="checkbox" name="delete_merged" value="1"{" checked" if delete_after_merge(repo) else ""}{c.dis}> '
                    f'{T("Supprimer la branche source après la fusion d’une PR")}</label>'
                    f'<p class="muted small" style="margin-top:4px">{T("Coche d’avance la case de la page de la PR, et vaut pour une fusion par l’API. Une branche protégée ou utilisée par une autre PR ouverte est toujours gardée.")}'
                    + (f' {T("Ce dépôt est recopié d’un autre serveur (miroir entrant) : une branche supprimée ici revient à la synchronisation suivante.")}'
                       if pull_mirror(name) else "")
                    + f'<br><a href="{url(name, "branches/merged")}">{T("Voir et supprimer les branches déjà fusionnées")}</a></p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn green"{c.dis}>{T("Enregistrer")}</button></div>')


def _access(name, repo, c):
    """Utilisateurs et équipes ajoutés directement au dépôt, puis rôle effectif de chacun."""
    with db() as con:
        rusers = [dict(r) for r in con.execute(
            "SELECT u.username, r.role FROM repo_users r JOIN users u ON u.id=r.user_id WHERE r.repo=? "
            "ORDER BY u.username COLLATE NOCASE", (name,))]
        rteams = [dict(r) for r in con.execute(
            "SELECT t.id, t.org, t.name, r.role FROM repo_teams r JOIN teams t ON t.id=r.team_id WHERE r.repo=? "
            "ORDER BY t.org, t.name", (name,))]
    rows = ""

    def locked(role):
        return f'<span class="badge">{ROLE_LABEL[role]}</span>' if c.grant is not None and role not in c.grant else ""

    for u in rusers:
        rows += (f'<tr><td class="n">{who_html(u["username"])}</td><td class="right">'
                 + (locked(u["role"]) or
                    mini_form(c.act, {"section": "access", "do": "set_user", "user": u["username"]}, role_select("role", u["role"], submit=True, allowed=c.grant), T("Changer"), "btn hidden-js")
                    + mini_form(c.act, {"section": "access", "do": "del_user", "user": u["username"]}, "", T("Retirer"), "btn red"))
                 + "</td></tr>")
    for tm in rteams:
        rows += (f'<tr><td class="n">{ICON_TEAM}<a href="{team_url(tm)}"><b>{e(team_label(tm))}</b></a>'
                 f'<span class="badge">{T("équipe")}</span></td><td class="right">'
                 + (locked(tm["role"]) or
                    mini_form(c.act, {"section": "access", "do": "set_team", "team": tm["id"]}, role_select("role", tm["role"], submit=True, allowed=c.grant), T("Changer"), "btn hidden-js")
                    + mini_form(c.act, {"section": "access", "do": "del_team", "team": tm["id"]}, "", T("Retirer"), "btn red"))
                 + "</td></tr>")
    inherit = {"org": T("Les membres et les équipes de l'organisation {org} ont aussi accès selon leur rôle.",
                        org=f'<a href="/{quote(c.ns)}">{e(c.ns)}</a>'),
               "user": T("{name} est propriétaire de ce dépôt personnel.", name=e(c.ns))}.get(c.kind, T("Les administrateurs ont accès à tout."))
    usel = user_select("user", [u["username"] for u in rusers])
    have_t = {tm["id"] for tm in rteams}
    no_team = (T("Aucune équipe pour l'instant : un administrateur peut en créer dans {link}", link=f'<a href="/-/teams">{T("Équipes")}</a>')
               + (T(", et les propriétaires de {org} dans l'onglet {link} de l'organisation.", org=e(c.ns),
                    link=f'<a href="{url(c.ns, "teams")}">{T("Équipes")}</a>') if c.kind == "org" else "."))
    if teams_for_repo(name) and not [tm for tm in teams_for_repo(name) if tm["id"] not in have_t]:
        no_team = T("Toutes les équipes disponibles ont déjà accès à ce dépôt.")
    topts = "".join(f'<option value="{tm["id"]}">{e(team_label(tm))}</option>' for tm in teams_for_repo(name) if tm["id"] not in have_t)
    body = (f'<div class="box setting" id="access"><div class="boxhead"><b>{T("Accès")}</b></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucun utilisateur ni équipe ajouté directement.")}</div>')
             + f'<div class="pad" style="border-top:1px solid var(--border)"><p class="muted small" style="margin-top:0">{inherit} '
             f'{T("Quand plusieurs droits s'appliquent, c'est le plus élevé qui compte.")}</p><div class="bar" style="margin:0">'
             + (mini_form(c.act, {"section": "access", "do": "add_user"}, usel + role_select("role", "developer", allowed=c.grant), T("Ajouter l'utilisateur"), "btn green") if usel else "")
             + (mini_form(c.act, {"section": "access", "do": "add_team"},
                          f'<select name="team" required><option value="">{T("— équipe —")}</option>{topts}</select>' + role_select("role", "developer", allowed=c.grant),
                          T("Ajouter l'équipe"), "btn green") if topts else "")
             + "</div>" + ("" if topts else f'<p class="muted small" style="margin-bottom:0">{no_team}</p>') + "</div></div>")
    people = repo_access_list(name)
    lvl_label = {lvl: ROLE_LABEL[k] for k, lvl in ROLES.items()}
    rows = "".join(f'<tr><td class="n">{who_html(p["username"])}</td><td><span class="badge">{lvl_label[p["level"]]}</span></td>'
                   f'<td class="muted small">{"<br>".join(e(s) for s in p["sources"])}</td></tr>' for p in people)
    body += (f'<div class="box setting"><div class="boxhead"><b>{T("Qui a accès")}</b> <span class="muted small">'
             f'{T("(rôle effectif de chacun, et d'où il vient)")}</span></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Personne.")}</div>') + "</div>")
    return body


def _audit(name, repo, c):
    return audit_box(audit_rows(repo=name), T("Historique des accès"))


def _deploy(name, repo, c):
    with db() as con:
        dkeys = [dict(r) for r in con.execute("SELECT * FROM ssh_keys WHERE repo=? ORDER BY id", (name,))]
    rows = "".join(f'<tr><td class="n">{ICON_KEY}<div><b>{e(k["title"])}</b> <span class="badge">{T("lecture et écriture") if k["write"] else T("lecture seule")}</span>'
                   f'<div class="mono muted">{e(k["fingerprint"])}</div></div></td><td class="right muted small">'
                   + (T("utilisée {when}", when=when(k["last_used"])) + " " if k["last_used"] else T("jamais utilisée") + " ")
                   + mini_form(c.act, {"section": "deploy", "do": "del", "id": k["id"]}, "", T("Supprimer"), "btn red", T("Supprimer cette clé ?"))
                   + "</td></tr>" for k in dkeys)
    return (f'<div class="box setting" id="deploy"><div class="boxhead"><b>{T("Clés de déploiement")}</b> <span class="muted small">'
             f'{T("(accès SSH à ce seul dépôt, pour un serveur ou une CI)")}</span></div>'
             + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "")
             + f'<form method="post" action="{c.act}" class="pad"><input type="hidden" name="section" value="deploy"><input type="hidden" name="do" value="add">'
               f'<label class="lbl">{T("Titre")}</label><input type="text" name="title" class="wide" placeholder="{T("Serveur de prod")}">'
               f'<label class="lbl">{T("Clé publique")}</label><textarea name="key" rows="2" required placeholder="ssh-ed25519 AAAA…"></textarea>'
               f'<div class="bar" style="margin:0"><label><input type="checkbox" name="write" value="1"> {T("Autoriser le push")}</label>'
               f'<span class="grow"></span><button class="btn green">{T("Ajouter la clé")}</button></div></form></div>')


def _ci(name, repo, c):
    on = ci_enabled(repo)
    if acc().admin:
        ci_inner = (f'<label><input type="checkbox" name="enabled" value="1"{" checked" if on else ""}{c.dis}> '
                    + T("Lancer la CI à chaque push ({config} ou {script})", config=f'<span class="mono">{CI_CONFIG}</span>',
                        script=f'<span class="mono">{CI_SCRIPT}</span>') + '</label>'
                    f'<label class="lbl">{T("Délai maximal (minutes)")}</label>'
                    f'<input type="number" name="timeout" min="1" max="{CI_MAX}" value="{ci_timeout(repo)}"{c.dis}>'
                    f'<label class="lbl">{T("Garder les fichiers produits (jours)")}</label>'
                    f'<input type="number" name="keep" min="1" max="365" value="{ci_keep(repo)}"{c.dis}>'
                    f'<p class="muted small">{T("Les scripts viennent du dépôt : toute personne qui peut y pousser choisit ce qui s’exécute. Sur le NAS, ils tournent dans le conteneur, sous un compte sans droits, dans une copie du code. Pour les lancer sur une autre machine, ajoutez-la dans « Exécuteurs de CI ».")}</p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn green"{c.dis}>{T("Enregistrer")}</button></div>')
    else:
        ci_inner = (f'<p>{T("CI activée : chaque push lance {config} ou {script}.", config=f"<span class=mono>{CI_CONFIG}</span>", script=f"<span class=mono>{CI_SCRIPT}</span>") if on else T("CI désactivée. Seul un administrateur peut l’activer.")}</p>')
    ci_inner += f'<p class="small" style="margin-bottom:0">{help_link()}</p>'
    return c.section("ci", "CI", ci_inner)


def _hooks(name, repo, c):
    hs = hook_status(repo)
    hooks_ok = hs["pre"] and hs["post"] and hs["options"]
    hook_line = (f'<span class="ok">✓ {T("Hooks installés")}</span> : {T("création de PR au push, branches protégées, archivage et détection de secrets actifs.")}'
                 if hooks_ok else
                 f'<span class="ko">⚠ {T("Hooks absents ou anciens")}</span> : '
                 + T("la protection des branches, l'archivage, la détection de secrets et {cmd} ne fonctionneront pas.",
                     cmd='<span class="mono">git push -o pr.title=…</span>'))
    return c.section("hooks", T("Hooks Git"),
                    f'<p>{hook_line}</p><p class="muted small">'
                    + T("Les hooks sont placés dans {pre} et {post}. Un hook existant est conservé sous le nom {local} et reste appelé.",
                        pre='<span class="mono">hooks/pre-receive</span>', post='<span class="mono">hooks/post-receive</span>',
                        local='<span class="mono">*.local</span>') + '</p>'
                    f'<div class="bar"><span class="grow"></span><button class="btn"{c.dis}>'
                    f'{T("Réinstaller les hooks") if hooks_ok else T("Installer les hooks")}</button></div>')


PAGES = {
    "general": _general, "access": _access, "audit": _audit, "branches": _branches, "ci": _ci, "deploy": _deploy, "hooks": _hooks,
    "templates": lambda name, repo, c: templates_box(name, repo, c.act) + templates_box(name, repo, c.act, "pull"),
    "webhooks": lambda name, repo, c: webhooks_box(name, c.act),
    "mirrors": lambda name, repo, c: mirrors_box(name, c.act),
    "import": lambda name, repo, c: import_box(name, c.act, c.is_owner),
    "lfs": lambda name, repo, c: lfs_box(name, repo, c.act),
    "secrets": lambda name, repo, c: secrets_box(name, repo, c.act),
    "deps": lambda name, repo, c: c.section("deps", T("Alertes sur les dépendances"), deps_inner(name)),
    "runners": lambda name, repo, c: runners_box(name, c.act),
    "pages": lambda name, repo, c: c.section("pages", T("Pages statiques"), pages_inner(name, repo, c.is_owner, c.dis)),
}


def templates_box(name, repo, act, kind="issue"):
    pull = kind == "pull"
    own = db_templates(name, kind)
    files = pull_file_templates(repo) if pull else file_templates(repo)

    def form(t=None):
        t = t or {}
        hid = f'<input type="hidden" name="id" value="{t["id"]}">' if t else ""
        return (f'<form method="post" action="{act}" class="pad"><input type="hidden" name="section" value="templates">'
                f'<input type="hidden" name="do" value="{"edit" if t else "add"}">'
                f'<input type="hidden" name="kind" value="{kind}">{hid}<div class="grid2">'
                f'<div><label class="lbl">{T("Nom")}</label><input type="text" name="name" class="wide" required maxlength="80" value="{e(t.get("name", ""))}"></div>'
                f'<div><label class="lbl">{T("Description courte")}</label><input type="text" name="about" class="wide" maxlength="200" value="{e(t.get("about", ""))}"></div>'
                f'<div><label class="lbl">{T("Début du titre")}</label><input type="text" name="title" class="wide" maxlength="100" value="{e(t.get("title", ""))}" placeholder="{"[WIP] " if pull else "[Bug] "}"></div>'
                + ("" if pull else f'<div><label class="lbl">{T("Étiquettes")}</label><input type="text" name="labels" class="wide" value="{e(t.get("labels", ""))}" placeholder="bug"></div>')
                + '</div>'
                f'<label class="lbl">{T("Texte proposé (Markdown)")}</label><textarea name="body" rows="6">{e(t.get("body", ""))}</textarea>'
                f'<div class="bar" style="margin:8px 0 0"><span class="grow"></span><button class="btn green">'
                f'{T("Enregistrer") if t else T("Ajouter le modèle")}</button></div></form>')
    rows = ""
    for t in own:
        rows += (f'<tr><td><details><summary><b>{e(t["name"])}</b> <span class="muted small">{e(t["about"])}</span></summary>{form(t)}</details></td>'
                 f'<td class="right">' + mini_form(act, {"section": "templates", "do": "del", "id": t["id"]}, "", T("Supprimer"),
                                                    "btn small red", T("Supprimer ce modèle ?")) + "</td></tr>")
    for t in files:
        rows += (f'<tr><td><b>{e(t["name"])}</b> <span class="muted small">{e(t["about"])}</span></td>'
                 f'<td class="right muted small mono">{e(t["key"][5:])}</td></tr>')
    note = ""
    if pull:
        note = ('<p class="muted small" style="margin:0">' + T("Le premier modèle est appliqué d'office à une nouvelle pull request ; les autres se choisissent dans un menu.")
                + " " + T("{commits} est remplacé par la description tirée des commits.").replace(COMMITS, f'<span class="mono">{COMMITS}</span>') + "</p>")
    elif not own and not files:
        note = (f'<p class="muted small" style="margin-top:0">' + (T("Aucun modèle : la nouvelle demande s'ouvre directement.")
                if defaults_disabled(repo) else T("Ce dépôt n'a pas encore ses propres modèles : les modèles par défaut « Signaler un bug » et « Proposer une évolution » sont proposés.")) + "</p>")
    toggle = mini_form(act, {"section": "templates", "do": "defaults", "on": "1" if defaults_disabled(repo) else "0"}, "",
                       T("Proposer les modèles par défaut") if defaults_disabled(repo) else T("Ne pas proposer les modèles par défaut"), "btn small")
    return (f'<div class="box setting" id="{"pull-templates" if pull else "templates"}"><div class="boxhead"><b>{T("Modèles de pull request") if pull else T("Modèles de demande")}</b> <span class="muted small">'
            + T("(aussi lus dans {path} du dépôt)", path=f'<span class="mono">.github/{"PULL_REQUEST_TEMPLATE.md" if pull else "ISSUE_TEMPLATE/*.md"}</span>') + "</span></div>"
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "")
            + f'<div class="pad" style="border-top:1px solid var(--border)">{note}<div class="bar" style="margin:0">'
              f'<span class="grow"></span>{toggle if not pull and not own and not files else ""}</div></div>'
            + f'<details class="pad" style="border-top:1px solid var(--border)"><summary><b>＋ {T("Nouveau modèle")}</b></summary>{form()}</details></div>')


def post_templates(name, repo, f, done):
    do = f.get("do", "")
    try:
        tid = int(f.get("id") or 0)
    except ValueError:
        tid = 0
    if do == "defaults":
        if f.get("on") == "1":
            git(repo, "config", "--unset", "gitwebsyno.notemplates", check=False)
        else:
            git(repo, "config", "gitwebsyno.notemplates", "true", check=False)
        fix_ownership(repo)
        return done(T("Réglage enregistré."))
    if do == "del":
        with _db_write, db() as con:
            con.execute("DELETE FROM issue_templates WHERE id=? AND repo=?", (tid, name))
        return done(T("Modèle supprimé."))
    tname = " ".join((f.get("name") or "").split())[:80]
    if not tname:
        return done(err=T("Le nom du modèle est obligatoire."))
    vals = (tname, " ".join((f.get("about") or "").split())[:200], (f.get("title") or "")[:100],
            (f.get("body") or "").replace("\r\n", "\n")[:65000], clean_labels(f.get("labels")))
    with _db_write, db() as con:
        if do == "edit":
            con.execute("UPDATE issue_templates SET name=?, about=?, title=?, body=?, labels=? WHERE id=? AND repo=?",
                        (*vals, tid, name))
            return done(T("Modèle enregistré."))
        n = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM issue_templates WHERE repo=?", (name,)).fetchone()[0]
        con.execute("INSERT INTO issue_templates(repo,name,about,title,body,labels,position,kind) VALUES(?,?,?,?,?,?,?,?)",
                    (name, *vals, n, "pull" if f.get("kind") == "pull" else "issue"))
    return done(T("Modèle ajouté."))


def webhooks_box(name, act):
    hooks = hooks_of(name)
    rows = ""
    for h in hooks:
        u = urlsplit(h["url"])
        shown = f"{u.scheme}://{u.netloc}{'/…' if len(u.path) > 1 else ''}"
        st = h["last_status"]
        status = ("" if not h["last_time"] else
                  f'<span class="{"ok" if st.isdigit() and st.startswith("2") else "ko"}">{e(st.replace("erreur :", T("erreur :"), 1))}</span> '
                  f'<span class="muted">{when(h["last_time"])}</span>')
        evs = ", ".join(WH_EVENTS.get(x, x) for x in h["events"].split(",") if x)
        rows += (f'<tr><td class="n"><div><b class="mono">{e(shown)}</b> <span class="badge">{e(WH_KINDS.get(h["kind"], h["kind"]))}</span>'
                 + ("" if h["active"] else f' <span class="badge">{T("désactivé")}</span>')
                 + f'<div class="muted small">{e(evs)} · {e(LANGS.get(h["lang"], h["lang"]))}</div></div></td>'
                 f'<td class="right small">{status} '
                 + mini_form(act, {"section": "webhooks", "do": "test", "id": h["id"]}, "", T("Tester"), "btn small")
                 + mini_form(act, {"section": "webhooks", "do": "toggle", "id": h["id"]}, "",
                             T("Désactiver") if h["active"] else T("Activer"), "btn small")
                 + mini_form(act, {"section": "webhooks", "do": "del", "id": h["id"]}, "", T("Supprimer"), "btn small red",
                             T("Supprimer ce webhook ?"))
                 + "</td></tr>")
    kinds = "".join(f'<option value="{k}">{e(v)}</option>' for k, v in WH_KINDS.items())
    langs = "".join(f'<option value="{k}">{e(v)}</option>' for k, v in LANGS.items())
    evs = "".join(f'<label><input type="checkbox" name="ev_{k}" value="1" checked> {e(v)}</label> ' for k, v in WH_EVENTS.items())
    return (f'<div class="box setting" id="webhooks"><div class="boxhead"><b>Webhooks</b> <span class="muted small">'
            f'{T("(prévient Slack, Discord ou une URL au choix)")}</span></div>'
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else "")
            + f'<form method="post" action="{act}" class="pad"{' style="border-top:1px solid var(--border)"' if rows else ""}>'
              '<input type="hidden" name="section" value="webhooks">'
              '<input type="hidden" name="do" value="add">'
              f'<label class="lbl">{T("URL")} <span class="muted">{T("(adresse du webhook entrant Slack ou Discord, ou de votre service)")}</span></label>'
              '<input type="url" name="url" class="wide" required placeholder="https://hooks.slack.com/services/…">'
              f'<div class="grid2"><div><label class="lbl">{T("Format")}</label><select name="kind">{kinds}</select></div>'
              f'<div><label class="lbl">{T("Langue des messages")}</label><select name="lang">{langs}</select></div></div>'
              f'<label class="lbl">{T("Événements")}</label><div class="bar" style="margin:0">{evs}</div>'
              f'<label class="lbl">{T("Secret")} <span class="muted">{T("(facultatif, format JSON : signature HMAC dans l’en-tête X-Gitwebsyno-Signature-256)")}</span></label>'
              '<input type="text" name="secret" class="wide" autocomplete="off">'
              f'<div class="bar" style="margin:12px 0 0"><span class="grow"></span><button class="btn green">{T("Ajouter le webhook")}</button></div>'
              "</form></div>")


def post_webhooks(name, f, done):
    do = f.get("do", "")
    try:
        hid = int(f.get("id") or 0)
    except ValueError:
        hid = 0
    if do == "add":
        u = (f.get("url") or "").strip()
        if not WH_URL.match(u) or len(u) > 500:
            return done(err=T("Adresse invalide : elle doit commencer par http:// ou https://."))
        kind = f.get("kind") if f.get("kind") in WH_KINDS else "json"
        events = ",".join(k for k in WH_EVENTS if f.get("ev_" + k))
        if not events:
            return done(err=T("Choisissez au moins un événement."))
        with _db_write, db() as con:
            con.execute("INSERT INTO webhooks(repo,url,kind,events,secret,lang,created) VALUES(?,?,?,?,?,?,?)",
                        (name, u, kind, events, (f.get("secret") or "").strip()[:200], wh_lang(f.get("lang")), now_iso()))
            audit(con, "a ajouté un webhook vers {host} sur {repo}", repo=name, host=urlsplit(u).netloc)
        return done(T("Webhook ajouté. Utilisez « Tester » pour vérifier qu’il arrive."))
    with db() as con:
        h = con.execute("SELECT * FROM webhooks WHERE id=? AND repo=?", (hid, name)).fetchone()
    if not h:
        return done(err=T("Webhook introuvable."))
    h = dict(h)
    if do == "del":
        with _db_write, db() as con:
            con.execute("DELETE FROM webhooks WHERE id=?", (hid,))
            audit(con, "a supprimé le webhook vers {host} de {repo}", repo=name, host=urlsplit(h["url"]).netloc)
        return done(T("Webhook supprimé."))
    if do == "toggle":
        with _db_write, db() as con:
            con.execute("UPDATE webhooks SET active=? WHERE id=?", (0 if h["active"] else 1, hid))
        return done(T("Webhook désactivé.") if h["active"] else T("Webhook activé."))
    if do == "test":
        st = test_hook(h, me())
        if st.isdigit() and st.startswith("2"):
            return done(T("Test envoyé : réponse {status}.", status=st))
        return done(err=T("Échec du test : {status}", status=st))
    return done(err=T("Action inconnue."))


def post_settings(name, repo, f):
    is_owner = need_repo(name, MAINTAIN) >= OWNER
    back = section_url(name, f.get("section"))

    def done(msg=None, err=None, to=None):
        return redirect((to or back) + "?" + urlencode({"err": err} if err else {"msg": msg}))

    sec = f.get("section")
    do = f.get("do", "")
    if sec in OWNER_SECTIONS and not is_owner:
        raise PermissionError(T("Réservé aux propriétaires du dépôt."))
    if sec == "secrets":
        return post_secrets(name, f, done)
    if sec == "runners":
        return post_runners(name, f, done)
    if sec == "access":
        role = f.get("role", "reporter")
        if do in ("add_user", "set_user", "add_team", "set_team") and role not in ROLES:
            return done(err=T("Rôle invalide."))
        if not is_owner and do in ("add_user", "set_user", "add_team", "set_team") and role == "owner":
            return done(err=T("Seul un propriétaire peut donner le rôle Propriétaire."))
        with _db_write, db() as con:
            if do in ("add_user", "set_user", "del_user"):
                u = get_user(f.get("user", ""))
                if not u:
                    return done(err=T("Utilisateur introuvable."))
                cur = con.execute("SELECT role FROM repo_users WHERE repo=? AND user_id=?", (name, u["id"])).fetchone()
                if not is_owner and cur and cur["role"] == "owner":
                    return done(err=T("Seul un propriétaire peut modifier l'accès d'un propriétaire."))
                if do == "del_user":
                    con.execute("DELETE FROM repo_users WHERE repo=? AND user_id=?", (name, u["id"]))
                    audit(con, "a retiré l'accès direct de {user} à {repo}", repo=name, user=u["username"])
                    return done(T("{user} retiré du dépôt.", user=u["username"]))
                con.execute("INSERT OR REPLACE INTO repo_users(repo,user_id,role) VALUES(?,?,?)", (name, u["id"], role))
                audit(con, "a donné à {user} le rôle {role} sur {repo}", repo=name, user=u["username"], role=role_tr(role))
                return done(f"{u['username']} : {ROLE_LABEL[role]}.")  # rôle traduit par ROLE_LABEL
            if do in ("add_team", "set_team", "del_team"):
                try:
                    tid = int(f.get("team") or 0)
                except ValueError:
                    tid = 0
                t = con.execute("SELECT * FROM teams WHERE id=?", (tid,)).fetchone()
                cur = con.execute("SELECT role FROM repo_teams WHERE repo=? AND team_id=?", (name, tid)).fetchone()
                if not is_owner and cur and cur["role"] == "owner":
                    return done(err=T("Seul un propriétaire peut modifier l'accès d'un propriétaire."))
                if do == "del_team":
                    con.execute("DELETE FROM repo_teams WHERE repo=? AND team_id=?", (name, tid))
                    if t:
                        audit(con, "a retiré l'accès de l'équipe {team} à {repo}", repo=name, team_id=tid, team=team_label(t))
                    return done(T("Équipe retirée du dépôt."))
                if not t or tid not in {x["id"] for x in teams_for_repo(name)}:
                    return done(err=T("Équipe invalide pour ce dépôt."))
                con.execute("INSERT OR REPLACE INTO repo_teams(repo,team_id,role) VALUES(?,?,?)", (name, tid, role))
                audit(con, "a donné à l'équipe {team} le rôle {role} sur {repo}", repo=name, team_id=tid,
                      team=team_label(t), role=role_tr(role))
                return done(T("Équipe {team} : {role}.", team=team_label(t), role=ROLE_LABEL[role]))
        return done(err=T("Action inconnue."))
    if sec == "templates":
        return post_templates(name, repo, f, done)
    if sec == "webhooks":
        return post_webhooks(name, f, done)
    if sec == "mirrors":
        return post_mirrors(name, f, done)
    if sec == "import":
        return post_import(name, repo, f, is_owner, done)
    if sec == "lfs":
        return post_lfs(name, f, done)
    if sec == "deps":
        return post_deps(name, f, done)
    if sec == "pages":
        return post_pages(name, repo, f, is_owner, done)
    if sec == "deploy":
        try:
            if do == "add":
                fp = add_ssh_key(f.get("key", ""), f.get("title", ""), repo=name, write=bool(f.get("write")))
                with _db_write, db() as con:
                    audit(con, "a ajouté une clé de déploiement en écriture « {title} » sur {repo}" if f.get("write")
                          else "a ajouté une clé de déploiement en lecture « {title} » sur {repo}", repo=name,
                          title=f.get("title", "").strip() or fp)
                return done(T("Clé de déploiement ajoutée : {fp}", fp=fp))
            if do == "del":
                with _db_write, db() as con:
                    k = con.execute("SELECT title FROM ssh_keys WHERE id=? AND repo=?", (int(f.get("id") or 0), name)).fetchone()
                    con.execute("DELETE FROM ssh_keys WHERE id=? AND repo=?", (int(f.get("id") or 0), name))
                    if k:
                        audit(con, "a supprimé la clé de déploiement « {title} » de {repo}", repo=name, title=k["title"])
                write_authorized_keys()
                return done(T("Clé de déploiement supprimée."))
        except (FormError, ValueError) as ex:
            return done(err=str(ex))
        return done(err=T("Action inconnue."))
    if not repo_writable(repo):
        return done(err=T("Les dépôts sont montés en lecture seule."))
    try:
        with repo_lock(repo):
            if sec == "general":
                desc = " ".join(f.get("description", "").split())[:300]
                with open(os.path.join(repo, "description"), "w", encoding="utf-8") as fh:
                    fh.write(desc + "\n" if desc else "Unnamed repository; edit this file 'description' to name the repository.\n")
                return done(T("Description enregistrée."))
            if sec in ("default", "branches"):
                d = f.get("default", "")
                if d and branch_sha(repo, d):
                    git(repo, "symbolic-ref", "HEAD", f"refs/heads/{d}")
                if sec == "default":
                    return done(T("Branche par défaut enregistrée."))
                pats = [p.strip() for p in f.get("protected", "").replace(" ", ",").split(",") if p.strip()]
                if any(not re.fullmatch(r"[A-Za-z0-9._/*-]+", p) for p in pats):
                    return done(err=T("Nom de branche protégée invalide."))
                if pats:
                    git(repo, "config", "gitwebsyno.protected", ",".join(pats))
                else:
                    git(repo, "config", "--unset", "gitwebsyno.protected", check=False)
                old = (gconf(repo, "gitwebsyno.protected"), merge_rule(repo), push_rule(repo), review_required(repo))
                for key, field in (("gitwebsyno.mergers", "mergers"), ("gitwebsyno.pushers", "pushers")):
                    rule = f.get(field, "")
                    if rule in ("owners", "maintainers") or re.fullmatch(r"team:\d+", rule):
                        git(repo, "config", key, rule)
                    else:
                        git(repo, "config", "--unset", key, check=False)
                if f.get("require_review"):
                    git(repo, "config", "gitwebsyno.requirereview", "true")
                else:
                    git(repo, "config", "--unset", "gitwebsyno.requirereview", check=False)
                new = (gconf(repo, "gitwebsyno.protected"), merge_rule(repo), push_rule(repo), review_required(repo))
                if new != old:
                    with _db_write, db() as con:
                        audit(con, "a changé les branches protégées de {repo} : « {branches} », fusion : {merge}, "
                                   "push direct : {push}, revue approuvée {review}", repo=name,
                              branches=new[0] or tr("aucune"), merge=rule_ref(new[1]),
                              push=rule_ref(new[2]) if new[2] else tr("personne"),
                              review=tr("exigée") if new[3] else tr("facultative"))
                if bool(f.get("require_codeowners")) != codeowners_required(repo):
                    if f.get("require_codeowners"):
                        git(repo, "config", "gitwebsyno.requirecodeowners", "true")
                    else:
                        git(repo, "config", "--unset", "gitwebsyno.requirecodeowners", check=False)
                    with _db_write, db() as con:
                        audit(con, "a rendu l'approbation des propriétaires du code {state} sur {repo}", repo=name,
                              state=tr("exigée") if f.get("require_codeowners") else tr("facultative"))
                if f.get("require_ci"):
                    git(repo, "config", "gitwebsyno.requireci", "true")
                else:
                    git(repo, "config", "--unset", "gitwebsyno.requireci", check=False)
                if bool(f.get("merge_queue")) != queue_on(repo):
                    if f.get("merge_queue"):
                        git(repo, "config", "gitwebsyno.mergequeue", "true")
                    else:
                        git(repo, "config", "--unset", "gitwebsyno.mergequeue", check=False)
                    with _db_write, db() as con:
                        audit(con, "a activé la file de fusion de {repo}" if f.get("merge_queue") else "a désactivé la file de fusion de {repo}",
                              repo=name)
                git(repo, "config", "gitwebsyno.deletemerged", "true" if f.get("delete_merged") else "false")
                if f.get("deny_ff"):
                    git(repo, "config", "receive.denyNonFastForwards", "true")
                else:
                    git(repo, "config", "--unset", "receive.denyNonFastForwards", check=False)
                return done(T("Réglages des branches enregistrés."))
            if sec == "ci":
                if not acc().admin:
                    raise PermissionError(T("Réservé aux administrateurs."))
                if f.get("enabled"):
                    git(repo, "config", "gitwebsyno.ci", "true")
                else:
                    git(repo, "config", "--unset", "gitwebsyno.ci", check=False)
                t = f.get("timeout", "")
                if t.isdigit() and 1 <= int(t) <= CI_MAX:
                    git(repo, "config", "gitwebsyno.citimeout", t)
                k = f.get("keep", "")
                if k.isdigit() and 1 <= int(k) <= 365:
                    git(repo, "config", "gitwebsyno.cikeep", k)
                with _db_write, db() as con:
                    audit(con, "a activé la CI de {repo}" if f.get("enabled") else "a désactivé la CI de {repo}", repo=name)
                return done(T("Réglages de la CI enregistrés."))
            if sec == "wiki":
                if bool(f.get("enabled")) != wiki_enabled(repo):
                    if f.get("enabled"):
                        git(repo, "config", "--unset", "gitwebsyno.wiki", check=False)
                    else:
                        git(repo, "config", "gitwebsyno.wiki", "false")
                    with _db_write, db() as con:
                        audit(con, "a activé le wiki de {repo}" if f.get("enabled") else "a désactivé le wiki de {repo}",
                              repo=name)
                return done(T("Réglages du wiki enregistrés."))
            if sec == "discussions":
                if bool(f.get("enabled")) != discussions_enabled(repo):
                    if f.get("enabled"):
                        git(repo, "config", "--unset", "gitwebsyno.discussions", check=False)
                    else:
                        git(repo, "config", "gitwebsyno.discussions", "false")
                    with _db_write, db() as con:
                        audit(con, "a activé les discussions de {repo}" if f.get("enabled") else "a désactivé les discussions de {repo}", repo=name)
                return done(T("Réglages des discussions enregistrés."))
            if sec == "hooks":
                install_hooks(repo)
                return done(T("Hooks installés."))
            if sec == "archive":
                if f.get("archived") == "1":
                    git(repo, "config", "gitwebsyno.archived", "true")
                    return done(T("Dépôt archivé."))
                git(repo, "config", "--unset", "gitwebsyno.archived", check=False)
                return done(T("Dépôt désarchivé."))
            if sec == "rename":
                new_short = f.get("new_name", "").strip().strip("/")
                if new_short.endswith(".git"):
                    new_short = new_short[:-4]
                new = move_repo(name, repo, repo_ns(name), new_short)
                return done(T("Nom inchangé.") if new == name else T("Dépôt renommé en {name}.", name=new), to=url(new, "settings"))
            if sec == "transfer":
                dest = f.get("dest", "")
                err = acc().can_create(dest)
                if err:
                    return done(err=err)
                new = move_repo(name, repo, dest)
                return done(T("Dépôt transféré : {name}.", name=new), to=url(new, "settings"))
            if sec == "delete":
                if f.get("confirm", "").strip() != name:
                    return done(err=T("Confirmation incorrecte : le dépôt n'a pas été supprimé."))
                trash = os.path.join(REPOS_DIR, "#recycle", "gitwebsyno")
                os.makedirs(trash, exist_ok=True)
                base = os.path.basename(repo)
                stem = base[:-4] if base.endswith(".git") else base
                dest = os.path.join(trash, f"{stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}" + (".git" if base.endswith(".git") else ""))
                os.rename(repo, dest)
                db_forget_repo(name)
                find_repos(True)
                return redirect("/?" + urlencode({"msg": T("Dépôt {name} déplacé dans #recycle/gitwebsyno.", name=name)}))
    except (GitError, OSError, FormError) as ex:
        return done(err=T("Échec : {err}", err=ex))
    finally:
        if os.path.isdir(repo):
            fix_ownership(repo)
    raise NotFound(T("Section inconnue"))
