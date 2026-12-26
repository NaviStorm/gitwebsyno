"""Lecture de .gitwebsyno/ci.ini : les tâches de CI d'un commit.

    [compiler]
    machine  = linux
    script   = make all
    fichiers = build/novaos.img

    [tester]
    après    = compiler
    machine  = linux
    délai    = 20
    script   =
        ./tests/qemu.sh
        ./tests/autres.sh

Une section par tâche. Une valeur sur plusieurs lignes s'écrit en retrait, l'indentation relative est gardée.
Clés (accents et majuscules facultatifs, équivalent anglais accepté) :
  script              commandes, lancées par « sh -e » (obligatoire)
  machine / runner    nas (défaut : dans le conteneur gitwebsyno), linux, macos, ou toute étiquette d'un exécuteur
  après / after       tâches à réussir avant celle-ci ; leurs fichiers sont remis en place dans la copie du code
  fichiers / files    fichiers à garder : chemins ou motifs (*, **, ?), un dossier compte en entier
  délai / timeout     minutes, dans la limite réglée par l'administrateur
"""
import re
import textwrap
import unicodedata

from .i18n import T

MAX_JOBS = 30
KEYS = {"script": "script", "machine": "machine", "runner": "machine", "apres": "after", "after": "after", "needs": "after",
        "fichiers": "files", "files": "files", "artifacts": "files", "delai": "timeout", "timeout": "timeout"}
LABEL_ALIASES = {"mac": "macos", "darwin": "macos", "osx": "macos", "aarch64": "arm64", "amd64": "x86_64"}
LABEL_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}")
JOB_RE = re.compile(r"\w[\w .-]{0,39}")
NAS = "nas"


class ConfigError(Exception):
    pass


def _plain(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c)).strip().lower()


def labels(text):
    """« Linux, arm64 » → ["linux", "arm64"] ; ValueError si une étiquette est invalide."""
    out = []
    for w in re.split(r"[\s,]+", (text or "").strip().lower()):
        w = LABEL_ALIASES.get(w, w)
        if not w or w in out:
            continue
        if not LABEL_RE.fullmatch(w):
            raise ValueError(w)
        out.append(w)
    return out


def _sections(text):
    """[(nom de la section, {clé: (valeur, n° de ligne)})]"""
    out, cur, key = [], None, None
    for n, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        if not line.strip():
            if key:
                cur[key][0].append("")
            continue
        if line[0] in " \t":
            if not key:
                raise ConfigError(T("ligne {n} : ligne en retrait sans clé au-dessus.", n=n))
            cur[key][0].append(line)
            continue
        if line[0] in "#;":
            continue
        m = re.fullmatch(r"\[(.+)\]\s*", line)
        if m:
            name = " ".join(m.group(1).split())
            if not JOB_RE.fullmatch(name):
                raise ConfigError(T("ligne {n} : nom de tâche invalide « {name} ».", n=n, name=name))
            if any(s[0] == name for s in out):
                raise ConfigError(T("ligne {n} : la tâche « {name} » est écrite deux fois.", n=n, name=name))
            cur, key = {}, None
            out.append((name, cur))
            continue
        k, eq, v = line.partition("=")
        key = KEYS.get(_plain(k))
        if not eq or not key:
            raise ConfigError(T("ligne {n} : clé inconnue « {key} » (script, machine, après, fichiers, délai).", n=n, key=k.strip()[:40]))
        if cur is None:
            raise ConfigError(T("ligne {n} : commencez par un nom de tâche entre crochets, par exemple [compiler].", n=n))
        if key in cur:
            raise ConfigError(T("ligne {n} : clé « {key} » écrite deux fois.", n=n, key=k.strip()))
        cur[key] = ([v.strip()], n)
    return out


def _value(cur, key):
    lines = cur.get(key, ([""], 0))[0]
    return (lines[0] + "\n" + textwrap.dedent("\n".join(lines[1:]))).strip("\n")


def _items(text):
    return [w.strip() for w in re.split(r"[,\n]", text) if w.strip()]


def parse(text, max_timeout):
    """[{name, machine, script, after, files, timeout}] dans l'ordre du fichier, ou ConfigError."""
    jobs = []
    for name, cur in _sections(text):
        def bad(msg, name=name):
            return ConfigError(T("tâche « {name} » : {msg}", name=name, msg=msg))
        script = _value(cur, "script")
        if not script.strip():
            raise bad(T("il manque « script »."))
        try:
            machine = labels(_value(cur, "machine")) or [NAS]
        except ValueError as ex:
            raise bad(T("machine invalide « {name} ».", name=ex)) from None
        if NAS in machine and len(machine) > 1:
            raise bad(T("« nas » s'emploie seul."))
        files = []
        for p in _items(_value(cur, "files")):
            p = re.sub(r"^(\./+)+", "", p).rstrip("/")
            if not p or p.startswith("/") or ".." in p.split("/"):
                raise bad(T("les fichiers se donnent par un chemin relatif au dépôt, sans « .. »."))
            files.append(p)
        t = _value(cur, "timeout").strip()
        if t and not (t.isdigit() and int(t) > 0):
            raise bad(T("« délai » est un nombre de minutes."))
        jobs.append({"name": name, "machine": machine, "script": script + "\n", "files": files,
                     "after": list(dict.fromkeys(" ".join(a.split()) for a in _items(_value(cur, "after")))),
                     "timeout": min(int(t), max_timeout) if t else max_timeout})
    if not jobs:
        raise ConfigError(T("aucune tâche."))
    if len(jobs) > MAX_JOBS:
        raise ConfigError(T("{n} tâches au plus.", n=MAX_JOBS))
    names = {j["name"] for j in jobs}
    for j in jobs:
        for a in j["after"]:
            if a not in names:
                raise ConfigError(T("tâche « {name} » : {msg}", name=j["name"], msg=T("« après » cite une tâche inconnue : « {name} ».", name=a)))
    done, left = set(), jobs
    while left:
        ready = [j for j in left if set(j["after"]) <= done]
        if not ready:
            raise ConfigError(T("ces tâches s'attendent l'une l'autre : {names}.", names=", ".join(j["name"] for j in left)))
        done |= {j["name"] for j in ready}
        left = [j for j in left if j["name"] not in done]
    return jobs
