"""Détection de secrets : au push (hook pre-receive), dans l'éditeur du navigateur et dans l'historique.

Deux niveaux :
- « block » : secret quasi certain (format reconnaissable, mot de passe dans une URL, valeur d'aspect aléatoire
  dans un fichier de configuration). Le push ou l'enregistrement est refusé.
- « warn » : cas douteux (password = "soleil"). Simple avertissement.

Au push, seules les lignes ajoutées par les commits nouveaux sont analysées, commit par commit : un secret ajouté
puis effacé reste dans l'historique. Un secret n'est jamais affiché ni enregistré en entier (voir mask).
Exceptions : `git push -o secret.allow` (tracé dans le journal) et le fichier .gitwebsyno-secrets (chemins ignorés).
"""
import fnmatch
import math
import os
import re
import subprocess
import threading
import time
import traceback

from .i18n import T
from .config import e, GIT_ENV
from .db import _db_write, db
from .gitrepo import git, repo_from_path

IGNORE_FILE = ".gitwebsyno-secrets"
ALLOW_OPTION = "secret.allow"
PUSH_TIMEOUT = 100          # secondes ; le hook attend un peu plus (curl -m 120)
MAX_FINDINGS = 500
MAX_LINE = 200_000          # au-delà : fin de ligne ignorée
MAX_HEURISTIC_LINE = 2_000  # au-delà (fichier minifié) : seuls les formats reconnaissables sont cherchés
MANY_REFS = 20              # au-delà : analyse groupée
SHOWN = 20                  # résultats affichés au push


# --------------------------------------------------------------------------- formats reconnaissables

# (groupe, libellé, expression)
TOKENS = (
    ("github", "jeton GitHub", r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,}"),
    ("gitlab", "jeton GitLab", r"gl(?:pat|dt|rt|ptt|cbt|soat)-[A-Za-z0-9_-]{20,}"),
    ("aws", "clé d'accès AWS", r"(?:AKIA|ASIA)[A-Z2-7]{16}(?![A-Za-z0-9])"),
    ("slack", "jeton Slack", r"xox[abeoprs]-[A-Za-z0-9-]{20,}|xapp-[A-Za-z0-9-]{20,}"),
    ("slackhook", "webhook Slack", r"hooks\.slack\.com/services/T[A-Za-z0-9]+/B[A-Za-z0-9]+/[A-Za-z0-9]{20,}"),
    ("stripe", "clé Stripe", r"[sr]k_live_[A-Za-z0-9]{20,}"),
    ("gws", "jeton gitwebsyno", r"gws_[A-Za-z0-9_-]{40}(?![A-Za-z0-9_-])"),
    ("ai", "clé d'API", r"sk-(?:ant|proj)-[A-Za-z0-9_-]{32,}"),
    ("npm", "jeton npm", r"npm_[A-Za-z0-9]{36}(?![A-Za-z0-9])"),
    ("pypi", "jeton PyPI", r"pypi-AgE[A-Za-z0-9_-]{50,}"),
)
TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])(?:" + "|".join(f"(?P<{k}>{rx})" for k, _, rx in TOKENS) + ")")
TOKEN_LABEL = {k: label for k, label, _ in TOKENS}

KEY_LABEL = "clé privée"
KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]+ ){0,2}PRIVATE KEY(?: BLOCK)?-----(.*)")
KEY_BODY = re.compile(r"[A-Za-z0-9+/=]{40,}")
KEY_WAIT = 8                # lignes examinées après l'en-tête (Proc-Type, DEK-Info, Version…)


# --------------------------------------------------------------------------- mots de passe

URL_LABEL = "mot de passe dans une URL"
PW_LABEL = "mot de passe"
SECRET_LABEL = "clé ou jeton"
URL_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]{1,20}://([^\s:/@'\"<>`]{0,100}):([^\s/@'\"<>`]{1,200})@([^\s/:'\"<>?#`]+)")
NAME = (r"(?:(?P<pw>password|passwd|passphrase|pwd|mot_?de_?passe|(?-i:(?<![A-Za-z])mdp|(?<![A-Za-z])MDP|Mdp)"
        r"|(?-i:(?<![A-Za-z])pass|(?<![A-Za-z])PASS|(?<=[a-z])Pass))"
        r"|secret|secret_?key|api_?key|access_?key|private_?key|token)(?:_?\d+)?")
