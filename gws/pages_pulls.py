"""Pages des pull requests."""
from datetime import datetime, timezone
from urllib.parse import urlencode

from .config import e, GitError, MAX_DIFF, NotFound, PRError, redirect, url
from .gitrepo import (
    branch_sha, default_branch, gconf, git, is_ancestor, is_archived, LOG_FMT, obj_exists, parse_log,
    read_only_notice, refs, repo_writable)
from .config import REQ
from .db import _db_write, db, now_iso
from .gitrepo import review_required
from .accounts import (
    acc, Access, get_user, me, merge_denied, need_repo, repo_access_list, review_status, team_label, teams_for_repo,
    teams_with_access)
from .prs import (
    comment_counts, do_merge, mark_closed, mark_merged, merge_check, pr_counts, pr_create, pr_event,
    pr_events, pr_get, pr_list, pr_open_for, pr_shas, pr_update, pr_url)
from .diff import parse_diff, render_diff
from .web import (
    branch_select, commit_rows, empty_repo, flash_from, ICON_BRANCH, ICON_COMMIT, ICON_PR, ICON_TEAM, md_block,
    md_textarea, mini_form, name_input, page, repo_header, state_badge, when, who_html)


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
        out.append(f'<div class="suggest">{ICON_BRANCH}<span>La branche <b class="mono">{e(b["name"])}</b> a été '
                   f'poussée {when(b["date"])}.</span><span class="grow"></span>'
                   f'<a class="btn green" href="{url(name, "pulls/new", source=b["name"])}">Ouvrir une pull request</a></div>')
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
        info = (f'#{p["number"]} ouverte {when(p["created"])} par <b>{e(p["author"] or "?")}</b>'
                if p["state"] == "open" else
                f'#{p["number"]} {"fusionnée" if p["state"] == "merged" else "fermée"} {when(p["closed_at"] or p["updated"])}')
        com = f'<span class="muted">💬 {cc[p["id"]]}</span>' if cc.get(p["id"]) else ""
        rows.append(f'<tr data-name="{e(p["title"].lower())}"><td class="n pr-row">{state_badge(p)}'
                    f'<div><a class="t" href="{pr_url(name, p["number"])}">{e(p["title"])}</a>'
                    f'<div class="muted small">{info} · <span class="mono">{e(p["source"])}</span> → '
                    f'<span class="mono">{e(p["target"])}</span></div></div></td><td class="right">{com}</td></tr>')
    tabs = (f'<a class="{"on" if state == "open" else ""}" href="{url(name, "pulls")}">{ICON_PR} {n_open} ouverte{"s" if n_open > 1 else ""}</a>'
            f'<a class="{"on" if state == "closed" else ""}" href="{url(name, "pulls", state="closed")}">✓ {n_closed} fermée{"s" if n_closed > 1 else ""}</a>')
    new_btn = "" if is_archived(repo) or acc().repo(name) < 2 else f'<a class="btn green" href="{url(name, "pulls/new")}">Nouvelle pull request</a>'
    body = (flash_from(q) + pr_suggestions(name, repo, heads, default)
            + f'<div class="bar"><input type="search" id="filter" placeholder="Filtrer les pull requests…">'
              f'<span class="grow"></span>{new_btn}</div>'
            + f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{"".join(rows)}</tbody></table>' if rows else
               '<div class="empty">Aucune pull request ici.<br><span class="small">Depuis le Mac : '
               '<span class="mono">git push -o pr.title="Mon titre" origin ma-branche</span></span></div>')
            + "</div>")
    return page(f"Pull requests · {name}", body, repo_header(name, "pulls"))


