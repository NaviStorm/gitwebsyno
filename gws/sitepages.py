"""Pages statiques : un site HTML publié depuis une branche (et un dossier) du dépôt, comme GitHub Pages.

Le site est servi sous /<dépôt>/-/site/<jeton>/… avec « Content-Security-Policy: sandbox » sans allow-same-origin :
son JavaScript tourne dans une origine opaque et ne peut ni lire la session ni agir dans gitwebsyno.
Les cookies ne suivent donc pas : le jeton dans l'URL (signé, 12 h, lié au compte et au dépôt) donne la lecture
du site à ses images et feuilles de style. Un site public utilise le jeton « public » et s'ouvre sans compte.
Réglages dans la config git du dépôt : gitwebsyno.pages, gitwebsyno.pagesBranch, gitwebsyno.pagesDir, gitwebsyno.pagesPublic.
"""
import hashlib
import hmac
import mimetypes
import posixpath
import re
import time
from urllib.parse import quote, unquote, urlsplit

from .config import e, redirect, REQ, url
from .db import hook_secret
from .gitrepo import branch_sha, default_branch, gconf, git, refs
from .i18n import T

SITE_RE = re.compile(r"^/(.+?)/-/site/([A-Za-z0-9_-]+)(/.*)?$")
TTL = 12 * 3600
CSP = ("sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-modals allow-downloads; "
       "frame-ancestors 'self'")
DIRS = ("", "docs")


def settings(repo):
    return {"enabled": gconf(repo, "gitwebsyno.pages", "false") == "true",
            "branch": gconf(repo, "gitwebsyno.pagesBranch", "") or ("gh-pages" if branch_sha(repo, "gh-pages") else default_branch(repo) or "main"),
            "dir": gconf(repo, "gitwebsyno.pagesDir", "") if gconf(repo, "gitwebsyno.pagesDir", "") in DIRS else "",
            "public": gconf(repo, "gitwebsyno.pagesPublic", "false") == "true"}