ASSIGN = NAME + r"[\"'\]]{0,3}\s*(?::\s*(?:str|string)\s*=|=>|:=|=|:)\s*"
QUOTED_RE = re.compile(ASSIGN + r"[rbuf]{0,2}(?P<q>[\"'`])(?P<v>(?:(?!(?P=q)).){1,300})(?P=q)", re.I)
BARE_RE = re.compile(ASSIGN + r"(?P<v>[^\s\"'`]\S{0,300})", re.I)

CONFIG_EXT = {".env", ".yml", ".yaml", ".ini", ".conf", ".cfg", ".cnf", ".config", ".properties", ".toml", ".tfvars", ".json"}
CONFIG_NAMES = {".npmrc", ".pypirc", ".my.cnf", "credentials", "dockerfile"}
SAMPLE_EXT = (".example", ".exemple", ".sample", ".template", ".modele", ".dist", ".tpl")
DOC_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc", ".html", ".htm"}
TEST_DIRS = {"test", "tests", "spec", "specs", "fixtures", "__tests__", "testdata", "examples", "exemples"}
LOCAL_HOSTS = re.compile(r"(?:localhost|127\.|0\.0\.0\.0|\[::1|host$|hostname$|serveur$|server$|example\b|.*\.example\b|.*\bexample\.(?:com|org|net)$)", re.I)

WORDS = {"changeme", "change-me", "change_me", "changeit", "password", "passwd", "passphrase", "pass", "pwd", "motdepasse",
         "mot_de_passe", "mdp", "secret", "token", "example", "exemple", "test", "dummy", "placeholder", "todo", "none", "null",
         "nil", "true", "false", "undefined", "string", "str", "text", "bool", "int", "required", "optional", "hidden",
         "redacted", "passwort", "contraseña", "foo", "bar", "foobar", "user", "username"}
PLACEHOLDER = re.compile(
    r"^\$\w+$|\$\{|\$\(|\{\{|<[^>]*>?|%\(|^%\w|%s|\{[^{}]*\}|^(?:os\.|process\.|env\.|getenv|!)|ENC\[|\.\.\.|…"
    r"|^\$(?:2[abxy]?|5|6|y|argon2\w*|pbkdf2[\w-]*)\$|^(?:sha\d+|md5|ssh-\w+)[:\s-]"      # empreintes, clés publiques
    r"|^(?:your|votre|ton|my|mon|ma)[-_ ]|example|exemple|change.?me|placeholder|^(?:https?|file):|^[~.]{0,2}/", re.I)
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.I)


def _entropy(v):
    n = len(v)
    return -sum(c / n * math.log2(c / n) for c in (v.count(x) for x in set(v)))


def is_random(v):
    """La valeur ressemble-t-elle à un secret généré (x9$Kq2!vLp) plutôt qu'à un mot (soleil, app-db) ?"""
    if UUID.match(v):
        return True
    if len(v) < 8 or len(set(v)) < 6:
        return False
    digit, letter = any(c.isdigit() for c in v), any(c.isalpha() for c in v)
    classes = (any(c.islower() for c in v) + any(c.isupper() for c in v) + digit
               + any(not c.isalnum() and c not in "-_. " for c in v))
    if classes >= 3:
        return True
    return len(v) >= 20 and digit and letter and sum(v.count(c) for c in "-_.") <= 2 and _entropy(v) >= 3.3


def is_placeholder(v):
    return len(v) < 4 or len(set(v)) < 3 or v.lower().strip("-_.") in WORDS or bool(PLACEHOLDER.search(v))


def mask(v):
    """Extrait affichable : jamais la valeur entière."""
    if len(v) >= 20:
        return f"{v[:4]}…{v[-4:]}"
    return f"{v[:2]}…" if len(v) >= 8 else "…"


def _kind(path):
    """(type, exemple) : type « config », « doc » ou « code » ; exemple : modèle ou dossier de tests."""
    parts = path.lower().split("/")
    base = parts[-1]
    sample = any(p in TEST_DIRS for p in parts[:-1])
    for ext in SAMPLE_EXT:
        if base.endswith(ext):
            base, sample = base[:-len(ext)], True
    ext = os.path.splitext(base)[1]
    if base == ".env" or base.startswith((".env.", "dockerfile")) or ext in CONFIG_EXT or base in CONFIG_NAMES:
        return "config", sample
    return ("doc" if ext in DOC_EXT else "code"), sample