def page_pull_new(name, repo, q):
    need_repo(name, 2)
    heads = refs(repo)
    default = default_branch(repo, heads)
    if not default:
        return empty_repo(name)
    if is_archived(repo):
        return page(f"Nouvelle PR · {name}", '<div class="box empty">Ce dépôt est archivé.</div>', repo_header(name, "pulls"))
    target = q.get("target") or default
    source = q.get("source") or ""
    form = (f'<form method="get" action="{url(name, "pulls/new")}" class="bar">{ICON_BRANCH}'
            f'<span class="muted">cible :</span>{branch_select("target", heads, target)}<span>←</span>'
            f'<span class="muted">source :</span>{branch_select("source", heads, source, "— choisir —")}</form>')
    body = '<h2 style="margin-top:0">Nouvelle pull request</h2>' + flash_from(q) + form
    if not source:
        body += ('<div class="box empty">Choisissez la branche qui contient vos modifications.<br>'
                 '<span class="small">Astuce : <span class="mono">git push -o pr.title="Titre" origin ma-branche</span> '
                 'crée la PR directement depuis le terminal.</span></div>')
        return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))
    tsha, ssha = branch_sha(repo, target), branch_sha(repo, source)
    if not (tsha and ssha):
        raise NotFound("Branche introuvable")
    existing = pr_open_for(name, source, target)
    if existing:
        body += (f'<div class="flash">Une pull request est déjà ouverte pour ces branches : '
                 f'<a href="{pr_url(name, existing["number"])}">#{existing["number"]} {e(existing["title"])}</a></div>')
        return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))
    if source == target or is_ancestor(repo, ssha, tsha):
        body += (f'<div class="box empty"><span class="mono">{e(source)}</span> ne contient aucun commit absent de '
                 f'<span class="mono">{e(target)}</span>.</div>')
        return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{tsha}..{ssha}"))
    status, _ = merge_check(repo, tsha, ssha)
    if len(commits) == 1:
        title = commits[0]["subject"]
        desc = git(repo, "log", "-1", "--format=%b", ssha).strip()
    else:
        title = source.replace("-", " ").replace("_", " ").split("/")[-1].capitalize()
        desc = "\n".join(f"- {c['subject']}" for c in reversed(commits))
    hint = ('<span class="ok">✓ Fusion automatique possible.</span>' if status in ("clean", "ff") else
            '<span class="ko">⚠ Conflits avec la cible : la PR peut être créée, la fusion se fera en local.</span>'
            if status == "conflict" else "")
    body += (f'<form method="post" action="{url(name, "pulls/new")}" class="box prform">'
             f'<input type="hidden" name="source" value="{e(source)}"><input type="hidden" name="target" value="{e(target)}">'
             f'<div class="pad">{hint}'
             f'<input type="text" name="title" class="title" required maxlength="300" placeholder="Titre" value="{e(title)}">'
             + md_textarea("body", 9, "Description (Markdown)", desc, mention_users(name)) +
             f'<div class="bar" style="margin:0">{name_input()}<label><input type="checkbox" name="draft" value="1"> Brouillon</label>'
             f'<span class="grow"></span><button class="btn green" type="submit">Créer la pull request</button></div></div></form>')
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{tsha}...{ssha}", limit=MAX_DIFF)
    body += (f'<h3>{len(commits)} commit{"s" if len(commits) > 1 else ""}</h3>' + commit_rows(name, commits)
             + "<h3>Fichiers modifiés</h3>" + render_diff(parse_diff(diff), trunc))
    return page(f"Nouvelle PR · {name}", body, repo_header(name, "pulls"))


