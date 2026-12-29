"""Extraits de code partagés (l'équivalent de Gist) : un ou plusieurs fichiers texte qui appartiennent à un compte.

Visibilité : « private » (l'auteur seul, pas même les administrateurs), « shared » (comptes choisis),
« internal » (tous les comptes), « public » (toute personne qui a le lien, sans compte ; demande une confirmation).
L'adresse contient un identifiant tiré au hasard. Un extrait qu'on ne peut pas lire répond comme s'il n'existait pas.
"""
import io
import secrets
import zipfile
from urllib.parse import quote, urlencode

from .i18n import T, TDict
from .config import e, HTML, NotFound, redirect, REQ
from .db import _db_write, db, now_iso, public_url
from .accounts import acc, audit, list_users
from .secretscan import allow_box, refusal, scan_change, split_levels
from .web import avatar, flash_from, human_size, ICON_CODE, ICON_COPY, ICON_FILE, lang_of, md_block, mini_form, page, when

BASE = "/-/snippets"
VISIBILITY = TDict({"private": "Privé", "shared": "Comptes choisis", "internal": "Tous les comptes", "public": "Public"})
VIS_ICON = {"private": "🔒", "shared": "👥", "internal": "🏠", "public": "🌍"}
VIS_HELP = TDict({"private": "Vous seul pouvez le lire.", "shared": "Vous et les comptes cochés ci-dessous.",
                  "internal": "Toute personne qui a un compte ici.", "public": "Toute personne qui a le lien, même sans compte."})
MAX_FILES, MAX_CHARS, LIST_LIMIT = 20, 1_000_000, 300


# --------------------------------------------------------------------------- base

def _load(slug):
    with db() as con:
        r = con.execute("SELECT s.*, u.username AS owner, u.active AS owner_active FROM snippets s JOIN users u ON u.id=s.user_id "
                        "WHERE s.slug=?", (slug,)).fetchone()
        if not r:
            return None
        s = dict(r)
        s["files"] = [dict(f) for f in con.execute("SELECT name, content FROM snippet_files WHERE snippet_id=? ORDER BY position", (s["id"],))]
        s["shares"] = {x[0] for x in con.execute("SELECT user_id FROM snippet_shares WHERE snippet_id=?", (s["id"],))}
    return s


def _owns(s):
    return bool(REQ.user) and s["user_id"] == REQ.user["id"]


def _can_read(s):
    if not REQ.user:
        return s["visibility"] == "public" and bool(s["owner_active"])
    return _owns(s) or s["visibility"] in ("internal", "public") or s["visibility"] == "shared" and REQ.user["id"] in s["shares"]


def _can_delete(s):
    """L'auteur ; un administrateur aussi, pour retirer un extrait ouvert à tous."""
    return _owns(s) or acc().admin and s["visibility"] in ("internal", "public")


def _get(slug):
    s = _load(slug)
    if not s or not _can_read(s):
        raise NotFound(T("Extrait introuvable"))
    return s


# --------------------------------------------------------------------------- affichage

def _badge(s):
    v = s["visibility"]
    return f'<span class="badge{" private" if v == "public" else ""}" title="{e(VIS_HELP[v])}">{VIS_ICON[v]} {e(VISIBILITY[v])}</span>'


def _name(s):
    return s["title"] or s["files"][0]["name"]


def public_get(path):
    """Page demandée sans connexion : l'extrait s'il est public, sinon None (connexion, qu'il existe ou non)."""
    if not path.startswith(BASE + "/"):
        return None
    sub = path[len(BASE) + 1:]
    s = _load(sub.split("/")[0])
    return route_get(sub, {}) if s and _can_read(s) else None


def route_get(sub, q):
    if not sub:
        return page_list(q)
    if sub == "new":
        return _form_page(None, _blank(), q.get("err", ""))
    slug, _, action = sub.partition("/")
    s = _get(slug)
    if not action:
        return 200, HTML, page_snippet(s, q), {"X-Robots-Tag": "noindex"}
    if action == "edit" and _owns(s):
        return _form_page(s, s, q.get("err", ""))
    if action == "zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in s["files"]:
                z.writestr(f["name"], f["content"])
        return 200, "application/zip", buf.getvalue(), {"Content-Disposition": f'attachment; filename="{slug}.zip"', "X-Robots-Tag": "noindex"}
    kind, _, n = action.partition("/")
    if kind == "raw" and n.isascii() and n.isdigit() and len(n) < 4 and int(n) < len(s["files"]):
        f = s["files"][int(n)]
        return 200, "text/plain; charset=utf-8", f["content"], {
            "Content-Security-Policy": "sandbox; default-src 'none'", "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex",
            "Content-Disposition": "inline; filename*=UTF-8''" + quote(f["name"], safe="")}
    raise NotFound(T("Page introuvable"))


