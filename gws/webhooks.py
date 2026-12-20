"""Webhooks : prévient Slack, Discord ou une URL au choix des push, demandes, pull requests et releases d'un dépôt.

Format « json » : {"event", "action", "repository", "sender", "text", "url", …} ; avec un secret, l'en-tête
X-Gitwebsyno-Signature-256 vaut « sha256=<HMAC-SHA256 du corps> », comme chez GitHub.
Les envois partent d'un fil d'exécution à part : un service lent ou injoignable ne ralentit jamais gitwebsyno.
"""
import hashlib
import hmac
import json
import queue
import re
import threading
import traceback
import urllib.error
import urllib.request

from .i18n import lang_as, LANGS, T, TDict
from .config import VERSION, url
from .db import _db_write, db, now_iso, public_url

EVENTS = TDict({"push": "Push", "issues": "Demandes", "pulls": "Pull requests", "releases": "Releases"})
KINDS = TDict({"json": "JSON (générique)", "slack": "Slack", "discord": "Discord"})
ISSUE_ACTIONS = {"opened", "closed", "reopened", "comment", "assigned"}
PR_ACTIONS = {"opened", "closed", "reopened", "merged", "comment", "review_approved", "review_changes", "ready"}
MAX_COMMITS = 10
URL_RE = re.compile(r"^https?://[^\s/]+[^\s]*$")

_queue = queue.Queue()
_worker = {"t": None}
_lock = threading.Lock()


def _run():
    while True:
        job = _queue.get()
        try:
            job()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def _submit(job):
    with _lock:
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_run, name="gitwebsyno-webhooks", daemon=True)
            _worker["t"].start()
    _queue.put(job)


def hooks_of(repo):
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM webhooks WHERE repo=? ORDER BY id", (repo,))]


def _targets(repo, event):
    return [h for h in hooks_of(repo) if h["active"] and event in h["events"].split(",")]


# --------------------------------------------------------------------------- textes

def _summary(event, action, d):
    """(ligne principale, lignes de détail) dans la langue courante."""
    who, repo = d.get("sender") or T("Quelqu’un"), d["repository"]
    if event == "push":
        n = d.get("count", len(d.get("commits", [])))
        line = T("{who} a poussé {n} commit sur {branch} ({repo})" if n == 1 else "{who} a poussé {n} commits sur {branch} ({repo})",
                 who=who, n=n, branch=d["branch"], repo=repo)
        return line, [f"{c['short']} {c['subject']}" for c in d.get("commits", [])]
    if event == "release":
        return T("{who} a publié la release {tag} ({repo})", who=who, tag=d.get("title") or d["tag"], repo=repo), []
    what = {
        ("issues", "opened"): "{who} a ouvert la demande #{n} « {title} » ({repo})",
        ("issues", "closed"): "{who} a fermé la demande #{n} « {title} » ({repo})",
        ("issues", "reopened"): "{who} a rouvert la demande #{n} « {title} » ({repo})",
        ("issues", "comment"): "{who} a commenté la demande #{n} « {title} » ({repo})",
        ("issues", "assigned"): "{who} a assigné la demande #{n} « {title} » à {assignee} ({repo})",
        ("pulls", "opened"): "{who} a ouvert la pull request #{n} « {title} » ({repo})",
        ("pulls", "closed"): "{who} a fermé la pull request #{n} « {title} » ({repo})",
        ("pulls", "reopened"): "{who} a rouvert la pull request #{n} « {title} » ({repo})",
        ("pulls", "merged"): "{who} a fusionné la pull request #{n} « {title} » ({repo})",
        ("pulls", "comment"): "{who} a commenté la pull request #{n} « {title} » ({repo})",
        ("pulls", "review_approved"): "{who} a approuvé la pull request #{n} « {title} » ({repo})",
        ("pulls", "review_changes"): "{who} a demandé des modifications sur la pull request #{n} « {title} » ({repo})",
        ("pulls", "ready"): "{who} a marqué la pull request #{n} « {title} » prête pour la revue ({repo})",
    }.get(("pulls" if event == "pulls" else "issues", action), "{who} : {title} ({repo})")
    line = T(what, who=who, n=d.get("number", ""), title=d.get("title", ""), repo=repo, assignee=d.get("assignee", ""))
    extra = []
    if action in ("opened", "comment") and d.get("body"):
        b = " ".join(d["body"].split())
        extra.append(b[:300] + ("…" if len(b) > 300 else ""))
    return line, extra