def timeline_item(ev, name):
    who = f'<b>{e(ev["author"] or "?")}</b>'
    t = when(ev["created"])
    k = ev["kind"]
    if k == "comment":
        return (f'<div class="comment" id="c{ev["id"]}"><div class="chead">{who_html(ev["author"])} '
                f'<span class="muted">a commenté {t}</span></div>{md_block(ev["body"], "md" + str(ev["id"]))}</div>')
    if k in ("review_approved", "review_changes"):
        verb = "a approuvé" if k == "review_approved" else "a demandé des modifications"
        cls = "green" if k == "review_approved" else "red"
        if ev["body"]:
            return (f'<div class="comment" id="c{ev["id"]}"><div class="chead">{who_html(ev["author"])} '
                    f'<span class="badge {cls}">{verb}</span> <span class="muted">{t}</span></div>'
                    f'{md_block(ev["body"], "md" + str(ev["id"]))}</div>')
        return f'<div class="ev">{ICON_PR} {who} <span class="badge {cls}">{verb}</span> {t}</div>'
    if k == "review_requested":
        return f'<div class="ev">{ICON_PR} {who} a demandé une revue à <b>{e(ev["body"])}</b> {t}</div>'
    if k == "push":
        n, old, new, forced = (ev["body"].split("|") + ["", "", "", "0"])[:4]
        txt = (f'a forcé la branche ({e(old[:7])} → {e(new[:7])})' if forced == "1"
               else f'a poussé {e(n)} commit{"s" if n not in ("0", "1") else ""}')
        return f'<div class="ev">{ICON_COMMIT} {who} {txt} {t}</div>'
    labels = {"merged": "a fusionné cette pull request", "closed": "a fermé cette pull request",
              "reopened": "a rouvert cette pull request", "ready": "a marqué la PR prête pour la revue",
              "draft": "a repassé la PR en brouillon", "branch_deleted": "a supprimé la branche source",
              "edited": "a modifié la pull request", "retarget": "a changé la branche cible"}
    extra = ""
    if k == "merged" and ev["body"]:
        extra = f' <a class="sha" href="{url(name, "commit/" + ev["body"])}">{e(ev["body"][:8])}</a>'
    elif k in ("retarget", "edited") and ev["body"]:
        extra = f' <span class="muted">{e(ev["body"])}</span>'
    return f'<div class="ev ev-{e(k)}">{ICON_PR} {who} {labels.get(k, e(k))}{extra} {t}</div>'


def merge_box(name, repo, pr):
    st = pr["state"]
    if st == "merged":
        sha = pr["merge_sha"] or ""
        return (f'<div class="mergebox merged">{ICON_PR}<div><b>Fusionnée</b> dans <span class="mono">{e(pr["target"])}</span>'
                + (f' par {e(pr["merged_by"])}' if pr["merged_by"] else "")
                + (f' · <a class="sha" href="{url(name, "commit/" + sha)}">{e(sha[:8])}</a>' if sha else "") + "</div></div>")
    if st == "closed":
        return f'<div class="mergebox closed">{ICON_PR}<div><b>Fermée</b> sans fusion.</div></div>'
    tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
    if not tsha or not ssha:
        missing = pr["target"] if not tsha else pr["source"]
        return f'<div class="mergebox conflict"><div><b>La branche {e(missing)} n\'existe plus.</b></div></div>'
    can_write = acc().repo(name) >= 2 or pr["author"] == me()
    if pr["draft"]:
        if not can_write:
            return f'<div class="mergebox draft">{ICON_PR}<div><b>Brouillon.</b> Elle ne peut pas encore être fusionnée.</div></div>'
        btn = (f'<form method="post" action="{pr_url(name, pr["number"])}/state">'
               f'<input type="hidden" name="do" value="ready">{name_input()}'
               f'<button class="btn">Prête pour la revue</button></form>')
        return f'<div class="mergebox draft">{ICON_PR}<div><b>Brouillon.</b> Elle ne peut pas encore être fusionnée.</div>{btn}</div>'
    status, files = merge_check(repo, tsha, ssha)
    if status == "conflict":
        lst = "".join(f"<li class=mono>{e(f)}</li>" for f in files[:30])
        cmd = (f"git switch {pr['source']}\ngit pull\ngit merge origin/{pr['target']}\n"
               f"# résoudre les conflits, puis\ngit commit\ngit push")
        return (f'<div class="mergebox conflict"><div><b>Conflits avec {e(pr["target"])}</b> : à résoudre en local.'
                f'<ul>{lst}</ul><pre class="plain">{e(cmd)}</pre></div></div>')
    if status == "error":
        return f'<div class="mergebox conflict"><div><b>Vérification impossible :</b> {e(files[0] if files else "")}</div></div>'
    if not repo_writable(repo):
        return f'<div class="mergebox mok"><div><b>✓ Fusion possible.</b></div></div>' + read_only_notice()
    if is_archived(repo):
        return '<div class="mergebox draft"><div>Dépôt archivé : fusion désactivée.</div></div>'
    if acc().repo(name) < 2:
        return f'<div class="mergebox mok"><div><b>✓ Fusion possible.</b> Un membre en écriture peut la fusionner.</div></div>'
    denied = merge_denied(name, repo, pr["target"], pr)
    if denied:
        return f'<div class="mergebox draft"><div><b>✓ Aucun conflit.</b> {e(denied)}</div></div>'
    methods = [("merge", "Commit de fusion"), ("squash", "Squash (un seul commit)")]
    if status == "ff":
        methods.append(("ff", "Avance rapide (sans commit de fusion)"))
    opts = "".join(f'<option value="{k}">{e(v)}</option>' for k, v in methods)
    protected = [p.strip() for p in gconf(repo, "gitwebsyno.protected").split(",") if p.strip()]
    keep = pr["source"] in protected or pr["source"] == default_branch(repo)
    return (f'<form class="mergebox mok" method="post" action="{pr_url(name, pr["number"])}/merge">'
            f'<div><b>✓ Aucun conflit avec {e(pr["target"])}.</b><div class="bar" style="margin:8px 0 0">'
            f'<select name="method">{opts}</select>{name_input()}'
            + ("" if keep else '<label><input type="checkbox" name="delete_branch" value="1" checked> Supprimer la branche source</label>')
            + f'<button class="btn green" type="submit">Fusionner</button></div></div></form>')


