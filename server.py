#!/usr/bin/env python3
"""Explorateur Git : interface web en lecture seule, façon GitHub, pour des dépôts « bare ».

Aucune dépendance Python : bibliothèque standard + commande `git`.
Variables d'environnement :
  REPOS_DIR         dossier des dépôts (défaut /repos)
  PORT              port d'écoute (défaut 8080)
  SITE_TITLE        titre affiché (défaut « Dépôts Git »)
  CLONE_URL_PREFIX  préfixe des URL de clonage, ex. ssh://user@nas/volume1/git/
"""
import html
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

REPOS_DIR = os.path.abspath(os.environ.get("REPOS_DIR", "/repos"))
PORT = int(os.environ.get("PORT", "8080"))
SITE_TITLE = os.environ.get("SITE_TITLE", "Dépôts Git")
CLONE_PREFIX = os.environ.get("CLONE_URL_PREFIX", "")
MAX_BLOB = 1_000_000      # au-delà : pas d'affichage du contenu
MAX_DIFF = 1_500_000      # au-delà : diff tronqué
PER_PAGE = 30

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_COUNT="2",
    GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*",
    GIT_CONFIG_KEY_1="core.quotePath", GIT_CONFIG_VALUE_1="false",
    GIT_TERMINAL_PROMPT="0",
    LC_ALL="C.UTF-8",
)

MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
        "juil.", "août", "sept.", "oct.", "nov.", "déc."]


class NotFound(Exception):
    pass


class GitError(Exception):
    pass


e = html.escape


# --------------------------------------------------------------------------- git

def git(repo, *args, check=True, binary=False, limit=None):
    p = subprocess.run(["git", "--git-dir", repo, *args],
                       capture_output=True, env=GIT_ENV, timeout=120)
    if check and p.returncode != 0:
        raise GitError(p.stderr.decode("utf-8", "replace").strip() or "erreur git")
    out = p.stdout
    truncated = False
    if limit and len(out) > limit:
        out, truncated = out[:limit], True
    if binary:
        return out
    text = out.decode("utf-8", "replace")
    return (text, truncated) if limit else text


_repo_cache = {"t": 0.0, "repos": {}}


def find_repos():
    """Cherche les dépôts bare (jusqu'à 3 niveaux), en ignorant #recycle et @eaDir."""
    now = time.time()
    if now - _repo_cache["t"] < 20:
        return _repo_cache["repos"]
    repos = {}
    for root, dirs, _files in os.walk(REPOS_DIR):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("#", "@")))
        if root != REPOS_DIR and os.path.isfile(os.path.join(root, "HEAD")) \
                and os.path.isdir(os.path.join(root, "objects")):
            rel = os.path.relpath(root, REPOS_DIR).replace(os.sep, "/")
            repos[rel[:-4] if rel.endswith(".git") else rel] = root
            dirs[:] = []
            continue
        if root[len(REPOS_DIR):].count(os.sep) >= 3:
            dirs[:] = []
    _repo_cache.update(t=now, repos=repos)
    return repos


def refs(repo, kind="heads"):
    sort = "-committerdate" if kind == "heads" else "-creatordate"
    out = git(repo, "for-each-ref", f"--sort={sort}",
              "--format=%(refname:short)%1f%(objectname)%1f%(committerdate:iso-strict)"
              "%1f%(authorname)%1f%(subject)%1f%(creatordate:iso-strict)",
              f"refs/{kind}", check=False)
    res = []
    for line in out.splitlines():
        f = line.split("\x1f")
        if len(f) >= 6:
            res.append(dict(name=f[0], sha=f[1], date=f[2] or f[5], author=f[3], subject=f[4]))
    return res


def default_branch(repo, branches=None):
    names = [b["name"] for b in (branches if branches is not None else refs(repo))]
    head = git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip()
    if head in names:
        return head
    for b in ("main", "master"):
        if b in names:
            return b
    return names[0] if names else None


def resolve(repo, ref):
    if not ref or ref.startswith("-") or "\0" in ref or ".." in ref:
        raise NotFound("Référence invalide")
    sha = git(repo, "rev-parse", "--verify", "-q", ref + "^{commit}", check=False).strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise NotFound(f"Branche ou commit introuvable : {ref}")
    return sha


