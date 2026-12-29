"""Pages des pull requests."""
from datetime import datetime, timezone
from urllib.parse import urlencode

from .i18n import T, TDict
from .config import e, GitError, MAX_DIFF, NotFound, PRError, redirect, url
from .gitrepo import (
    branch_sha, default_branch, find_repos, git, is_ancestor, is_archived, LOG_FMT, obj_exists, parse_log,
    read_only_notice, refs, repo_writable)
from .config import REQ
from .db import _db_write, db, now_iso
from .gitrepo import ci_required, is_protected, review_required
from .branches import can_delete_source, delete_after_merge
from .ci import badge as ci_badge, jobs_line as ci_jobs_line, latest as ci_latest
from .accounts import (
    acc, Access, get_user, MAINTAIN, me, merge_denied, need_repo, repo_access_list, review_status, team_label, teams_for_repo,
    teams_with_access)
from . import mergequeue
from .pages_queue import queue_box, queue_button
from .prs import (
    comment_counts, do_merge, mark_closed, mark_merged, merge_check, pr_counts, pr_create, pr_event,
    pr_events, pr_get, pr_list, pr_open_for, pr_shas, pr_update, pr_url, text_from_commits)
from .templates import fill_pull, pull_templates
from .github_import import origin
from .diff import parse_diff, render_diff
from .linecomments import comments_for, form_js, notes_for, post_line_action, render_comment
from .web import (
    branch_select, commit_rows, empty_repo, flash_from, ICON_BRANCH, ICON_COMMIT, ICON_PR, ICON_TEAM, md_block,
    md_textarea, menu, mini_form, name_input, page, repo_header, state_badge, when, who_html)


def pr_suggestions(name, repo, heads, default):
    """Branches poussées récemment, sans PR ouverte, en avance sur la branche par défaut."""
    if not default or is_archived(repo) or acc().repo(name) < 2:
        return ""
    dsha = branch_sha(repo, default)
    limit = datetime.now(timezone.utc).timestamp() - 3 * 86400
    with_pr = {p["source"] for p in pr_list(name, "open")}
    out = []
    for b in heads:
        if b["name"] == default or b["name"] in with_pr:
            continue
        try:
            ts = datetime.fromisoformat(b["date"]).timestamp()
        except ValueError:
            continue
        if ts < limit:
            break
        if dsha and is_ancestor(repo, b["sha"], dsha):
            continue
        out.append(f'<div class="suggest">{ICON_BRANCH}<span>'
                   + T("La branche {branch} a été poussée {when}.", branch=f'<b class="mono">{e(b["name"])}</b>', when=when(b["date"]))
                   + '</span><span class="grow"></span>'
                   f'<a class="btn green" href="{url(name, "pulls/new", source=b["name"])}">{T("Ouvrir une pull request")}</a></div>')
        if len(out) == 3:
            break
    return "".join(out)


def page_pulls(name, repo, q):
    state = q.get("state", "open")
    if state not in ("open", "closed", "all"):
        state = "open"
    prs = pr_list(name, state)
    n_open, n_closed = pr_counts(name)
    heads = refs(repo)
    default = default_branch(repo, heads)
    cc = comment_counts([p["id"] for p in prs])
    rows = []
    for p in prs:
        info = (T("#{n} ouverte {when} par {who}", n=p["number"], when=when(p["created"]), who=f'<b>{e(p["author"] or "?")}</b>')
                if p["state"] == "open" else
                T("#{n} fusionnée {when}" if p["state"] == "merged" else "#{n} fermée {when}", n=p["number"],
                  when=when(p["closed_at"] or p["updated"])))
        com = f'<span class="muted">💬 {cc[p["id"]]}</span>' if cc.get(p["id"]) else ""
        rows.append(f'<tr data-name="{e(p["title"].lower())}"><td class="n pr-row">{state_badge(p)}'
                    f'<div><a class="t" href="{pr_url(name, p["number"])}">{e(p["title"])}</a>'
                    f'<div class="muted small">{info} · <span class="mono">{e(p["source"])}</span> → '
                    f'<span class="mono">{e(p["target"])}</span></div></div></td><td class="right">{com}</td></tr>')
    tabs = (f'<a class="{"on" if state == "open" else ""}" href="{url(name, "pulls")}">{ICON_PR} {T("{n} ouvertes" if n_open > 1 else "{n} ouverte", n=n_open)}</a>'
            f'<a class="{"on" if state == "closed" else ""}" href="{url(name, "pulls", state="closed")}">✓ {T("{n} fermées" if n_closed > 1 else "{n} fermée", n=n_closed)}</a>')
    new_btn = "" if is_archived(repo) or acc().repo(name) < 2 else f'<a class="btn green" href="{url(name, "pulls/new")}">{T("Nouvelle pull request")}</a>'
    body = (flash_from(q) + pr_suggestions(name, repo, heads, default)
            + f'<div class="bar"><input type="search" id="gws-filter" placeholder="{T("Filtrer les pull requests…")}">'
              f'<span class="grow"></span>{queue_button(name, repo)}{new_btn}</div>'
            + f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows else
               f'<div class="empty">{T("Aucune pull request ici.")}<br><span class="small">{T("Depuis le Mac :")} '
               f'<span class="mono">git push -o pr.title="{T("Mon titre")}" origin {T("ma-branche")}</span></span></div>')
            + "</div>")
    return page(f"Pull requests · {name}", body, repo_header(name, "pulls"))


