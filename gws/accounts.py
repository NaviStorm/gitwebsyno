"""Comptes, sessions, jetons, organisations, équipes et droits."""
import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote

from .config import (
    ADMIN_PASSWORD, ADMIN_USER, FormError, GIT_ENV, MERGE_EMAIL, NotFound, REPOS_DIR, REQ,
    SECURE_COOKIES, url)
from .db import _db_write, db, now_iso, sha256
from .gitrepo import find_repos, fix_ownership, git, install_hooks, SCAN_CALLBACKS, is_protected, merge_rule, push_rule, review_required, VALID_BRANCH
from .keys import write_authorized_keys


def current_user():
    return me()


# --------------------------------------------------------------------------- comptes et sessions

# « issues » (Demandes) : lecture du code, plus créer, modifier, fermer et rouvrir les demandes (pas les supprimer).
ISSUES = 1.5
ROLES = {"read": 1, "issues": ISSUES, "write": 2, "owner": 3}
ROLE_NAMES = {v: k for k, v in ROLES.items()}
ROLE_LABEL = {"read": "Lecture", "issues": "Demandes", "write": "Écriture", "owner": "Propriétaire"}
VALID_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,38}$")
RESERVED_NAMES = {"api", "-", "favicon.ico", "robots.txt"}
PW_ITER = 150_000
SESSION_DAYS = 30


def hash_pw(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PW_ITER)
    return f"pbkdf2_sha256${PW_ITER}${salt.hex()}${dk.hex()}"


def check_pw(pw, stored):
    try:
        algo, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), int(it))
    except (ValueError, TypeError):
        return False
    return algo == "pbkdf2_sha256" and hmac.compare_digest(calc.hex(), dk)


def valid_name(n):
    return bool(VALID_NAME.fullmatch(n or "")) and n.lower() not in RESERVED_NAMES \
        and not n.lower().endswith(".git") and ".." not in n


def check_password_rules(pw):
    if len(pw or "") < 8:
        raise FormError("Le mot de passe doit faire au moins 8 caractères.")


def user_count():
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def get_user(username=None, uid=None):
    with db() as con:
        if uid is not None:
            r = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        else:
            r = con.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", ((username or "").strip(),)).fetchone()
    return dict(r) if r else None


def list_users(active_only=False):
    with db() as con:
        sql = "SELECT * FROM users" + (" WHERE active=1" if active_only else "") + " ORDER BY username COLLATE NOCASE"
        return [dict(r) for r in con.execute(sql)]


def namespace_taken(name, ignore=None):
    """Nom déjà utilisé par un utilisateur, une organisation ou un dépôt à la racine ?"""
    low = name.lower()
    if ignore and low == ignore.lower():
        return None
    with db() as con:
        if con.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (name,)).fetchone():
            return "un utilisateur"
        if con.execute("SELECT 1 FROM orgs WHERE name=? COLLATE NOCASE", (name,)).fetchone():
            return "une organisation"
    if any(r.lower() == low for r in find_repos(True) if "/" not in r):
        return "un dépôt"
    return None


def create_user(username, password, full_name="", email="", is_admin=False, personal=True):
    username = (username or "").strip()
    if not valid_name(username):
        raise FormError("Identifiant invalide : lettres, chiffres, . _ - (39 caractères au plus).")
    check_password_rules(password)
    if get_user(username):
        raise FormError("Cet identifiant est déjà pris.")
    taken = namespace_taken(username)
    if taken:
        raise FormError(f"Ce nom est déjà utilisé par {taken}.")
    with _db_write, db() as con:
        con.execute("INSERT INTO users(username,full_name,email,pw_hash,is_admin,personal,created) VALUES(?,?,?,?,?,?,?)",
                    (username, full_name.strip()[:100], email.strip()[:200], hash_pw(password),
                     1 if is_admin else 0, 1 if personal else 0, now_iso()))
    return get_user(username)


def set_password(uid, pw, keep_session=None):
    check_password_rules(pw)
    with _db_write, db() as con:
        con.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_pw(pw), uid))
        con.execute("DELETE FROM sessions WHERE user_id=? AND token!=?", (uid, sha256(keep_session or "")))
    _auth_cache.clear()


