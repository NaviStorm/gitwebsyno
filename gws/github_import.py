"""Import des demandes et des pull requests d'un dépôt GitHub (Paramètres → Import GitHub, rôle Propriétaire).

- Tout est écrit directement dans la base : ni e-mail, ni notification, ni webhook, ni mot-clé pour l'ancien contenu.
- github_items retient ce qui a déjà été importé, avec l'empreinte de chaque champ. Relancer l'import ne crée donc pas de
  doublon, ne remplace que les champs modifiés sur GitHub entre-temps, et ne recrée pas ce qui a été supprimé ici.
- Une personne de GitHub devient un compte de gitwebsyno si une correspondance est donnée ou si le compte est lié à
  GitHub ; sinon elle s'affiche « nom@github », qui ne peut être le nom d'aucun compte.
- Le jeton est chiffré dans la base comme les variables secrètes de la CI, et ne part que vers l'API de GitHub.
"""
import hashlib
import json
import re
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from .i18n import T
from .config import e, GITHUB_URL, trim_memory, VERSION
from .db import _db_write, db, now_iso
from .accounts import Access, audit, get_user, GUEST, me
from .ci_secrets import decrypt, encrypt, Unreadable
from .github_status import _opener, API, github_repo
from .gitrepo import find_repos, fix_ownership, git, is_archived, obj_exists, repo_lock, repo_writable
from .mirrors import _env, mirrors_of

SUFFIX = "@github"
TOKEN_KEY = "github-import"
MAX_TEXT = 65000
STEPS = {"start": "Connexion à GitHub", "commits": "Commits des pull requests", "pulls": "Pull requests", "issues": "Demandes",
         "comments": "Commentaires", "events": "Historique", "reviews": "Revues"}
COUNTS = {"issue": "demandes", "pr": "pull requests", "comment": "commentaires et avis"}
_running = {}  # {id de l'import: événement « arrêter »}
_guard = threading.Lock()


class Stopped(Exception):
    """Import arrêté à la demande, ou dépôt supprimé."""


class Failure(Exception):
    """Erreur à afficher : modèle français et ses champs, traduits à l'affichage."""

    def __init__(self, text, **kw):
        super().__init__(text)
        self.data = {"t": text, "k": kw}


class Missing(Failure):
    """Liste absente ou refusée au-delà d'une certaine page (HTTP 410 et 422)."""


def _show(data):
    return e(T(data["t"], **data.get("k", {})))


def _time(s):
    return s.replace("Z", "+00:00") if s else None


def _text(s):
    return (s or "").replace("\r\n", "\n")[:MAX_TEXT]


def _digest(v):
    return hashlib.sha256(json.dumps(v, ensure_ascii=False).encode()).hexdigest()[:16]


# --------------------------------------------------------------------------- base

def config(name):
    with db() as con:
        r = con.execute("SELECT * FROM github_imports WHERE repo=?", (name,)).fetchone()
    return dict(r) if r else None


def recover():
    """Au démarrage : un import coupé par l'arrêt du serveur est à relancer (il reprendra sans doublon)."""
    err = json.dumps({"t": "Import interrompu par l'arrêt de gitwebsyno : relancez-le, il reprendra sans doublon."}, ensure_ascii=False)
    with _db_write, db() as con:
        con.execute("UPDATE github_imports SET state='error', error=?, finished=?, resume='' WHERE state='running'", (err, now_iso()))


def put(con, repo, source, kind, gh_id, table, fixed, values, adopt=None):
    """Crée une ligne, ou y reporte les champs modifiés sur GitHub depuis le dernier import.
    Renvoie (id, créée ?), ou (None, False) si elle a été supprimée ici."""
    new = {k: _digest(v) for k, v in values.items()}
    key = (repo, source, kind, gh_id)
    r = con.execute("SELECT local_id, data FROM github_items WHERE repo=? AND source=? AND kind=? AND gh_id=?", key).fetchone()
    if not r:
        lid = adopt
        if not lid:
            row = {**fixed, **values}
            lid = con.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values())).lastrowid
        con.execute("INSERT INTO github_items(repo,source,kind,gh_id,local_id,data) VALUES(?,?,?,?,?,?)", (*key, lid, json.dumps(new)))
        return lid, not adopt
    if not r["local_id"]:
        return None, False
    old = json.loads(r["data"])
    changed = {k: v for k, v in values.items() if old.get(k) != new[k]}
    if changed:
        cur = con.execute(f"SELECT * FROM {table} WHERE id=?", (r["local_id"],)).fetchone()
        if "deleted" in cur.keys() and cur["deleted"]:
            return None, False
        if table == "prs" and cur["state"] == "merged" and values["state"] != "merged":
            for k in ("state", "draft", "closed_at", "base_sha", "head_sha", "merge_sha"):  # une fusion faite ici le reste
                changed.pop(k, None)
        if changed:
            con.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in changed)} WHERE id=?", (*changed.values(), r["local_id"]))
        con.execute("UPDATE github_items SET data=? WHERE repo=? AND source=? AND kind=? AND gh_id=?", (json.dumps(new), *key))
    return r["local_id"], False