def clean_path(path):
    parts = [p for p in (path or "").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise NotFound("Chemin invalide")
    return "/".join(parts)


LOG_FMT = "%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s%x1f%P%x1e"


def parse_log(out):
    commits = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        f = rec.split("\x1f")
        commits.append(dict(sha=f[0], short=f[1], author=f[2], email=f[3],
                            date=f[4], subject=f[5], parents=f[6].split()))
    return commits


def log(repo, rev, path="", skip=0, count=PER_PAGE + 1):
    args = ["log", f"--format={LOG_FMT}", f"--skip={skip}", f"--max-count={count}", rev]
    if path:
        args += ["--", path]
    return parse_log(git(repo, *args))


def ls_tree(repo, sha, path):
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "tree":
        return None
    entries = []
    for rec in git(repo, "ls-tree", "-z", "-l", spec).split("\0"):
        if not rec:
            continue
        meta, name = rec.split("\t", 1)
        mode, typ, _obj, size = meta.split()
        entries.append(dict(mode=mode, type=typ, name=name, size=size))
    entries.sort(key=lambda x: (x["type"] != "tree", x["name"].lower()))
    return entries


# --------------------------------------------------------------------------- diff

HUNK_RE = re.compile(r"^@@+ -(\d+)(?:,\d+)? \+(\d+)")


def parse_diff(text):
    files, cur = [], None
    for line in text.split("\n"):
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            cur = dict(header=line, old=None, new=None, lines=[], add=0, rem=0,
                       binary=False, status="modifié", rename=None)
            files.append(cur)
            continue
        if cur is None:
            continue
        if not cur["lines"]:
            if line.startswith("--- "):
                cur["old"] = line[4:]
                continue
            if line.startswith("+++ "):
                cur["new"] = line[4:]
                continue
            if line.startswith("Binary files"):
                cur["binary"] = True
                continue
            if line.startswith("new file"):
                cur["status"] = "ajouté"
                continue
            if line.startswith("deleted file"):
                cur["status"] = "supprimé"
                continue
            if line.startswith("rename from "):
                cur["status"], cur["rename"] = "renommé", line[12:]
                continue
            if line.startswith(("rename to", "similarity", "dissimilarity", "index ",
                                "old mode", "new mode", "copy ")):
                continue
        if line.startswith("@@"):
            m = HUNK_RE.match(line)
            cur["lines"].append(("hunk", line, None, None))
            cur["o"], cur["n"] = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        elif line.startswith("+"):
            cur["add"] += 1
            cur["lines"].append(("add", line, None, cur.get("n")))
            cur["n"] = cur.get("n", 0) + 1
        elif line.startswith("-"):
            cur["rem"] += 1
            cur["lines"].append(("rem", line, cur.get("o"), None))
            cur["o"] = cur.get("o", 0) + 1
        elif line.startswith("\\"):
            cur["lines"].append(("meta", line, None, None))
        elif cur["lines"]:
            cur["lines"].append(("ctx", line, cur.get("o"), cur.get("n")))
            cur["o"] = cur.get("o", 0) + 1
            cur["n"] = cur.get("n", 0) + 1
    for f in files:
        name = None
        if f["new"] and f["new"] != "/dev/null":
            name = f["new"][2:] if f["new"].startswith("b/") else f["new"]
        elif f["old"] and f["old"] != "/dev/null":
            name = f["old"][2:] if f["old"].startswith("a/") else f["old"]
        else:
            h = f["header"]
            name = h[h.rfind(" b/") + 3:] if " b/" in h else h
        f["name"] = name
        while f["lines"] and f["lines"][-1][0] == "ctx" and f["lines"][-1][1] == "":
            f["lines"].pop()
    return files


def render_diff(files, truncated):
    if not files:
        return '<div class="box empty">Aucune différence.</div>'
    adds = sum(f["add"] for f in files)
    rems = sum(f["rem"] for f in files)
    out = [f'<div class="diffstat"><b>{len(files)}</b> fichier{"s" if len(files) > 1 else ""} '
           f'modifié{"s" if len(files) > 1 else ""} · <span class="plus">+{adds}</span> '
           f'<span class="minus">−{rems}</span></div>']
    if truncated:
        out.append('<div class="flash">Le diff est trop volumineux : il a été tronqué.</div>')
    budget = 4000
    for i, f in enumerate(files):
        is_open = budget > 0
        budget -= len(f["lines"])
        label = e(f["name"])
        if f["rename"]:
            label = f'{e(f["rename"])} → {label}'
        out.append(f'<details class="file" id="f{i}"{" open" if is_open else ""}><summary>'
                   f'<span class="chev">▸</span><span class="plus">+{f["add"]}</span> '
                   f'<span class="minus">−{f["rem"]}</span> '
                   f'<span class="tag tag-{f["status"]}">{f["status"]}</span> '
                   f'<span class="mono">{label}</span></summary>')
        if f["binary"]:
            out.append('<div class="empty">Fichier binaire.</div>')
        elif not f["lines"]:
            out.append('<div class="empty">Pas de changement de contenu.</div>')
        else:
            out.append('<table class="diff"><tbody>')
            for kind, text, o, n in f["lines"]:
                if kind == "hunk":
                    out.append(f'<tr class="hunk"><td colspan="3">{e(text)}</td></tr>')
                else:
                    out.append(f'<tr class="{kind}"><td class="ln">{"" if o is None else o}</td>'
                               f'<td class="ln">{"" if n is None else n}</td>'
                               f'<td class="code">{e(text)}</td></tr>')
            out.append("</tbody></table>")
        out.append("</details>")
    return "".join(out)


# --------------------------------------------------------------------------- html helpers

def url(name, action=None, **params):
    u = "/" + "/".join(quote(p) for p in name.split("/"))
    if action:
        u += "/-/" + action
    params = {k: v for k, v in params.items() if v not in (None, "")}
    if params:
        u += "?" + urlencode(params)
    return u


def fdate(iso):
    if not iso:
        return ""
    try:
        y, m, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
        return f"{d} {MOIS[m - 1]} {y}"
    except (ValueError, IndexError):
        return iso


def when(iso):
    return f'<time datetime="{e(iso)}" title="{e(iso)}">{e(fdate(iso))}</time>'


def avatar(name, email=""):
    initials = "".join(w[0] for w in re.split(r"[\s._-]+", name) if w)[:2].upper() or "?"
    hue = sum(ord(c) for c in (email or name)) * 37 % 360
    return f'<span class="avatar" style="--h:{hue}" title="{e(name)}">{e(initials)}</span>'


def human_size(n):
    n = int(n)
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024:
            return f"{n} {unit}" if unit == "o" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} To"


