"""Base SQLite : schéma, connexion, petites valeurs clé/valeur."""
import hashlib
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

from .config import DATA_DIR, HOOK_URL, PUBLIC_URL


# --------------------------------------------------------------------------- base de données des PR

SCHEMA = """
CREATE TABLE IF NOT EXISTS prs(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  number INTEGER NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open',
  draft INTEGER NOT NULL DEFAULT 0,
  author TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  closed_at TEXT,
  merged_by TEXT,
  base_sha TEXT,
  head_sha TEXT,
  merge_sha TEXT,
  UNIQUE(repo, number));
CREATE INDEX IF NOT EXISTS prs_repo_state ON prs(repo, state);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_pr ON events(pr_id);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  full_name TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  pw_hash TEXT NOT NULL DEFAULT '',
  is_admin INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  personal INTEGER NOT NULL DEFAULT 1,
  quota INTEGER NOT NULL DEFAULT 0,
  dsm_user TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  last_login TEXT,
  notify INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created TEXT NOT NULL,
  expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tokens(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  token TEXT NOT NULL UNIQUE,
  write INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL,
  last_used TEXT,
  expires TEXT);
CREATE TABLE IF NOT EXISTS ssh_keys(
  id INTEGER PRIMARY KEY,
  user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
  repo TEXT,
  title TEXT NOT NULL DEFAULT '',
  key TEXT NOT NULL,
  fingerprint TEXT NOT NULL UNIQUE,
  write INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL,
  last_used TEXT);
CREATE TABLE IF NOT EXISTS orgs(
  name TEXT PRIMARY KEY,
  description TEXT NOT NULL DEFAULT '',
  members_create INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS org_members(
  org TEXT NOT NULL,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  PRIMARY KEY(org, user_id));
CREATE TABLE IF NOT EXISTS teams(
  id INTEGER PRIMARY KEY,
  org TEXT NOT NULL,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '',
  UNIQUE(org, name));
CREATE TABLE IF NOT EXISTS team_members(
  team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  PRIMARY KEY(team_id, user_id));
CREATE TABLE IF NOT EXISTS repo_users(
  repo TEXT NOT NULL,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  PRIMARY KEY(repo, user_id));
CREATE TABLE IF NOT EXISTS repo_teams(
  repo TEXT NOT NULL,
  team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  PRIMARY KEY(repo, team_id));
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY,
  created TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  repo TEXT NOT NULL DEFAULT '',
  team_id INTEGER);
CREATE INDEX IF NOT EXISTS audit_repo ON audit(repo);
CREATE INDEX IF NOT EXISTS audit_team ON audit(team_id);
CREATE TABLE IF NOT EXISTS pr_reviews(
  id INTEGER PRIMARY KEY,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
  team_id INTEGER REFERENCES teams(id) ON DELETE CASCADE,
  requested_by TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'pending',
  reviewer TEXT NOT NULL DEFAULT '',
  updated TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS pr_reviews_pr ON pr_reviews(pr_id);
CREATE TABLE IF NOT EXISTS issues(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  number INTEGER NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'open',
  author TEXT NOT NULL DEFAULT '',
  assignee TEXT NOT NULL DEFAULT '',
  labels TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  closed_at TEXT,
  closed_by TEXT,
  milestone TEXT NOT NULL DEFAULT '',
  private INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '',
  parent_id INTEGER REFERENCES issues(id) ON DELETE SET NULL,
  estimate INTEGER NOT NULL DEFAULT 0,
  UNIQUE(repo, number));
CREATE INDEX IF NOT EXISTS issues_repo_state ON issues(repo, state);
CREATE TABLE IF NOT EXISTS issue_times(
  id INTEGER PRIMARY KEY,
  issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  user TEXT NOT NULL,
  minutes INTEGER NOT NULL,
  day TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS issue_times_issue ON issue_times(issue_id);
CREATE TABLE IF NOT EXISTS issue_subs(
  issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  sub INTEGER NOT NULL,
  PRIMARY KEY(issue_id, user_id));
CREATE TABLE IF NOT EXISTS issue_events(
  id INTEGER PRIMARY KEY,
  issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  parent_id INTEGER,
  edited TEXT,
  deleted TEXT);
CREATE INDEX IF NOT EXISTS issue_events_issue ON issue_events(issue_id);
CREATE TABLE IF NOT EXISTS releases(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  tag TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  prerelease INTEGER NOT NULL DEFAULT 0,
  author TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  UNIQUE(repo, tag));
CREATE TABLE IF NOT EXISTS webhooks(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  url TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'json',
  events TEXT NOT NULL DEFAULT 'push,issues,pulls,releases',
  secret TEXT NOT NULL DEFAULT '',
  lang TEXT NOT NULL DEFAULT 'fr',
  active INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL,
  last_time TEXT,
  last_status TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS webhooks_repo ON webhooks(repo);
CREATE TABLE IF NOT EXISTS external_ids(
  provider TEXT NOT NULL,
  subject TEXT NOT NULL,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  login TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  PRIMARY KEY(provider, subject));
CREATE TABLE IF NOT EXISTS packages(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  filename TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  uploader TEXT NOT NULL,
  created TEXT NOT NULL,
  UNIQUE(repo, name, version, filename));
CREATE TABLE IF NOT EXISTS lfs_locks(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  path TEXT NOT NULL,
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  locked_at TEXT NOT NULL,
  UNIQUE(repo, path));
CREATE TABLE IF NOT EXISTS mirrors(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  direction TEXT NOT NULL,
  url TEXT NOT NULL,
  username TEXT NOT NULL DEFAULT '',
  secret TEXT NOT NULL DEFAULT '',
  interval_min INTEGER NOT NULL DEFAULT 60,
  enabled INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL,
  last_run TEXT,
  last_status TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  fingerprint TEXT NOT NULL DEFAULT '',
  status_token TEXT NOT NULL DEFAULT '',
  status_time TEXT,
  status_error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS mirrors_repo ON mirrors(repo);
CREATE TABLE IF NOT EXISTS passkeys(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  cred_id TEXT NOT NULL UNIQUE,
  public_key TEXT NOT NULL,
  sign_count INTEGER NOT NULL DEFAULT 0,
  name TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  last_used TEXT);
CREATE TABLE IF NOT EXISTS login_links(
  hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires TEXT NOT NULL,
  next TEXT NOT NULL DEFAULT '/');
CREATE TABLE IF NOT EXISTS forks(
  repo TEXT PRIMARY KEY,
  parent TEXT NOT NULL,
  created TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS forks_parent ON forks(parent);
CREATE TABLE IF NOT EXISTS fork_prs(
  pr_id INTEGER PRIMARY KEY REFERENCES prs(id) ON DELETE CASCADE,
  repo TEXT NOT NULL,
  branch TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stars(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  repo TEXT NOT NULL,
  PRIMARY KEY(user_id, repo));
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  repo TEXT NOT NULL,
  type TEXT NOT NULL,
  number INTEGER NOT NULL,
  title TEXT NOT NULL,
  verb TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  read INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS notifications_user ON notifications(user_id, read);
CREATE TABLE IF NOT EXISTS pr_line_comments(
  id INTEGER PRIMARY KEY,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  event_id INTEGER NOT NULL DEFAULT 0,
  path TEXT NOT NULL,
  side TEXT NOT NULL,
  line INTEGER NOT NULL,
  commit_sha TEXT NOT NULL,
  code TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL,
  body TEXT NOT NULL,
  created TEXT NOT NULL,
  resolved INTEGER NOT NULL DEFAULT 0,
  applied TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS pr_line_comments_pr ON pr_line_comments(pr_id);
CREATE TABLE IF NOT EXISTS reactions(
  id INTEGER PRIMARY KEY,
  issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  event_id INTEGER NOT NULL DEFAULT 0,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  emoji TEXT NOT NULL,
  created TEXT NOT NULL,
  UNIQUE(issue_id, event_id, user_id, emoji));
CREATE TABLE IF NOT EXISTS discussions(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  number INTEGER NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open',
  author TEXT NOT NULL,
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  edited TEXT,
  answer_id INTEGER,
  pinned INTEGER NOT NULL DEFAULT 0,
  locked INTEGER NOT NULL DEFAULT 0,
  UNIQUE(repo, number));
CREATE TABLE IF NOT EXISTS discussion_comments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  discussion_id INTEGER NOT NULL REFERENCES discussions(id) ON DELETE CASCADE,
  author TEXT NOT NULL,
  body TEXT NOT NULL,
  created TEXT NOT NULL,
  parent_id INTEGER,
  edited TEXT,
  deleted TEXT);
CREATE INDEX IF NOT EXISTS discussion_comments_discussion ON discussion_comments(discussion_id);
CREATE TABLE IF NOT EXISTS discussion_reactions(
  id INTEGER PRIMARY KEY,
  discussion_id INTEGER NOT NULL REFERENCES discussions(id) ON DELETE CASCADE,
  comment_id INTEGER NOT NULL DEFAULT 0,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  emoji TEXT NOT NULL,
  UNIQUE(discussion_id, comment_id, user_id, emoji));
CREATE TABLE IF NOT EXISTS discussion_subs(
  discussion_id INTEGER NOT NULL REFERENCES discussions(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  sub INTEGER NOT NULL,
  PRIMARY KEY(discussion_id, user_id));
CREATE TABLE IF NOT EXISTS snippets(
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT '',
  visibility TEXT NOT NULL DEFAULT 'private',
  created TEXT NOT NULL,
  updated TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS snippets_user ON snippets(user_id);
CREATE TABLE IF NOT EXISTS snippet_files(
  snippet_id INTEGER NOT NULL REFERENCES snippets(id) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  name TEXT NOT NULL,
  content TEXT NOT NULL,
  PRIMARY KEY(snippet_id, position));
CREATE TABLE IF NOT EXISTS snippet_shares(
  snippet_id INTEGER NOT NULL REFERENCES snippets(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  PRIMARY KEY(snippet_id, user_id));
CREATE TABLE IF NOT EXISTS issue_templates(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  name TEXT NOT NULL,
  about TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  labels TEXT NOT NULL DEFAULT '',
  position INTEGER NOT NULL DEFAULT 0,
  kind TEXT NOT NULL DEFAULT 'issue');
CREATE INDEX IF NOT EXISTS issue_templates_repo ON issue_templates(repo);
CREATE TABLE IF NOT EXISTS ci_runs(
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  sha TEXT NOT NULL,
  branch TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'queued',
  pusher TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  started TEXT,
  finished TEXT,
  exit_code INTEGER,
  log TEXT NOT NULL DEFAULT '',
  published TEXT NOT NULL DEFAULT '',
  planned TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ci_runs_repo_sha ON ci_runs(repo, sha);
CREATE TABLE IF NOT EXISTS ci_jobs(
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES ci_runs(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  machine TEXT NOT NULL,
  script TEXT NOT NULL,
  after TEXT NOT NULL DEFAULT '[]',
  files TEXT NOT NULL DEFAULT '[]',
  timeout INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',
  runner_id INTEGER,
  runner TEXT NOT NULL DEFAULT '',
  started TEXT,
  finished TEXT,
  exit_code INTEGER,
  seen REAL NOT NULL DEFAULT 0,
  log TEXT NOT NULL DEFAULT '',
  log_bytes INTEGER NOT NULL DEFAULT 0,
  secrets INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ci_secrets(
  repo TEXT NOT NULL,
  name TEXT NOT NULL,
  value TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  updated TEXT NOT NULL,
  PRIMARY KEY(repo, name));
CREATE TABLE IF NOT EXISTS ci_schedules(
  repo TEXT NOT NULL,
  job TEXT NOT NULL,
  spec TEXT NOT NULL,
  last REAL NOT NULL,
  PRIMARY KEY(repo, job));
CREATE INDEX IF NOT EXISTS ci_jobs_run ON ci_jobs(run_id);
CREATE INDEX IF NOT EXISTS ci_jobs_state ON ci_jobs(state);
CREATE TABLE IF NOT EXISTS ci_files(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES ci_jobs(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  executable INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL,
  expires TEXT NOT NULL,
  UNIQUE(job_id, path));
CREATE TABLE IF NOT EXISTS ci_runners(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  token TEXT NOT NULL UNIQUE,
  labels TEXT NOT NULL DEFAULT '',
  system TEXT NOT NULL DEFAULT '',
  host TEXT NOT NULL DEFAULT '',
  version TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  last_seen TEXT);
CREATE TABLE IF NOT EXISTS ci_runner_repos(
  runner_id INTEGER NOT NULL REFERENCES ci_runners(id) ON DELETE CASCADE,
  repo TEXT NOT NULL,
  PRIMARY KEY(runner_id, repo));
CREATE TABLE IF NOT EXISTS merge_queue(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL UNIQUE REFERENCES prs(id) ON DELETE CASCADE,
  target TEXT NOT NULL,
  head TEXT NOT NULL,
  method TEXT NOT NULL,
  delete_branch INTEGER NOT NULL DEFAULT 0,
  who TEXT NOT NULL,
  added TEXT NOT NULL,
  base TEXT NOT NULL DEFAULT '',
  sha TEXT NOT NULL DEFAULT '',
  run_id INTEGER,
  landing INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS secret_scans(
  repo TEXT PRIMARY KEY,
  state TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  started TEXT NOT NULL,
  finished TEXT,
  commits INTEGER NOT NULL DEFAULT 0,
  complete INTEGER NOT NULL DEFAULT 0,
  findings TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS dep_alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  repo TEXT NOT NULL UNIQUE,
  author TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',
  sha TEXT NOT NULL DEFAULT '',
  files_key TEXT NOT NULL DEFAULT '',
  tried TEXT,
  checked TEXT,
  error TEXT NOT NULL DEFAULT '',
  packages INTEGER NOT NULL DEFAULT 0,
  open INTEGER NOT NULL DEFAULT 0,
  report TEXT NOT NULL DEFAULT '[]',
  alerts TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS dep_ignored(
  repo TEXT NOT NULL,
  eco TEXT NOT NULL,
  package TEXT NOT NULL,
  vuln TEXT NOT NULL,
  reason TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  PRIMARY KEY(repo, eco, package, vuln));
CREATE TABLE IF NOT EXISTS osv_vulns(
  id TEXT PRIMARY KEY,
  modified TEXT NOT NULL,
  data TEXT NOT NULL,
  used TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS github_imports(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  repo TEXT NOT NULL UNIQUE,
  url TEXT NOT NULL DEFAULT '',
  token TEXT NOT NULL DEFAULT '',
  what TEXT NOT NULL DEFAULT '',
  people TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL DEFAULT '',
  since TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT '',
  step TEXT NOT NULL DEFAULT '',
  resume TEXT NOT NULL DEFAULT '',
  counts TEXT NOT NULL DEFAULT '{}',
  error TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '[]',
  author TEXT NOT NULL DEFAULT '',
  started TEXT,
  finished TEXT);
CREATE TABLE IF NOT EXISTS github_items(
  repo TEXT NOT NULL,
  source TEXT NOT NULL,
  kind TEXT NOT NULL,
  gh_id INTEGER NOT NULL,
  local_id INTEGER NOT NULL,
  data TEXT NOT NULL,
  url TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(repo, source, kind, gh_id));
CREATE INDEX IF NOT EXISTS github_items_local ON github_items(local_id);
"""