def session_create(uid):
    tok = secrets.token_urlsafe(32)
    exp = datetime.fromtimestamp(time.time() + SESSION_DAYS * 86400, timezone.utc).isoformat(timespec="seconds")
    with _db_write, db() as con:
        con.execute("DELETE FROM sessions WHERE expires<?", (now_iso(),))
        con.execute("INSERT INTO sessions(token,user_id,created,expires) VALUES(?,?,?,?)", (sha256(tok), uid, now_iso(), exp))
        con.execute("UPDATE users SET last_login=? WHERE id=?", (now_iso(), uid))
    return tok


def session_user(tok):
    if not tok:
        return None
    with db() as con:
        r = con.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                        "WHERE s.token=? AND s.expires>? AND u.active=1", (sha256(tok), now_iso())).fetchone()
    return dict(r) if r else None


def session_delete(tok):
    with _db_write, db() as con:
        con.execute("DELETE FROM sessions WHERE token=?", (sha256(tok or ""),))


def session_cookie(tok, max_age=SESSION_DAYS * 86400):
    return (f"gws_session={tok}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax"
            + ("; Secure" if SECURE_COOKIES else ""))


def token_create(uid, name, write):
    tok = "gws_" + secrets.token_urlsafe(30)
    with _db_write, db() as con:
        con.execute("INSERT INTO tokens(user_id,name,token,write,created) VALUES(?,?,?,?,?)",
                    (uid, (name or "jeton").strip()[:80], sha256(tok), 1 if write else 0, now_iso()))
    return tok


_auth_cache = {}
_fails = {}
_fails_guard = threading.Lock()


def throttled(ip):
    with _fails_guard:
        limit = time.time() - 600
        if len(_fails) > 200:
            for k in [k for k, v in _fails.items() if not v or v[-1] < limit]:
                del _fails[k]
        lst = [t for t in _fails.get(ip, []) if t > limit]
        if lst:
            _fails[ip] = lst
        else:
            _fails.pop(ip, None)
        return len(lst) >= 10


def note_fail(ip):
    with _fails_guard:
        _fails.setdefault(ip, []).append(time.time())


def password_login(username, pw):
    u = get_user(username)
    if u and u["active"] and u["pw_hash"] and check_pw(pw, u["pw_hash"]):
        return u
    return None


def basic_auth(header, ip=""):
    """En-tête Authorization (Basic identifiant:mot de passe ou jeton, ou « token xxx »).
    Renvoie (utilisateur, niveau maximal) ou (None, 0)."""
    header = (header or "").strip()
    if not header:
        return None, 0
    key = sha256(header)
    hit = _auth_cache.get(key)
    if hit and hit[0] > time.time():
        u = get_user(uid=hit[1])
        if u and u["active"]:
            return u, hit[2]
    scheme, _, val = header.partition(" ")
    login, pw = "", ""
    if scheme.lower() == "basic":
        try:
            login, _, pw = base64.b64decode(val.strip()).decode("utf-8").partition(":")
        except (ValueError, UnicodeDecodeError):
            return None, 0
    elif scheme.lower() in ("token", "bearer"):
        pw = val.strip()
    else:
        return None, 0
    if throttled(ip):
        return None, 0
    user, cap = None, 0
    if pw.startswith("gws_"):
        with db() as con:
            r = con.execute("SELECT t.id, t.write, t.user_id FROM tokens t JOIN users u ON u.id=t.user_id "
                            "WHERE t.token=? AND u.active=1", (sha256(pw),)).fetchone()
        if r:
            user, cap = get_user(uid=r["user_id"]), (2 if r["write"] else 1)
            if user and user["is_admin"] and r["write"]:
                cap = 3
            with _db_write, db() as con:
                con.execute("UPDATE tokens SET last_used=? WHERE id=?", (now_iso(), r["id"]))
    if not user and login:
        user = password_login(login, pw)
        cap = 3 if user else 0
    if not user:
        note_fail(ip)
        return None, 0
    if len(_auth_cache) > 500:
        _auth_cache.clear()
    _auth_cache[key] = (time.time() + 300, user["id"], cap)
    return user, cap