def page_pull_new(name, repo, q):
    need_repo(name, 2)
    heads = refs(repo)
    default = default_branch(repo, heads)
    if not default:
        return empty_repo(name)
    if is_archived(repo):
        return page(f"{T('Nouvelle PR')} · {name}", f'<div class="box empty">{T("Ce dépôt est archivé.")}</div>', repo_header(name, "pulls"))
    from .forks import can_propose, mirror_branch, preview_target
    parent = can_propose(name)
    into = parent if parent and q.get("into") == parent else ""
    prepo = find_repos().get(into) if into else None
    theads = refs(prepo) if prepo else heads
    target = q.get("target") or (default_branch(prepo, theads) if prepo else default)
    if prepo and target not in {h["name"] for h in theads}:
        target = default_branch(prepo, theads)
    source = q.get("source") or ""
    repo_sel = ""
    if parent:
        repo_sel = (f'<select name="into" onchange="this.form.submit()"><option value="">{e(name)}</option>'
                    f'<option value="{e(parent)}"{" selected" if into else ""}>{e(parent)} {T("(origine)")}</option></select>')
    form = (f'<form method="get" action="{url(name, "pulls/new")}" class="bar">{ICON_BRANCH}'
            f'<span class="muted">{T("cible :")}</span>{repo_sel}{branch_select("target", theads, target)}<span>←</span>'
            f'<span class="muted">{T("source :")}</span>{branch_select("source", heads, source, T("— choisir —"))}</form>')
    body = f'<h2 style="margin-top:0">{T("Nouvelle pull request")}</h2>' + flash_from(q) + form
    if not source:
        body += (f'<div class="box empty">{T("Choisissez la branche qui contient vos modifications.")}<br>'
                 f'<span class="small">{T("Astuce :")} <span class="mono">git push -o pr.title="{T("Titre")}" origin {T("ma-branche")}</span> '
                 f'{T("crée la PR directement depuis le terminal.")}</span></div>')
        return page(f"{T('Nouvelle PR')} · {name}", body, repo_header(name, "pulls"))
    tsha = preview_target(repo, prepo, target) if prepo else branch_sha(repo, target)
    ssha = branch_sha(repo, source)
    if not (tsha and ssha):
        raise NotFound(T("Branche introuvable"))
    existing = pr_open_for(into, mirror_branch(name, source), target) if into else pr_open_for(name, source, target)
    if existing:
        body += (f'<div class="flash">{T("Une pull request est déjà ouverte pour ces branches :")} '
                 f'<a href="{pr_url(into or name, existing["number"])}">#{existing["number"]} {e(existing["title"])}</a></div>')
        return page(f"{T('Nouvelle PR')} · {name}", body, repo_header(name, "pulls"))
    if (source == target and not into) or is_ancestor(repo, ssha, tsha):
        body += ('<div class="box empty">' + T("{source} ne contient aucun commit absent de {target}.",
                                                source=f'<span class="mono">{e(source)}</span>',
                                                target=f'<span class="mono">{e(target)}</span>') + '</div>')
        return page(f"{T('Nouvelle PR')} · {name}", body, repo_header(name, "pulls"))
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{tsha}..{ssha}"))
    status, _ = merge_check(repo, tsha, ssha)
    title, desc = text_from_commits(repo, target, ssha, commits)
    if len(commits) != 1:
        title = source.replace("-", " ").replace("_", " ").split("/")[-1].capitalize()
    tpls = pull_templates(into or name, prepo or repo)
    tpl_menu = ""
    if tpls:
        chosen = q.get("template", "")
        tpl = None if chosen == "none" else next((t for t in tpls if t["key"] == chosen), tpls[0])
        if tpl:
            title, desc = fill_pull(tpl, title, desc)

        def pick(key):
            return url(name, "pulls/new", source=source, target=target, into=into, template=key)
        none = T("Sans modèle")
        tpl_menu = ('<div class="bar">' + menu(ICON_PR, tpl["name"] if tpl else none, T("Choisir un modèle"),
                                               [(t["name"], pick(t["key"]), t is tpl) for t in tpls] + [(none, pick("none"), not tpl)])
                    + f'<span class="muted small">{e(tpl["about"]) if tpl else ""}</span></div>')
    hint = (f'<span class="ok">✓ {T("Fusion automatique possible.")}</span>' if status in ("clean", "ff") else
            f'<span class="ko">⚠ {T("Conflits avec la cible : la PR peut être créée, la fusion se fera en local.")}</span>'
            if status == "conflict" else "")
    body += (f'<form method="post" action="{url(name, "pulls/new")}" class="box prform">'
             f'<input type="hidden" name="source" value="{e(source)}"><input type="hidden" name="target" value="{e(target)}">'
             f'<input type="hidden" name="into" value="{e(into)}">'
             + (f'<div class="flash">{T("La pull request sera ouverte dans {repo}, le dépôt d’origine.", repo=e(into))}</div>' if into else "")
             + f'<div class="pad">{tpl_menu}{hint}'
             f'<input type="text" name="title" class="title" required maxlength="300" placeholder="{T("Titre")}" value="{e(title)}">'
             + md_textarea("body", 9, T("Description (Markdown)"), desc, mention_users(name)) +
             f'<div class="bar" style="margin:0">{name_input()}<label><input type="checkbox" name="draft" value="1"> {T("Brouillon")}</label>'
             f'<span class="grow"></span><button class="btn green" type="submit">{T("Créer la pull request")}</button></div></div></form>')
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{tsha}...{ssha}", limit=MAX_DIFF)
    body += (f'<h3>{len(commits)} commit{"s" if len(commits) > 1 else ""}</h3>' + commit_rows(name, commits)
             + f'<h3>{T("Fichiers modifiés")}</h3>' + render_diff(parse_diff(diff), trunc))
    return page(f"{T('Nouvelle PR')} · {name}", body, repo_header(name, "pulls"))


