"""Statistiques : page Statistiques d'un dépôt (activité, contributeurs, langages) et graphe des contributions
d'une personne (sur sa page, comme GitHub).

Tout est calculé avec git et la base, puis mis en cache (dépôt : jusqu'au prochain commit ; personne : 10 minutes).
Graphiques en SVG produits côté serveur ; survol : infobulle native ; chaque graphique a aussi sa vue en tableau.
"""
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from .i18n import T
from .config import e, url
from .db import db
from .gitrepo import default_branch, find_repos, git
from .accounts import acc, get_user, need_repo, READ
from .web import page, repo_header, avatar

MAX_COMMITS = 20000
_cache = {}

# Palette (méthode dataviz) : bleu séquentiel pour les quantités, catégorielles dans un ordre fixe.
CSS = """
.viz{--viz-empty:#ebedf0;--viz-1:#b6d5f8;--viz-2:#6aabf1;--viz-3:#2370cd;--viz-4:#0f4a96;--viz-bar:#257de0;
 --viz-c1:#257de0;--viz-c2:#f47230;--viz-c3:#00b894;--viz-c4:#f2a600;--viz-c5:#ee7fac;--viz-other:#9198a1}
@media (prefers-color-scheme:dark){.viz{--viz-empty:#212830;--viz-1:#0f4a96;--viz-2:#1b64be;--viz-3:#338ced;--viz-4:#84b9f3;
 --viz-bar:#338ced;--viz-c1:#338ced;--viz-c2:#e76624;--viz-c3:#00a888;--viz-c4:#d28e05;--viz-c5:#e24d8b;--viz-other:#656c76}}
.viz svg{display:block;max-width:100%;height:auto}.viz text{fill:var(--muted);font-size:10px}
.viz rect.c:hover,.viz rect.b:hover{stroke:var(--fg);stroke-width:1}
.viz .legend{display:flex;gap:4px;align-items:center;justify-content:flex-end;font-size:11px;color:var(--muted)}
.viz .legend i{display:inline-block;width:10px;height:10px;border-radius:2px}
.viz .tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:16px}
.viz .tile{border:1px solid var(--border);border-radius:6px;padding:12px 16px}.viz .tile b{font-size:26px;font-weight:600;display:block}
.viz .langbar{display:flex;gap:2px;height:10px;border-radius:5px;overflow:hidden;margin:4px 0 10px}
.viz .langs{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px}.viz .langs i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
.viz .hbar{height:8px;border-radius:0 4px 4px 0;background:var(--viz-bar);min-width:2px}
.viz details{margin-top:8px}.viz details summary{cursor:pointer;color:var(--muted);font-size:12px}
.viz details table{font-size:12px;margin-top:6px}.viz details td,.viz details th{padding:2px 12px 2px 0;text-align:left}
"""

LANGS = {
    "py": "Python", "js": "JavaScript", "mjs": "JavaScript", "ts": "TypeScript", "tsx": "TypeScript", "jsx": "JavaScript",
    "c": "C", "h": "C", "cc": "C++", "cpp": "C++", "hpp": "C++", "cxx": "C++", "rs": "Rust", "go": "Go",
    "java": "Java", "kt": "Kotlin", "swift": "Swift", "m": "Objective-C", "mm": "Objective-C", "rb": "Ruby",
    "php": "PHP", "cs": "C#", "sh": "Shell", "bash": "Shell", "zsh": "Shell", "html": "HTML", "htm": "HTML",
    "css": "CSS", "scss": "SCSS", "vue": "Vue", "svelte": "Svelte", "sql": "SQL", "lua": "Lua", "pl": "Perl",
    "r": "R", "dart": "Dart", "scala": "Scala", "zig": "Zig", "asm": "Assembleur", "s": "Assembleur", "S": "Assembleur",
    "md": "Markdown", "json": "JSON", "yml": "YAML", "yaml": "YAML", "toml": "TOML", "xml": "XML", "ld": "Linker script",
    "mk": "Makefile", "cmake": "CMake", "dockerfile": "Dockerfile", "makefile": "Makefile",
}
NOT_CODE = {"Markdown", "JSON", "YAML", "TOML", "XML"}


def _week_start(d):
    return d - timedelta(days=d.weekday())


def _months():
    return [T("janv."), T("févr."), T("mars"), T("avr."), T("mai"), T("juin"), T("juil."), T("août"), T("sept."),
            T("oct."), T("nov."), T("déc.")]


# --------------------------------------------------------------------------- dépôt