# --------------------------------------------------------------------------- organisations et droits

_ns_cache = {"t": 0.0, "orgs": {}, "users": set()}


def namespaces(force=False):
    """{organisation: ligne} et ensemble des identifiants (minuscules), relus toutes les 5 s au plus."""
    if force or time.time() - _ns_cache["t"] > 5:
        with db() as con:
            _ns_cache["orgs"] = {r["name"]: dict(r) for r in con.execute("SELECT * FROM orgs")}
            _ns_cache["users"] = {r["username"] for r in con.execute("SELECT username FROM users")}
        _ns_cache["t"] = time.time()
    return _ns_cache["orgs"], _ns_cache["users"]


def ns_kind(ns):
    orgs, users = namespaces()
    if ns in orgs:
        return "org"
    if ns in users:
        return "user"
    return None


def ns_dirs():
    """Dossiers de premier niveau qui ne sont pas des dépôts."""
    out = []
    try:
        for d in sorted(os.listdir(REPOS_DIR)):
            p = os.path.join(REPOS_DIR, d)
            if d.startswith(("#", "@", ".")) or not os.path.isdir(p):
                continue
            if os.path.isfile(os.path.join(p, "HEAD")) and os.path.isdir(os.path.join(p, "objects")):
                continue
            out.append(d)
    except OSError:
        pass
    return out


def sync_orgs(repos):
    """Un dossier de premier niveau contenant des dépôts devient une organisation (sauf espace personnel)."""
    try:
        orgs, users = namespaces(True)
        tops = {n.split("/", 1)[0] for n in repos if "/" in n}
        missing = [d for d in tops if d not in orgs and d not in users and valid_name(d)]
        if missing:
            with _db_write, db() as con:
                for d in missing:
                    con.execute("INSERT OR IGNORE INTO orgs(name,created) VALUES(?,?)", (d, now_iso()))
            namespaces(True)
    except sqlite3.Error:
        pass


SCAN_CALLBACKS.append(sync_orgs)


class Access:
    """Droits d'un utilisateur : 0 aucun, 1 lecture, 2 écriture, 3 propriétaire."""

    def __init__(self, user):
        self.user = user
        self.admin = bool(user and user["is_admin"])
        self.org_roles, self.repo_roles, self.team_orgs, self.team_ids = {}, {}, set(), set()
        if not user or self.admin:
            return
        uid = user["id"]

        def bump(d, k, role):
            d[k] = max(d.get(k, 0), ROLES.get(role, 0))

        with db() as con:
            for r in con.execute("SELECT org, role FROM org_members WHERE user_id=?", (uid,)):
                bump(self.org_roles, r["org"], r["role"])
            for r in con.execute("SELECT t.id, t.org, t.role FROM teams t JOIN team_members m ON m.team_id=t.id "
                                 "WHERE m.user_id=?", (uid,)):
                self.team_orgs.add(r["org"])
                self.team_ids.add(r["id"])
                if r["role"]:
                    bump(self.org_roles, r["org"], r["role"])
            for r in con.execute("SELECT repo, role FROM repo_users WHERE user_id=?", (uid,)):
                bump(self.repo_roles, r["repo"], r["role"])
            for r in con.execute("SELECT rt.repo, rt.role FROM repo_teams rt JOIN team_members m "
                                 "ON m.team_id=rt.team_id WHERE m.user_id=?", (uid,)):
                bump(self.repo_roles, r["repo"], r["role"])

    def repo(self, name):
        if self.admin:
            return 3
        if not self.user:
            return 0
        lvl = self.repo_roles.get(name, 0)
        ns, sep, _ = name.partition("/")
        if sep:
            if ns == self.user["username"] and ns_kind(ns) != "org":
                return 3
            lvl = max(lvl, self.org_roles.get(ns, 0))
        return lvl

    def org(self, org):
        if self.admin:
            return 3
        return self.org_roles.get(org, 0)

    def sees_org(self, org):
        if self.admin or org in self.org_roles or org in self.team_orgs:
            return True
        return any(n.startswith(org + "/") and lvl for n, lvl in self.repo_roles.items())

    def can_create(self, ns):
        """Peut créer un dépôt dans ns ("" = racine) ? Renvoie un message d'erreur ou None."""
        u = self.user
        if not u:
            return "Connexion requise."
        if self.admin:
            return None
        if not ns:
            return "Seul un administrateur peut créer un dépôt à la racine."
        kind = ns_kind(ns)
        if kind == "org":
            lvl = self.org(ns)
            org = namespaces()[0].get(ns) or {}
            if lvl >= 3 or (lvl >= 2 and org.get("members_create")):
                return None
            return "Vous ne pouvez pas créer de dépôt dans cette organisation."
        if ns == u["username"]:
            if not u["personal"]:
                return "Les dépôts personnels sont désactivés pour votre compte."
            if u["quota"]:
                n = sum(1 for r in find_repos(True) if r.startswith(ns + "/"))
                if n >= u["quota"]:
                    return f"Quota atteint : {u['quota']} dépôt(s) personnel(s) au plus."
            return None
        return "Espace inconnu."

    def create_targets(self):
        """Espaces où l'utilisateur peut créer un dépôt."""
        out = []
        if not self.user:
            return out
        if self.user["personal"] or self.admin:
            out.append(self.user["username"])
        for org in sorted(namespaces()[0], key=str.lower):
            if self.can_create(org) is None:
                out.append(org)
        if self.admin:
            out.append("")
        return out