def timeline_item(ev, name):
    who = f'<b>{e(ev["author"] or "?")}</b>'
    t = when(ev["created"])
    k = ev["kind"]
    if k == "comment":
        return (f'<div class="comment" id="c{ev["id"]}"><div class="chead">{who_html(ev["author"])} '
                f'<span class="muted">{T("a commenté")} {t}</span></div>{md_block(ev["body"], "md" + str(ev["id"]))}</div>')
    if k in ("review_approved", "review_changes"):
        verb = T("a approuvé") if k == "review_approved" else T("a demandé des modifications")
        cls = "green" if k == "review_approved" else "red"
        if ev["body"]:
            return (f'<div class="comment" id="c{ev["id"]}"><div class="chead">{who_html(ev["author"])} '
                    f'<span class="badge {cls}">{verb}</span> <span class="muted">{t}</span></div>'
                    f'{md_block(ev["body"], "md" + str(ev["id"]))}</div>')
        return f'<div class="ev">{ICON_PR} {who} <span class="badge {cls}">{verb}</span> {t}</div>'
    if k == "review_requested":
        rv = ev["body"]
        if rv.startswith("l'équipe "):  # enregistré en français : traduit à l'affichage
            rv = T("l'équipe {team}", team=rv[len("l'équipe "):])
        return f'<div class="ev">{ICON_PR} {who} {T("a demandé une revue à {who}", who=f"<b>{e(rv)}</b>")} {t}</div>'
    if k == "push":
        n, old, new, forced = (ev["body"].split("|") + ["", "", "", "0"])[:4]
        txt = (T("a forcé la branche ({old} → {new})", old=e(old[:7]), new=e(new[:7])) if forced == "1"
               else T("a poussé {n} commits" if n not in ("0", "1") else "a poussé {n} commit", n=e(n)))
        return f'<div class="ev">{ICON_COMMIT} {who} {txt} {t}</div>'
    labels = TDict({"merged": "a fusionné cette pull request", "closed": "a fermé cette pull request",
                    "reopened": "a rouvert cette pull request", "ready": "a marqué la PR prête pour la revue",
                    "draft": "a repassé la PR en brouillon", "branch_deleted": "a supprimé la branche source",
                    "edited": "a modifié la pull request", "retarget": "a changé la branche cible",
                    "queued": "a mis la pull request dans la file de fusion", "dequeued": "a retiré la pull request de la file de fusion"})
    extra = ""
    if k == "merged" and ev["body"]:
        extra = f' <a class="sha" href="{url(name, "commit/" + ev["body"])}">{e(ev["body"][:8])}</a>'
    elif k in ("retarget", "edited") and ev["body"]:
        extra = f' <span class="muted">{e(ev["body"])}</span>'
    elif k == "dequeued" and ev["body"]:
        extra = f' <span class="muted">({e(mergequeue.reason(ev["body"]))})</span>'
        if ev["body"].startswith("ci|"):
            extra += f' <a href="{url(name, "ci/" + ev["body"].split("|")[1])}">{T("Voir le journal")}</a>'
    return f'<div class="ev ev-{e(k)}">{ICON_PR} {who} {labels.get(k, e(k))}{extra} {t}</div>'


