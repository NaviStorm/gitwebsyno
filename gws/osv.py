"""Client d'OSV (https://osv.dev), la base publique de failles de Google : API v1 sans clé ni compte.

Deux appels : POST /v1/querybatch donne les identifiants des failles de chaque paquet, GET /v1/vulns/{id} le détail d'une
faille. Seuls partent l'écosystème, le nom et la version des paquets : ni le nom du dépôt, ni celui des personnes.
Documentation : https://google.github.io/osv.dev/api/ ; format des failles : https://ossf.github.io/osv-schema/
"""
import json
import math
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from .config import OSV_URL, VERSION

BATCH = 1000             # paquets par appel, maximum de l'API
MAX_PAGES = 20
MAX_BODY = 40_000_000    # l'API s'arrête à 32 Mo
LEVELS = ("critical", "high", "moderate", "low", "unknown")  # du plus grave au moins grave
ID_OK = re.compile(r"[A-Za-z0-9][\w.:-]{0,99}", re.A)


class OSVError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Ne suit aucune redirection : la liste des paquets ne part que vers le serveur réglé."""

    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _call(path, body=None):
    req = urllib.request.Request(OSV_URL + path, None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": f"gitwebsyno/{VERSION}"})
    try:
        with _opener.open(req, timeout=60) as r:
            raw = r.read(MAX_BODY + 1)
        data = json.loads(raw) if len(raw) <= MAX_BODY else None
        if isinstance(data, dict):
            return data
        raise OSVError("réponse illisible")
    except urllib.error.HTTPError as ex:
        raise OSVError(f"HTTP {ex.code}") from ex
    except ValueError as ex:
        raise OSVError("réponse illisible") from ex
    except Exception as ex:  # noqa: BLE001 : réseau, DNS, TLS, coupure…
        if isinstance(ex, OSVError):
            raise
        raise OSVError(str(getattr(ex, "reason", "") or ex)[:200] or type(ex).__name__) from ex


def query(packages):
    """{paquet: {identifiant: date de modification}} pour les paquets (écosystème, nom, version) touchés."""
    out = {}
    for i in range(0, len(packages), BATCH):
        todo = [(p, None) for p in packages[i:i + BATCH]]
        for _ in range(MAX_PAGES):
            res = _call("/v1/querybatch", {"queries": [
                dict({"package": {"ecosystem": p[0], "name": p[1]}, "version": p[2]}, **({"page_token": t} if t else {})) for p, t in todo]})
            results = res.get("results")
            if not isinstance(results, list) or len(results) != len(todo):
                raise OSVError("réponse illisible")
            following = []
            for (p, _t), r in zip(todo, results):
                for v in (r or {}).get("vulns") or []:
                    if ID_OK.fullmatch(str(v.get("id"))):
                        out.setdefault(p, {})[v["id"]] = str(v.get("modified", ""))
                if (r or {}).get("next_page_token"):
                    following.append((p, r["next_page_token"]))
            todo = following
            if not todo:
                break
        else:
            raise OSVError("trop de pages de résultats")
    return out


def details(ids):
    """{identifiant: résumé de la faille (voir digest)}."""
    if not ids:
        return {}
    with ThreadPoolExecutor(6) as pool:
        return dict(zip(ids, pool.map(lambda i: digest(_call("/v1/vulns/" + quote(i, safe=""))), ids)))


# --------------------------------------------------------------------------- ce qui est gardé d'une faille

def digest(v):
    ranges = []
    for a in v.get("affected") or []:
        p = a.get("package") or {}
        for r in a.get("ranges") or []:
            if r.get("type") in ("SEMVER", "ECOSYSTEM"):
                fixed = [ev["fixed"] for ev in r.get("events") or [] if ev.get("fixed")]
                if fixed:
                    ranges.append([str(p.get("ecosystem")).split(":")[0], str(p.get("name")), fixed])
    return {"summary": " ".join(str(v.get("summary") or v.get("details") or "").split())[:300], "aliases": [str(x) for x in v.get("aliases") or []],
            "severity": severity(v), "withdrawn": bool(v.get("withdrawn")), "fixed": ranges}


def severity(v):
    if str(v.get("id")).startswith("MAL-"):  # paquet malveillant
        return "critical"
    word = str((v.get("database_specific") or {}).get("severity", "")).lower()
    word = {"medium": "moderate"}.get(word, word)
    if word in LEVELS:
        return word
    scores = [s for x in (v, *(v.get("affected") or [])) for s in x.get("severity") or []]
    best = max((cvss3(str(s.get("score"))) for s in scores if s.get("type") == "CVSS_V3"), default=0)
    return "critical" if best >= 9 else "high" if best >= 7 else "moderate" if best >= 4 else "low" if best > 0 else "unknown"


def cvss3(vector):
    """Score de base CVSS 3.x d'un vecteur (formule de la spécification de FIRST) ; 0 s'il est illisible."""
    m = dict(x.split(":", 1) for x in vector.split("/") if ":" in x)
    try:
        changed = m["S"] == "C"
        weight = {"H": 0.56, "L": 0.22, "N": 0}
        iss = 1 - (1 - weight[m["C"]]) * (1 - weight[m["I"]]) * (1 - weight[m["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if changed else 6.42 * iss
        exploit = (8.22 * {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}[m["AV"]] * {"L": 0.77, "H": 0.44}[m["AC"]]
                   * {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}[m["PR"]] * {"N": 0.85, "R": 0.62}[m["UI"]])
    except KeyError:
        return 0
    if impact <= 0:
        return 0
    n = round(min((1.08 if changed else 1) * (impact + exploit), 10) * 100000)
    return n / 100000 if n % 10000 == 0 else (math.floor(n / 10000) + 1) / 10


# --------------------------------------------------------------------------- regroupement

def version_key(v):
    """Clé de comparaison approchée, commune aux écosystèmes : les nombres, puis les préversions avant la version finale."""
    m = re.match(r"v?(?:\d+!)?(\d+(?:\.\d+)*)(.*)", v)
    if not m:
        return (), 0, v
    nums = [int(x) for x in m[1].split(".")]
    while nums and nums[-1] == 0:
        nums.pop()
    pre = re.match(r"[-._]?(?:a|b|c|rc|alpha|beta|pre|dev|canary|next|m)[-._]?\d*", m[2], re.I)
    return tuple(nums), 0 if pre else 1, m[2]


def fix_for(package, *vulns):
    """Première version corrigée au-dessus de celle installée ("" : aucune connue)."""
    eco, name, version = package
    here = version_key(version)
    for v in vulns:
        later = [f for e, n, fixed in v["fixed"] if e == eco and re.sub(r"[-_.]+", "-", n).lower() == re.sub(r"[-_.]+", "-", name).lower()
                 for f in fixed if version_key(f) > here]
        if later:
            return min(later, key=version_key)
    return ""


def group(package, ids, vulns):
    """Une même faille a souvent plusieurs fiches (GHSA-…, PYSEC-…, GO-…) : une seule alerte par faille."""
    groups = []
    for i in sorted(i for i in ids if not vulns[i]["withdrawn"]):
        names, members = {i, *vulns[i]["aliases"]}, [i]
        for g in [g for g in groups if g[0] & names]:
            groups.remove(g)
            names |= g[0]
            members += g[1]
        groups.append((names, members))
    out = []
    for names, members in groups:
        members.sort(key=lambda i: (not i.startswith("GHSA-"), i))  # les fiches de GitHub donnent la gravité
        first = members[0]
        rated = [vulns[i]["severity"] for i in members if vulns[i]["severity"] != "unknown"]
        out.append({"id": first, "ids": sorted(names), "cve": min((n for n in names if n.startswith("CVE-")), default=""),
                    "summary": next((vulns[i]["summary"] for i in members if vulns[i]["summary"]), ""),
                    "severity": rated[0] if rated else "unknown", "fixed": fix_for(package, *(vulns[i] for i in members))})
    return sorted(out, key=lambda a: (LEVELS.index(a["severity"]), a["id"]))