ICON_DIR = '<svg class="ico dir" viewBox="0 0 16 16"><path d="M1.75 1A1.75 1.75 0 0 0 0 2.75v10.5C0 14.22.78 15 1.75 15h12.5A1.75 1.75 0 0 0 16 13.25v-8.5A1.75 1.75 0 0 0 14.25 3H7.5a.25.25 0 0 1-.2-.1l-.9-1.2C6.07 1.26 5.55 1 5 1H1.75Z"/></svg>'
ICON_FILE = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 1.75C2 .78 2.78 0 3.75 0h6.59c.46 0 .91.18 1.24.51l2.91 2.91c.33.33.51.78.51 1.24v9.59A1.75 1.75 0 0 1 13.25 16h-9.5A1.75 1.75 0 0 1 2 14.25Zm1.75-.25a.25.25 0 0 0-.25.25v12.5c0 .14.11.25.25.25h9.5a.25.25 0 0 0 .25-.25V6h-2.75A1.75 1.75 0 0 1 9 4.25V1.5Zm6.75.06V4.25c0 .14.11.25.25.25h2.69Z"/></svg>'
ICON_REPO = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.71 1.71.75.75 0 0 1-1.06 1.06A2.49 2.49 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.71A2.49 2.49 0 0 1 4.5 9h8ZM5 12.25a.25.25 0 0 1 .25-.25h3.5a.25.25 0 0 1 .25.25v3.25a.25.25 0 0 1-.4.2l-1.45-1.09a.25.25 0 0 0-.3 0L5.4 15.7a.25.25 0 0 1-.4-.2Z"/></svg>'
ICON_BRANCH = '<svg class="ico" viewBox="0 0 16 16"><path d="M9.5 3.25a2.25 2.25 0 1 1 3 2.12V6A2.5 2.5 0 0 1 10 8.5H6a1 1 0 0 0-1 1v1.13a2.25 2.25 0 1 1-1.5 0V5.37a2.25 2.25 0 1 1 1.5 0v1.66A2.49 2.49 0 0 1 6 7h4a1 1 0 0 0 1-1v-.63A2.25 2.25 0 0 1 9.5 3.25Zm-6 0a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Zm8.25-.75a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5ZM4.25 12a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Z"/></svg>'
ICON_TAG = '<svg class="ico" viewBox="0 0 16 16"><path d="M1 7.78V2.75C1 1.78 1.78 1 2.75 1h5.03c.46 0 .91.18 1.24.51l6.25 6.25a1.75 1.75 0 0 1 0 2.48l-5.03 5.03a1.75 1.75 0 0 1-2.48 0L1.51 9.02A1.75 1.75 0 0 1 1 7.78Zm1.5 0c0 .07.03.13.07.18l6.25 6.25c.1.1.26.1.36 0l5.03-5.03a.25.25 0 0 0 0-.36L7.96 2.57a.25.25 0 0 0-.18-.07H2.75a.25.25 0 0 0-.25.25ZM6 5a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z"/></svg>'
ICON_COMMIT = '<svg class="ico" viewBox="0 0 16 16"><path d="M11.93 8.5a4 4 0 0 1-7.86 0H.75a.75.75 0 0 1 0-1.5h3.32a4 4 0 0 1 7.86 0h3.32a.75.75 0 0 1 0 1.5Zm-1.43-.75a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Z"/></svg>'