def merge_box(name, repo, pr):
    st = pr["state"]
    if st == "merged":
        sha = pr["merge_sha"] or ""
        return (f'<div class="mergebox merged">{ICON_PR}<div>'
                + T("{merged} dans {target}", merged=f'<b>{T("Fusionnée")}</b>', target=f'<span class="mono">{e(pr["target"])}</span>')
                + (" " + T("par {who}", who=e(pr["merged_by"])) if pr["merged_by"] else "")
                + (f' · <a class="sha" href="{url(name, "commit/" + sha)}">{e(sha[:8])}</a>' if sha else "") + "</div></div>")
    if st == "closed":
        return f'<div class="mergebox closed">{ICON_PR}<div><b>{T("Fermée")}</b> {T("sans fusion.")}</div></div>'
    tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
    if not tsha or not ssha:
        missing = pr["target"] if not tsha else pr["source"]
        return f'<div class="mergebox conflict"><div><b>{T("La branche {name} n'existe plus.", name=e(missing))}</b></div></div>'
    can_write = acc().repo(name) >= 2 or pr["author"] == me()
    rank, entry = mergequeue.position(name, pr)
    if entry:
        return queue_box(name, pr, rank, entry, can_write)
    if pr["draft"]:
        if not can_write:
            return f'<div class="mergebox draft">{ICON_PR}<div><b>{T("Brouillon.")}</b> {T("Elle ne peut pas encore être fusionnée.")}</div></div>'
        btn = (f'<form method="post" action="{pr_url(name, pr["number"])}/state">'
               f'<input type="hidden" name="do" value="ready">{name_input()}'
               f'<button class="btn">{T("Prête pour la revue")}</button></form>')
        return f'<div class="mergebox draft">{ICON_PR}<div><b>{T("Brouillon.")}</b> {T("Elle ne peut pas encore être fusionnée.")}</div>{btn}</div>'
    status, files = merge_check(repo, tsha, ssha)
    if status == "conflict":
        lst = "".join(f"<li class=mono>{e(f)}</li>" for f in files[:30])
        cmd = (f"git switch {pr['source']}\ngit pull\ngit merge origin/{pr['target']}\n"
               f"# {T('résoudre les conflits, puis')}\ngit commit\ngit push")
        return (f'<div class="mergebox conflict"><div><b>{T("Conflits avec {target}", target=e(pr["target"]))}</b> : {T("à résoudre en local.")}'
                f'<ul>{lst}</ul><pre class="plain">{e(cmd)}</pre></div></div>')
    if status == "error":
        return f'<div class="mergebox conflict"><div><b>{T("Vérification impossible :")}</b> {e(files[0] if files else "")}</div></div>'
    if not repo_writable(repo):
        return f'<div class="mergebox mok"><div><b>✓ {T("Fusion possible.")}</b></div></div>' + read_only_notice()
    if is_archived(repo):
        return f'<div class="mergebox draft"><div>{T("Dépôt archivé : fusion désactivée.")}</div></div>'
    if acc().repo(name) < 2:
        return f'<div class="mergebox mok"><div><b>✓ {T("Fusion possible.")}</b> {T("Un membre en écriture peut la fusionner.")}</div></div>'
    queued = mergequeue.enabled(repo)
    denied = merge_denied(name, repo, pr["target"], pr, ci=not queued)
    if denied:
        return f'<div class="mergebox draft"><div><b>✓ {T("Aucun conflit.")}</b> {e(denied)}</div></div>'
    methods = [("merge", T("Commit de fusion")), ("squash", T("Squash (un seul commit)")),
               ("rebase", T("Rebase (commits rejoués sur la cible, sans commit de fusion)"))]
    if status == "ff" and not queued:
        methods.append(("ff", T("Avance rapide (sans commit de fusion)")))
    opts = "".join(f'<option value="{k}">{e(v)}</option>' for k, v in methods)
    keep = not can_delete_source(name, repo, pr)
    ticked = " checked" if delete_after_merge(repo) else ""
    return (f'<form class="mergebox mok" method="post" action="{pr_url(name, pr["number"])}/{"queue" if queued else "merge"}">'
            f'<div><b>✓ {T("Aucun conflit avec {target}.", target=e(pr["target"]))}</b><div class="bar" style="margin:8px 0 0">'
            f'<select name="method">{opts}</select>{name_input()}'
            + ("" if keep else f'<label><input type="checkbox" name="delete_branch" value="1"{ticked}> {T("Supprimer la branche source")}</label>')
            + (f'<button class="btn green" type="submit">{T("Mettre dans la file de fusion")}</button>'
               + (f'<button class="btn" formaction="{pr_url(name, pr["number"])}/merge">{T("Fusionner sans attendre")}</button>'
                  if acc().repo(name) >= MAINTAIN and not merge_denied(name, repo, pr["target"], pr) else "")
               + f'</div><p class="muted small" style="margin:8px 0 0">{T("La CI teste le résultat de la fusion, avec les PR placées devant ; la PR est fusionnée toute seule si elle réussit.")}</p>'
               if queued else f'<button class="btn green" type="submit">{T("Fusionner")}</button></div>')
            + '</div></form>')


def mention_users(name):
    return ([p["username"] for p in repo_access_list(name)]
            + [{"v": team_label(t), "t": 1} for t in teams_with_access(name)])