def origin(kind, local_id):
    """Pastille « GitHub #12 » d'une demande ou d'une PR importée, avec le lien vers l'original."""
    with db() as con:
        r = con.execute("SELECT gh_id, url FROM github_items WHERE kind=? AND local_id=?", (kind, local_id)).fetchone()
    if not r:
        return ""
    return (f'<a class="badge" href="{e(r["url"])}" target="_blank" rel="noopener noreferrer" title="{T("Importée de GitHub")}">'
            f'GitHub #{r["gh_id"]}</a>')


# --------------------------------------------------------------------------- import

class Job:
    def __init__(self, row, stop):
        self.id, self.stop, self.row = row["id"], stop, row
        self.token = decrypt(TOKEN_KEY, row["token"]) if row["token"] else ""
        self.full = github_repo(row["url"])
        self.what = row["what"].split(",")
        self.people = {k: u["username"] for k, v in json.loads(row["people"]).items() if (u := get_user(v))}
        self.linked = {}
        if API == "https://api.github.com":  # la connexion par GitHub ne passe que par github.com
            with db() as con:
                self.linked = {r["subject"]: r["username"] for r in con.execute(
                    "SELECT x.subject, u.username FROM external_ids x JOIN users u ON u.id=x.user_id WHERE x.provider='github'")}
        self.counts = dict.fromkeys(COUNTS, 0)
        self.notes, self.partial, self.moved, self.top = [], False, 0, 0
        self.clock = ""  # heure de GitHub au premier appel : celle d'ici peut être décalée

    # ---- GitHub

    def pause(self, seconds):
        if self.stop.wait(seconds):
            raise Stopped()

    def get(self, u):
        """(données, adresse de la page suivante). Attend la fin d'une limite d'appels, réessaie après une panne."""
        if not u.startswith(API + "/"):
            u = API + u
        failures = 0
        while True:
            self.pause(0)
            h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": f"gitwebsyno/{VERSION}"}
            if self.token:
                h["Authorization"] = "Bearer " + self.token
            try:
                with _opener.open(urllib.request.Request(u, headers=h), timeout=60) as r:
                    data = json.loads(r.read())
                    if not self.clock and r.headers.get("Date"):
                        self.clock = parsedate_to_datetime(r.headers["Date"]).strftime("%Y-%m-%dT%H:%M:%SZ")
                    m = re.search(r'<([^>]+)>;\s*rel="next"', r.headers.get("Link") or "")
                return data, m[1] if m and m[1].startswith(API + "/") else None
            except urllib.error.HTTPError as ex:
                wait = self.limited(ex)
                if wait:
                    with self.write() as (con, _):
                        con.execute("UPDATE github_imports SET resume=? WHERE id=?",
                                    (datetime.fromtimestamp(time.time() + wait, timezone.utc).isoformat(timespec="seconds"), self.id))
                    self.pause(wait)
                    with self.write() as (con, _):
                        con.execute("UPDATE github_imports SET resume='' WHERE id=?", (self.id,))
                    continue
                if ex.code < 500:
                    raise self.refused(ex) from None
                err = f"HTTP {ex.code}"
            except (OSError, ValueError) as ex:  # réseau, DNS, TLS, réponse coupée
                err = str(getattr(ex, "reason", "") or ex)[:200] or type(ex).__name__
            failures += 1
            if failures > 3:
                raise Failure("GitHub ne répond pas : {err}", err=err)
            self.pause(5 ** failures)

    @staticmethod
    def limited(ex):
        """Secondes à attendre si GitHub limite les appels, sinon 0."""
        if ex.code not in (403, 429):
            return 0
        after, reset = ex.headers.get("Retry-After") or "", ex.headers.get("X-RateLimit-Reset") or ""
        if after.isdigit():
            return min(int(after), 3600) + 1
        if ex.headers.get("X-RateLimit-Remaining") == "0" and reset.isdigit():
            return min(max(int(reset) - time.time(), 0), 3600) + 2
        return 60 if ex.code == 429 else 0

    def refused(self, ex):
        try:
            msg = str(json.loads(ex.read(20_000))["message"])[:200]
        except (OSError, ValueError, KeyError, TypeError):
            msg = ""
        if ex.code in (410, 422):
            return Missing("GitHub refuse la demande : {err}", err=f"HTTP {ex.code} {msg}")
        if ex.code == 401:
            return Failure("Jeton GitHub refusé ou expiré.")
        if ex.code == 404:
            return Failure("Dépôt introuvable avec ce jeton : vérifiez l'adresse et les dépôts auxquels le jeton donne accès." if self.token else
                           "Dépôt introuvable. S'il est privé, un jeton est nécessaire.")
        if ex.code in (301, 302, 307, 308):
            return Failure("Ce dépôt a changé de nom sur GitHub : indiquez sa nouvelle adresse.")
        if ex.code == 403 and "not accessible" in msg:
            return Failure("Il manque au jeton un droit en lecture : Issues, Pull requests ou Contents.")
        return Failure("GitHub refuse la demande : {err}", err=f"HTTP {ex.code} {msg}")

    def pages(self, path):
        """Pages d'une liste, 100 éléments à la fois."""
        u = f"/repos/{quote(self.full)}/{path}{'&' if '?' in path else '?'}per_page=100"
        while u:
            try:
                data, u = self.get(u)
            except Missing:  # demandes désactivées sur GitHub, ou historique trop long
                return
            yield data

    # ---- base

    @contextmanager
    def write(self):
        """Transaction (connexion, nom actuel du dépôt) ; s'arrête si l'import a été annulé ou le dépôt supprimé."""
        with _db_write, db() as con:
            r = con.execute("SELECT repo FROM github_imports WHERE id=? AND state='running'", (self.id,)).fetchone()
            if not r or self.stop.is_set():
                raise Stopped()
            yield con, r["repo"]
            con.execute("UPDATE github_imports SET counts=? WHERE id=?", (json.dumps(self.counts), self.id))

    def step(self, name):
        with self.write() as (con, _):
            con.execute("UPDATE github_imports SET step=? WHERE id=?", (name, self.id))

    def path(self):
        with self.write() as (_, name):
            pass
        repo = find_repos().get(name) or find_repos(True).get(name)
        if not repo:
            raise Stopped()
        return repo

    def account(self, u):
        """Compte d'une personne de GitHub, ou None."""
        return (self.people.get(u["login"].lower()) or self.linked.get(str(u["id"]))) if u else None

    def who(self, u):
        return self.account(u) or (u["login"] if u else "ghost") + SUFFIX

    def put(self, con, repo, *args, **kw):
        return put(con, repo, self.source, *args, **kw)

    def number(self, con, table, repo, n):
        """Le numéro de GitHub s'il est libre ici ; sinon un numéro que GitHub n'utilise pas encore."""
        if not con.execute(f"SELECT 1 FROM {table} WHERE repo=? AND number=?", (repo, n)).fetchone():
            return n
        self.moved += 1
        return max(self.top, con.execute(f"SELECT MAX(number) FROM {table} WHERE repo=?", (repo,)).fetchone()[0]) + 1

    def item(self, con, repo, kind, x, table, values):
        """Demande ou PR : même numéro que sur GitHub si possible."""
        n = x["number"]
        known = con.execute("SELECT 1 FROM github_items WHERE repo=? AND source=? AND kind=? AND gh_id=?", (repo, self.source, kind, n)).fetchone()
        fixed = {} if known else {"repo": repo, "number": self.number(con, table, repo, n)}
        _, new = self.put(con, repo, kind, n, table, fixed, values)
        if new:
            con.execute("UPDATE github_items SET url=? WHERE repo=? AND source=? AND kind=? AND gh_id=?",
                        (f"{GITHUB_URL}/{self.full}/{'pull' if kind == 'pr' else 'issues'}/{n}", repo, self.source, kind, n))
            self.counts[kind] += 1

    def parent(self, con, repo, n):
        """("issue" ou "pr", id ici) de la demande ou de la PR n de GitHub, ou (None, None)."""
        r = con.execute("SELECT kind, local_id FROM github_items WHERE repo=? AND source=? AND kind IN ('issue','pr') AND gh_id=?",
                        (repo, self.source, n)).fetchone()
        return (r["kind"], r["local_id"]) if r and r["local_id"] else (None, None)

    # ---- étapes

    def run(self):
        self.step("start")
        info, _ = self.get(f"/repos/{quote(self.full)}")
        self.full, self.source = info["full_name"], str(info["id"])
        self.since = self.row["since"] if self.row["source"] == self.source else ""
        for path in ("issues", "pulls"):
            for page in self.pages(path + "?state=all&sort=created&direction=desc"):
                self.top = max([self.top, *(x["number"] for x in page)])
                break
        pulls = []
        if "pulls" in self.what:
            self.step("commits")
            self.fetch()
            self.step("pulls")
            pulls = self.pulls()
        if "issues" in self.what:
            self.step("issues")
            self.issues()
        self.step("comments")
        self.comments()
        if "pulls" in self.what:
            self.line_comments()
        self.step("events")
        self.events()
        self.step("reviews")
        for n in pulls:
            self.reviews(n)
        if self.moved:
            self.notes.append({"t": "{n} numéros étaient déjà pris ici : ces demandes ou PR en ont reçu un autre, leur page rappelle le numéro de GitHub.",
                               "k": {"n": self.moved}})
        with self.write() as (con, _):
            con.execute("UPDATE github_imports SET source=?, since=? WHERE id=?", (self.source, "" if self.partial else self.clock, self.id))

    def fetch(self):
        """Commits des PR (refs/pull/*/head), pour que leurs diffs s'affichent même quand leur branche a disparu."""
        repo = self.path()
        if not repo_writable(repo):
            return
        try:
            with repo_lock(repo):
                p = subprocess.run(["git", "-c", "credential.helper=", "-c", "http.followRedirects=false", "--git-dir", repo, "fetch", "-q", "--no-tags",
                                    "--no-write-fetch-head", f"{GITHUB_URL}/{self.full}.git", "+refs/pull/*/head:refs/gws/github/*"],
                                   capture_output=True, env=_env({"username": "x-access-token", "secret": self.token}), timeout=1800)
                fix_ownership(repo)
            ok, err = p.returncode == 0, p.stderr.decode("utf-8", "replace").strip()
        except subprocess.TimeoutExpired:
            ok, err = False, "timeout"
        if not ok:
            self.partial = True
            if self.token:
                err = err.replace(self.token, "***")
            self.notes.append({"t": "Les commits des PR n'ont pas pu être copiés, certains diffs manqueront (droit Contents en lecture nécessaire) : {err}",
                               "k": {"err": err[-300:]}})

    def pulls(self):
        """Importe les PR ; renvoie les numéros de celles à relire."""
        order = "sort=updated&direction=desc" if self.since else "sort=created&direction=asc"
        seen = []
        for page in self.pages(f"pulls?state=all&{order}"):
            fresh = [x for x in page if not self.since or x["updated_at"] >= self.since]
            repo = self.path()
            rows = [(x, self.pull_values(repo, x)) for x in fresh]
            with self.write() as (con, name):
                for x, values in rows:
                    self.item(con, name, "pr", x, "prs", values)
            seen += [x["number"] for x in fresh]
            if len(fresh) < len(page):
                break
        return seen

    def pull_values(self, repo, x):
        head, base = x["head"], x["base"]
        same = head["repo"] and head["repo"]["full_name"].lower() == self.full.lower()
        merged = bool(x["merged_at"])
        merge = x["merge_commit_sha"] if merged else None
        # Une branche d'un fork n'existe pas ici : « compte:branche » ne peut pas être confondu avec une branche du dépôt.
        source = head["ref"] if same else f'{(head.get("user") or {}).get("login") or "ghost"}:{head["ref"]}'
        return {"title": x["title"][:300], "body": _text(x["body"]), "source": source, "target": base["ref"],
                "state": "merged" if merged else x["state"], "draft": int(bool(x.get("draft")) and x["state"] == "open"),
                "author": self.who(x["user"]), "created": _time(x["created_at"]), "updated": _time(x["updated_at"]),
                "closed_at": _time(x["closed_at"]), "base_sha": self.fork_point(repo, base["sha"], head["sha"], merge),
                "head_sha": head["sha"], "merge_sha": merge}

    @staticmethod
    def fork_point(repo, base, head, merge):
        """Départ de la branche : base du diff. GitHub donne le sommet de la cible, parfois bien avant la fusion."""
        if not obj_exists(repo, head):
            return base
        start = f"{merge}^1" if merge and merge != head and obj_exists(repo, merge) else base
        return git(repo, "merge-base", start, head, check=False).strip() or base

    def issues(self):
        for page in self.pages("issues?state=all&sort=created&direction=asc" + (f"&since={self.since}" if self.since else "")):
            with self.write() as (con, repo):
                for x in page:
                    if "pull_request" in x:
                        continue
                    self.item(con, repo, "issue", x, "issues", {
                        "title": x["title"][:300], "body": _text(x["body"]), "state": x["state"], "author": self.who(x["user"]),
                        "assignee": next((a for a in map(self.account, x["assignees"]) if a), ""), "labels": self.labels(x["labels"]),
                        "milestone": " ".join((x["milestone"] or {}).get("title", "").split())[:60], "created": _time(x["created_at"]),
                        "updated": _time(x["updated_at"]), "closed_at": _time(x["closed_at"]),
                        "closed_by": self.who(x["closed_by"]) if x.get("closed_by") else None})

    @staticmethod
    def labels(labels):
        from .pages_issues import clean_labels
        return clean_labels(",".join(x["name"].replace(",", " ") for x in labels))

    def add(self, con, repo, kind, gh_id, table, fixed, values):
        lid, new = self.put(con, repo, kind, gh_id, table, fixed, values)
        self.counts["comment"] += new
        return lid

    def comments(self):
        for page in self.pages("issues/comments?sort=created&direction=asc" + (f"&since={self.since}" if self.since else "")):
            with self.write() as (con, repo):
                for x in page:
                    kind, pid = self.parent(con, repo, int(x["issue_url"].rsplit("/", 1)[1]))
                    if not pid:
                        continue
                    created = _time(x["created_at"])
                    values = {"author": self.who(x["user"]), "body": _text(x["body"])}
                    if kind == "issue":
                        edited = _time(x["updated_at"])
                        self.add(con, repo, "issue_comment", x["id"], "issue_events", {"issue_id": pid, "kind": "comment", "created": created},
                                 {**values, "edited": edited if edited != created else None})
                    else:
                        self.add(con, repo, "pr_comment", x["id"], "events", {"pr_id": pid, "kind": "comment", "created": created}, values)

    def line_comments(self):
        for page in self.pages("pulls/comments?sort=created&direction=asc" + (f"&since={self.since}" if self.since else "")):
            with self.write() as (con, repo):
                for x in page:
                    kind, pid = self.parent(con, repo, int(x["pull_request_url"].rsplit("/", 1)[1]))
                    if kind != "pr":
                        continue
                    body, who, created = _text(x["body"]), self.who(x["user"]), _time(x["created_at"])
                    line = x.get("line") or x.get("original_line")
                    if x.get("start_line") or x.get("original_start_line"):
                        body = body.replace("```suggestion", "```")  # plusieurs lignes : l'appliquer ici n'en remplacerait qu'une
                    text = f"{x['path']}:{line}\n\n{body}" if line else f"`{x['path']}`\n\n{body}"
                    eid = self.add(con, repo, "review_comment", x["id"], "events",
                                   {"pr_id": pid, "kind": "line_comment" if line else "comment", "created": created},
                                   {"author": who, "body": text[:MAX_TEXT]})
                    if not eid or not line:
                        continue
                    code = (x.get("diff_hunk") or "").split("\n")[-1]
                    self.put(con, repo, "line", x["id"], "pr_line_comments",
                             {"pr_id": pid, "event_id": eid, "path": x["path"][:500], "side": "old" if x.get("side") == "LEFT" else "new", "line": line,
                              "commit_sha": (x["commit_id"] if x.get("line") else x["original_commit_id"]) or "",
                              "code": "" if code.startswith("@@") else code[1:][:2000], "created": created},
                             {"author": who, "body": body})

    def events(self):
        for page in self.pages("issues/events"):  # du plus récent au plus ancien
            fresh = [x for x in page if not self.since or x["created_at"] >= self.since]
            with self.write() as (con, repo):
                for x in fresh:
                    if x.get("issue"):
                        self.event(con, repo, x)
            if len(fresh) < len(page):
                break

    def event(self, con, repo, x):
        parent, pid = self.parent(con, repo, x["issue"]["number"])
        kind, who, body, adopt = x["event"], self.who(x["actor"]), "", None
        if not pid:
            return
        if kind == "renamed":
            kind, body = ("retitled" if parent == "issue" else "edited"), f'{x["rename"]["from"]} → {x["rename"]["to"]}'
        elif parent == "issue":
            if kind not in ("closed", "reopened"):
                return
        else:
            kind = {"ready_for_review": "ready", "convert_to_draft": "draft", "head_ref_deleted": "branch_deleted"}.get(kind, kind)
            merged = (x["issue"].get("pull_request") or {}).get("merged_at")
            if kind not in ("closed", "reopened", "merged", "ready", "draft", "branch_deleted") or kind == "closed" and merged and x["created_at"] >= merged:
                return
            if kind == "merged":
                body = x["commit_id"] or ""
                r = con.execute("SELECT id FROM events WHERE pr_id=? AND kind='merged'", (pid,)).fetchone()
                adopt = r and r["id"]  # fusion déjà vue ici, par un miroir
                con.execute("UPDATE prs SET merged_by=? WHERE id=?", (who, pid))
        table, col = ("issue_events", "issue_id") if parent == "issue" else ("events", "pr_id")
        self.put(con, repo, parent + "_event", x["id"], table, {col: pid, "kind": kind, "body": body, "created": _time(x["created_at"])},
                 {"author": who}, adopt=adopt)

    def reviews(self, n):
        """Avis, affichés dans la conversation. Ils ne comptent pas comme des approbations d'ici pour fusionner."""
        for page in self.pages(f"pulls/{n}/reviews"):
            with self.write() as (con, repo):
                kind, pid = self.parent(con, repo, n)
                if kind != "pr":
                    return
                for x in page:
                    ev = {"APPROVED": "review_approved", "CHANGES_REQUESTED": "review_changes"}.get(x["state"], "comment")
                    if x["state"] == "PENDING" or ev == "comment" and not x["body"]:
                        continue
                    self.add(con, repo, "review", x["id"], "events", {"pr_id": pid, "kind": ev, "created": _time(x["submitted_at"])},
                             {"author": self.who(x["user"]), "body": _text(x["body"])})