def repo_data(repo):
    ref = default_branch(repo)
    head = git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{ref}", check=False).strip() if ref else ""
    if not head:
        return None
    key = ("repo", repo, head)
    if key in _cache:
        return _cache[key]
    out = git(repo, "log", "--no-merges", f"-n{MAX_COMMITS}", "--format=%x1e%aN%x1f%aE%x1f%at", "--numstat", head,
              check=False)
    authors = {}
    weeks = Counter()
    total = 0
    for chunk in out.split("\x1e")[1:]:
        lines = chunk.strip("\n").split("\n")
        p = lines[0].split("\x1f")
        if len(p) != 3:
            continue
        name, mail, ts = p[0], p[1].lower(), int(p[2] or 0)
        total += 1
        a = authors.setdefault(mail or name, {"name": name, "email": mail, "commits": 0, "add": 0, "del": 0, "last": 0})
        a["commits"] += 1
        a["last"] = max(a["last"], ts)
        for ln in lines[1:]:
            parts = ln.split("\t")
            if len(parts) == 3 and parts[0].isdigit():
                a["add"] += int(parts[0])
                a["del"] += int(parts[1])
        weeks[_week_start(datetime.fromtimestamp(ts).date())] += 1
    sizes = Counter()
    for ln in git(repo, "ls-tree", "-r", "-l", head, check=False).splitlines():
        meta, _, path = ln.partition("\t")
        f = meta.split()
        if len(f) != 4 or f[1] != "blob" or not f[3].isdigit():
            continue
        base = path.rsplit("/", 1)[-1]
        ext = base.lower() if base.lower() in ("makefile", "dockerfile") else (base.rsplit(".", 1)[-1] if "." in base else "")
        lang = LANGS.get(ext) or LANGS.get(ext.lower())
        if lang:
            sizes[lang] += int(f[3])
    data = {"head": head, "ref": ref, "total": total, "truncated": total >= MAX_COMMITS,
            "authors": sorted(authors.values(), key=lambda a: -a["commits"]), "weeks": weeks, "langs": sizes}
    for k in [k for k in _cache if k[0] == "repo" and k[1] == repo]:
        del _cache[k]
    _cache[key] = data
    return data


def week_bars(weeks):
    """Commits par semaine sur 52 semaines : barres fines, une seule série."""
    today = date.today()
    start = _week_start(today) - timedelta(weeks=51)
    vals = [(start + timedelta(weeks=i), weeks.get(start + timedelta(weeks=i), 0)) for i in range(52)]
    top = max(v for _, v in vals) or 1
    w, h, pad, left = 14, 120, 18, 28
    bars, labels = [], []
    months = _months()
    for i, (d, v) in enumerate(vals):
        x = left + i * w
        bh = round(v / top * h) if v else 0
        if bh:
            r = min(3, bh)
            y = pad + h - bh
            # extrémité arrondie en haut, ancrée à la ligne de base
            bars.append(f'<path class="b" d="M{x + 1},{pad + h} V{y + r} Q{x + 1},{y} {x + 1 + r},{y} H{x + w - 3 - r} '
                        f'Q{x + w - 3},{y} {x + w - 3},{y + r} V{pad + h} Z" fill="var(--viz-bar)">'
                        f'<title>{T("Semaine du {d} : {n} commits", d=d.strftime("%d/%m/%Y"), n=v)}</title></path>')
        bars.append(f'<rect x="{x}" y="{pad}" width="{w}" height="{h}" fill="transparent">'
                    f'<title>{T("Semaine du {d} : {n} commits", d=d.strftime("%d/%m/%Y"), n=v)}</title></rect>')
        if d.day <= 7:
            labels.append(f'<text x="{x}" y="{pad + h + 14}">{months[d.month - 1]}</text>')
    axis = (f'<text x="{left - 6}" y="{pad + 4}" text-anchor="end">{top}</text>'
            f'<text x="{left - 6}" y="{pad + h}" text-anchor="end">0</text>'
            f'<line x1="{left}" x2="{left + 52 * w}" y1="{pad + h + .5}" y2="{pad + h + .5}" stroke="var(--border)"/>')
    svg = (f'<svg viewBox="0 0 {left + 52 * w + 4} {pad + h + 20}" role="img" aria-label="{T("Commits par semaine")}">'
           + axis + "".join(bars) + "".join(labels) + "</svg>")
    rows = "".join(f"<tr><td>{d.strftime('%d/%m/%Y')}</td><td>{v}</td></tr>" for d, v in vals if v)
    table = (f'<details><summary>{T("Voir en tableau")}</summary><table><tr><th>{T("Semaine du")}</th><th>Commits</th></tr>'
             f'{rows}</table></details>')
    return svg + table, sum(v for _, v in vals)