REVIEW_STATE = {"pending": ("en attente", ""), "approved": ("approuvée", "green"), "changes": ("modifications demandées", "red")}  # libellés passés par T()


def review_box(name, repo, pr):
    """Relecteurs demandés (personnes ou équipes) et avis rendus, avec les formulaires de demande et d'avis."""
    revs = review_status(pr["id"])
    a, who = acc(), me()
    pu = pr_url(name, pr["number"])
    is_open = pr["state"] == "open"
    can_ask = is_open and a.repo(name) >= 2
    rows = ""
    for r in revs:
        lbl, cls = REVIEW_STATE.get(r["state"], (r["state"], ""))
        lbl = T(lbl)
        icon = ICON_TEAM if r["team_id"] else ""
        by = " " + T("par {who}", who=f'<b>{e(r["reviewer"])}</b>') if r["reviewer"] and (r["team_id"] or r["reviewer"] != r["label"]) else ""
        if r["requested_by"] == "CODEOWNERS":
            by += ' <span class="badge" title="' + T("Demandée automatiquement : propriétaire du code des fichiers modifiés") + '">CODEOWNERS</span>'
        rows += (f'<tr><td class="n">{icon}<b>{e(r["label"])}</b></td>'
                 f'<td><span class="badge {cls}">{lbl}</span><span class="muted small">{by} {when(r["updated"])}</span></td>'
                 f'<td class="right">'
                 + (mini_form(pu + "/reviewers", {"do": "remove", "id": r["id"]}, "", T("Retirer"), "btn") if can_ask else "")
                 + "</td></tr>")
    body = (f'<div class="box"><div class="boxhead"><b>{T("Revues")}</b>'
            + (f' <span class="muted small">{T("(une revue approuvée est exigée pour fusionner dans une branche protégée)")}</span>'
               if review_required(repo) else "") + "</div>"
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else f'<div class="empty">{T("Aucune revue demandée.")}</div>'))
    if can_ask:
        asked_u = {r["username"] for r in revs if r["user_id"]}
        asked_t = {r["team_id"] for r in revs if r["team_id"]}
        uopts = "".join(f'<option value="u:{e(p["username"])}">{e(p["username"])}</option>' for p in repo_access_list(name)
                        if p["username"] != pr["author"] and p["username"] not in asked_u)
        topts = "".join(f'<option value="t:{tm["id"]}">{e(T("Équipe {team}", team=team_label(tm)))}</option>'
                        for tm in teams_for_repo(name) if tm["id"] not in asked_t)
        if uopts or topts:
            body += ('<div class="pad" style="border-top:1px solid var(--border)">'
                     + mini_form(pu + "/reviewers", {"do": "add"},
                                 f'<select name="who" required><option value="">{T("— relecteur —")}</option>'
                                 + (f'<optgroup label="{T("Équipes")}">{topts}</optgroup>' if topts else "")
                                 + (f'<optgroup label="{T("Personnes")}">{uopts}</optgroup>' if uopts else "") + "</select>",
                                 T("Demander une revue"), "btn") + "</div>")
    if is_open and a.user and a.repo(name) >= 1 and who != pr["author"]:
        body += (f'<form method="post" action="{pu}/review" class="pad" style="border-top:1px solid var(--border)">'
                 + md_textarea("body", 2, T("Votre avis (facultatif, Markdown)"), users=mention_users(name)) +
                 f'<div class="bar" style="margin:0">{name_input()}<span class="grow"></span>'
                 f'<button class="btn red" name="do" value="changes">{T("Demander des modifications")}</button>'
                 f'<button class="btn green" name="do" value="approve">{T("Approuver")}</button></div></form>')
    return body + "</div>"