def _run(row, stop):
    state, err, job = "error", None, None
    try:
        job = Job(row, stop)
        job.run()
        state = "done"
    except Stopped:
        state = "stopped"
    except Unreadable:
        err = {"t": "Le jeton enregistré est illisible : saisissez-le de nouveau."}
    except Failure as ex:
        err = ex.data
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        err = {"t": "Erreur interne (voir les logs du conteneur)."}
    finally:
        with _db_write, db() as con:
            con.execute("UPDATE github_imports SET state=?, error=?, notes=?, finished=?, resume='' WHERE id=?",
                        (state, json.dumps(err, ensure_ascii=False) if err else "", json.dumps(job.notes if job else [], ensure_ascii=False),
                         now_iso(), row["id"]))
        with _guard:
            _running.pop(row["id"], None)
        trim_memory()


# --------------------------------------------------------------------------- Paramètres → Import GitHub

def parse_people(name, text):
    """Lignes « nom-github = compte » ; ValueError si un compte n'existe pas ou n'a pas accès au dépôt."""
    out = {}
    for ln in text.splitlines():
        if not ln.strip():
            continue
        m = re.fullmatch(r"\s*@?([A-Za-z0-9_-]+(?:\[bot\])?)\s*=\s*@?(\S+)\s*", ln)
        if not m:
            raise ValueError(T("Ligne incomprise : « {line} ». Écrivez nom-github = compte.", line=ln.strip()[:80]))
        u = get_user(m[2])
        if not u or Access(u).repo(name) < GUEST:
            raise ValueError(T("Le compte {name} n'existe pas ou n'a pas accès à ce dépôt.", name=m[2][:40]))
        out[m[1].lower()] = u["username"]
    return out


