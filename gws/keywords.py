"""Mots-clés dans les commits et options de push pour les demandes.

- « Fixes #12 », « Closes #3, #4 », « Corrige #7 », « Ferme #8 »… dans un message de commit (ou dans le titre ou la
  description d'une PR fusionnée par gitwebsyno) ferme la demande quand le commit arrive sur la branche par défaut.
  Sur une autre branche, la demande reçoit seulement une mention du commit.
- Toute autre référence « #12 » dans un message de commit ajoute une mention du commit dans la demande.
- git push -o issue.title="…" [-o issue.description="…" -o issue.labels=bug,urgent -o issue.assignee=bob
  -o issue.milestone=v1] crée une demande ; git push -o issue=12 -o issue.assignee=bob assigne la demande #12.
"""
import re

from .i18n import T
from .db import _db_write, db, now_iso
from .gitrepo import git

CLOSE_WORDS = (r"close[sd]?|closing|fix(?:e[sd]|ing)?|resolve[sd]?|resolving|"
               r"ferme[sr]?|fermée?s?|corrige[sr]?|corrigée?s?|résou[dt]s?|résolue?s?|resou[dt]s?|resolue?s?")
CLOSE_RE = re.compile(r"(?<![\w-])(?:" + CLOSE_WORDS + r")\s*:?\s+((?:#\d+(?:\s*(?:,|&|\bet\b|\band\b)\s*)?)+)", re.I)
REF_RE = re.compile(r"(?<![\w/&])#(\d+)\b")
MAX_COMMITS = 300


def parse_refs(text):
    """(numéros à fermer, numéros seulement mentionnés) d'un texte."""
    closes = []
    for m in CLOSE_RE.finditer(text or ""):
        closes += [int(x) for x in re.findall(r"#(\d+)", m.group(1))]
    refs = [int(x) for x in REF_RE.findall(text or "")]
    closes = list(dict.fromkeys(closes))
    return closes, [n for n in dict.fromkeys(refs) if n not in closes]


def _issue(con, name, number):
    r = con.execute("SELECT * FROM issues WHERE repo=? AND number=?", (name, number)).fetchone()
    return dict(r) if r else None


def _already(con, issue_id, kind, sha):
    return con.execute("SELECT 1 FROM issue_events WHERE issue_id=? AND kind=? AND body LIKE ?",
                       (issue_id, kind, sha + "|%")).fetchone() is not None


def _visible_to(i, who):
    return not i["private"] or i["author"] == who


def apply_refs(name, text, who, sha, subject, close, kind_ref="referenced", kind_close="commit_closed"):
    """Applique les références d'un texte (message de commit, ou PR). Renvoie les lignes à afficher au push."""
    from .pages_issues import issue_event, issue_update
    from .mail import notify_issue
    closes, refs = parse_refs(text)
    if not close:
        refs, closes = closes + refs, []
    out = []
    body = f"{sha}|{subject[:200]}"
    for n in closes + refs:
        with db() as con:
            i = _issue(con, name, n)
            if not i or not _visible_to(i, who):
                continue
            if n in closes:
                if i["state"] != "open" or _already(con, i["id"], kind_close, sha):
                    continue
            elif _already(con, i["id"], kind_ref, sha) or _already(con, i["id"], kind_close, sha):
                continue
        if n in closes:
            issue_update(i["id"], state="closed", closed_at=now_iso(), closed_by=who)
            issue_event(i["id"], kind_close, who, body)
            notify_issue(i["id"], "closed", who)
            out.append(T("Demande #{n} fermée par {sha}.", n=n, sha=sha[:8]))
        else:
            issue_event(i["id"], kind_ref, who, body)
    return out


def scan_push(name, repo, branch, old, new, who, default):
    """Commits arrivés sur branch (old..new, ou absents des autres branches pour une nouvelle branche)."""
    if set(new) == {"0"}:
        return []
    if set(old) == {"0"}:
        others = [ln.split()[0] for ln in git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads",
                                               check=False).splitlines() if ln.split()[1:] != [f"refs/heads/{branch}"]]
        rng = [new] + [f"^{s}" for s in others]
    else:
        rng = [f"{old}..{new}"]
    out = git(repo, "log", "--reverse", f"--max-count={MAX_COMMITS}", "--format=%H%x1f%s%x1f%B%x1e", *rng, check=False)
    lines = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec or "#" not in rec:
            continue
        sha, subject, msg = (rec.split("\x1f") + ["", ""])[:3]
        lines += apply_refs(name, msg, who, sha, subject, close=(branch == default))
    return lines