CSS = """
:root{--bg:#fff;--bg2:#f6f8fa;--fg:#1f2328;--muted:#59636e;--border:#d1d9e0;--link:#0969da;
--accent:#1f883d;--hover:#f3f5f7;--add-bg:#dafbe1;--add-ln:#aceebb;--rem-bg:#ffebe9;--rem-ln:#ffcecb;
--hunk:#ddf4ff;--plus:#1a7f37;--minus:#d1242f;--badge:#eff2f5}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--bg2:#151b23;--fg:#f0f6fc;--muted:#9198a1;
--border:#3d444d;--link:#4493f8;--accent:#238636;--hover:#151b23;--add-bg:#12261e;--add-ln:#1b4721;
--rem-bg:#25171c;--rem-ln:#542426;--hunk:#121d2f;--plus:#3fb950;--minus:#f85149;--badge:#212830}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.mono,code,pre,.code,.ln{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;font-size:12px}
header.top{background:var(--bg2);border-bottom:1px solid var(--border);padding:14px 24px;display:flex;gap:12px;align-items:center}
header.top a.site{color:var(--fg);font-weight:600;font-size:16px;display:flex;gap:8px;align-items:center}
.wrap{max-width:1280px;margin:0 auto;padding:24px}
.repohead{background:var(--bg2);border-bottom:1px solid var(--border);padding:16px 24px 0}
.repohead h1{margin:0 0 12px;font-size:20px;font-weight:400;display:flex;gap:8px;align-items:center}
.repohead h1 b{font-weight:600}
.tabs{display:flex;gap:4px;overflow-x:auto}
.tabs a{color:var(--fg);padding:8px 12px;border-bottom:2px solid transparent;display:flex;gap:6px;align-items:center;white-space:nowrap}
.tabs a:hover{text-decoration:none;background:var(--hover);border-radius:6px 6px 0 0}
.tabs a.on{border-bottom-color:#fd8c73;font-weight:600}
.count{background:var(--badge);border-radius:20px;padding:0 7px;font-size:12px;color:var(--fg)}
.ico{width:16px;height:16px;fill:var(--muted);vertical-align:text-bottom;flex:none}.ico.dir{fill:#54aeff}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
.bar .grow{flex:1}
select,input[type=text],input[type=search]{background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:5px 10px;font:inherit}
.btn{display:inline-flex;gap:6px;align-items:center;background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:5px 12px;font:inherit;font-weight:500;cursor:pointer}
.btn:hover{background:var(--hover);text-decoration:none}
.btn.green{background:var(--accent);border-color:rgba(0,0,0,.15);color:#fff}
.box{border:1px solid var(--border);border-radius:6px;overflow:hidden;margin-bottom:16px}
.boxhead{background:var(--bg2);padding:10px 16px;border-bottom:1px solid var(--border);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.boxhead .msg{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
table.list{width:100%;border-collapse:collapse}
table.list td{padding:8px 16px;border-top:1px solid var(--border);vertical-align:middle}
table.list tr:first-child td{border-top:0}
table.list tr:hover td{background:var(--hover)}
table.list td.n{display:flex;gap:8px;align-items:center}
.muted{color:var(--muted)}.right{text-align:right;white-space:nowrap}
.empty{padding:24px;text-align:center;color:var(--muted)}
.avatar{display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:50%;font-size:9px;font-weight:700;color:#fff;background:hsl(var(--h) 55% 45%);flex:none}
.crumbs{font-size:16px;margin:0 0 12px}.crumbs b{font-weight:600}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px}
.card{border:1px solid var(--border);border-radius:6px;padding:16px;display:flex;flex-direction:column;gap:6px}
.card h3{margin:0;font-size:16px;display:flex;gap:8px;align-items:center}
.card .meta{display:flex;gap:16px;color:var(--muted);font-size:12px;margin-top:auto}
.sha{font-family:ui-monospace,monospace;font-size:12px;background:var(--badge);padding:2px 6px;border-radius:6px;color:var(--fg)}
.badge{border:1px solid var(--border);border-radius:20px;padding:0 8px;font-size:12px;color:var(--muted)}
.day{margin:20px 0 8px;color:var(--muted);display:flex;gap:8px;align-items:center}
.commit-row td.n{flex-direction:column;align-items:flex-start;gap:2px}
.commit-row .t{font-weight:600;color:var(--fg)}
.pager{display:flex;gap:8px;justify-content:center;margin:16px 0}
.blob{display:flex;overflow:auto}
.blob pre{margin:0;padding:8px 0;line-height:20px}
.blob .nums{text-align:right;padding:8px 10px 8px 16px;color:var(--muted);user-select:none;border-right:1px solid var(--border)}
.blob .nums a{color:inherit;display:block}
.blob code{display:block;padding:0 16px;background:none!important}
.blob img{max-width:100%;margin:16px auto;display:block}
.markdown{padding:24px 32px;line-height:1.6;font-size:15px}
.markdown img{max-width:100%}.markdown pre{background:var(--bg2);padding:12px;border-radius:6px;overflow:auto}
.markdown code{background:var(--badge);padding:2px 5px;border-radius:5px}.markdown pre code{background:none;padding:0}
.markdown table{border-collapse:collapse}.markdown td,.markdown th{border:1px solid var(--border);padding:6px 12px}
.markdown h1,.markdown h2{border-bottom:1px solid var(--border);padding-bottom:.3em}
pre.plain{padding:16px;margin:0;white-space:pre-wrap}
.diffstat{margin:8px 0 12px}.plus{color:var(--plus);font-weight:600}.minus{color:var(--minus);font-weight:600}
details.file{border:1px solid var(--border);border-radius:6px;margin-bottom:12px;overflow:hidden}
details.file>summary{background:var(--bg2);padding:8px 12px;cursor:pointer;list-style:none;display:flex;gap:8px;align-items:center;position:sticky;top:0}
details.file>summary::-webkit-details-marker{display:none}
details.file[open] .chev{transform:rotate(90deg)}.chev{display:inline-block;transition:transform .1s;color:var(--muted)}
.tag{font-size:11px;border-radius:10px;padding:0 7px;background:var(--badge);color:var(--muted)}
.tag-ajouté{color:var(--plus)}.tag-supprimé{color:var(--minus)}
table.diff{width:100%;border-collapse:collapse;font-family:ui-monospace,monospace;font-size:12px}
table.diff td{padding:0 8px;line-height:20px;vertical-align:top}
table.diff td.ln{width:1%;min-width:44px;text-align:right;color:var(--muted);user-select:none}
table.diff td.code{white-space:pre-wrap;word-break:break-all}
tr.add td{background:var(--add-bg)}tr.add td.ln{background:var(--add-ln)}
tr.rem td{background:var(--rem-bg)}tr.rem td.ln{background:var(--rem-ln)}
tr.hunk td{background:var(--hunk);color:var(--muted);padding:4px 8px}
tr.meta td{color:var(--muted)}
.clone{display:flex;gap:6px;align-items:center}
.clone input{width:340px;font-family:ui-monospace,monospace;font-size:12px}
.flash{background:var(--hunk);border:1px solid var(--border);border-radius:6px;padding:10px 16px;margin-bottom:16px}
.commit-head{border:1px solid var(--border);border-radius:6px;margin-bottom:16px}
.commit-head .title{padding:16px;font-size:18px;font-weight:600;white-space:pre-wrap}
.commit-head .body{padding:0 16px 16px;white-space:pre-wrap;font-family:ui-monospace,monospace;font-size:12px;color:var(--muted)}
.commit-head .foot{background:var(--bg2);border-top:1px solid var(--border);padding:10px 16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.ahead{font-size:12px;color:var(--muted);white-space:nowrap}
@media (max-width:700px){.wrap{padding:12px}.clone input{width:200px}.cards{grid-template-columns:1fr}}
"""

JS = """
(function(){
  var rtf = window.Intl && Intl.RelativeTimeFormat ? new Intl.RelativeTimeFormat('fr',{numeric:'auto'}) : null;
  var steps=[[60,'second'],[60,'minute'],[24,'hour'],[30,'day'],[12,'month'],[Infinity,'year']];
  document.querySelectorAll('time[datetime]').forEach(function(t){
    var d=new Date(t.getAttribute('datetime')); if(isNaN(d)||!rtf) return;
    var v=(d-new Date())/1000;
    for(var i=0;i<steps.length;i++){ if(Math.abs(v)<steps[i][0]){ t.textContent=rtf.format(Math.round(v),steps[i][1]); break;} v/=steps[i][0]; }
    t.title=d.toLocaleString('fr-FR');
  });
  document.querySelectorAll('[data-copy]').forEach(function(b){
    b.addEventListener('click',function(){
      var i=document.getElementById(b.getAttribute('data-copy')); i.select();
      var done=function(){var o=b.textContent;b.textContent='Copié ✓';setTimeout(function(){b.textContent=o},1500)};
      if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(i.value).then(done)}
      else{try{document.execCommand('copy');done()}catch(x){}}
    });
  });
  var f=document.getElementById('filter');
  if(f){f.addEventListener('input',function(){var q=f.value.toLowerCase();
    document.querySelectorAll('[data-name]').forEach(function(c){c.style.display=c.getAttribute('data-name').indexOf(q)>=0?'':'none'})})}
  document.querySelectorAll('script[type="application/json"][data-md]').forEach(function(s){
    var target=document.getElementById(s.getAttribute('data-md'));
    if(!window.marked||!target) return;
    var h=marked.parse(JSON.parse(s.textContent));
    if(window.DOMPurify) h=DOMPurify.sanitize(h);
    target.innerHTML=h; target.className='markdown';
    if(window.hljs) target.querySelectorAll('pre code').forEach(function(c){hljs.highlightElement(c)});
  });
  if(window.hljs){document.querySelectorAll('code[data-lang]').forEach(function(c){
    var l=c.getAttribute('data-lang');
    try{ if(l&&hljs.getLanguage(l)){c.innerHTML=hljs.highlight(c.textContent,{language:l}).value}
         else if(c.textContent.length<100000){c.innerHTML=hljs.highlightAuto(c.textContent).value} }catch(x){}
  })}
})();
"""

