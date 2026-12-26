"""Commentaires ligne par ligne dans les pull requests, et suggestions applicables.

Un commentaire vise une ligne du diff : (fichier, côté « old » ou « new », numéro de ligne), sur le commit
source du moment. Un bloc ```suggestion … ``` propose de remplacer cette ligne ; « Appliquer la suggestion »
fait le commit sur la branche source (rôle Développeur, branche non protégée ou push direct autorisé).
"""
import re
from urllib.parse import urlencode

from .i18n import T
from .config import e, NotFound, redirect, url
from .db import _db_write, db, now_iso
from .gitrepo import branch_sha, fix_ownership, git, is_archived, is_protected, repo_lock
from .accounts import acc, me, protected_push_ok, WRITE
from .web import md_block, mini_form, when, who_html

SUGGEST_RE = re.compile(r"```suggestion[ \t]*\r?\n(.*?)\r?\n?```", re.S)


def comments_for(pr_id):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM pr_line_comments WHERE pr_id=? ORDER BY created, id", (pr_id,))]


def comment_get(pr_id, cid):
    with db() as con:
        r = con.execute("SELECT * FROM pr_line_comments WHERE id=? AND pr_id=?", (cid, pr_id)).fetchone()
    if not r:
        raise NotFound(T("Commentaire introuvable"))
    return dict(r)


def suggestion_of(body):
    m = SUGGEST_RE.search(body or "")
    return None if m is None else m.group(1).replace("\r\n", "\n")


def can_apply(name, repo, pr, c):
    if c["side"] != "new" or c["applied"] or pr["state"] != "open" or is_archived(repo):
        return False
    if acc().repo(name) < WRITE or not branch_sha(repo, pr["source"]):
        return False
    return not is_protected(repo, pr["source"]) or protected_push_ok(acc(), name, repo)


def render_body(c, key):
    """Texte Markdown, et chaque bloc suggestion en « avant / après »."""
    out, pos = [], 0
    for i, m in enumerate(SUGGEST_RE.finditer(c["body"])):
        before = c["body"][pos:m.start()].strip()
        if before:
            out.append(md_block(before, f"{key}t{i}"))
        new = m.group(1).replace("\r\n", "\n")
        rows = f'<tr class="rem"><td class="code">-{e(c["code"])}</td></tr>' if c["side"] == "new" else ""
        rows += "".join(f'<tr class="add"><td class="code">+{e(x)}</td></tr>' for x in new.split("\n"))
        out.append(f'<div class="suggest"><div class="shead">{T("Suggestion")}</div><table class="diff"><tbody>{rows}</tbody></table></div>')
        pos = m.end()
    rest = c["body"][pos:].strip()
    if rest:
        out.append(md_block(rest, f"{key}r"))
    return "".join(out)


def render_comment(name, repo, pr, c, head, in_timeline=False, current=None):
    """current : la ligne commentée est-elle toujours dans le diff, inchangée ? (par défaut : même commit)"""
    pu = url(name, f"pull/{pr['number']}")
    outdated = not (c["commit_sha"] == head if current is None else current)
    tags = ""
    if outdated:
        tags += f' <span class="badge">{T("ancienne version")}</span>'
    if c["applied"]:
        tags += (f' <span class="badge green">{T("suggestion appliquée")}</span> '
                 f'<a class="sha" href="{url(name, "commit/" + c["applied"])}">{e(c["applied"][:8])}</a>')
    elif c["resolved"]:
        tags += f' <span class="badge">{T("résolu")}</span>'
    acts = ""
    if suggestion_of(c["body"]) is not None and can_apply(name, repo, pr, c) and not outdated:
        acts += mini_form(pu + "/suggestion", {"id": c["id"]}, "", T("Appliquer la suggestion"), "btn small green")
    if pr["state"] == "open" and (acc().repo(name) >= WRITE or c["author"] == me() or pr["author"] == me()) and not c["applied"]:
        acts += mini_form(pu + "/lcresolve", {"id": c["id"]}, "", T("Rouvrir") if c["resolved"] else T("Marquer comme résolu"), "btn small")
    loc = (f'<a class="mono" href="{pu}?tab=files#lc{c["id"]}">{e(c["path"])}:{c["line"]}</a>' if in_timeline else "")
    code = (f'<table class="diff"><tbody><tr class="{"rem" if c["side"] == "old" else "ctx"}"><td class="ln">{c["line"]}</td>'
            f'<td class="code">{e(c["code"])}</td></tr></tbody></table>' if in_timeline else "")
    body = (f'<div class="chead">{who_html(c["author"])} <span class="muted">{T("a commenté")} {loc} {when(c["created"])}</span>{tags}'
            f'<span class="grow"></span>{acts}</div>{code}{render_body(c, ("tl" if in_timeline else "lc") + str(c["id"]))}')
    if c["resolved"] and not in_timeline:
        return f'<details class="lc resolved" id="lc{c["id"]}"><summary>{T("Commentaire résolu de {who}", who=e(c["author"]))}</summary>{body}</details>'
    return f'<div class="lc comment" id="{"" if in_timeline else "lc"}{c["id"]}">{body}</div>'