def _slack_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build(hook, event, action, d):
    """(corps, en-têtes) de l'envoi pour ce webhook."""
    with lang_as(hook["lang"]):
        line, extra = _summary(event, action, d)
    link = d.get("url", "")
    if hook["kind"] == "slack":
        text = (f"<{link}|{_slack_escape(line)}>" if link else _slack_escape(line))
        if extra:
            text += "\n" + "\n".join(f"> {_slack_escape(x)}" for x in extra)
        payload = {"text": text}
    elif hook["kind"] == "discord":
        text = (f"[{line}](<{link}>)" if link else line)
        if extra:
            text += "\n" + "\n".join(f"> {x}" for x in extra)
        payload = {"username": "gitwebsyno", "content": text[:1990]}
    else:
        payload = dict(d, event=event, action=action, text=line)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": f"gitwebsyno/{VERSION}",
               "X-Gitwebsyno-Event": event}
    if hook["kind"] == "json" and hook["secret"]:
        headers["X-Gitwebsyno-Signature-256"] = "sha256=" + hmac.new(hook["secret"].encode(), body, hashlib.sha256).hexdigest()
    return body, headers


def deliver(hook, event, action, d):
    """Envoie, note le résultat sur le webhook et le renvoie ("200", "HTTP 404", "erreur : …")."""
    body, headers = build(hook, event, action, d)
    req = urllib.request.Request(hook["url"], data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            status = str(r.status)
    except urllib.error.HTTPError as ex:
        status = f"HTTP {ex.code}"
    except Exception as ex:  # noqa: BLE001 : réseau, DNS, TLS…
        status = "erreur : " + (str(getattr(ex, "reason", "")) or str(ex))[:200]
    with _db_write, db() as con:
        con.execute("UPDATE webhooks SET last_time=?, last_status=? WHERE id=?", (now_iso(), status, hook["id"]))
    return status


def fire(repo, event, action, d):
    hooks = _targets(repo, event)
    if not hooks:
        return
    d = dict(d, repository=repo)
    for h in hooks:
        _submit(lambda h=h: deliver(h, event if event != "releases" else "release", action, d))


# --------------------------------------------------------------------------- points d'appel

def fire_issue(issue_id, kind, actor, body=""):
    if kind not in ISSUE_ACTIONS:
        return
    with db() as con:
        i = con.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
    if not i or i["private"]:
        return
    fire(i["repo"], "issues", kind, {"sender": actor, "number": i["number"], "title": i["title"], "state": i["state"],
                                     "assignee": body if kind == "assigned" else i["assignee"],
                                     "body": body if kind in ("comment", "opened") else "",
                                     "url": public_url() + url(i["repo"], f"issue/{i['number']}")})


def fire_pr(pr_id, kind, actor, body=""):
    if kind not in PR_ACTIONS:
        return
    with db() as con:
        p = con.execute("SELECT * FROM prs WHERE id=?", (pr_id,)).fetchone()
    if not p:
        return
    fire(p["repo"], "pulls", kind, {"sender": actor, "number": p["number"], "title": p["title"], "state": p["state"],
                                    "source": p["source"], "target": p["target"],
                                    "body": body if kind in ("comment", "opened") else "",
                                    "url": public_url() + url(p["repo"], f"pull/{p['number']}")})


def fire_push(name, repo, branch, old, new, pusher):
    if not _targets(name, "push"):
        return
    from .gitrepo import git
    rng = [f"{old}..{new}"]
    if set(old) == {"0"}:  # nouvelle branche : commits absents des autres branches
        others = [ln for ln in git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads",
                                   check=False).splitlines() if not ln.endswith(f" refs/heads/{branch}")]
        rng = [new] + [f"^{ln.split()[0]}" for ln in others]
    count = git(repo, "rev-list", "--count", *rng, check=False).strip()
    log = git(repo, "log", f"--max-count={MAX_COMMITS}", "--format=%H%x1f%h%x1f%an%x1f%s", *rng, check=False)
    commits = []
    for ln in log.splitlines():
        f = ln.split("\x1f")
        if len(f) == 4:
            commits.append({"sha": f[0], "short": f[1], "author": f[2], "subject": f[3],
                            "url": public_url() + url(name, "commit/" + f[0])})
    fire(name, "push", "push", {"sender": pusher, "branch": branch, "before": old, "after": new,
                                "count": int(count) if count.isdigit() else len(commits), "commits": commits,
                                "url": public_url() + url(name, "commits", ref=branch)})


def fire_release(name, tag, title, body, prerelease, actor):
    fire(name, "releases", "published", {"sender": actor, "tag": tag, "title": title or tag, "body": body,
                                         "prerelease": bool(prerelease),
                                         "url": public_url() + url(name, "releases") + "#" + tag})


def test_hook(hook, actor):
    """Envoi de test, immédiat (dans la requête) pour afficher le résultat."""
    return deliver(hook, "ping", "ping", {"repository": hook["repo"], "sender": actor,
                                           "number": "", "title": T("Test du webhook"),
                                           "url": public_url() + url(hook["repo"])})


def valid_lang(code):
    return code if code in LANGS else "fr"