def mention_users(name):
    return ([p["username"] for p in repo_access_list(name)]
            + [{"v": team_label(t), "t": 1} for t in teams_with_access(name)])


REVIEW_STATE = {"pending": ("en attente", ""), "approved": ("approuvée", "green"), "changes": ("modifications demandées", "red")}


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
        icon = ICON_TEAM if r["team_id"] else ""
        by = f' par <b>{e(r["reviewer"])}</b>' if r["reviewer"] and (r["team_id"] or r["reviewer"] != r["label"]) else ""
        rows += (f'<tr><td class="n">{icon}<b>{e(r["label"])}</b></td>'
                 f'<td><span class="badge {cls}">{lbl}</span><span class="muted small">{by} {when(r["updated"])}</span></td>'
                 f'<td class="right">'
                 + (mini_form(pu + "/reviewers", {"do": "remove", "id": r["id"]}, "", "Retirer", "btn") if can_ask else "")
                 + "</td></tr>")
    body = ('<div class="box"><div class="boxhead"><b>Revues</b>'
            + (' <span class="muted small">(une revue approuvée est exigée pour fusionner dans une branche protégée)</span>'
               if review_required(repo) else "") + "</div>"
            + (f'<table class="list"><tbody>{rows}</tbody></table>' if rows else '<div class="empty">Aucune revue demandée.</div>'))
    if can_ask:
        asked_u = {r["username"] for r in revs if r["user_id"]}
        asked_t = {r["team_id"] for r in revs if r["team_id"]}
        uopts = "".join(f'<option value="u:{e(p["username"])}">{e(p["username"])}</option>' for p in repo_access_list(name)
                        if p["username"] != pr["author"] and p["username"] not in asked_u)
        topts = "".join(f'<option value="t:{t["id"]}">Équipe {e(team_label(t))}</option>' for t in teams_for_repo(name)
                        if t["id"] not in asked_t)
        if uopts or topts:
            body += ('<div class="pad" style="border-top:1px solid var(--border)">'
                     + mini_form(pu + "/reviewers", {"do": "add"},
                                 f'<select name="who" required><option value="">— relecteur —</option>'
                                 + (f'<optgroup label="Équipes">{topts}</optgroup>' if topts else "")
                                 + (f'<optgroup label="Personnes">{uopts}</optgroup>' if uopts else "") + "</select>",
                                 "Demander une revue", "btn") + "</div>")
    if is_open and a.user and a.repo(name) >= 1 and who != pr["author"]:
        body += (f'<form method="post" action="{pu}/review" class="pad" style="border-top:1px solid var(--border)">'
                 + md_textarea("body", 2, "Votre avis (facultatif, Markdown)", users=mention_users(name)) +
                 f'<div class="bar" style="margin:0">{name_input()}<span class="grow"></span>'
                 '<button class="btn red" name="do" value="changes">Demander des modifications</button>'
                 '<button class="btn green" name="do" value="approve">Approuver</button></div></form>')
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
                    return redirect(back + "?" + urlencode({"err": "Cette personne n'a pas accès au dépôt."}))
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
                return redirect(back + "?" + urlencode({"err": "Relecteur invalide."}))
        pr_event(pr["id"], "review_requested", who, label, notify_to=to)
        return redirect(back)
    # action == "review"
    need_repo(name, 1)
    if who == pr["author"]:
        raise PermissionError("Vous ne pouvez pas relire votre propre pull request.")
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