def _sig(uid, name, exp):
    return hmac.new(hook_secret().encode(), f"site|{uid}|{name}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def make_token(uid, name):
    exp = int(time.time()) + TTL
    return f"{uid}-{exp}-{_sig(uid, name, exp)}"


def check_token(tok, name):
    """→ id du compte si le jeton est valide pour ce dépôt, sinon None."""
    parts = tok.split("-")
    if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    uid, exp = int(parts[0]), int(parts[1])
    if exp < time.time() or not hmac.compare_digest(parts[2], _sig(uid, name, exp)):
        return None
    return uid


def site_url(name, repo):
    """Adresse d'entrée affichée aux utilisateurs (elle redirige vers l'URL à jeton)."""
    return url(name, "pages") + "/"


def link(name, repo):
    s = settings(repo)
    if not s["enabled"] or not branch_sha(repo, s["branch"]):
        return ""
    return f'<a class="muted" href="{site_url(name, repo)}" target="_blank" rel="noopener">🌐 {T("Site")}</a>'


def enter(name, repo, rest):
    """/<dépôt>/-/pages/… (compte connecté, droit de lecture vérifié par l'appelant) → URL à jeton."""
    from .config import NotFound
    s = settings(repo)
    if not s["enabled"]:
        raise NotFound(T("Les pages statiques ne sont pas activées pour ce dépôt."))
    tok = "public" if s["public"] else make_token(REQ.user["id"], name)
    return redirect(url(name, f"site/{tok}") + "/" + quote(rest.lstrip("/")))


def _not_found(repo, sha, base, msg):
    page404 = _blob(repo, sha, posixpath.join(base, "404.html") if base else "404.html")
    body = page404 if page404 is not None else (msg + "\n").encode("utf-8")
    ctype = "text/html; charset=utf-8" if page404 is not None else "text/plain; charset=utf-8"
    return 404, ctype, body, {"Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def _kind(repo, sha, path):
    return git(repo, "cat-file", "-t", f"{sha}:{path}" if path else f"{sha}^{{tree}}", check=False).strip()


def _blob(repo, sha, path):
    if _kind(repo, sha, path) != "blob":
        return None
    return git(repo, "cat-file", "blob", f"{sha}:{path}", binary=True)


def serve(raw_path):
    """Requête /<dépôt>/-/site/<jeton>/<chemin>, avant toute redirection vers la connexion. None : pas pour nous."""
    from .accounts import Access, get_user, READ
    from .gitrepo import find_repos
    from .lfs import obj_path, parse_pointer
    u = urlsplit(raw_path)
    m = SITE_RE.match(unquote(u.path))
    if not m:
        return None
    name, tok, sub = m.group(1), m.group(2), m.group(3)
    repos = find_repos()
    repo = repos.get(name) or find_repos(True).get(name)
    denied = (404, "text/plain; charset=utf-8", (T("Site introuvable ou accès refusé.") + "\n").encode("utf-8"),
              {"Referrer-Policy": "no-referrer"})
    if not repo:
        return denied
    s = settings(repo)
    if not s["enabled"]:
        return denied
    if tok == "public":
        if not s["public"]:
            return denied
    else:
        uid = check_token(tok, name)
        user = get_user(uid=uid) if uid else None
        if not (user and user["active"] and Access(user).repo(name) >= READ):
            # Jeton expiré : on repasse par l'entrée, qui en donne un nouveau après connexion.
            return redirect(url(name, "pages") + "/" + quote((sub or "/").lstrip("/")))
    if sub is None:
        return redirect(url(name, f"site/{tok}") + "/")
    sha = branch_sha(repo, s["branch"])
    if not sha:
        return (404, "text/plain; charset=utf-8", (T("La branche {branch} n’existe pas encore.", branch=s["branch"]) + "\n").encode("utf-8"),
             {"Referrer-Policy": "no-referrer"})
    rel = posixpath.normpath("/" + sub).lstrip("/")
    if rel == ".":
        rel = ""
    if any(p.startswith(".") for p in rel.split("/") if p):
        return _not_found(repo, sha, s["dir"], T("Page introuvable"))
    path = posixpath.join(s["dir"], rel) if s["dir"] else rel
    kind = _kind(repo, sha, path)
    if kind == "tree":
        if not sub.endswith("/"):
            return redirect(url(name, f"site/{tok}") + "/" + quote(rel) + "/")
        path = posixpath.join(path, "index.html") if path else "index.html"
        kind = _kind(repo, sha, path)
    elif kind != "blob" and not posixpath.splitext(path)[1] and _kind(repo, sha, path + ".html") == "blob":
        path, kind = path + ".html", "blob"
    if kind != "blob":
        return _not_found(repo, sha, s["dir"], T("Page introuvable"))
    data = git(repo, "cat-file", "blob", f"{sha}:{path}", binary=True)
    ptr = parse_pointer(data)
    if ptr:
        try:
            data = open(obj_path(repo, ptr[0]), "rb")
        except OSError:
            pass
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if mime.startswith("text/") or mime in ("application/javascript", "application/json", "image/svg+xml"):
        mime += "; charset=utf-8"
    return 200, mime, data, {"Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer",
                             "X-Content-Type-Options": "nosniff", "Access-Control-Allow-Origin": "*"}


# --------------------------------------------------------------------------- paramètres du dépôt

def settings_inner(name, repo, is_owner, dis):
    s = settings(repo)
    branches = sorted(r["name"] for r in refs(repo, "heads"))
    if s["branch"] not in branches:
        branches.append(s["branch"])
    opts = "".join(f'<option value="{e(b)}"{" selected" if b == s["branch"] else ""}>{e(b)}</option>' for b in branches)
    dopts = "".join(f'<option value="{d}"{" selected" if d == s["dir"] else ""}>/{d}</option>' for d in DIRS)
    pub_dis = dis if is_owner else " disabled"
    live = ""
    if s["enabled"]:
        live = (f'<p>{T("Site en ligne :")} <a href="{site_url(name, repo)}" target="_blank" rel="noopener" class="mono">'
                f'{e(site_url(name, repo))}</a></p>' if branch_sha(repo, s["branch"])
                else f'<p class="ko">{T("La branche {branch} n’existe pas encore.", branch=e(s["branch"]))}</p>')
    return (live
            + f'<label><input type="checkbox" name="enabled" value="1"{" checked" if s["enabled"] else ""}{dis}> '
              f'{T("Publier un site statique depuis ce dépôt")}</label>'
            f'<div class="grid2"><div><label class="lbl">{T("Branche")}</label><select name="branch"{dis}>{opts}</select></div>'
            f'<div><label class="lbl">{T("Dossier")}</label><select name="dir"{dis}>{dopts}</select></div></div>'
            f'<label><input type="checkbox" name="public" value="1"{" checked" if s["public"] else ""}{pub_dis}> '
            f'{T("Site public : visible sans compte gitwebsyno (réservé aux propriétaires)")}</label>'
            f'<p class="muted small">{T("Le site est servi tel quel (HTML, CSS, JavaScript, images) : index.html pour un dossier, 404.html pour une page absente. Il s’ouvre dans un bac à sable : son JavaScript ne peut pas agir dans gitwebsyno. Sans « Site public », il faut pouvoir lire le dépôt.")}</p>'
            f'<div class="bar"><span class="grow"></span><button class="btn green"{dis}>{T("Enregistrer")}</button></div>')


def post_settings(name, repo, f, is_owner, done):
    from .accounts import audit
    from .db import _db_write, db
    old = settings(repo)
    branch = (f.get("branch") or "").strip()
    if branch and not re.fullmatch(r"[A-Za-z0-9._/\-]{1,200}", branch):
        return done(err=T("Nom de branche invalide."))
    d = f.get("dir", "")
    if d not in DIRS:
        return done(err=T("Dossier invalide."))
    on, pub = bool(f.get("enabled")), bool(f.get("public")) if is_owner else old["public"]
    git(repo, "config", "gitwebsyno.pages", "true" if on else "false")
    if branch:
        git(repo, "config", "gitwebsyno.pagesBranch", branch)
    git(repo, "config", "gitwebsyno.pagesDir", d)
    git(repo, "config", "gitwebsyno.pagesPublic", "true" if pub else "false")
    with _db_write, db() as con:
        if on != old["enabled"]:
            audit(con, "a activé le site statique de {repo}" if on else "a désactivé le site statique de {repo}", repo=name)
        if pub != old["public"]:
            audit(con, "a rendu public le site statique de {repo}" if pub else "a rendu privé le site statique de {repo}",
                  repo=name)
    return done(T("Réglages du site enregistrés."))