def lang_html(sizes):
    code = Counter({k: v for k, v in sizes.items() if k not in NOT_CODE}) or sizes
    total = sum(code.values())
    if not total:
        return ""
    top = code.most_common(5)
    other = total - sum(v for _, v in top)
    parts = [(k, v, f"var(--viz-c{i + 1})") for i, (k, v) in enumerate(top)]
    if other > 0:
        parts.append((T("Autres"), other, "var(--viz-other)"))
    bar = "".join(f'<span style="flex:{v};background:{c}" title="{e(k)} {v * 100 / total:.1f} %"></span>' for k, v, c in parts)
    leg = "".join(f'<span><i style="background:{c}"></i><b>{e(k)}</b> <span class="muted">{v * 100 / total:.1f} %</span></span>'
                  for k, v, c in parts)
    return f'<div class="langbar">{bar}</div><div class="langs">{leg}</div>'


def _activity(name, days=30):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with db() as con:
        q = lambda sql: con.execute(sql, (name, since)).fetchone()[0]  # noqa: E731
        return {"pr_open": q("SELECT COUNT(*) FROM prs WHERE repo=? AND created>=?"),
                "pr_merged": q("SELECT COUNT(*) FROM prs WHERE repo=? AND state='merged' AND closed_at>=?"),
                "is_open": q("SELECT COUNT(*) FROM issues WHERE repo=? AND created>=?"),
                "is_closed": q("SELECT COUNT(*) FROM issues WHERE repo=? AND state='closed' AND closed_at>=?")}


def page_stats(name, repo, q):
    need_repo(name, READ)
    hdr = repo_header(name, "code")
    d = repo_data(repo)
    if not d:
        return page(f"{T('Statistiques')} · {name}", f'<div class="box empty">{T("Ce dépôt est vide.")}</div>', hdr)
    act = _activity(name)
    bars, year = week_bars(d["weeks"])
    tiles = "".join(f'<div class="tile"><b>{v}</b><span class="muted small">{lbl}</span></div>' for v, lbl in (
        (d["total"], T("commits sur {ref}", ref=e(d["ref"]))), (len(d["authors"]), T("contributeurs")),
        (act["pr_open"], T("PR ouvertes (30 jours)")), (act["pr_merged"], T("PR fusionnées (30 jours)")),
        (act["is_open"], T("demandes ouvertes (30 jours)")), (act["is_closed"], T("demandes fermées (30 jours)"))))
    top = d["authors"][:25]
    mx = max((a["commits"] for a in top), default=1)
    rows = "".join(
        f'<tr><td class="n">{avatar(a["name"], a["email"])} <b>{e(a["name"])}</b></td>'
        f'<td style="width:40%"><div class="hbar" style="width:{a["commits"] * 100 / mx:.1f}%" title="{a["commits"]} commits"></div></td>'
        f'<td class="right">{a["commits"]}</td><td class="right small"><span class="ok">+{a["add"]}</span> '
        f'<span class="ko">−{a["del"]}</span></td><td class="right muted small">{datetime.fromtimestamp(a["last"]).strftime("%d/%m/%Y")}</td></tr>'
        for a in top)
    ref_html = f'<span class="mono">{e(d["ref"])}</span>'
    note = (f'<p class="muted small">{T("Calcul limité aux {n} derniers commits.", n=MAX_COMMITS)}</p>' if d["truncated"] else "")
    body = (f'<style>{CSS}</style><div class="viz"><div class="bar"><h2 style="margin:0">{T("Statistiques")}</h2>'
            f'<span class="muted">{T("branche {ref}", ref=ref_html)}</span></div>'
            f'<div class="tiles">{tiles}</div>'
            f'<div class="box"><div class="boxhead"><b>{T("Commits par semaine")}</b> <span class="muted small">'
            f'{T("{n} sur les 12 derniers mois", n=year)}</span></div><div class="pad">{bars}</div></div>'
            + (f'<div class="box"><div class="boxhead"><b>{T("Langages")}</b> <span class="muted small">{T("(taille des fichiers)")}</span></div>'
               f'<div class="pad">{lang_html(d["langs"])}</div></div>' if d["langs"] else "")
            + f'<div class="box"><div class="boxhead"><b>{T("Contributeurs")}</b> <span class="count">{len(d["authors"])}</span></div>'
              f'<table class="list"><thead><tr><th>{T("Auteur")}</th><th></th><th class="right">Commits</th>'
              f'<th class="right">{T("Lignes")}</th><th class="right">{T("Dernier commit")}</th></tr></thead><tbody>{rows}</tbody></table></div>'
            + note + "</div>")
    return page(f"{T('Statistiques')} · {name}", body, hdr)


# --------------------------------------------------------------------------- personne