def start(name, repo, f):
    """Enregistre les réglages et lance l'import ; ValueError s'ils ne conviennent pas."""
    if is_archived(repo):
        raise ValueError(T("Ce dépôt est archivé."))
    u, token = f.get("url", "").strip(), f.get("token", "").strip()
    if not github_repo(u):
        raise ValueError(T("Adresse attendue : {url}", url=GITHUB_URL + "/compte/depot"))
    if token and not re.fullmatch(r"[A-Za-z0-9_]{10,300}", token):
        raise ValueError(T("Ce texte n’est pas un jeton GitHub."))
    what = ",".join(k for k in ("issues", "pulls") if f.get(k))
    if not what:
        raise ValueError(T("Choisissez les demandes, les pull requests, ou les deux."))
    people = json.dumps(parse_people(name, f.get("people", "")), sort_keys=True)
    sealed = encrypt(TOKEN_KEY, token) if token else ""
    with _guard:
        with _db_write, db() as con:
            old = con.execute("SELECT * FROM github_imports WHERE repo=?", (name,)).fetchone()
            if old and old["id"] in _running:
                raise ValueError(T("Un import est déjà en cours."))
            if not old:
                con.execute("INSERT INTO github_imports(repo) VALUES(?)", (name,))
            elif (old["what"], old["people"]) != (what, people):
                con.execute("UPDATE github_imports SET since='' WHERE repo=?", (name,))  # tout relire
            con.execute("UPDATE github_imports SET url=?, what=?, people=?, token=CASE WHEN ?!='' THEN ? ELSE token END, state='running', author=?, "
                        "started=?, finished=NULL, step='start', resume='', error='', notes='[]', counts='{}' WHERE repo=?",
                        (u, what, people, sealed, sealed, me(), now_iso(), name))
            audit(con, "a lancé l'import des demandes et des pull requests de {url} dans {repo}", repo=name, url=u)
            row = dict(con.execute("SELECT * FROM github_imports WHERE repo=?", (name,)).fetchone())
        _running[row["id"]] = threading.Event()
    threading.Thread(target=_run, args=(row, _running[row["id"]]), name="gitwebsyno-import", daemon=True).start()