def page_list(q):
    uid = REQ.user["id"]
    tab = q.get("tab") if q.get("tab") in ("shared", "all") else "mine"
    where = {"mine": "s.user_id=?",
             "shared": "s.visibility='shared' AND EXISTS(SELECT 1 FROM snippet_shares x WHERE x.snippet_id=s.id AND x.user_id=?)",
             "all": "s.visibility IN ('internal','public') AND s.user_id!=?"}[tab]
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT s.*, u.username AS owner, (SELECT COUNT(*) FROM snippet_files f WHERE f.snippet_id=s.id) AS n, "
            "(SELECT name FROM snippet_files f WHERE f.snippet_id=s.id ORDER BY position LIMIT 1) AS first "
            f"FROM snippets s JOIN users u ON u.id=s.user_id WHERE {where} ORDER BY s.updated DESC, s.id DESC LIMIT {LIST_LIMIT}", (uid,))]
    items = ""
    for s in rows:
        title = s["title"] or s["first"]
        items += (f'<tr data-name="{e((title + " " + s["first"] + " " + s["owner"]).lower())}"><td class="n pr-row">{ICON_CODE}<div>'
                  f'<a class="t" href="{BASE}/{s["slug"]}">{e(title)}</a> {_badge(s)}<div class="muted small"><b>{e(s["owner"])}</b> · '
                  f'{e(s["first"])}{" + " + str(s["n"] - 1) if s["n"] > 1 else ""} · {T("modifié {when}", when=when(s["updated"]))}</div></div></td></tr>')
    tabs = "".join(f'<a class="{"on" if k == tab else ""}" href="{BASE}{"" if k == "mine" else "?tab=" + k}">{lbl}</a>'
                   for k, lbl in (("mine", T("Mes extraits")), ("shared", T("Partagés avec moi")), ("all", T("Ouverts à tous"))))
    body = (flash_from(q) + f'<h2 style="margin-top:0">{T("Extraits de code")}</h2>'
            f'<div class="bar"><input type="search" id="gws-filter" placeholder="{T("Filtrer les extraits…")}"><span class="grow"></span>'
            f'<a class="btn green" href="{BASE}/new">{T("Nouvel extrait")}</a></div>'
            f'<div class="box"><div class="boxhead subtabs">{tabs}</div>'
            + (f'<table class="list"><tbody>{items}</tbody></table>' if items else f'<div class="empty">{T("Aucun extrait ici.")}</div>') + "</div>")
    return 200, HTML, page(T("Extraits de code"), body), {}


def page_snippet(s, q):
    link = f'{BASE}/{s["slug"]}'
    owner = e(s["owner"])
    if REQ.user:
        owner = f'<a href="/{quote(s["owner"])}">{owner}</a>'
    btns = f'<a class="btn" href="{link}/zip">⬇ ZIP</a>'
    if _owns(s):
        btns += f'<a class="btn" href="{link}/edit">{T("Modifier")}</a>'
    if _can_delete(s):
        btns += mini_form(link + "/delete", {}, "", T("Supprimer"), "btn red", T("Supprimer cet extrait ?"))
    share = ""
    if _owns(s):
        note = e(VIS_HELP[s["visibility"]])
        if s["visibility"] == "shared":
            names = [u["username"] for u in list_users(True) if u["id"] in s["shares"]]
            note = T("Lisible par vous et : {names}", names=e(", ".join(names) or "—"))
        share = f'<p class="muted small">{VIS_ICON[s["visibility"]]} {note}</p>'
        if s["visibility"] != "private":
            share += (f'<div class="clone" style="margin-bottom:16px"><input id="sniplink" type="text" readonly value="{e(public_url() + link)}">'
                      f'<button type="button" class="btn" data-copy="sniplink">{T("Copier le lien")}</button></div>')
    files = ""
    for i, f in enumerate(s["files"]):
        text = f["content"]
        if f["name"].lower().endswith((".md", ".markdown")):
            content = md_block(text, f"snip{i}")
        else:
            lines = text.removesuffix("\n").split("\n")
            nums = "".join(f'<a id="F{i}L{n}" href="#F{i}L{n}">{n}</a>' for n in range(1, len(lines) + 1))
            content = (f'<div class="blob"><pre class="nums">{nums}</pre>'
                       f'<pre><code data-lang="{e(lang_of(f["name"]))}">{e(chr(10).join(lines))}</code></pre></div>')
        files += (f'<div class="box"><div class="boxhead sniphead">{ICON_FILE}<b>{e(f["name"])}</b> '
                  f'<span class="muted small">{human_size(len(text.encode("utf-8")))}</span><span class="grow"></span>'
                  f'<button type="button" class="btn small" data-copytext="{e(text)}" title="{T("Copier le contenu")}">{ICON_COPY} {T("Copier")}</button>'
                  f'<a class="btn small" href="{link}/raw/{i}">{T("Brut")}</a></div>{content}</div>')
    head = (f'<div class="ihead"><h1>{e(_name(s))}</h1><span class="ibtns">{btns}</span></div>'
            f'<div class="bar isub">{_badge(s)}<span class="muted">{avatar(s["owner"])} <b>{owner}</b> · '
            f'{T("modifié {when}", when=when(s["updated"]))}</span></div>')
    return page(f"{_name(s)} · {T('Extraits de code')}", head + flash_from(q) + share + files)