def post_review(name, pr, action, f):
    """Demande de revue (/reviewers) ou avis (/review). Renvoie la redirection."""
    a, who = acc(), me()
    back = pr_url(name, pr["number"])
    if pr["state"] != "open":
        return redirect(back)
    if action == "reviewers":
        need_repo(name, 2)
        do = f.get("do")
        with _db_write, db() as con:
            if do == "remove":
                con.execute("DELETE FROM pr_reviews WHERE id=? AND pr_id=?", (int(f.get("id") or 0), pr["id"]))
                return redirect(back)
            kind, _, val = f.get("who", "").partition(":")
            if kind == "u":
                u = get_user(val)
                if not u or Access(u).repo(name) < 1:
                    return redirect(back + "?" + urlencode({"err": T("Cette personne n'a pas accès au dépôt.")}))
                if not con.execute("SELECT 1 FROM pr_reviews WHERE pr_id=? AND user_id=?", (pr["id"], u["id"])).fetchone():
                    con.execute("INSERT INTO pr_reviews(pr_id,user_id,requested_by,updated) VALUES(?,?,?,?)",
                                (pr["id"], u["id"], who, now_iso()))
                label, to = u["username"], [u["username"]]
            elif kind == "t" and val.isdigit() and int(val) in {t["id"] for t in teams_for_repo(name)}:
                tid = int(val)
                if not con.execute("SELECT 1 FROM pr_reviews WHERE pr_id=? AND team_id=?", (pr["id"], tid)).fetchone():
                    con.execute("INSERT INTO pr_reviews(pr_id,team_id,requested_by,updated) VALUES(?,?,?,?)",
                                (pr["id"], tid, who, now_iso()))
                label = "l'équipe " + team_label(con.execute("SELECT org, name FROM teams WHERE id=?", (tid,)).fetchone())
                to = [r["username"] for r in con.execute("SELECT u.username FROM team_members m JOIN users u ON u.id=m.user_id "
                                                         "WHERE m.team_id=?", (tid,))]
            else:
                return redirect(back + "?" + urlencode({"err": T("Relecteur invalide.")}))
        pr_event(pr["id"], "review_requested", who, label, notify_to=to)
        return redirect(back)
    # action == "review"
    need_repo(name, 1)
    if who == pr["author"]:
        raise PermissionError(T("Vous ne pouvez pas relire votre propre pull request."))
    state = {"approve": "approved", "changes": "changes"}.get(f.get("do"))
    if not state:
        return redirect(back)
    uid = REQ.user["id"]
    with _db_write, db() as con:
        tids = sorted(a.team_ids) or [0]
        cur = con.execute(
            f"UPDATE pr_reviews SET state=?, reviewer=?, updated=? WHERE pr_id=? AND "
            f"(user_id=? OR team_id IN ({','.join('?' * len(tids))}))", (state, who, now_iso(), pr["id"], uid, *tids))
        if not cur.rowcount:
            con.execute("INSERT INTO pr_reviews(pr_id,user_id,state,reviewer,updated) VALUES(?,?,?,?,?)",
                        (pr["id"], uid, state, who, now_iso()))
    pr_event(pr["id"], "review_" + state, who, f.get("body", "").strip()[:65000])
    return redirect(back)


def _source_html(name, pr):
    """Branche source ; pour une PR venue d'un fork : « fork:branche », lien vers le fork si on peut le voir."""
    from .forks import fork_origin
    o = fork_origin(pr["id"])
    if o and acc().repo(o[0]) >= 1:
        return f'<a class="mono br" href="{url(o[0], "tree", ref=o[1])}">{e(o[0])}:{e(o[1])}</a>'
    if o:
        return f'<span class="mono br">{e(o[0])}:{e(o[1])}</span>'
    if ":" in pr["source"]:  # importée de GitHub, branche d'un fork
        return f'<span class="mono br">{e(pr["source"])}</span>'
    return f'<a class="mono br" href="{url(name, "tree", ref=pr["source"])}">{e(pr["source"])}</a>'