def post_settings(name, repo, f, is_owner, done):
    if not is_owner:
        raise PermissionError(T("Réservé au rôle Propriétaire."))
    do = f.get("do")
    if do == "start":
        try:
            start(name, repo, f)
        except ValueError as ex:
            return done(err=str(ex))
        return done(T("Import lancé."))
    c = config(name)
    if do == "stop":
        if c and (ev := _running.get(c["id"])):
            ev.set()
        return done(T("Arrêt demandé. Ce qui est déjà importé est gardé."))
    if do == "forget":
        with _db_write, db() as con:
            if con.execute("UPDATE github_imports SET token='' WHERE repo=? AND token!=''", (name,)).rowcount:
                audit(con, "a retiré le jeton d'import GitHub de {repo}", repo=name)
        return done(T("Jeton retiré."))
    return done(err=T("Action inconnue."))


def _status(c, act):
    from .web import mini_form, when
    counts = json.loads(c["counts"])
    total = " · ".join(f"{counts.get(k, 0)} {T(v)}" for k, v in COUNTS.items())
    if c["state"] == "running":
        step = (T("en attente jusqu'à {when} (limite d'appels de GitHub)", when=when(c["resume"])) if c["resume"] else T(STEPS[c["step"]]) + "…")
        return ('<meta http-equiv="refresh" content="3">'
                f'<p><span class="badge">{T("en cours")}</span> {step}<br><span class="muted">{T("Ajoutés :")} {total}</span></p>'
                + mini_form(act, {"section": "import", "do": "stop"}, "", T("Arrêter"), "btn red"))
    label = {"done": f'<span class="ok">✓ {T("Import terminé")}</span>', "stopped": f'<span class="muted">{T("Import arrêté")}</span>'}.get(
        c["state"], f'<span class="ko">✗ {T("Import en échec")}</span>')
    out = f'<p>{label} {when(c["finished"])}<br><span class="muted">{T("Ajoutés :")} {total}</span></p>'
    if c["error"]:
        out += f'<div class="flash err">{_show(json.loads(c["error"]))}</div>'
    return out + "".join(f'<div class="flash warn">{_show(n)}</div>' for n in json.loads(c["notes"]))