def page_pull(name, repo, number, q):
    pr = pr_get(name, number)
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
    ncom = sum(1 for ev in events if ev["kind"] == "comment")
    nfiles = len(git(repo, "diff", "--name-only", f"{base}...{head}", check=False).splitlines()) if commits else 0
    verb = {"open": "veut fusionner", "merged": "a fusionné", "closed": "voulait fusionner"}[pr["state"]]
    can_edit = acc().repo(name) >= 2 or (pr["author"] and pr["author"] == me())
    head_html = (f'<div class="prhead"><h1>{e(pr["title"])} <span class="muted">#{pr["number"]}</span></h1>'
                 f'<div class="bar">{state_badge(pr)}<span><b>{e(pr["author"] or "?")}</b> {verb} '
                 f'{len(commits)} commit{"s" if len(commits) > 1 else ""} de <a class="mono br" href="{url(name, "tree", ref=pr["source"])}">'
                 f'{e(pr["source"])}</a> dans <a class="mono br" href="{url(name, "tree", ref=pr["target"])}">{e(pr["target"])}</a></span>'
                 f'<span class="grow"></span>'
                 + (f'<a class="btn" href="{pr_url(name, number)}?edit=1">Modifier</a>' if pr["state"] == "open" and can_edit else "")
                 + "</div></div>")
    pu = pr_url(name, number)
    tabs = (f'<nav class="tabs prtabs"><a class="{"on" if tab == "conversation" else ""}" href="{pu}">Conversation <span class="count">{ncom}</span></a>'
            f'<a class="{"on" if tab == "commits" else ""}" href="{pu}?tab=commits">Commits <span class="count">{len(commits)}</span></a>'
            f'<a class="{"on" if tab == "files" else ""}" href="{pu}?tab=files">Fichiers modifiés <span class="count">{nfiles}</span></a></nav>')
    body = head_html + flash_from(q) + tabs
    if q.get("edit") and pr["state"] == "open" and can_edit:
        heads = refs(repo)
        body += (f'<form method="post" action="{pu}/edit" class="box prform"><div class="pad">'
                 f'<input type="text" name="title" class="title" required maxlength="300" value="{e(pr["title"])}">'
                 + md_textarea("body", 10, value=pr["body"], users=mention_users(name)) +
                 f'<div class="bar" style="margin:0"><span class="muted">Cible :</span>'
                 f'{branch_select("target", heads, pr["target"], submit=False)}'
                 f'{name_input()}<span class="grow"></span><a class="btn" href="{pu}">Annuler</a>'
                 f'<button class="btn green">Enregistrer</button></div></div></form>')
    elif tab == "commits":
        body += commit_rows(name, commits) or '<div class="box empty">Aucun commit.</div>'
    elif tab == "files":
        if base and head and obj_exists(repo, head):
            diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{base}...{head}", limit=MAX_DIFF)
            body += render_diff(parse_diff(diff), trunc)
        else:
            body += '<div class="box empty">Les commits de cette pull request ne sont plus disponibles.</div>'
    else:
        desc = pr["body"].strip()
        body += (f'<div class="comment"><div class="chead">{who_html(pr["author"])} '
                 f'<span class="muted">a ouvert la PR {when(pr["created"])}</span></div>'
                 + (md_block(desc, "prbody") if desc else '<div class="pad muted"><i>Pas de description.</i></div>') + "</div>")
        body += '<div class="timeline">' + "".join(timeline_item(ev, name) for ev in events) + "</div>"
        body += review_box(name, repo, pr)
        body += merge_box(name, repo, pr)
        actions = ""
        if not can_edit:
            pass
        elif pr["state"] == "open":
            actions = '<button class="btn" name="do" value="close" formnovalidate>Fermer la PR</button>'
            if not pr["draft"]:
                actions += '<button class="btn" name="do" value="draft" formnovalidate>Repasser en brouillon</button>'
        elif pr["state"] == "closed" and branch_sha(repo, pr["source"]) and branch_sha(repo, pr["target"]):
            actions = '<button class="btn" name="do" value="reopen" formnovalidate>Rouvrir</button>'
        body += (f'<form method="post" action="{pu}/comment" class="box prform"><div class="pad">'
                 + md_textarea("body", 5, "Laisser un commentaire (Markdown, @pseudo pour mentionner)", users=mention_users(name)) +
                 f'<div class="bar" style="margin:0">{name_input()}<span class="grow"></span>{actions}'
                 f'<button class="btn green" name="do" value="comment">Commenter</button></div></div></form>')
    return page(f"{pr['title']} · PR #{number} · {name}", body, repo_header(name, "pulls"))