def user_days(username):
    """Contributions par jour sur un an : commits (dépôts visibles), PR et demandes ouvertes, revues, commentaires."""
    viewer = (getattr(acc(), "user", None) or {}).get("username", "")
    key = ("user", username, viewer)
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    u = get_user(username)
    if not u:
        return Counter()
    mails = {m.lower() for m in (u.get("email"),) if m}
    names = {n for n in (u["username"], u.get("full_name")) if n}
    days = Counter()
    seen = set()
    a = acc()
    since = (date.today() - timedelta(days=371)).isoformat()
    for name, path in find_repos().items():
        if a.repo(name) < READ:
            continue
        out = git(path, "log", "--branches", f"--since={since}", "--format=%H%x1f%aE%x1f%aN%x1f%at", check=False)
        for ln in out.splitlines():
            p = ln.split("\x1f")
            if len(p) != 4 or p[0] in seen:
                continue
            if p[1].lower() in mails or p[2] in names:
                seen.add(p[0])
                days[datetime.fromtimestamp(int(p[3])).date()] += 1
    visible = {n for n in find_repos() if a.repo(n) >= READ}
    with db() as con:
        for sql in ("SELECT repo, created FROM prs WHERE author=? AND created>=?",
                    "SELECT repo, created FROM issues WHERE author=? AND created>=? AND private=0"):
            for r in con.execute(sql, (username, since)):
                if r["repo"] in visible:
                    days[datetime.fromisoformat(r["created"]).astimezone().date()] += 1
    _cache[key] = (time.time() + 600, days)
    return days


def heatmap(days):
    """Calendrier des contributions (53 semaines × 7 jours), bleu séquentiel en 4 niveaux."""
    today = date.today()
    start = _week_start(today) - timedelta(weeks=52)
    vals = sorted(v for d, v in days.items() if start <= d <= today and v)
    # Seuils par quartiles des jours actifs (comme GitHub), pour que quelques gros jours n'écrasent pas le reste.
    qs = [vals[min(len(vals) - 1, int(len(vals) * f))] for f in (.25, .5, .75)] if vals else [1, 1, 1]

    def level(v):
        return 0 if not v else 1 if v <= qs[0] else 2 if v <= qs[1] else 3 if v <= qs[2] else 4
    s, g, top, left = 11, 3, 16, 30
    cells, labels = [], []
    months = _months()
    for wk in range(53):
        col = start + timedelta(weeks=wk)
        if col.day <= 7:
            labels.append(f'<text x="{left + wk * (s + g)}" y="{top - 5}">{months[col.month - 1]}</text>')
        for dow in range(7):
            d = col + timedelta(days=dow)
            if d > today:
                continue
            v = days.get(d, 0)
            tip = (T("{n} contributions le {d}", n=v, d=d.strftime("%d/%m/%Y")) if v != 1
                   else T("1 contribution le {d}", d=d.strftime("%d/%m/%Y")))
            cells.append(f'<rect class="c" x="{left + wk * (s + g)}" y="{top + dow * (s + g)}" width="{s}" height="{s}" rx="2" '
                         f'fill="var(--viz-{"empty" if not level(v) else level(v)})"><title>{tip}</title></rect>')
    for dow, lbl in ((0, T("lun.")), (2, T("mer.")), (4, T("ven."))):
        labels.append(f'<text x="{left - 6}" y="{top + dow * (s + g) + 9}" text-anchor="end">{lbl}</text>')
    width, height = left + 53 * (s + g), top + 7 * (s + g)
    total = sum(v for d, v in days.items() if start <= d <= today)
    legend = (f'<div class="legend">{T("Moins")} ' + "".join(f'<i style="background:var(--viz-{k})"></i>' for k in ("empty", 1, 2, 3, 4))
              + f' {T("Plus")}</div>')
    by_month = defaultdict(int)
    for d, v in days.items():
        if start <= d <= today:
            by_month[(d.year, d.month)] += v
    rows = "".join(f"<tr><td>{months[m - 1]} {y}</td><td>{v}</td></tr>" for (y, m), v in sorted(by_month.items()))
    table = (f'<details><summary>{T("Voir en tableau")}</summary><table><tr><th>{T("Mois")}</th><th>{T("Contributions")}</th></tr>'
             f'{rows}</table></details>')
    svg = (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{T("Contributions sur un an")}">'
           + "".join(labels) + "".join(cells) + "</svg>")
    return total, svg + legend + table


def contrib_box(username):
    total, html = heatmap(user_days(username))
    head = (T("{n} contributions sur les 12 derniers mois", n=total) if total != 1
            else T("1 contribution sur les 12 derniers mois"))
    return (f'<style>{CSS}</style><div class="box viz"><div class="boxhead"><b>{head}</b> <span class="muted small">'
            f'{T("(commits, pull requests et demandes, dans les dépôts que vous pouvez voir)")}</span></div>'
            f'<div class="pad">{html}</div></div>')


def stats_link(name):
    return f'<a class="muted" href="{url(name, "stats")}">📈 {T("Statistiques")}</a>'
