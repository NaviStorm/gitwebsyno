"""Fichiers de dépendances d'un dépôt : lesquels sont lus, et les paquets (écosystème, nom, version exacte) qu'ils fixent.

Seules les versions exactes comptent : fichiers de verrouillage, « paquet==1.2.3 » de requirements.txt, go.mod. Les paquets
qui viennent d'un dossier local ou d'un dépôt git sont laissés de côté : ils ne sont pas publiés, et leur nom ne doit pas
sortir du serveur. Les écosystèmes portent les noms d'OSV (PyPI, npm, crates.io…).
"""
import fnmatch
import json
import re
import tomllib

from .gitrepo import git

MAX_FILES = 200
MAX_SIZE = 20_000_000
SKIP_DIRS = {"node_modules", "vendor", "site-packages", ".venv", "venv"}
NAME_OK = re.compile(r"[@\w][\w.@/:+~-]{0,213}", re.A)
VERSION_OK = re.compile(r"\w[\w.+!~-]{0,99}", re.A)


def _pypi(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirements(text):
    found, loose = [], 0
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        m = re.match(r"([A-Za-z0-9][\w.-]*)\s*(?:\[[^\]]*\])?\s*(.*)", line, re.A)
        if not m or m[2].startswith("@") or re.match(r"[/\\:]", m[2]):  # option, adresse ou chemin
            continue
        v = re.match(r"\(?={2,3}\s*([^\s;,)*]+)\)?\s*(?:;|--|$)", m[2])
        if v:
            found.append(("PyPI", m[1], v[1]))
        else:
            loose += 1
    return found, loose


def _toml_lock(eco):
    """poetry.lock, uv.lock, pdm.lock et Cargo.lock : une table [[package]] par paquet."""
    def read(text):
        found = []
        for p in tomllib.loads(text).get("package", []):
            src = p.get("source")
            if eco == "crates.io":
                local = not str(src or "").startswith(("registry+", "sparse+"))
            else:
                local = isinstance(src, dict) and (src.get("type") in ("directory", "file", "git", "url")
                                                   or src.keys() & {"editable", "virtual", "directory", "path", "git", "url"})
                local = local or p.keys() & {"path", "git", "url", "editable"}
            if not local:
                found.append((eco, p.get("name"), p.get("version")))
        return found, 0
    return read


def _pipfile(text):
    data, found, loose = json.loads(text), [], 0
    for section in ("default", "develop"):
        for name, p in data.get(section, {}).items():
            v = p.get("version", "")
            if v.startswith("=="):
                found.append(("PyPI", name, v.lstrip("=")))
            elif not p.keys() & {"git", "path", "file"}:
                loose += 1
    return found, loose


def _npm_lock(text):
    data, found = json.loads(text), []

    def add(name, p):
        v, src = p.get("version", ""), str(p.get("resolved", ""))
        alias = re.fullmatch(r"npm:(@?[^@]+)@(.+)", v)
        if alias:
            name, v = alias.groups()
        if not p.get("link") and not src.startswith(("git", "file:")):
            found.append(("npm", name, v))

    def walk(deps):  # versions 5 et 6 de npm : dépendances imbriquées
        for name, p in deps.items():
            add(name, p)
            walk(p.get("dependencies", {}))

    if "packages" in data:
        for path, p in data["packages"].items():
            _, inside, name = path.rpartition("node_modules/")
            if inside:
                add(p.get("name") or name, p)
    else:
        walk(data.get("dependencies", {}))
    return found, 0


def _yarn(text):
    found, name = [], None
    for line in text.splitlines():
        if line and not line[0].isspace() and line[0] != "#":
            name = None
            m = re.match(r'"?(@?[^@"\s]+)@([^",:]*(?::[^",]*)?)', line)
            if m:
                alias = re.match(r"npm:(@?[^@]+)@", m[2])
                if not re.match(r"(?:workspace|link|portal|file|git\S*|https?|ssh):|\.{0,2}/|[\w.-]+/[\w.-]+(?:#|$)", m[2]):
                    name = alias[1] if alias else m[1]
        elif name:
            m = re.match(r'  version:? "?([^"\s]+)"?\s*$', line)
            if m:
                found.append(("npm", name, m[1]))
                name = None
    return found, 0


def _pnpm(text):
    found, inside = [], False
    for line in text.splitlines():
        if line and not line[0].isspace():
            inside = line.startswith("packages:")
        elif inside:
            # « /a/1.2.3 », « /@b/a@1.2.3(c@4) » ou « '@b/a@1.2.3' » selon la version de pnpm
            m = re.match(r"  ['\"]?/?(@[^/@\s]+/[^/@\s]+|[^/@\s'\"]+)[/@](\d[^\s:'\"(_]*)", line)
            if m:
                found.append(("npm", m[1], m[2]))
    return found, 0


def _go_mod(text):
    found, replaced, block = [], {}, ""
    for line in text.splitlines():
        line = line.split("//")[0].strip()
        if block and line == ")":
            block = ""
            continue
        m = re.match(r"(\w+)\s*\($", line)
        if m:
            block = m[1]
            continue
        word, _, rest = (block, "", line) if block else line.partition(" ")
        parts = [p.strip('"`') for p in rest.split()]
        if word == "require" and len(parts) == 2:
            found.append(tuple(parts))
        elif word == "replace" and "=>" in parts:
            i = parts.index("=>")
            replaced[tuple(parts[:i])] = parts[i + 1:]
    out = []
    for name, v in found:
        new = replaced.get((name, v)) or replaced.get((name,))
        if new:
            if len(new) != 2:  # dossier local
                continue
            name, v = new
        out.append(("Go", name, v.removeprefix("v").removesuffix("+incompatible")))
    return out, 0


def _composer(text):
    data = json.loads(text)
    return [("Packagist", p.get("name"), str(p.get("version", "")).removeprefix("v"))
            for k in ("packages", "packages-dev") for p in data.get(k) or []
            if (p.get("dist") or {}).get("type") != "path" and not str(p.get("version", "")).startswith("dev-")], 0


def _gemfile(text):
    found, section = [], ""
    for line in text.splitlines():
        if line and not line[0].isspace():
            section = line.strip()
        m = re.match(r"    (\S+) \(([^)\s]+)\)$", line)
        if m and section == "GEM":
            found.append(("RubyGems", m[1], re.sub(r"-(?=[a-z]).*", "", m[2])))  # 1.16.0-x86_64-linux
    return found, 0


def _gradle(text):
    return [("Maven", f"{m[1]}:{m[2]}", m[3]) for m in re.finditer(r"^([\w.-]+):([\w.-]+):([^=\s:]+)=", text, re.M)], 0


def _nuget(text):
    return [("NuGet", name, p.get("resolved")) for deps in json.loads(text).get("dependencies", {}).values()
            for name, p in deps.items() if p.get("type") != "Project"], 0


READERS = {
    "poetry.lock": _toml_lock("PyPI"), "uv.lock": _toml_lock("PyPI"), "pdm.lock": _toml_lock("PyPI"), "Pipfile.lock": _pipfile,
    "package-lock.json": _npm_lock, "npm-shrinkwrap.json": _npm_lock, "yarn.lock": _yarn, "pnpm-lock.yaml": _pnpm,
    "Cargo.lock": _toml_lock("crates.io"), "go.mod": _go_mod, "composer.lock": _composer, "Gemfile.lock": _gemfile,
    "gradle.lockfile": _gradle, "packages.lock.json": _nuget}
# Sans son fichier de verrouillage, un de ces fichiers ne donne pas les versions installées : la page le signale.
NEED_LOCK = {
    "package.json": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"), "Pipfile": ("Pipfile.lock",),
    "Cargo.toml": ("Cargo.lock",), "composer.json": ("composer.lock",), "Gemfile": ("Gemfile.lock",)}


def reader(path):
    """Fonction qui lit ce fichier, ou None."""
    parts = path.split("/")
    if SKIP_DIRS.intersection(parts[:-1]):
        return None
    base = parts[-1]
    if fnmatch.fnmatchcase(base, "*requirements*.txt") or base.endswith(".txt") and parts[-2:-1] == ["requirements"]:
        return _requirements
    return READERS.get(base)


def parse(path, text):
    """(paquets {(écosystème, nom, version)}, nombre de dépendances sans version exacte). ValueError si le fichier est illisible."""
    try:
        found, loose = reader(path)(text)
    except (AttributeError, KeyError, TypeError, RecursionError) as ex:  # JSON ou TOML valide, mais d'une autre forme
        raise ValueError(str(ex)) from ex
    out = set()
    for eco, name, version in found:
        if isinstance(name, str) and isinstance(version, str) and NAME_OK.fullmatch(name) and VERSION_OK.fullmatch(version):
            out.add((eco, _pypi(name) if eco == "PyPI" else name, version))
        else:
            loose += 1
    return out, loose


def listing(repo, sha):
    """Fichiers de dépendances du commit : ([(chemin, objet git, taille)], [fichiers sans verrouillage])."""
    files, bare = [], []
    for rec in git(repo, "ls-tree", "-r", "-z", "-l", sha).split("\0"):
        meta, _, path = rec.partition("\t")
        parts = meta.split()
        if len(parts) != 4 or parts[1] != "blob" or parts[0] == "120000":
            continue
        if reader(path):
            files.append((path, parts[2], int(parts[3])))
        elif path.rsplit("/", 1)[-1] in NEED_LOCK and not SKIP_DIRS.intersection(path.split("/")[:-1]):
            bare.append(path)
    have = {f[0] for f in files}

    def locked(path):  # le verrou peut être plus haut (espaces de travail)
        folder, _, base = path.rpartition("/")
        while True:
            if any((folder + "/" if folder else "") + lock in have for lock in NEED_LOCK[base]):
                return True
            if not folder:
                return False
            folder = folder.rpartition("/")[0]
    return files, [p for p in bare if not locked(p)]


def read(repo, files):
    """({(écosystème, nom, version): [chemins]}, [{path, count, loose, error}])."""
    packages, report = {}, []
    for i, (path, blob, size) in enumerate(files):
        row = {"path": path, "count": 0, "loose": 0, "error": ""}
        report.append(row)
        if i >= MAX_FILES or size > MAX_SIZE:
            row["error"] = "size" if size > MAX_SIZE else "many"
            continue
        try:
            found, row["loose"] = parse(path, git(repo, "cat-file", "blob", blob).removeprefix("\ufeff"))
        except ValueError:
            row["error"] = "format"
            continue
        row["count"] = len(found)
        for p in found:
            packages.setdefault(p, []).append(path)
    return packages, report