def page_pull(name, repo, number, q):
    pr = pr_get(name, number)
    if REQ.user:
        from .notifications import mark_read
        mark_read(REQ.user["id"], name, "pr", number)
    if pr["state"] == "open":
        tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
        if tsha and ssha and is_ancestor(repo, ssha, tsha):
            # Intégrée en dehors de gitwebsyno (merge local puis push).
            mark_merged(repo, pr, "", tsha, ssha, tsha)
            pr_event(pr["id"], "merged", "", tsha)
            pr = pr_get(name, number)
    tab = q.get("tab", "conversation")
    base, head = pr_shas(repo, pr)
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{base}..{head}")) \
        if base and head and obj_exists(repo, head) else []
    events = pr_events(pr["id"])
    ncom = sum(1 for ev in events if ev["kind"] in ("comment", "line_comment"))
    nfiles = len(git(repo, "diff", "--name-only", f"{base}...{head}", check=False).splitlines()) if commits else 0
    many = len(commits) > 1
    verb = {"open": ("{who} veut fusionner {n} commits de {source} dans {target}" if many else
                     "{who} veut fusionner {n} commit de {source} dans {target}"),
            "merged": ("{who} a fusionné {n} commits de {source} dans {target}" if many else
                       "{who} a fusionné {n} commit de {source} dans {target}"),
            "closed": ("{who} voulait fusionner {n} commits de {source} dans {target}" if many else
                       "{who} voulait fusionner {n} commit de {source} dans {target}")}[pr["state"]]
    can_edit = acc().repo(name) >= 2 or (pr["author"] and pr["author"] == me())
    head_html = (f'<div class="prhead"><h1>{e(pr["title"])} <span class="muted">#{pr["number"]}</span></h1>'
                 f'<div class="bar">{state_badge(pr)}{origin("pr", pr["id"])}<span>'
                 + T(verb, who=f'<b>{e(pr["author"] or "?")}</b>', n=len(commits),
                     source=_source_html(name, pr),
                     target=f'<a class="mono br" href="{url(name, "tree", ref=pr["target"])}">{e(pr["target"])}</a>')
                 + '</span><span class="grow"></span>'
                 + (f'<a class="btn" href="{pr_url(name, number)}?edit=1">{T("Modifier")}</a>' if pr["state"] == "open" and can_edit else "")
                 + "</div></div>")
    pu = pr_url(name, number)
    tabs = (f'<nav class="tabs prtabs"><a class="{"on" if tab == "conversation" else ""}" href="{pu}">{T("Conversation")} <span class="count">{ncom}</span></a>'
            f'<a class="{"on" if tab == "commits" else ""}" href="{pu}?tab=commits">Commits <span class="count">{len(commits)}</span></a>'
            f'<a class="{"on" if tab == "files" else ""}" href="{pu}?tab=files">{T("Fichiers modifiés")} <span class="count">{nfiles}</span></a></nav>')
    body = head_html + flash_from(q) + tabs
    if q.get("edit") and pr["state"] == "open" and can_edit:
        heads = refs(repo)
        body += (f'<form method="post" action="{pu}/edit" class="box prform"><div class="pad">'
                 f'<input type="text" name="title" class="title" required maxlength="300" value="{e(pr["title"])}">'
                 + md_textarea("body", 10, value=pr["body"], users=mention_users(name)) +
                 f'<div class="bar" style="margin:0"><span class="muted">{T("Cible :")}</span>'
                 f'{branch_select("target", heads, pr["target"], submit=False)}'
                 f'{name_input()}<span class="grow"></span><a class="btn" href="{pu}">{T("Annuler")}</a>'
                 f'<button class="btn green">{T("Enregistrer")}</button></div></div></form>')
    elif tab == "commits":
        body += commit_rows(name, commits) or f'<div class="box empty">{T("Aucun commit.")}</div>'
    elif tab == "files":
        if base and head and obj_exists(repo, head):
            diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{base}...{head}", limit=MAX_DIFF)
            files = parse_diff(diff)
            commentable = pr["state"] == "open" and REQ.user is not None
            body += render_diff(files, trunc, notes_for(name, repo, pr, head, files), commentable)
            if commentable:
                body += form_js(name, pr, head)
        else:
            body += f'<div class="box empty">{T("Les commits de cette pull request ne sont plus disponibles.")}</div>'
    else:
        desc = pr["body"].strip()
        body += (f'<div class="comment"><div class="chead">{who_html(pr["author"])} '
                 f'<span class="muted">{T("a ouvert la PR")} {when(pr["created"])}</span></div>'
                 + (md_block(desc, "prbody") if desc else f'<div class="pad muted"><i>{T("Pas de description.")}</i></div>') + "</div>")
        lcs = {c["event_id"]: c for c in comments_for(pr["id"])}
        body += '<div class="timeline">' + "".join(
            render_comment(name, repo, pr, lcs[ev["id"]], head, in_timeline=True) if ev["kind"] == "line_comment" and ev["id"] in lcs
            else timeline_item(ev, name) for ev in events) + "</div>"
        body += review_box(name, repo, pr)
        if pr["state"] == "open":
            run = ci_latest(name, branch_sha(repo, pr["source"]) or "")
            if run:
                body += (f'<div class="box pad cibox">{ci_badge(run, name, True)} <span class="muted">'
                         + T("sur le dernier commit de {branch}", branch=f'<span class="mono">{e(pr["source"])}</span>')
                         + (" · " + T("exigée pour fusionner dans une branche protégée") if ci_required(repo) else "")
                         + "</span>" + ci_jobs_line(run, name) + "</div>")
            elif ci_required(repo) and is_protected(repo, pr["target"]):
                body += f'<div class="box pad cibox muted">{T("La CI n’a pas encore tourné sur le dernier commit : elle est exigée pour fusionner.")}</div>'
        body += merge_box(name, repo, pr)
        actions = ""
        if not can_edit:
            pass
        elif pr["state"] == "open":
            actions = f'<button class="btn" name="do" value="close" formnovalidate>{T("Fermer la PR")}</button>'
            if not pr["draft"]:
                actions += f'<button class="btn" name="do" value="draft" formnovalidate>{T("Repasser en brouillon")}</button>'
        elif pr["state"] == "closed" and branch_sha(repo, pr["source"]) and branch_sha(repo, pr["target"]):
            actions = f'<button class="btn" name="do" value="reopen" formnovalidate>{T("Rouvrir")}</button>'
        body += (f'<form method="post" action="{pu}/comment" class="box prform"><div class="pad">'
                 + md_textarea("body", 5, T("Laisser un commentaire (Markdown, @pseudo pour mentionner)"), users=mention_users(name)) +
                 f'<div class="bar" style="margin:0">{name_input()}<span class="grow"></span>{actions}'
                 f'<button class="btn green" name="do" value="comment">{T("Commenter")}</button></div></div></form>')
    return page(f"{pr['title']} · PR #{number} · {name}", body, repo_header(name, "pulls"))