def scan_line(kind, sample, text):
    """Secrets d'une ligne : [(niveau, libellé, valeur)]."""
    text = text[:MAX_LINE]
    out = []
    for m in TOKEN_RE.finditer(text):
        v = m.group()
        if len(set(v)) < 12 or "EXAMPLE" in v:
            continue
        if m.lastgroup == "gws" and not (any(c.isdigit() for c in v[4:]) and any(c.isupper() for c in v)):
            continue  # identifiant du genre gws_nom_de_fonction
        out.append(("block", TOKEN_LABEL[m.lastgroup], v))
    if len(text) > MAX_HEURISTIC_LINE:
        return out
    seen = "\n".join(v for _, _, v in out)

    def add(level, label, v):
        nonlocal seen
        if v not in seen and not any(o[2] in v for o in out):
            out.append((level, label, v))
            seen += "\n" + v

    if "://" in text:
        for m in URL_RE.finditer(text):
            user, v, host = m.groups()
            if is_placeholder(v) or PLACEHOLDER.search(host):
                continue
            sure = is_random(v) if kind == "doc" else v != user
            add("block" if sure and not sample and not LOCAL_HOSTS.match(host) else "warn", URL_LABEL, v)
    found = list(QUOTED_RE.finditer(text))
    if kind == "config" or not found and re.match(r"\s*(?:export\s+)?\w+=", text):
        found += BARE_RE.finditer(text)
    for m in found:
        v = m.group("v")
        if not m.groupdict().get("q"):
            v = v.rstrip("\"',;")
        if is_placeholder(v):
            continue
        rnd = is_random(v)
        if any(c.isspace() for c in v) and not (rnd and kind == "config"):
            continue  # libellé (« password »: « Mot de passe invalide »)
        if not rnd and (not m.group("pw") or kind == "doc"
                        or re.search(r"pass|pwd|secret|token", v, re.I)):
            continue
        add("block" if rnd and kind == "config" and not sample else "warn", PW_LABEL if m.group("pw") else SECRET_LABEL, v)
    return out


# --------------------------------------------------------------------------- fichiers ignorés

def parse_ignore(text):
    return [p for p in (line.strip() for line in text.splitlines()) if p and not p.startswith("#")]


def ignore_patterns(repo, sha, env=None):
    if not sha:
        return []
    return parse_ignore(git(repo, "cat-file", "blob", f"{sha}:{IGNORE_FILE}", check=False, env=env))


def ignored(path, patterns):
    """tests/ : tout le dossier ; *.pem : nom de fichier, où qu'il soit ; docs/*.md : chemin depuis la racine."""
    for p in patterns:
        p = p.lstrip("/")
        if p.endswith("/"):
            if path.startswith(p) or fnmatch.fnmatchcase(path, p + "*"):
                return True
        elif fnmatch.fnmatchcase(path, p) or "/" not in p and fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], p):
            return True
    return False


# --------------------------------------------------------------------------- analyse

class _Scanner:
    """Reçoit les lignes ajoutées, dans l'ordre. Un même secret du même fichier n'est signalé qu'une fois."""

    def __init__(self, patterns=()):
        self.patterns, self.findings, self.seen = patterns, [], set()
        self.meta, self.path, self.skip, self.key = {}, "", True, None

    def file(self, path):
        self.path, self.key = path, None
        self.skip = ignored(path, self.patterns)
        self.kind = _kind(path)

    def _add(self, level, label, value, line):
        k = (self.path, label, value)
        if k not in self.seen:
            self.seen.add(k)
            self.findings.append(dict(self.meta, level=level, rule=label, path=self.path, line=line, sample=mask(value)))

    def line(self, no, text):
        if self.skip:
            return
        if self.key:  # en-tête de clé privée vu : la clé suit-elle vraiment ?
            start, left = self.key
            b = KEY_BODY.search(text)
            if b:
                self._add("block", KEY_LABEL, b.group(), start)
                self.key = None
            else:
                self.key = (start, left - 1) if left > 1 else None
        if "PRIVATE KEY" in text:
            m = KEY_RE.search(text[:MAX_LINE])
            if m:
                b = KEY_BODY.search(m.group(1))
                if b:
                    self._add("block", KEY_LABEL, b.group(), no)
                else:
                    self.key = (no, KEY_WAIT)
        for level, label, value in scan_line(*self.kind, text):
            self._add(level, label, value, no)