def post_pull_new(name, repo, f):
    need_repo(name, 2)
    f["author"] = me()
    try:
        pr, _ = pr_create(name, repo, f.get("source"), f.get("target"), f.get("title"), f.get("body", ""),
                          f.get("author", ""), bool(f.get("draft")))
    except PRError as ex:
        return redirect(url(name, "pulls/new", source=f.get("source"), target=f.get("target"), err=str(ex)))
    return redirect(pr_url(name, pr["number"]))


def post_pull_action(name, repo, number, action, f):
    pr = pr_get(name, number)
    who = me()
    back = pr_url(name, number)
    if action in ("review", "reviewers"):
        return post_review(name, pr, action, f)
    can_edit = acc().repo(name) >= 2 or (pr["author"] and pr["author"] == who)
    if action != "comment" and not can_edit or action == "comment" and f.get("do", "comment") != "comment" and not can_edit:
        raise PermissionError("Vos droits sur ce dépôt ne permettent pas cette action.")
    if action == "comment":
        do = f.get("do", "comment")
        text = f.get("body", "").strip()
        if text:
            pr_event(pr["id"], "comment", who, text[:65000])
        if do in ("close", "reopen", "draft"):
            action = "state"
        elif not text:
            return redirect(back + "?" + urlencode({"err": "Le commentaire est vide."}))
        else:
            return redirect(back)
    if action == "state":
        do = f.get("do")
        if do == "close" and pr["state"] == "open":
            mark_closed(repo, pr, who)
        elif do == "reopen" and pr["state"] == "closed":
            if pr_open_for(name, pr["source"], pr["target"]):
                return redirect(back + "?" + urlencode({"err": "Une autre PR est déjà ouverte pour ces branches."}))
            pr_update(pr["id"], state="open", closed_at=None)
            pr_event(pr["id"], "reopened", who)
        elif do == "ready" and pr["draft"]:
            pr_update(pr["id"], draft=0)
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
                return redirect(back + "?" + urlencode({"err": "Branche cible invalide."}))
            fields["target"] = target
            pr_event(pr["id"], "retarget", who, f"{pr['target']} → {target}")
        if title != pr["title"] or fields["body"] != pr["body"]:
            pr_event(pr["id"], "edited", who)
        pr_update(pr["id"], **fields)
        return redirect(back)
    if action == "merge":
        need_repo(name, 2)
        denied = merge_denied(name, repo, pr["target"], pr)
        if denied:
            return redirect(back + "?" + urlencode({"err": denied}))
        try:
            do_merge(name, repo, pr, f.get("method", "merge"), who, bool(f.get("delete_branch")))
        except (PRError, GitError) as ex:
            return redirect(back + "?" + urlencode({"err": f"Fusion impossible : {ex}"}))
        return redirect(back + "?" + urlencode({"msg": "Pull request fusionnée."}))
    raise NotFound("Action inconnue")