def acc():
    a = getattr(REQ, "access", None)
    if a is None or a.user is not REQ.user:
        a = REQ.access = Access(REQ.user)
    return a


def need_repo(name, level):
    lvl = acc().repo(name)
    if lvl == 0:
        raise NotFound(f"Dépôt introuvable : {name}")
    if lvl < level:
        raise PermissionError("Vos droits sur ce dépôt ne permettent pas cette action.")
    return lvl


def need_org(org, level):
    a = acc()
    if not a.sees_org(org):
        raise NotFound(f"Organisation introuvable : {org}")
    if a.org(org) < level:
        raise PermissionError("Réservé aux propriétaires de l'organisation.")


def owner_ids():
    """uid/gid à donner aux dossiers créés par gitwebsyno : ceux du dossier des dépôts."""
    try:
        st = os.stat(REPOS_DIR)
        return st.st_uid, st.st_gid
    except OSError:
        return None, None


def chown_new(path):
    uid, gid = owner_ids()
    if uid is None or uid == os.geteuid():
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        return
    if os.path.isdir(path):
        fix_ownership(path)


def ensure_ns_dir(ns):
    p = os.path.join(REPOS_DIR, ns)
    if not os.path.isdir(p):
        os.makedirs(p)
        chown_new(p)
    return p


def db_rename_repo(old, new):
    with _db_write, db() as con:
        for t in ("prs", "issues", "repo_users", "repo_teams", "ssh_keys", "audit"):
            con.execute(f"UPDATE {t} SET repo=? WHERE repo=?", (new, old))


def db_rename_ns(old, new):
    n = len(old) + 1
    with _db_write, db() as con:
        for t in ("prs", "issues", "repo_users", "repo_teams", "ssh_keys", "audit"):
            con.execute(f"UPDATE {t} SET repo=?||substr(repo,?) WHERE substr(repo,1,?)=?",
                        (new + "/", n + 1, n, old + "/"))


def db_forget_repo(name):
    with _db_write, db() as con:
        for t in ("repo_users", "repo_teams", "ssh_keys"):
            con.execute(f"DELETE FROM {t} WHERE repo=?", (name,))
    write_authorized_keys()