def scan_change(path, new, old="", patterns=()):
    """Lignes de new absentes de old (édition dans le navigateur)."""
    sc = _Scanner(patterns)
    sc.file(path)
    before = set(old.replace("\r\n", "\n").split("\n"))
    for i, text in enumerate(new.replace("\r\n", "\n").split("\n"), 1):
        if text not in before:
            sc.line(i, text)
    return sc.findings


HUNK = re.compile(rb"@@+ .*?\+(\d+)(?:,\d+)? @@+")


def _diff_path(raw):
    s = raw.decode("utf-8", "replace").rstrip("\t\r")
    if s.startswith('"') and s.endswith('"'):
        s = re.sub(r"\\(.)", r"\1", s[1:-1])
    return s[2:] if s.startswith("b/") else s


def scan_commits(repo, revs, patterns=(), env=None, timeout=None, limit=MAX_FINDINGS):
    """Analyse les lignes ajoutées par chaque commit de revs (arguments de git log).
    Renvoie (résultats, nombre de commits, complet)."""
    cmd = ["git", "--git-dir", repo, "-c", "core.bigFileThreshold=20m",
           "-c", "attr.tree=4b825dc642cb6eb9a060e54bf8d69288fbee4904",  # arbre vide : « *.pem binary » ne cache rien
           "log", "--format=%x01%H%x1f%an%x1f%aI", "-p", "--cc", "-U0", "-M", "--no-color", "--no-ext-diff", "--no-textconv",
           "--src-prefix=a/", "--dst-prefix=b/", "--root", "--stdin"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         env=dict(GIT_ENV, **(env or {})))
    late = threading.Event()

    def stop():
        late.set()
        p.kill()
    timer = threading.Timer(timeout, stop) if timeout else None
    if timer:
        timer.daemon = True
        timer.start()
    sc, commits, hunk, cols, no, full = _Scanner(patterns), 0, False, 1, 0, True
    try:
        try:
            p.stdin.write(("\n".join(revs) + "\n").encode("utf-8"))
            p.stdin.close()
        except BrokenPipeError:
            pass
        for raw in p.stdout:
            raw = raw.rstrip(b"\n")
            c = raw[:1]
            if hunk and c in (b"+", b"-", b" ", b"\\"):
                if c == b"\\" or sc.skip:
                    continue
                prefix = raw[:cols]
                if b"-" in prefix:
                    continue
                if prefix == b"+" * cols:  # fusion : ligne absente de tous les parents
                    sc.line(no, raw[cols:].decode("utf-8", "replace"))
                no += 1
            elif c == b"@":
                m = HUNK.match(raw)
                hunk = bool(m)
                if m:
                    cols, no = len(raw) - len(raw.lstrip(b"@")) - 1, int(m.group(1))
                    sc.key = None
            elif c == b"\x01":
                sha, author, date = raw[1:].decode("utf-8", "replace").split("\x1f")
                sc.meta = {"sha": sha, "author": author, "date": date}
                hunk, commits = False, commits + 1
            else:
                hunk = False
                if raw.startswith(b"+++ "):
                    sc.file(_diff_path(raw[4:]))
            if len(sc.findings) >= limit:
                full = False
                break
    finally:
        if timer:
            timer.cancel()
        if not full:
            p.kill()
        p.stdout.close()
        rc = p.wait()
    return sc.findings, commits, full and not late.is_set() and rc == 0


# --------------------------------------------------------------------------- textes

def finding_text(f, commit=True):
    s = f"{f['path']}:{f['line']}  {T(f['rule'])} ({f['sample']})"
    return s + (f"  [commit {f['sha'][:7]}]" if commit and f.get("sha") else "")


def split_levels(findings):
    return [f for f in findings if f["level"] == "block"], [f for f in findings if f["level"] == "warn"]


def short_list(findings, commit=False, n=5):
    return " ; ".join(finding_text(f, commit) for f in findings[:n]) + (" ; …" if len(findings) > n else "")


def check_web(name, repo, base, path, new, old, allow, who):
    """Contrôle d'une écriture depuis le navigateur. Renvoie (secrets bloquants, avertissements) ;
    avec allow, les bloquants passent en avertissements et l'exception est tracée."""
    block, warn = split_levels(scan_change(path, new, old, ignore_patterns(repo, base)))
    if block and allow:
        log_allowed(name, who, block)
        return [], block + warn
    return block, warn


def refusal(block):
    """Message de refus d'une écriture depuis le navigateur."""
    return T("Enregistrement refusé, secret détecté : {list}", list=short_list(block))


def warning(items):
    return " " + T("Avertissement, mot de passe ou clé possible : {list}", list=short_list(items)) if items else ""