def line_map(files):
    """{(fichier, côté, ligne): texte} des lignes du diff affiché."""
    m = {}
    for f in files:
        for kind, text, o, n in f["lines"]:
            if kind == "rem" and o is not None:
                m[(f["name"], "old", o)] = text[1:]
            elif kind in ("add", "ctx") and n is not None:
                m[(f["name"], "new", n)] = text[1:]
    return m


def notes_for(name, repo, pr, head, files):
    """{(fichier, côté, ligne): html} : commentaires dont la ligne est toujours dans le diff, inchangée
    (même après de nouveaux commits, tant que la ligne garde son numéro et son texte)."""
    notes, lm = {}, line_map(files)
    for c in comments_for(pr["id"]):
        k = (c["path"], c["side"], c["line"])
        if lm.get(k) != c["code"]:
            continue
        notes[k] = notes.get(k, "") + render_comment(name, repo, pr, c, head, current=True)
    return notes


FORM_JS = """<template id="lcform"><tr class="lcrow lcnew"><td colspan="3"><form method="post" class="lcform">
<input type="hidden" name="path"><input type="hidden" name="side"><input type="hidden" name="line">
<input type="hidden" name="commit"><input type="hidden" name="code">
<textarea name="body" rows="4" class="wide" required placeholder="%(ph)s"></textarea>
<div class="bar" style="margin:6px 0 0"><button type="button" class="btn small" data-suggest>%(sugg)s</button>
<span class="grow"></span><button type="button" class="btn small" data-cancel>%(cancel)s</button>
<button class="btn small green">%(send)s</button></div></form></td></tr></template>
<script>(function(){var tpl=document.getElementById('lcform');if(!tpl)return;
document.addEventListener('click',function(ev){var b=ev.target.closest('.lcadd');if(b){var tr=b.closest('tr');
var nx=tr.nextElementSibling;if(nx&&nx.classList.contains('lcnew')){nx.querySelector('textarea').focus();return;}
var row=tpl.content.firstElementChild.cloneNode(true),f=row.querySelector('form');f.action=tpl.dataset.action;
['path','side','line','code'].forEach(function(k){f.elements[k].value=tr.dataset[k]});f.elements.commit.value=tpl.dataset.commit;
if(tr.dataset.side!=='new')row.querySelector('[data-suggest]').remove();
tr.after(row);f.elements.body.focus();return;}
if(ev.target.matches('[data-cancel]')){ev.target.closest('tr').remove();return;}
if(ev.target.matches('[data-suggest]')){var t=ev.target.closest('form').elements.body,c=ev.target.closest('form').elements.code.value;
t.value+=(t.value&&!/\\n$/.test(t.value)?'\\n':'')+'```suggestion\\n'+c+'\\n```\\n';t.focus();}});})();</script>"""


def form_js(name, pr, head):
    return (FORM_JS % {"ph": e(T("Commentaire sur cette ligne (Markdown)")), "sugg": e(T("Suggérer une modification")),
                       "cancel": e(T("Annuler")), "send": e(T("Commenter"))}).replace(
        '<template id="lcform">', f'<template id="lcform" data-action="{url(name, "pull/" + str(pr["number"]))}/linecomment" '
                                  f'data-commit="{e(head)}">')