def create_repo(ns, short, description="", branch="main", readme=False, creator=None):
    """git init --bare dans ns/short.git, hooks, README facultatif. Renvoie le nom complet."""
    short = (short or "").strip()
    if short.endswith(".git"):
        short = short[:-4]
    if not valid_name(short):
        raise FormError("Nom de dépôt invalide : lettres, chiffres, . _ - (39 caractères au plus).")
    branch = (branch or "main").strip()
    if not VALID_BRANCH.fullmatch(branch):
        raise FormError("Nom de branche invalide.")
    name = f"{ns}/{short}" if ns else short
    repos = find_repos(True)
    if any(r.lower() == name.lower() for r in repos):
        raise FormError("Un dépôt porte déjà ce nom.")
    if not ns and namespace_taken(short):
        raise FormError(f"Ce nom est déjà utilisé par {namespace_taken(short)}.")
    parent = ensure_ns_dir(ns) if ns else REPOS_DIR
    path = os.path.join(parent, short + ".git")
    if os.path.exists(path) or os.path.exists(os.path.join(parent, short)):
        raise FormError("Ce dossier existe déjà sur le NAS.")
    subprocess.run(["git", "init", "--bare", "-q", f"--initial-branch={branch}", path],
                   check=True, capture_output=True, env=GIT_ENV, timeout=60)
    try:
        if description:
            with open(os.path.join(path, "description"), "w", encoding="utf-8") as fh:
                fh.write(" ".join(description.split())[:300] + "\n")
        if readme:
            who = creator or {"username": "gitwebsyno", "full_name": "", "email": ""}
            ident = dict(GIT_AUTHOR_NAME=who["full_name"] or who["username"], GIT_AUTHOR_EMAIL=who["email"] or MERGE_EMAIL,
                         GIT_COMMITTER_NAME=who["full_name"] or who["username"], GIT_COMMITTER_EMAIL=who["email"] or MERGE_EMAIL)
            text = f"# {short}\n\n{description}\n" if description else f"# {short}\n"
            blob = git(path, "hash-object", "-w", "--stdin", input=text.encode("utf-8")).strip()
            tree = git(path, "mktree", input=f"100644 blob {blob}\tREADME.md\n".encode()).strip()
            c = git(path, "commit-tree", tree, "-m", "Commit initial", env=ident).strip()
            git(path, "update-ref", f"refs/heads/{branch}", c)
        install_hooks(path)
    finally:
        chown_new(path)
    find_repos(True)
    return name


def move_repo(name, repo, dest_ns, new_short=None):
    """Renomme ou déplace un dépôt (dest_ns = "" pour la racine). Les PR, droits et clés suivent."""
    short = new_short or name.split("/")[-1]
    if not valid_name(short):
        raise FormError("Nom invalide : lettres, chiffres, . _ - (39 caractères au plus).")
    new = f"{dest_ns}/{short}" if dest_ns else short
    if new == name:
        return name
    if any(r.lower() == new.lower() and r != name for r in find_repos(True)):
        raise FormError("Un dépôt porte déjà ce nom.")
    if not dest_ns and namespace_taken(short):
        raise FormError(f"Ce nom est déjà utilisé par {namespace_taken(short)}.")
    parent = ensure_ns_dir(dest_ns) if dest_ns else REPOS_DIR
    dest = os.path.join(parent, short + (".git" if repo.endswith(".git") else ""))
    if os.path.exists(dest):
        raise FormError("Ce dossier existe déjà sur le NAS.")
    os.rename(repo, dest)
    db_rename_repo(name, new)
    old_ns = name.split("/", 1)[0] if "/" in name else ""
    if old_ns != dest_ns:
        # Les équipes d'une autre organisation n'ont plus de sens sur le dépôt déplacé.
        with _db_write, db() as con:
            con.execute("DELETE FROM repo_teams WHERE repo=? AND team_id IN (SELECT id FROM teams WHERE org!=? AND org!='')",
                        (new, dest_ns)) if ns_kind(dest_ns) == "org" else None
    find_repos(True)
    write_authorized_keys()
    return new


def rule_denied(a, name, rule, what):
    """Message de refus si la règle ("owners", "team:<id>") n'autorise pas a ; None sinon."""
    if a.admin:
        return None
    if rule == "owners" and a.repo(name) < 3:
        return f"Seuls les propriétaires du dépôt peuvent {what}."
    if rule.startswith("team:"):
        try:
            tid = int(rule[5:])
        except ValueError:
            return None
        if tid not in a.team_ids:
            with db() as con:
                r = con.execute("SELECT org, name FROM teams WHERE id=?", (tid,)).fetchone()
            if r:
                return f"Seule l'équipe {team_label(r)} peut {what}."
    return None