# --------------------------------------------------------------------------- formulaire

FORM_JS = r"""
(function(){
  var box=document.getElementById('snipfiles'),tpl=document.getElementById('snipfile'),form=box.closest('form');
  function count(){var r=box.querySelectorAll('.snipfile');r.forEach(function(x){x.querySelector('.snipdel').hidden=r.length<2})}
  document.getElementById('snipadd').addEventListener('click',function(){
    box.appendChild(tpl.content.cloneNode(true)); count(); box.lastElementChild.querySelector('input').focus()});
  box.addEventListener('click',function(ev){var b=ev.target.closest('.snipdel'); if(b){b.closest('.snipfile').remove(); count()}});
  function vis(){var v=form.querySelector('[name=visibility]:checked').value;
    document.getElementById('snipshare').hidden=v!=='shared'; document.getElementById('snippublic').hidden=v!=='public'}
  form.querySelectorAll('[name=visibility]').forEach(function(r){r.addEventListener('change',vis)}); vis(); count();
})();
"""


def _blank():
    return dict(title="", visibility="private", shares=set(), files=[dict(name="", content="")])


def _file_html(name="", content=""):
    return (f'<div class="box snipfile"><div class="boxhead sniphead"><input type="text" name="fname" maxlength="100" value="{e(name)}" '
            f'placeholder="{T("Nom du fichier, avec son extension")}" aria-label="{T("Nom du fichier, avec son extension")}" style="width:320px;max-width:100%">'
            f'<span class="grow"></span><button type="button" class="btn small red snipdel">{T("Retirer")}</button></div>'
            # Le navigateur retire le premier saut de ligne d'un textarea : on en ajoute un.
            f'<textarea name="ftext" rows="14" class="editor mono" spellcheck="false" aria-label="{T("Contenu")}" style="border:0;margin:0">\n{e(content)}</textarea></div>')


def _form_page(old, s, err="", blocked=False, status=200):
    """old : extrait enregistré (None : nouveau) ; s : valeurs du formulaire."""
    was_public = bool(old) and old["visibility"] == "public"
    choices = "".join(
        f'<label class="snipvis"><input type="radio" name="visibility" value="{k}"{" checked" if k == s["visibility"] else ""}> '
        f'<span>{VIS_ICON[k]} <b>{e(lbl)}</b> <span class="muted">{e(VIS_HELP[k])}</span></span></label>' for k, lbl in VISIBILITY.items())
    people = "".join(f'<label><input type="checkbox" name="share" value="{u["id"]}"{" checked" if u["id"] in s["shares"] else ""}> '
                     f'{avatar(u["username"])} {e(u["username"])}</label>' for u in list_users(True) if u["id"] != REQ.user["id"])
    confirm = ("" if was_public else
               f'<label><input type="checkbox" name="confirm_public" value="1"> {T("Je confirme : toute personne qui a le lien pourra lire cet extrait et mon identifiant, sans se connecter.")}</label>')
    act = f'{BASE}/{old["slug"]}/edit' if old else BASE + "/new"
    back = f'{BASE}/{old["slug"]}' if old else BASE
    title = T("Modifier l’extrait") if old else T("Nouvel extrait")
    body = ((f'<div class="flash err">{e(err)}</div>' if err else "")
            + f'<form method="post" action="{act}" class="prform"><h2 style="margin-top:0">{title}</h2>'
            f'<input type="text" name="title" class="title" maxlength="200" placeholder="{T("Description (facultative)")}" value="{e(s["title"])}">'
            f'<div id="snipfiles">{"".join(_file_html(f["name"], f["content"]) for f in s["files"])}</div>'
            f'<div class="bar"><button type="button" class="btn" id="snipadd">＋ {T("Ajouter un fichier")}</button></div>'
            f'<div class="box"><div class="boxhead"><b>{T("Qui peut le lire ?")}</b></div><div class="pad">{choices}'
            f'<div id="snipshare" class="snippeople">{people or T("Aucun autre compte.")}</div>'
            f'<div id="snippublic" class="flash warn"{" hidden" if was_public else ""}>{confirm or T("Cet extrait est déjà public.")}</div></div></div>'
            + (allow_box() if blocked else "")
            + f'<div class="bar"><span class="grow"></span><a class="btn" href="{back}">{T("Annuler")}</a>'
              f'<button class="btn green">{T("Enregistrer")}</button></div></form>'
              f'<template id="snipfile">{_file_html()}</template><script>{FORM_JS}</script>')
    return status, HTML, page(title, body), {}