def allow_box():
    return (f'<div class="flash warn"><label><input type="checkbox" name="secret_allow" value="1"> '
            f'{e(T("Fausse alerte : enregistrer quand même (tracé dans le journal)"))}</label></div>')


def log_allowed(name, who, block):
    from .accounts import audit
    with _db_write, db() as con:
        audit(con, "a forcé l'enregistrement de {n} secret(s) détecté(s) dans {repo} : {files}", repo=name, actor=who,
              n=len(block), files=", ".join(sorted({f"{f['path']}:{f['line']}" for f in block})[:10]))


# --------------------------------------------------------------------------- API appelée par le hook pre-receive

def _quarantine_env(repo, name):
    """Les objets d'un push en cours sont dans un dossier provisoire (objects/tmp_objdir-…) que git
    n'intègre au dépôt que si le hook accepte."""
    if not name or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in (".", ".."):
        return {}
    objects = os.path.join(repo, "objects")
    q = os.path.join(objects, name)
    if not os.path.isdir(q):
        raise FileNotFoundError(q)
    return {"GIT_OBJECT_DIRECTORY": q, "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}


def api_secret_scan(form):
    """Première ligne de la réponse : « gws-ok » ou « gws-block » ; la suite est affichée par git."""
    from .prs import push_account
    name, repo = repo_from_path(form.get("path", [""])[0])
    if not repo:
        return "gws-ok\n"
    pusher = push_account(form)
    allow = any(o.split("=")[0].strip().lower() == ALLOW_OPTION for o in form.get("opt", []))
    findings, full, done, end = [], True, [], time.monotonic() + PUSH_TIMEOUT
    try:
        env = _quarantine_env(repo, form.get("quarantine", [""])[0])
        # Branches d'abord : leur fichier .gitwebsyno-secrets vaut pour leurs commits, avant celui des tags.
        updates = [p for p in (line.split() for line in form.get("refs", [""])[0].splitlines())
                   if len(p) == 3 and re.fullmatch(r"[0-9a-f]{40,64}", p[1]) and set(p[1]) != {"0"}]
        updates.sort(key=lambda p: not p[2].startswith("refs/heads/"))
        news = list(dict.fromkeys(p[1] for p in updates))
        # Un tag peut désigner un fichier ou un arbre : on ne garde que ce qui mène à un commit.
        kinds = git(repo, "cat-file", "--batch-check=%(objecttype)", env=env,
                    input="".join(n + "^{commit}\n" for n in news).encode()).splitlines() if news else []
        news = [n for n, k in zip(news, kinds) if k == "commit"]
        # Import de nombreuses références : une seule analyse, avec les exceptions de la première.
        for group in ([news] if len(news) > MANY_REFS else [[n] for n in news]):
            res, _, ok = scan_commits(repo, [*group, "--not", *done, "--all"], ignore_patterns(repo, group[0], env), env,
                                      max(1, end - time.monotonic()))
            done += group
            findings += res
            full = full and ok
    except Exception:  # noqa: BLE001 : une panne de l'analyse ne doit pas empêcher de travailler
        traceback.print_exc()
        full = False
    block, warn = split_levels(findings)
    out = []

    def listing(items):
        for f in items[:SHOWN]:
            out.append("  " + finding_text(f))
        if len(items) > SHOWN:
            out.append("  " + T("… et {n} autre(s)", n=len(items) - SHOWN))

    if block and allow:
        log_allowed(name, pusher, block)
        out.append(T("Secret détecté, accepté avec secret.allow (tracé dans le journal) :"))
        listing(block)
    elif block:
        out.append(T("Push refusé : secret détecté"))
        listing(block)
        out += ["", T("Retirez-le des commits (git commit --amend ou git rebase -i) : l'effacer dans un nouveau commit ne suffit pas."),
                T("Fausse alerte : git push -o secret.allow …, ou le fichier {file} pour ignorer des chemins.", file=IGNORE_FILE)]
    if warn:
        out.append(T("Avertissement : mot de passe ou clé possible (push non bloqué par ces lignes)"))
        listing(warn)
    if not full:
        out.append(T("Attention : la recherche de secrets est incomplète sur ce push (trop volumineux, ou erreur)."))
    head = "gws-block" if block and not allow else "gws-ok"
    return head + "\n" + ("\ngitwebsyno\n" + "\n".join("  " + x if x else "" for x in out) + "\n\n" if out else "")