def review_status(pr_id):
    """Demandes et avis de revue d'une PR, avec le libellé du relecteur demandé."""
    with db() as con:
        rows = con.execute(
            "SELECT r.*, u.username, t.org AS t_org, t.name AS t_name FROM pr_reviews r "
            "LEFT JOIN users u ON u.id=r.user_id LEFT JOIN teams t ON t.id=r.team_id WHERE r.pr_id=? ORDER BY r.id",
            (pr_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["label"] = (team_label({"org": d["t_org"], "name": d["t_name"]}) if d["team_id"] else d["username"]) or "?"
        out.append(d)
    return out


def merge_denied(name, repo, target, pr=None):
    """Raison du refus de fusion sur une branche protégée réservée, ou None."""
    if not is_protected(repo, target):
        return None
    msg = rule_denied(acc(), name, merge_rule(repo), f"fusionner dans {target}")
    if msg:
        return msg
    if pr is not None and review_required(repo):
        revs = review_status(pr["id"])
        if any(r["state"] == "changes" for r in revs):
            return f"Des modifications ont été demandées en revue : fusion dans {target} bloquée."
        if not any(r["state"] == "approved" for r in revs):
            return f"Une revue approuvée est nécessaire pour fusionner dans {target}."
    return None


def protected_push_ok(a, name, repo):
    """L'utilisateur peut-il pousser directement sur les branches protégées de ce dépôt ?"""
    rule = push_rule(repo)
    return bool(rule) and a.user is not None and rule_denied(a, name, rule, "") is None


def audit(con, text, repo="", team_id=None, actor=None):
    """Journal des changements de droits (dans la transaction en cours)."""
    con.execute("INSERT INTO audit(created,actor,text,repo,team_id) VALUES(?,?,?,?,?)",
                (now_iso(), me() if actor is None else actor, text, repo, team_id))


def audit_rows(repo=None, team_id=None, limit=200):
    with db() as con:
        if repo is not None:
            q, args = "SELECT * FROM audit WHERE repo=? ORDER BY id DESC LIMIT ?", (repo, limit)
        elif team_id is not None:
            q, args = "SELECT * FROM audit WHERE team_id=? ORDER BY id DESC LIMIT ?", (team_id, limit)
        else:
            q, args = "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        return [dict(r) for r in con.execute(q, args)]


def team_maintainer(team_id, user=None):
    u = user or REQ.user
    if not u:
        return False
    with db() as con:
        r = con.execute("SELECT maintainer FROM team_members WHERE team_id=? AND user_id=?", (team_id, u["id"])).fetchone()
    return bool(r and r["maintainer"])


def repo_access_list(name):
    """Qui a accès au dépôt et pourquoi : [{username, level, sources:[texte]}], du rôle le plus élevé au plus bas."""
    ns = repo_ns(name)
    kind = ns_kind(ns) if ns else None
    people = {}

    def add(username, full_name, level, why):
        p = people.setdefault(username, {"username": username, "full_name": full_name, "level": 0, "sources": []})
        p["level"] = max(p["level"], level)
        p["sources"].append(why)

    with db() as con:
        for u in con.execute("SELECT username, full_name FROM users WHERE is_admin=1 AND active=1"):
            add(u["username"], u["full_name"], 3, "administrateur")
        if kind == "user":
            u = con.execute("SELECT username, full_name FROM users WHERE username=? AND active=1", (ns,)).fetchone()
            if u:
                add(u["username"], u["full_name"], 3, "dépôt personnel")
        if kind == "org":
            for r in con.execute("SELECT u.username, u.full_name, m.role FROM org_members m JOIN users u ON u.id=m.user_id "
                                 "WHERE m.org=? AND u.active=1", (ns,)):
                add(r["username"], r["full_name"], ROLES[r["role"]], f"membre de l'organisation {ns} ({ROLE_LABEL[r['role']]})")
            for r in con.execute("SELECT u.username, u.full_name, t.name, t.role FROM teams t JOIN team_members m ON m.team_id=t.id "
                                 "JOIN users u ON u.id=m.user_id WHERE t.org=? AND t.role!='' AND u.active=1", (ns,)):
                add(r["username"], r["full_name"], ROLES[r["role"]],
                    f"équipe {ns}/{r['name']} sur toute l'organisation ({ROLE_LABEL[r['role']]})")
        for r in con.execute("SELECT u.username, u.full_name, r.role FROM repo_users r JOIN users u ON u.id=r.user_id "
                             "WHERE r.repo=? AND u.active=1", (name,)):
            add(r["username"], r["full_name"], ROLES[r["role"]], f"accès direct ({ROLE_LABEL[r['role']]})")
        for r in con.execute("SELECT u.username, u.full_name, t.org, t.name, rt.role FROM repo_teams rt JOIN teams t ON t.id=rt.team_id "
                             "JOIN team_members m ON m.team_id=t.id JOIN users u ON u.id=m.user_id WHERE rt.repo=? AND u.active=1", (name,)):
            add(r["username"], r["full_name"], ROLES[r["role"]], f"équipe {team_label(r)} ({ROLE_LABEL[r['role']]})")
    return sorted(people.values(), key=lambda p: (-p["level"], p["username"].lower()))


def reset_admin(username=None):
    """docker exec gitwebsyno reset-admin [identifiant] : nouveau mot de passe administrateur."""
    pw = secrets.token_urlsafe(12)
    u = get_user(username) if username else None
    if not u and not username:
        with db() as con:
            r = con.execute("SELECT * FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()
        u = dict(r) if r else None
    if u:
        with _db_write, db() as con:
            con.execute("UPDATE users SET pw_hash=?, is_admin=1, active=1 WHERE id=?", (hash_pw(pw), u["id"]))
            con.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
        name = u["username"]
    else:
        name = username or "admin"
        create_user(name, pw, is_admin=True)
    print(f"Compte administrateur : {name}\nNouveau mot de passe : {pw}\n"
          "Changez-le ensuite dans gitwebsyno → Mon compte.")


def bootstrap_admin():
    if not ADMIN_USER or get_user(ADMIN_USER):
        return
    pw = ADMIN_PASSWORD or secrets.token_urlsafe(12)
    try:
        create_user(ADMIN_USER, pw, is_admin=True)
    except FormError as ex:
        print(f"Compte {ADMIN_USER} non créé : {ex}", flush=True)
        return
    print(f"Compte administrateur {ADMIN_USER} créé"
          + ("." if ADMIN_PASSWORD else f" avec le mot de passe : {pw}"), flush=True)


def is_local_ip(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local


def me():
    return REQ.user["username"] if getattr(REQ, "user", None) else ""


def org_members(org):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT u.username, u.full_name, m.role FROM org_members m JOIN users u ON u.id=m.user_id "
            "WHERE m.org=? ORDER BY u.username COLLATE NOCASE", (org,))]


def org_teams(org):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT t.*, (SELECT COUNT(*) FROM team_members m WHERE m.team_id=t.id) AS nmembers, "
            "(SELECT COUNT(*) FROM repo_teams r WHERE r.team_id=t.id) AS nrepos FROM teams t WHERE t.org=? "
            "ORDER BY t.name COLLATE NOCASE", (org,))]