def _read_form(form):
    """Valeurs envoyées, et message d'erreur ("" : tout va bien)."""
    def one(k):
        return form.get(k, [""])[0]
    names, texts = form.get("fname", []), form.get("ftext", [])
    files, err = [], ""
    for name, text in zip(names, texts):
        name, text = name.strip(), text.replace("\r\n", "\n")
        if name or text.strip():
            files.append(dict(name=name or T("extrait{n}.txt", n=len(files) + 1), content=text))
    vis = one("visibility")
    s = dict(title=" ".join(one("title").split())[:200], visibility=vis if vis in VISIBILITY else "private",
             shares={int(x) for x in form.get("share", []) if x.isascii() and x.isdigit() and len(x) < 16}, files=files or _blank()["files"])
    low = [f["name"].lower() for f in files]
    if not any(f["content"].strip() for f in files):
        err = T("L’extrait est vide.")
    elif any(len(n) > 100 or n in (".", "..") or any(c in "/\\" or not c.isprintable() for c in n) for n in low):
        err = T("Nom de fichier invalide : pas de « / » ni de « \\ », 100 caractères au plus.")
    elif len(set(low)) < len(low):
        err = T("Deux fichiers portent le même nom.")
    elif len(files) > MAX_FILES or sum(len(f["content"]) for f in files) > MAX_CHARS:
        err = T("Extrait trop gros : {n} fichiers et 1 million de caractères au plus.", n=MAX_FILES)
    return s, err


def _save(old, form):
    s, err = _read_form(form)
    if err:
        return _form_page(old, s, err, status=422)
    was_public = bool(old) and old["visibility"] == "public"
    if s["visibility"] == "public":
        if not was_public and form.get("confirm_public", [""])[0] != "1":
            return _form_page(old, s, T("Cochez la case de confirmation pour rendre cet extrait public."), status=422)
        # Ce qui devient lisible par tous : pas de clé ni de mot de passe, sauf si l'auteur insiste.
        before = "\n".join(f["content"] for f in old["files"]) if was_public else ""
        block = split_levels([x for f in s["files"] for x in scan_change(f["name"], f["content"], before)])[0]
        if block and form.get("secret_allow", [""])[0] != "1":
            return _form_page(old, s, refusal(block), blocked=True, status=422)
    t = now_iso()
    with _db_write, db() as con:
        if old:
            slug, sid = old["slug"], old["id"]
            con.execute("UPDATE snippets SET title=?, visibility=?, updated=? WHERE id=?", (s["title"], s["visibility"], t, sid))
            con.execute("DELETE FROM snippet_files WHERE snippet_id=?", (sid,))
            con.execute("DELETE FROM snippet_shares WHERE snippet_id=?", (sid,))
        else:
            slug = secrets.token_hex(16)
            sid = con.execute("INSERT INTO snippets(slug,user_id,title,visibility,created,updated) VALUES(?,?,?,?,?,?)",
                              (slug, REQ.user["id"], s["title"], s["visibility"], t, t)).lastrowid
        con.executemany("INSERT INTO snippet_files(snippet_id,position,name,content) VALUES(?,?,?,?)",
                        [(sid, i, f["name"], f["content"]) for i, f in enumerate(s["files"])])
        if s["visibility"] == "shared":
            con.executemany("INSERT INTO snippet_shares(snippet_id,user_id) SELECT ?, id FROM users WHERE id=? AND id!=?",
                            [(sid, u, REQ.user["id"]) for u in s["shares"]])
        if s["visibility"] == "public" and not was_public:
            audit(con, "a rendu public l'extrait « {title} »", title=_name(s))
    return redirect(f"{BASE}/{slug}?" + urlencode({"msg": T("Extrait enregistré.")}))


def route_post(sub, form):
    if sub == "new":
        return _save(None, form)
    slug, _, action = sub.partition("/")
    s = _get(slug)
    if action == "edit" and _owns(s):
        return _save(s, form)
    if action == "delete" and _can_delete(s):
        with _db_write, db() as con:
            con.execute("DELETE FROM snippets WHERE id=?", (s["id"],))
            if not _owns(s):
                audit(con, "a supprimé l'extrait « {title} » de {user}", title=_name(s), user=s["owner"])
        return redirect(BASE + "?" + urlencode({"msg": T("Extrait supprimé.")}))
    raise PermissionError(T("Seul l'auteur de l'extrait peut faire cela."))