def _unmatched(name):
    """Personnes de GitHub sans compte ici, les plus actives d'abord."""
    with db() as con:
        rows = con.execute("SELECT author, COUNT(*) AS n FROM (SELECT author FROM issues WHERE repo=:r UNION ALL SELECT author FROM prs WHERE repo=:r "
                           "UNION ALL SELECT v.author FROM issue_events v JOIN issues i ON i.id=v.issue_id WHERE i.repo=:r "
                           "UNION ALL SELECT v.author FROM events v JOIN prs p ON p.id=v.pr_id WHERE p.repo=:r) "
                           "WHERE author LIKE '%' || :s GROUP BY author ORDER BY n DESC LIMIT 20", {"r": name, "s": SUFFIX}).fetchall()
    return [r["author"][:-len(SUFFIX)] for r in rows]


def settings_box(name, act, is_owner):
    from .web import mini_form
    head = f'<div class="box setting" id="import"><div class="boxhead"><b>{T("Importer depuis GitHub")}</b></div><div class="pad">'
    if not is_owner:
        return head + f'<p>{T("Réservé au rôle Propriétaire.")}</p></div></div>'
    c = config(name)
    status = _status(c, act) if c else ""
    if c and c["state"] == "running":
        return head + status + "</div></div>"
    mirror = next((m["url"] for m in mirrors_of(name) if github_repo(m["url"])), "")
    what = c["what"].split(",") if c else ("issues", "pulls")
    people = "\n".join(f"{k} = {v}" for k, v in json.loads(c["people"]).items()) if c else ""
    others = _unmatched(name) if c else []
    checks = "".join(f'<label><input type="checkbox" name="{k}" value="1"{" checked" if k in what else ""}> {T(v)}</label> '
                     for k, v in (("issues", "Demandes"), ("pulls", "Pull requests")))
    saved = bool(c and c["token"])
    return (head + status
            + f'<p>{T("Copie les demandes et les pull requests avec leurs commentaires, étiquettes, états, auteurs et dates. Personne n’est prévenu. Relancer l’import ajoute les nouveautés sans doublon.")}</p>'
              f'<form method="post" action="{act}"><input type="hidden" name="section" value="import"><input type="hidden" name="do" value="start">'
              f'<label class="lbl" for="imp-url">{T("Dépôt GitHub")}</label><input type="url" id="imp-url" name="url" class="wide" required '
              f'placeholder="{e(GITHUB_URL)}/{T("compte/depot")}" value="{e(c["url"] if c else mirror)}">'
              f'<div class="bar">{checks}</div>'
              f'<label class="lbl" for="imp-token">{T("Jeton GitHub")}</label><input type="password" id="imp-token" name="token" class="wide" autocomplete="new-password" '
              f'placeholder="{T("Enregistré. Laisser vide pour le garder.") if saved else ""}">'
              f'<p class="muted small">{T("Nécessaire pour un dépôt privé, et conseillé pour un dépôt public : sans lui, GitHub limite à 60 appels par heure. Jeton « fine-grained » limité à ce dépôt, en lecture seule : Issues, Pull requests et Contents.")}</p>'
              f'<label class="lbl" for="imp-people">{T("Comptes correspondants")} <span class="muted">{T("(facultatif, un par ligne : nom-github = compte)")}</span></label>'
              f'<textarea id="imp-people" name="people" class="mono" rows="3" spellcheck="false" placeholder="octocat = {e(me() or "")}">{e(people)}</textarea>'
              f'<p class="muted small">{T("Les autres personnes s’affichent « nom@github ». Un compte déjà lié à GitHub est reconnu tout seul.")}'
            + (f'<br>{T("Sans correspondance :")} <span class="mono">{e(", ".join(others))}</span>' if others else "") + '</p>'
              f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Relancer l’import") if c else T("Importer")}</button></div></form>'
            + (mini_form(act, {"section": "import", "do": "forget"}, "", T("Retirer le jeton"), "btn small red") if saved else "")
            + "</div></div>")