# --------------------------------------------------------------------------- actions

def post_line_action(name, repo, pr, action, f):
    from .prs import pr_event
    who = me()
    pu = url(name, f"pull/{pr['number']}")
    if action == "linecomment":
        text = f.get("body", "").strip()
        try:
            line = int(f.get("line") or 0)
        except ValueError:
            line = 0
        side = "old" if f.get("side") == "old" else "new"
        if not text or line <= 0 or not f.get("path"):
            return redirect(pu + "?" + urlencode({"tab": "files", "err": T("Le commentaire est vide.")}))
        eid = pr_event(pr["id"], "line_comment", who, f"{f['path']}:{line}\n\n{text}"[:65000])
        with _db_write, db() as con:
            cid = con.execute("INSERT INTO pr_line_comments(pr_id,event_id,path,side,line,commit_sha,code,author,body,created)"
                              " VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (pr["id"], eid, f["path"][:500], side, line, f.get("commit", "")[:40], f.get("code", "")[:2000],
                               who, text[:65000], now_iso())).lastrowid
        return redirect(f"{pu}?tab=files#lc{cid}")
    c = comment_get(pr["id"], int(f.get("id") or 0))
    if action == "lcresolve":
        if not (acc().repo(name) >= WRITE or c["author"] == who or pr["author"] == who):
            raise PermissionError(T("Vos droits sur ce dépôt ne permettent pas cette action."))
        with _db_write, db() as con:
            con.execute("UPDATE pr_line_comments SET resolved=? WHERE id=?", (0 if c["resolved"] else 1, c["id"]))
        return redirect(f"{pu}?tab=files#lc{c['id']}")
    if action == "suggestion":
        return apply_suggestion(name, repo, pr, c, who)
    raise NotFound(T("Action inconnue"))


def apply_suggestion(name, repo, pr, c, who):
    from .pages_edit import after_push, EditError, make_commit
    from .secretscan import check_web, refusal
    pu = url(name, f"pull/{pr['number']}")

    def fail(msg):
        return redirect(pu + "?" + urlencode({"tab": "files", "err": msg}))
    new_text = suggestion_of(c["body"])
    if new_text is None or not can_apply(name, repo, pr, c):
        raise PermissionError(T("Vos droits sur ce dépôt ne permettent pas cette action."))
    with repo_lock(repo):
        head = branch_sha(repo, pr["source"])
        out = git(repo, "ls-tree", head, "--", c["path"], check=False).strip()
        if not out:
            return fail(T("Fichier introuvable : {path}", path=c["path"]))
        mode, _typ, blob = out.split("\t", 1)[0].split()
        data = git(repo, "cat-file", "blob", blob, binary=True).decode("utf-8")
        crlf = "\r\n" in data
        lines = data.replace("\r\n", "\n").split("\n")
        i = c["line"] - 1
        if i >= len(lines) or lines[i] != c["code"]:
            return fail(T("La ligne a changé : la suggestion ne s'applique plus."))
        lines[i:i + 1] = new_text.split("\n")
        content = "\n".join(lines)
        if crlf:
            content = content.replace("\n", "\r\n")
        block, _ = check_web(name, repo, head, c["path"], content, data, False, who)
        if block:
            return fail(refusal(block))
        msg = T("Applique la suggestion de {who}", who=c["author"])
        if c["author"] != who:
            from .accounts import get_user
            u = get_user(c["author"]) or {}
            if u.get("email"):
                msg += f"\n\nCo-authored-by: {u.get('full_name') or c['author']} <{u['email']}>"
        try:
            new = make_commit(repo, head, [(c["path"], content.encode("utf-8"), mode)], msg, who)
            git(repo, "update-ref", "-m", "gitwebsyno: suggestion", f"refs/heads/{pr['source']}", new, head)
        except EditError as ex:
            return fail(str(ex))
        finally:
            fix_ownership(repo)
    with _db_write, db() as con:
        con.execute("UPDATE pr_line_comments SET applied=?, resolved=1 WHERE id=?", (new, c["id"]))
    after_push(name, repo, who, pr["source"], head, new)
    return redirect(pu + "?" + urlencode({"tab": "files", "msg": T("Suggestion appliquée.")}))