def scan_merge(name, repo, pr, target_old, new, who, default):
    """Fusion d'une PR par gitwebsyno : commits fusionnés, puis titre et description de la PR."""
    out = scan_push(name, repo, pr["target"], target_old, new, who, default)
    out += apply_refs(name, f"{pr['title']}\n{pr['body']}", who, new, f"#{pr['number']} {pr['title']}",
                      close=(pr["target"] == default), kind_ref="pr_referenced", kind_close="pr_closed")
    return out


# --------------------------------------------------------------------------- git push -o issue.…

def parse_issue_options(opts):
    o = {}
    for raw in opts:
        k, sep, v = raw.partition("=")
        k = k.strip().lower()
        if k in ("issue", "issue.number"):
            o["number"] = v.strip().lstrip("#")
        elif k in ("issue.title", "issue.new"):
            o["title"] = v
        elif k in ("issue.description", "issue.desc", "issue.body"):
            o["body"] = v.replace("\\n", "\n")
        elif k in ("issue.labels", "issue.label"):
            o["labels"] = v
        elif k in ("issue.assignee", "issue.assign"):
            o["assignee"] = v.strip().lstrip("@")
        elif k == "issue.milestone":
            o["milestone"] = " ".join(v.split())[:60]
    return o


def push_issue(name, opts, who):
    """Crée ou assigne une demande d'après les options de push. Renvoie les lignes à afficher."""
    from .accounts import Access, get_user, ISSUES
    from .pages_issues import assignable, issue_create, issue_event, issue_update, issue_url
    from .mail import notify_issue
    from .db import public_url
    o = parse_issue_options(opts)
    if not o:
        return []
    u = get_user(who)
    if not u or Access(u).repo(name) < ISSUES:
        return [T("Demande ignorée : {who} n'a pas le rôle Planificateur (ou plus) sur ce dépôt.", who=who)]
    out = []
    assignee = o.get("assignee", "")
    if assignee:
        valid = {v.lower(): v for v, _ in assignable(name)}
        if assignee.lower() not in valid:
            out.append(T("{who} ne peut pas recevoir de demande sur ce dépôt : assignation ignorée.", who=assignee))
            assignee = ""
        else:
            assignee = valid[assignee.lower()]
    title = " ".join(o.get("title", "").split())[:300]
    if title:
        n = issue_create(name, title, o.get("body", ""), who, assignee, o.get("labels", ""))
        if o.get("milestone"):
            with _db_write, db() as con:
                con.execute("UPDATE issues SET milestone=? WHERE repo=? AND number=?", (o["milestone"], name, n))
        out.append(T("Demande #{n} créée : {url}", n=n, url=public_url() + issue_url(name, n)))
        return out
    num = o.get("number", "")
    if not num.isdigit():
        if o.get("assignee") or o.get("labels") or o.get("milestone") or o.get("body"):
            out.append(T("Précisez la demande (-o issue=12) ou son titre (-o issue.title=…)."))
        return out
    with db() as con:
        i = _issue(con, name, int(num))
    if not i or not _visible_to(i, who):
        return out + [T("Demande #{n} introuvable.", n=num)]
    if i["private"] and assignee:
        return out + [T("Une note privée ne peut pas être assignée.")]
    if assignee and assignee != i["assignee"]:
        issue_update(i["id"], assignee=assignee)
        issue_event(i["id"], "assigned", who, assignee)
        if i["assignee"]:
            notify_issue(i["id"], "unassigned", who, i["assignee"])
        out.append(T("Demande #{n} assignée à {who}.", n=num, who=assignee))
    if o.get("labels"):
        from .pages_issues import clean_labels
        labels = clean_labels(o["labels"])
        if labels != i["labels"]:
            issue_update(i["id"], labels=labels)
            issue_event(i["id"], "labels", who, labels)
            out.append(T("Étiquettes de la demande #{n} : {labels}", n=num, labels=labels))
    if o.get("milestone") and o["milestone"] != i.get("milestone"):
        issue_update(i["id"], milestone=o["milestone"])
        issue_event(i["id"], "milestone", who, o["milestone"])
    if o.get("body"):
        issue_event(i["id"], "comment", who, o["body"][:65000])
        out.append(T("Commentaire ajouté à la demande #{n}.", n=num))
    return out