CDN = """
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github.min.css" media="(prefers-color-scheme: light)">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github-dark.min.css" media="(prefers-color-scheme: dark)">
<script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js" defer></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js" defer></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/dompurify/3.1.6/purify.min.js" defer></script>
"""


def page(title, body, repo_header=""):
    return f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title>
<style>{CSS}</style>{CDN}
<script>document.addEventListener('DOMContentLoaded',function(){{ {JS} }});</script>
</head><body>
<header class="top"><a class="site" href="/">{ICON_REPO} {e(SITE_TITLE)}</a></header>
{repo_header}
<main class="wrap">{body}</main>
</body></html>"""


def repo_header(name, tab, ref=None):
    tabs = [("code", "Code", url(name, "tree", ref=ref), ICON_FILE),
            ("commits", "Commits", url(name, "commits", ref=ref), ICON_COMMIT),
            ("branches", "Branches", url(name, "branches"), ICON_BRANCH),
            ("tags", "Tags", url(name, "tags"), ICON_TAG),
            ("compare", "Comparer", url(name, "compare", head=ref), ICON_BRANCH)]
    t = "".join(f'<a class="{"on" if k == tab else ""}" href="{h}">{i}{lbl}</a>'
                for k, lbl, h, i in tabs)
    parts = name.split("/")
    title = " / ".join(e(p) for p in parts[:-1])
    title = (title + " / " if title else "") + f'<b><a href="{url(name)}">{e(parts[-1])}</a></b>'
    return f'<div class="repohead"><h1>{ICON_REPO} {title}</h1><nav class="tabs">{t}</nav></div>'


def ref_selector(repo, name, action, ref, extra=None):
    heads, tags = refs(repo), refs(repo, "tags")
    opts = []
    names = {b["name"] for b in heads} | {t["name"] for t in tags}
    if ref not in names:
        opts.append(f'<option selected value="{e(ref)}">{e(ref[:12])}</option>')
    opts.append('<optgroup label="Branches">' + "".join(
        f'<option value="{e(b["name"])}"{" selected" if b["name"] == ref else ""}>{e(b["name"])}</option>'
        for b in heads) + "</optgroup>")
    if tags:
        opts.append('<optgroup label="Tags">' + "".join(
            f'<option value="{e(t["name"])}"{" selected" if t["name"] == ref else ""}>{e(t["name"])}</option>'
            for t in tags) + "</optgroup>")
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">'
                     for k, v in (extra or {}).items() if v)
    return (f'<form method="get" action="{url(name, action)}" class="clone">{ICON_BRANCH}'
            f'<select name="ref" onchange="this.form.submit()">{"".join(opts)}</select>{hidden}</form>')


def crumbs(name, ref, path, last_is_file=False):
    out = [f'<a href="{url(name, "tree", ref=ref)}"><b>{e(name.split("/")[-1])}</b></a>']
    parts = path.split("/") if path else []
    for i, p in enumerate(parts):
        sub = "/".join(parts[:i + 1])
        if i == len(parts) - 1:
            out.append(f"<b>{e(p)}</b>")
        else:
            out.append(f'<a href="{url(name, "tree", ref=ref, path=sub)}">{e(p)}</a>')
    return '<div class="crumbs">' + " / ".join(out) + "</div>"


def clone_box(name):
    if not CLONE_PREFIX:
        return ""
    u = CLONE_PREFIX.rstrip("/") + "/" + name + ".git"
    return (f'<div class="clone"><input id="clone-url" type="text" readonly value="{e(u)}">'
            f'<button class="btn green" data-copy="clone-url">Copier</button></div>')


def md_block(text, target_id):
    payload = json.dumps(text).replace("<", "\\u003c")
    return (f'<div id="{target_id}"><pre class="plain">{e(text)}</pre></div>'
            f'<script type="application/json" data-md="{target_id}">{payload}</script>')


LANG_BY_NAME = {"makefile": "makefile", "dockerfile": "dockerfile", "cmakelists.txt": "cmake",
                "cargo.lock": "toml", "justfile": "makefile"}


def lang_of(filename):
    low = filename.lower()
    if low in LANG_BY_NAME:
        return LANG_BY_NAME[low]
    return low.rsplit(".", 1)[1] if "." in low else ""


# --------------------------------------------------------------------------- pages

def page_index(q):
    repos = find_repos()
    items = []
    for name, path in repos.items():
        heads = refs(path)
        desc = ""
        try:
            with open(os.path.join(path, "description"), encoding="utf-8", errors="replace") as fh:
                desc = fh.read().strip()
        except OSError:
            pass
        if desc.startswith("Unnamed repository"):
            desc = ""
        items.append(dict(name=name, desc=desc, branches=len(heads),
                          date=heads[0]["date"] if heads else ""))
    items.sort(key=lambda x: x["date"], reverse=True)
    if not items:
        cards = (f'<div class="box empty">Aucun dépôt trouvé dans <span class="mono">{e(REPOS_DIR)}</span>.'
                 '<br>Vérifiez le volume monté et les droits d\'accès.</div>')
    else:
        cards = '<div class="cards">' + "".join(
            f'<div class="card" data-name="{e(i["name"].lower())}">'
            f'<h3>{ICON_REPO}<a href="{url(i["name"])}">{e(i["name"])}</a></h3>'
            f'<div class="muted">{e(i["desc"]) if i["desc"] else "&nbsp;"}</div>'
            f'<div class="meta"><span>{ICON_BRANCH} {i["branches"]} branche{"s" if i["branches"] > 1 else ""}</span>'
            + (f'<span>Mis à jour {when(i["date"])}</span>' if i["date"] else '<span>Vide</span>')
            + "</div></div>" for i in items) + "</div>"
    body = (f'<div class="bar"><h2 style="margin:0" class="grow">Dépôts <span class="count">{len(items)}</span></h2>'
            f'<input type="search" id="filter" placeholder="Rechercher un dépôt…"></div>{cards}')
    return page(SITE_TITLE, body)


def empty_repo(name):
    return page(name, '<div class="box empty">Ce dépôt est vide : aucun commit n\'a encore été poussé.</div>'
                + f'<div style="text-align:center">{clone_box(name)}</div>', repo_header(name, "code"))


def page_tree(name, repo, q):
    heads = refs(repo)
    ref = q.get("ref") or default_branch(repo, heads)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    entries = ls_tree(repo, sha, path)
    if entries is None:
        return page_blob(name, repo, dict(q, ref=ref))
    last = log(repo, sha, path, count=1)
    ncommits = git(repo, "rev-list", "--count", sha).strip()
    ntags = len(refs(repo, "tags"))
    bar = (f'<div class="bar">{ref_selector(repo, name, "tree", ref, {"path": path})}'
           f'<a class="muted" href="{url(name, "branches")}">{ICON_BRANCH} <b>{len(heads)}</b> branche{"s" if len(heads) > 1 else ""}</a>'
           f'<a class="muted" href="{url(name, "tags")}">{ICON_TAG} <b>{ntags}</b> tag{"s" if ntags > 1 else ""}</a>'
           f'<span class="grow"></span>{clone_box(name)}</div>')
    head = ""
    if last:
        c = last[0]
        head = (f'<div class="boxhead">{avatar(c["author"], c["email"])}<b>{e(c["author"])}</b>'
                f'<a class="msg muted" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"])}</a>'
                f'<span class="sha">{e(c["short"])}</span><span class="muted">{when(c["date"])}</span>'
                f'<a href="{url(name, "commits", ref=ref, path=path)}">{ICON_COMMIT} <b>{e(ncommits)}</b> commits</a></div>')
    rows = []
    if path:
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        rows.append(f'<tr><td class="n"><a href="{url(name, "tree", ref=ref, path=parent)}">..</a></td><td></td></tr>')
    readme = None
    for ent in entries:
        full = f"{path}/{ent['name']}" if path else ent["name"]
        if ent["type"] == "tree":
            rows.append(f'<tr><td class="n">{ICON_DIR}<a href="{url(name, "tree", ref=ref, path=full)}">{e(ent["name"])}</a></td><td></td></tr>')
        elif ent["type"] == "commit":
            rows.append(f'<tr><td class="n">{ICON_REPO}<span>{e(ent["name"])} <span class="muted">(sous-module)</span></span></td><td></td></tr>')
        else:
            rows.append(f'<tr><td class="n">{ICON_FILE}<a href="{url(name, "blob", ref=ref, path=full)}">{e(ent["name"])}</a></td>'
                        f'<td class="right muted">{human_size(ent["size"]) if ent["size"] != "-" else ""}</td></tr>')
            if readme is None and ent["name"].lower() in ("readme.md", "readme", "readme.txt", "readme.markdown", "lisezmoi.md"):
                readme = full
    files = f'<div class="box">{head}<table class="list"><tbody>{"".join(rows)}</tbody></table></div>'
    readme_html = ""
    if readme:
        text = git(repo, "cat-file", "blob", f"{sha}:{readme}", binary=True)[:MAX_BLOB].decode("utf-8", "replace")
        body = md_block(text, "readme") if readme.lower().endswith((".md", ".markdown")) \
            else f'<pre class="plain">{e(text)}</pre>'
        readme_html = (f'<div class="box"><div class="boxhead">{ICON_FILE}<b>{e(readme.rsplit("/", 1)[-1])}</b></div>'
                       f'{body}</div>')
    crumb = crumbs(name, ref, path) if path else ""
    return page(f"{name} · {ref}", bar + crumb + files + readme_html, repo_header(name, "code", ref))


def page_blob(name, repo, q):
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound(f"Fichier introuvable : {path}")
    size = int(git(repo, "cat-file", "-s", spec).strip())
    fname = path.rsplit("/", 1)[-1]
    raw = url(name, "raw", ref=sha, path=path)
    last = log(repo, sha, path, count=1)
    head = f'<div class="boxhead"><span class="msg"><b>{e(fname)}</b> <span class="muted">· {human_size(size)}</span></span>'
    if last:
        c = last[0]
        head += (f'<a class="muted" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"][:60])}</a>'
                 f'<span class="muted">{when(c["date"])}</span>')
    head += (f'<a class="btn" href="{url(name, "commits", ref=ref, path=path)}">Historique</a>'
             f'<a class="btn" href="{raw}">Brut</a></div>')
    mime = mimetypes.guess_type(fname)[0] or ""
    if mime.startswith("image/"):
        content = f'<div class="blob"><img src="{raw}" alt="{e(fname)}"></div>'
    elif size > MAX_BLOB:
        content = f'<div class="empty">Fichier trop volumineux pour être affiché. <a href="{raw}">Télécharger</a></div>'
    else:
        data = git(repo, "cat-file", "blob", spec, binary=True)
        if b"\0" in data[:8000]:
            content = f'<div class="empty">Fichier binaire. <a href="{raw}">Télécharger</a></div>'
        else:
            text = data.decode("utf-8", "replace")
            if fname.lower().endswith((".md", ".markdown")):
                content = md_block(text, "mdview")
            else:
                lines = text.split("\n")
                if lines and lines[-1] == "":
                    lines.pop()
                nums = "".join(f'<a id="L{i}" href="#L{i}">{i}</a>' for i in range(1, len(lines) + 1))
                content = (f'<div class="blob"><pre class="nums">{nums}</pre>'
                           f'<pre><code data-lang="{e(lang_of(fname))}">{e(chr(10).join(lines))}</code></pre></div>')
    bar = f'<div class="bar">{ref_selector(repo, name, "blob", ref, {"path": path})}</div>'
    return page(f"{fname} · {name}", bar + crumbs(name, ref, path, True)
                + f'<div class="box">{head}{content}</div>', repo_header(name, "code", ref))


def page_raw(name, repo, q):
    sha = resolve(repo, q.get("ref") or "HEAD")
    path = clean_path(q.get("path"))
    spec = f"{sha}:{path}"
    if git(repo, "cat-file", "-t", spec, check=False).strip() != "blob":
        raise NotFound("Fichier introuvable")
    data = git(repo, "cat-file", "blob", spec, binary=True)
    fname = path.rsplit("/", 1)[-1]
    mime = mimetypes.guess_type(fname)[0] or ""
    if not mime.startswith("image/") or mime == "image/svg+xml":
        mime = "text/plain; charset=utf-8" if b"\0" not in data[:8000] else "application/octet-stream"
    if fname.lower().endswith(".svg"):
        mime = "image/svg+xml"
    return 200, mime, data, {"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
                             "X-Content-Type-Options": "nosniff"}


def commit_rows(name, commits):
    out, day = [], None
    for c in commits:
        d = c["date"][:10]
        if d != day:
            if day is not None:
                out.append("</tbody></table></div>")
            day = d
            out.append(f'<div class="day">{ICON_COMMIT} Commits du {e(fdate(c["date"]))}</div>'
                       '<div class="box"><table class="list"><tbody>')
        out.append(f'<tr class="commit-row"><td class="n"><a class="t" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"])}</a>'
                   f'<span class="muted">{avatar(c["author"], c["email"])} <b>{e(c["author"])}</b> · {when(c["date"])}</span></td>'
                   f'<td class="right"><a class="sha" href="{url(name, "commit/" + c["sha"])}">{e(c["short"])}</a> '
                   f'<a class="btn" title="Parcourir les fichiers" href="{url(name, "tree", ref=c["sha"])}">&lt;&gt;</a></td></tr>')
    if day is not None:
        out.append("</tbody></table></div>")
    return "".join(out)


def page_commits(name, repo, q):
    ref = q.get("ref") or default_branch(repo)
    if not ref:
        return empty_repo(name)
    sha = resolve(repo, ref)
    path = clean_path(q.get("path"))
    try:
        pg = max(1, int(q.get("page", "1")))
    except ValueError:
        pg = 1
    commits = log(repo, sha, path, skip=(pg - 1) * PER_PAGE)
    more = len(commits) > PER_PAGE
    commits = commits[:PER_PAGE]
    bar = f'<div class="bar">{ref_selector(repo, name, "commits", ref, {"path": path})}'
    if path:
        bar += f'<span class="muted">Historique de <span class="mono">{e(path)}</span></span>'
    bar += "</div>"
    body = commit_rows(name, commits) or '<div class="box empty">Aucun commit.</div>'
    pager = '<div class="pager">'
    if pg > 1:
        pager += f'<a class="btn" href="{url(name, "commits", ref=ref, path=path, page=pg - 1)}">← Plus récents</a>'
    if more:
        pager += f'<a class="btn" href="{url(name, "commits", ref=ref, path=path, page=pg + 1)}">Plus anciens →</a>'
    pager += "</div>"
    return page(f"Commits · {name}", bar + body + pager, repo_header(name, "commits", ref))


def page_commit(name, repo, sha_arg):
    sha = resolve(repo, sha_arg)
    meta = git(repo, "show", "-s", "--format=%H%x1f%an%x1f%ae%x1f%aI%x1f%cn%x1f%P%x1f%B", sha)
    f = meta.split("\x1f", 6)
    full, author, email, date, committer, parents, msg = f
    parents = parents.split()
    subject, _, rest = msg.strip().partition("\n")
    if parents:
        diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", parents[0], sha, limit=MAX_DIFF)
    else:
        diff, trunc = git(repo, "diff-tree", "-p", "-r", "-M", "--root", "--no-color", "--no-commit-id", sha, limit=MAX_DIFF)
    plinks = " ".join(f'<a class="sha" href="{url(name, "commit/" + p)}">{p[:8]}</a>' for p in parents)
    head = (f'<div class="commit-head"><div class="title">{e(subject)}</div>'
            + (f'<div class="body">{e(rest.strip())}</div>' if rest.strip() else "")
            + f'<div class="foot">{avatar(author, email)}<b>{e(author)}</b>'
            + (f'<span class="muted">(validé par {e(committer)})</span>' if committer != author else "")
            + f'<span class="muted">{when(date)}</span><span class="grow" style="flex:1"></span>'
            + (f'<span class="muted">{"Parents" if len(parents) > 1 else "Parent"}</span> {plinks}' if parents else "")
            + f'<span class="muted">commit</span> <span class="sha">{full}</span>'
            + f'<a class="btn" href="{url(name, "tree", ref=full)}">Parcourir les fichiers</a></div></div>')
    if len(parents) > 1:
        head += '<div class="flash">Commit de fusion : le diff est affiché par rapport au premier parent.</div>'
    return page(f"{subject} · {name}", head + render_diff(parse_diff(diff), trunc),
                repo_header(name, "commits"))


def page_branches(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    rows = []
    for b in heads:
        ahead = ""
        if default and b["name"] != default:
            out = git(repo, "rev-list", "--left-right", "--count", f"{default}...{b['sha']}", check=False).split()
            if len(out) == 2:
                ahead = (f'<span class="ahead" title="par rapport à {e(default)}">'
                         f'{out[0]} en retard · {out[1]} en avance</span>')
        badge = ' <span class="badge">par défaut</span>' if b["name"] == default else ""
        cmp = "" if b["name"] == default else f'<a class="btn" href="{url(name, "compare", base=default, head=b["name"])}">Comparer</a>'
        rows.append(f'<tr><td class="n">{ICON_BRANCH}<a class="mono" href="{url(name, "tree", ref=b["name"])}">{e(b["name"])}</a>{badge}</td>'
                    f'<td class="muted">{e(b["subject"][:70])}</td>'
                    f'<td class="right muted">{when(b["date"])}</td><td class="right">{ahead}</td>'
                    f'<td class="right"><a href="{url(name, "commits", ref=b["name"])}">Commits</a> {cmp}</td></tr>')
    body = (f'<div class="bar"><h2 class="grow" style="margin:0">Branches <span class="count">{len(heads)}</span></h2>'
            f'<input type="search" id="filter" placeholder="Filtrer…"></div>')
    body += (f'<div class="box"><table class="list"><tbody>'
             + "".join(r.replace("<tr>", f'<tr data-name="{e(b["name"].lower())}">', 1) for r, b in zip(rows, heads))
             + "</tbody></table></div>") if rows else '<div class="box empty">Aucune branche.</div>'
    return page(f"Branches · {name}", body, repo_header(name, "branches"))


def page_tags(name, repo, q):
    tags = refs(repo, "tags")
    rows = "".join(
        f'<tr><td class="n">{ICON_TAG}<a class="mono" href="{url(name, "tree", ref=t["name"])}">{e(t["name"])}</a></td>'
        f'<td class="muted">{e(t["subject"][:80])}</td><td class="right muted">{when(t["date"])}</td>'
        f'<td class="right"><a class="sha" href="{url(name, "commit/" + t["sha"])}">{t["sha"][:8]}</a></td></tr>'
        for t in tags)
    body = f'<h2 style="margin-top:0">Tags <span class="count">{len(tags)}</span></h2>'
    body += f'<div class="box"><table class="list"><tbody>{rows}</tbody></table></div>' if tags \
        else '<div class="box empty">Aucun tag.</div>'
    return page(f"Tags · {name}", body, repo_header(name, "tags"))


def page_compare(name, repo, q):
    heads = refs(repo)
    default = default_branch(repo, heads)
    if not default:
        return empty_repo(name)
    base = q.get("base") or default
    head = q.get("head") or ""
    if head == base:
        head = ""

    def sel(field, cur):
        opts = "".join(f'<option value="{e(b["name"])}"{" selected" if b["name"] == cur else ""}>{e(b["name"])}</option>'
                       for b in heads)
        if cur and cur not in {b["name"] for b in heads}:
            opts = f'<option selected value="{e(cur)}">{e(cur)}</option>' + opts
        if field == "head" and not cur:
            opts = '<option value="" selected>— choisir —</option>' + opts
        return f'<select name="{field}" onchange="this.form.submit()">{opts}</select>'

    form = (f'<form method="get" action="{url(name, "compare")}" class="bar">{ICON_BRANCH}'
            f'<span class="muted">base :</span>{sel("base", base)}<span>←</span>'
            f'<span class="muted">comparer :</span>{sel("head", head)}</form>')
    if not head:
        body = form + '<div class="box empty">Choisissez une branche à comparer avec la base.</div>'
        return page(f"Comparer · {name}", body, repo_header(name, "compare"))
    bsha, hsha = resolve(repo, base), resolve(repo, head)
    commits = parse_log(git(repo, "log", f"--format={LOG_FMT}", "--max-count=250", f"{bsha}..{hsha}"))
    diff, trunc = git(repo, "diff", "-M", "--no-color", "--no-ext-diff", f"{bsha}...{hsha}", limit=MAX_DIFF)
    files = parse_diff(diff)
    summary = (f'<div class="flash"><b>{len(commits)}</b> commit{"s" if len(commits) > 1 else ""} '
               f'dans <span class="mono">{e(head)}</span> absent{"s" if len(commits) > 1 else ""} de '
               f'<span class="mono">{e(base)}</span>.</div>')
    body = form + summary + commit_rows(name, commits) + '<h3>Fichiers modifiés</h3>' + render_diff(files, trunc)
    return page(f"{base}...{head} · {name}", body, repo_header(name, "compare", head))


def page_error(status, message):
    body = (f'<div class="box empty"><h2 style="margin-top:0">{status}</h2><p>{e(message)}</p>'
            f'<a class="btn" href="/">Retour aux dépôts</a></div>')
    return page(f"Erreur {status}", body)


# --------------------------------------------------------------------------- routing

def route(raw_path):
    u = urlsplit(raw_path)
    path = unquote(u.path)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if path in ("", "/"):
        return 200, "text/html; charset=utf-8", page_index(q), {}
    if path == "/favicon.ico":
        return 204, "text/plain", b"", {}
    p = path.strip("/")
    if "/-/" in p:
        name, _, rest = p.partition("/-/")
    else:
        name, rest = p, "tree"
    repos = find_repos()
    if name not in repos:
        raise NotFound(f"Dépôt introuvable : {name}")
    repo = repos[name]
    action, _, arg = rest.partition("/")
    handlers = {"tree": page_tree, "blob": page_blob, "commits": page_commits,
                "branches": page_branches, "tags": page_tags, "compare": page_compare}
    if action == "raw":
        return page_raw(name, repo, q)
    if action == "commit" and arg:
        return 200, "text/html; charset=utf-8", page_commit(name, repo, arg), {}
    if action in handlers:
        return 200, "text/html; charset=utf-8", handlers[action](name, repo, q), {}
    raise NotFound("Page introuvable")


class Handler(BaseHTTPRequestHandler):
    server_version = "GitExplorer/1.0"

    def do_GET(self):
        try:
            status, ctype, body, headers = route(self.path)
        except NotFound as ex:
            status, ctype, body, headers = 404, "text/html; charset=utf-8", page_error(404, str(ex)), {}
        except GitError as ex:
            status, ctype, body, headers = 500, "text/html; charset=utf-8", page_error(500, f"Erreur git : {ex}"), {}
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            status, ctype, body, headers = 500, "text/html; charset=utf-8", page_error(500, "Erreur interne (voir les logs du conteneur)."), {}
        if isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main():
    print(f"Explorateur Git : http://0.0.0.0:{PORT}  (dépôts : {REPOS_DIR})", flush=True)
    print(f"{len(find_repos())} dépôt(s) trouvé(s)", flush=True)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