def post_pull_new(name, repo, f):
    need_repo(name, 2)
    f["author"] = me()
    into = f.get("into", "")
    try:
        if into:
            from .forks import create_cross_pr
            pr = create_cross_pr(name, repo, into, f.get("source", ""), f.get("target", ""), f.get("title"),
                                 f.get("body", ""), bool(f.get("draft")))
            return redirect(pr_url(into, pr["number"]))
        pr, _ = pr_create(name, repo, f.get("source"), f.get("target"), f.get("title"), f.get("body", ""),
                          f.get("author", ""), bool(f.get("draft")))
    except (PRError, GitError) as ex:
        return redirect(url(name, "pulls/new", source=f.get("source"), target=f.get("target"), into=into, err=str(ex)))
    return redirect(pr_url(name, pr["number"]))


def post_pull_action(name, repo, number, action, f):
    pr = pr_get(name, number)
    who = me()
    back = pr_url(name, number)
    if action in ("review", "reviewers"):
        return post_review(name, pr, action, f)
    if action in ("linecomment", "lcresolve", "suggestion"):
        return post_line_action(name, repo, pr, action, f)
    can_edit = acc().repo(name) >= 2 or (pr["author"] and pr["author"] == who)
    if action != "comment" and not can_edit or action == "comment" and f.get("do", "comment") != "comment" and not can_edit:
        raise PermissionError(T("Vos droits sur ce dépôt ne permettent pas cette action."))
    if action == "comment":
        do = f.get("do", "comment")
        text = f.get("body", "").strip()
        if text:
            pr_event(pr["id"], "comment", who, text[:65000])
        if do in ("close", "reopen", "draft"):
            action = "state"
        elif not text:
            return redirect(back + "?" + urlencode({"err": T("Le commentaire est vide.")}))
        else:
            return redirect(back)
    if action == "state":
        do = f.get("do")
        if do == "close" and pr["state"] == "open":
            mark_closed(repo, pr, who)
        elif do == "reopen" and pr["state"] == "closed":
            if pr_open_for(name, pr["source"], pr["target"]):
                return redirect(back + "?" + urlencode({"err": T("Une autre PR est déjà ouverte pour ces branches.")}))
            pr_update(pr["id"], state="open", closed_at=None)
            pr_event(pr["id"], "reopened", who)
        elif do == "ready" and pr["draft"]:
            pr_update(pr["id"], draft=0)
            from .codeowners import request_reviews
            request_reviews(name, repo, pr_get(name, number))
            pr_event(pr["id"], "ready", who)
        elif do == "draft" and pr["state"] == "open" and not pr["draft"]:
            pr_update(pr["id"], draft=1)
            pr_event(pr["id"], "draft", who)
        return redirect(back)
    if action == "edit":
        if pr["state"] != "open":
            return redirect(back)
        title = f.get("title", "").strip()[:300] or pr["title"]
        target = f.get("target") or pr["target"]
        fields = dict(title=title, body=f.get("body", ""))
        if target != pr["target"]:
            if not branch_sha(repo, target) or target == pr["source"]:
                return redirect(back + "?" + urlencode({"err": T("Branche cible invalide.")}))
            fields["target"] = target
            pr_event(pr["id"], "retarget", who, f"{pr['target']} → {target}")
        if title != pr["title"] or fields["body"] != pr["body"]:
            pr_event(pr["id"], "edited", who)
        pr_update(pr["id"], **fields)
        return redirect(back)
    if action == "queue":
        if f.get("do") == "remove":
            if not mergequeue.remove(name, repo, pr, who):
                return redirect(back + "?" + urlencode({"err": T("Cette pull request n’est pas dans la file de fusion, ou sa fusion est en cours.")}))
            return redirect(back + "?" + urlencode({"msg": T("Pull request retirée de la file de fusion.")}))
        need_repo(name, 2)
        err = merge_denied(name, repo, pr["target"], pr, ci=False)
        try:
            if not err:
                mergequeue.add(name, repo, pr, f.get("method", "merge"), bool(f.get("delete_branch")), who)
        except (PRError, GitError) as ex:
            err = str(ex)
        return redirect(back + "?" + urlencode({"err": err} if err else {"msg": T("Pull request mise dans la file de fusion.")}))
    if action == "merge":
        need_repo(name, 2)
        if mergequeue.enabled(repo) and acc().repo(name) < MAINTAIN:
            return redirect(back + "?" + urlencode({"err": T("Ce dépôt a une file de fusion : mettez-y la pull request.")}))
        denied = merge_denied(name, repo, pr["target"], pr)
        if denied:
            return redirect(back + "?" + urlencode({"err": denied}))
        try:
            do_merge(name, repo, pr, f.get("method", "merge"), who, bool(f.get("delete_branch")))
        except (PRError, GitError) as ex:
            return redirect(back + "?" + urlencode({"err": T("Fusion impossible : {err}", err=ex)}))
        return redirect(back + "?" + urlencode({"msg": T("Pull request fusionnée.")}))
    raise NotFound(T("Action inconnue"))