def team_base(org):
    """Adresse de la liste des équipes : celle d'une organisation, ou /-/teams pour les équipes globales (org == "")."""
    return url(org, "teams") if org else "/-/teams"


def team_url(t):
    return team_base(t["org"]) + "/" + quote(t["name"])


def team_label(t):
    return f"{t['org']}/{t['name']}" if t["org"] else t["name"]


def team_get(org, tname):
    with db() as con:
        r = con.execute("SELECT * FROM teams WHERE org=? AND name=?", (org, tname)).fetchone()
    if not r:
        raise NotFound(f"Équipe introuvable : {tname}")
    return dict(r)


def create_org(name, description="", owner=None, move_same=False):
    name = (name or "").strip()
    if not valid_name(name):
        raise FormError("Nom invalide : lettres, chiffres, . _ - (39 caractères au plus).")
    repos = find_repos(True)
    same = next((r for r in repos if "/" not in r and r.lower() == name.lower()), None)
    taken = namespace_taken(name)
    if taken and not (same and move_same and taken == "un dépôt"):
        raise FormError(f"Ce nom est déjà utilisé par {taken}."
                        + (" Cochez « Déplacer ce dépôt dans l'organisation » pour le ranger dedans." if same else ""))
    if same and os.path.realpath(repos[same]) == os.path.realpath(os.path.join(REPOS_DIR, name)):
        raise FormError(f"Le dépôt {same} occupe le dossier {name}/ : renommez-le d'abord.")
    with _db_write, db() as con:
        con.execute("INSERT INTO orgs(name,description,created) VALUES(?,?,?)", (name, description.strip()[:300], now_iso()))
        if owner:
            con.execute("INSERT OR REPLACE INTO org_members(org,user_id,role) VALUES(?,?,'owner')", (name, owner["id"]))
    namespaces(True)
    ensure_ns_dir(name)
    if same and move_same:
        move_repo(same, repos[same], name)
    return name