# Élément importé de GitHub puis supprimé ici : local_id passe à 0. L'import ne le recrée pas, et ne touche pas non plus
# à une ligne plus récente qui aurait repris le même identifiant.
for _table, _kinds in (("issues", "'issue'"), ("prs", "'pr'"), ("issue_events", "'issue_comment','issue_event'"),
                       ("events", "'pr_comment','pr_event','review','review_comment'"), ("pr_line_comments", "'line'")):
    SCHEMA += (f"CREATE TRIGGER IF NOT EXISTS github_{_table}_deleted AFTER DELETE ON {_table} BEGIN\n"
               f"  UPDATE github_items SET local_id=0 WHERE local_id=OLD.id AND kind IN ({_kinds}); END;\n")


_db_write = threading.Lock()
_db_ready = False


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _Conn(sqlite3.Connection):
    """Connexion fermée à la sortie du bloc « with » (sqlite3 ne fait que valider la transaction)."""

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def db():
    global _db_ready
    if not _db_ready:
        os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA_DIR, "gitwebsyno.db"), timeout=15, factory=_Conn)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    if not _db_ready:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        # Migrations des bases créées par une version précédente.
        if "maintainer" not in {r[1] for r in con.execute("PRAGMA table_info(team_members)")}:
            con.execute("ALTER TABLE team_members ADD COLUMN maintainer INTEGER NOT NULL DEFAULT 0")
            con.commit()
        cols = {r[1] for r in con.execute("PRAGMA table_info(issue_events)")}
        if "parent_id" not in cols:
            con.execute("ALTER TABLE issue_events ADD COLUMN parent_id INTEGER")
        if "edited" not in cols:
            con.execute("ALTER TABLE issue_events ADD COLUMN edited TEXT")
        if "deleted" not in cols:
            con.execute("ALTER TABLE issue_events ADD COLUMN deleted TEXT")
        icols = {r[1] for r in con.execute("PRAGMA table_info(issues)")}
        if "milestone" not in icols:
            con.execute("ALTER TABLE issues ADD COLUMN milestone TEXT NOT NULL DEFAULT ''")
        if "private" not in icols:
            con.execute("ALTER TABLE issues ADD COLUMN private INTEGER NOT NULL DEFAULT 0")
        if "status" not in icols:
            # Colonne du tableau : "" = À faire, "doing" = En cours (une demande fermée est dans « Fait »).
            con.execute("ALTER TABLE issues ADD COLUMN status TEXT NOT NULL DEFAULT ''")
        if "parent_id" not in icols:  # sous-tâches et temps estimé (minutes)
            con.execute("ALTER TABLE issues ADD COLUMN parent_id INTEGER REFERENCES issues(id) ON DELETE SET NULL")
            con.execute("ALTER TABLE issues ADD COLUMN estimate INTEGER NOT NULL DEFAULT 0")
        con.execute("CREATE INDEX IF NOT EXISTS issues_parent ON issues(parent_id)")
        if "expires" not in {r[1] for r in con.execute("PRAGMA table_info(tokens)")}:
            # Date d'expiration d'un jeton d'accès (NULL : jamais).
            con.execute("ALTER TABLE tokens ADD COLUMN expires TEXT")
        if "notify" not in {r[1] for r in con.execute("PRAGMA table_info(users)")}:
            con.execute("ALTER TABLE users ADD COLUMN notify INTEGER NOT NULL DEFAULT 1")
        if "lang" not in {r[1] for r in con.execute("PRAGMA table_info(users)")}:
            # Langue de l'interface : "" = celle du navigateur, sinon "fr" ou "en".
            con.execute("ALTER TABLE users ADD COLUMN lang TEXT NOT NULL DEFAULT ''")
        if "browser_lang" not in {r[1] for r in con.execute("PRAGMA table_info(users)")}:
            # Dernière langue de navigateur vue : langue des e-mails quand le compte suit son navigateur.
            con.execute("ALTER TABLE users ADD COLUMN browser_lang TEXT NOT NULL DEFAULT ''")
            # Comptes créés quand l'interface n'existait qu'en français : e-mails en français jusqu'à leur prochaine visite.
            con.execute("UPDATE users SET browser_lang='fr'")
        ucols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
        if "totp_secret" not in ucols:  # double authentification (2026.12.20.32)
            con.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT NOT NULL DEFAULT ''")
            con.execute("ALTER TABLE users ADD COLUMN totp_recovery TEXT NOT NULL DEFAULT ''")
            con.execute("ALTER TABLE users ADD COLUMN totp_last INTEGER NOT NULL DEFAULT 0")
        if "status_token" not in {r[1] for r in con.execute("PRAGMA table_info(mirrors)")}:
            # État de la CI publié sur GitHub : jeton du miroir entrant et résultat du dernier envoi.
            con.execute("ALTER TABLE mirrors ADD COLUMN status_token TEXT NOT NULL DEFAULT ''")
            con.execute("ALTER TABLE mirrors ADD COLUMN status_time TEXT")
            con.execute("ALTER TABLE mirrors ADD COLUMN status_error TEXT NOT NULL DEFAULT ''")
        if "published" not in {r[1] for r in con.execute("PRAGMA table_info(ci_runs)")}:
            con.execute("ALTER TABLE ci_runs ADD COLUMN published TEXT NOT NULL DEFAULT ''")
        if "planned" not in {r[1] for r in con.execute("PRAGMA table_info(ci_runs)")}:
            # Tâches planifiées d'une exécution (liste JSON) ; vide pour un push.
            con.execute("ALTER TABLE ci_runs ADD COLUMN planned TEXT NOT NULL DEFAULT ''")
        if "secrets" not in {r[1] for r in con.execute("PRAGMA table_info(ci_jobs)")}:
            con.execute("ALTER TABLE ci_jobs ADD COLUMN secrets INTEGER NOT NULL DEFAULT 0")
        if "kind" not in {r[1] for r in con.execute("PRAGMA table_info(issue_templates)")}:
            # "issue" : modèle de demande ; "pull" : modèle de pull request.
            con.execute("ALTER TABLE issue_templates ADD COLUMN kind TEXT NOT NULL DEFAULT 'issue'")
        # Rôles GitLab (2026.12.20.25) : Lecture et Demandes → Rapporteur, Écriture → Développeur ; Propriétaire inchangé.
        for table in ("repo_users", "repo_teams", "org_members", "teams"):
            con.execute(f"UPDATE {table} SET role=CASE role WHEN 'write' THEN 'developer' ELSE 'reporter' END "
                        "WHERE role IN ('read','issues','write')")
        con.commit()
        _db_ready = True
    return con


def kv_get(k, default=""):
    with db() as con:
        r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(k, v):
    with _db_write, db() as con:
        con.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


_public = {"url": None}


def public_url():
    if PUBLIC_URL:
        return PUBLIC_URL
    if _public["url"] is None:
        _public["url"] = kv_get("public_url")
    return _public["url"] or HOOK_URL


def remember_host(host):
    """Mémorise l'adresse utilisée dans le navigateur, pour les liens affichés au push."""
    if PUBLIC_URL or not host or host.split(":")[0] in ("localhost", "127.0.0.1", "[::1]"):
        return
    if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", host):
        return
    u = "http://" + host
    if _public["url"] != u:
        _public["url"] = u
        kv_set("public_url", u)


def sha256(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def hook_secret():
    s = kv_get("hook_secret")
    if not s:
        s = secrets.token_hex(20)
        kv_set("hook_secret", s)
    return s


def write_hook_secret_file():
    p = os.path.join(DATA_DIR, "hook-secret")
    try:
        with open(p, "w", encoding="ascii") as fh:
            fh.write(hook_secret() + "\n")
        os.chmod(p, 0o600)
    except OSError:
        pass