def need_admin():
    if not acc().admin:
        raise PermissionError("Réservé aux administrateurs.")


def repo_ns(name):
    return name.split("/", 1)[0] if "/" in name else ""


def teams_for_repo(name):
    """Équipes proposables pour un dépôt : les équipes globales et celles de son organisation, ou toutes hors organisation."""
    ns = repo_ns(name)
    with db() as con:
        if ns and ns_kind(ns) == "org":
            rows = con.execute("SELECT * FROM teams WHERE org=? OR org='' ORDER BY org COLLATE NOCASE, name COLLATE NOCASE", (ns,))
        else:
            rows = con.execute("SELECT * FROM teams ORDER BY org COLLATE NOCASE, name COLLATE NOCASE")
        return [dict(r) for r in rows]


def rule_labels(name):
    """Choix possibles pour « qui peut fusionner / pousser » sur les branches protégées d'un dépôt."""
    out = {"": "Tous les membres en écriture", "owners": "Les propriétaires du dépôt seulement"}
    out.update({f"team:{t['id']}": f"L'équipe {team_label(t)}" for t in teams_for_repo(name)})
    return out


def teams_with_access(name):
    """Équipes qui ont accès au dépôt : ajoutées au dépôt, ou équipes de son organisation avec un rôle sur toute
    l'organisation. [{id, org, name, level}]"""
    ns = repo_ns(name)
    out = {}
    with db() as con:
        for t in con.execute("SELECT t.*, rt.role AS r FROM repo_teams rt JOIN teams t ON t.id=rt.team_id WHERE rt.repo=?", (name,)):
            out[t["id"]] = dict(t, level=ROLES.get(t["r"], 0))
        if ns and ns_kind(ns) == "org":
            for t in con.execute("SELECT t.*, t.role AS r FROM teams t WHERE t.org=? AND t.role!=''", (ns,)):
                lvl = ROLES.get(t["r"], 0)
                if lvl > out.get(t["id"], {}).get("level", 0):
                    out[t["id"]] = dict(t, level=lvl)
    return sorted(out.values(), key=lambda t: team_label(t).lower())


def team_member_names(team_id):
    with db() as con:
        return [r["username"] for r in con.execute(
            "SELECT u.username FROM team_members m JOIN users u ON u.id=m.user_id WHERE m.team_id=? AND u.active=1 "
            "ORDER BY u.username COLLATE NOCASE", (team_id,))]


def visible_teams():
    """Équipes que l'utilisateur connecté peut voir : {libellé: adresse} (pour les liens @équipe)."""
    a = acc()
    if not a.user:
        return {}
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT org, name FROM teams")]
    return {team_label(t): team_url(t) for t in rows if not t["org"] or a.sees_org(t["org"])}
