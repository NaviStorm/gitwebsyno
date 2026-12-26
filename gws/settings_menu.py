"""Menu des paramètres d'un dépôt : une page par rubrique, groupées par thème (/-/settings/<rubrique>)."""
import json

from .i18n import T
from .config import e, url
from .accounts import acc
from .notifications import ICON_BELL
from .web import (
    flash_from, ICON_BRANCH, ICON_CAL, ICON_CI, ICON_CODE, ICON_GEAR, ICON_ISSUE, ICON_KEY, ICON_PACKAGE, ICON_TEAM, page, repo_header)


def _line(d):
    return ('<svg class="ico" viewBox="0 0 16 16"><path fill="none" stroke="var(--muted)" stroke-width="1.5" stroke-linecap="round" '
            f'stroke-linejoin="round" d="{d}"/></svg>')


ICON_SERVER = _line("M1.5 2h13v5h-13ZM1.5 9h13v5h-13ZM4 4.5h.5M7.5 4.5H12M4 11.5h.5M7.5 11.5H12")
ICON_SYNC = _line("M2.5 7a5.7 5.7 0 0 1 10.2-2.5M13 1.5v3.2H9.8M13.5 9a5.7 5.7 0 0 1-10.2 2.5M3 14.5v-3.2h3.2")
ICON_IMPORT = _line("M8 1.5v8.5M4.5 6.8 8 10.2l3.5-3.4M1.5 11v3.5h13V11")
ICON_ARCHIVE = _line("M1.5 2h13v3.5h-13ZM2.5 5.5V14h11V5.5M6.5 8.5h3")
ICON_BROWSER = _line("M1.5 2.5h13v11h-13ZM1.5 6h13M4 4.3h.1M6.5 4.3h.1")
ICON_SHIELD = _line("M8 1.2 13.8 3v4.8c0 3.2-2.4 5.5-5.8 7-3.4-1.5-5.8-3.8-5.8-7V3ZM5.5 8l1.8 1.8 3.2-3.4")
ICON_ASTERISK = _line("M2 2h12v12H2ZM8 5v6M5.4 6.5l5.2 3M10.6 6.5l-5.2 3")

ADMIN_PAGES = ("runners", "scan")  # réservées aux administrateurs de gitwebsyno
# Sections de formulaire placées dans une autre rubrique que celle de leur nom.
SECTION_PAGE = {"default": "general", "rename": "general", "wiki": "general", "discussions": "general",
                "transfer": "general", "archive": "general", "delete": "general"}


def menu():
    """[(titre du groupe, [(rubrique, libellé, icône)])], selon les droits du compte."""
    groups = [
        ("", [("general", T("Général"), ICON_GEAR)]),
        (T("Droits"), [("access", T("Accès"), ICON_TEAM), ("audit", T("Historique des accès"), ICON_CAL)]),
        (T("Code et automatisation"), [
            ("branches", "Branches", ICON_BRANCH), ("templates", T("Modèles de demande"), ICON_ISSUE), ("ci", "CI", ICON_CI),
            ("runners", T("Exécuteurs de CI"), ICON_SERVER), ("webhooks", "Webhooks", ICON_BELL), ("mirrors", T("Miroirs"), ICON_SYNC),
            ("import", T("Import GitHub"), ICON_IMPORT),
            ("lfs", "Git LFS", ICON_ARCHIVE), ("pages", T("Pages statiques"), ICON_BROWSER), ("hooks", T("Hooks Git"), ICON_CODE)]),
        (T("Sécurité"), [
            ("deploy", T("Clés de déploiement"), ICON_KEY), ("secrets", T("Variables secrètes de la CI"), ICON_ASTERISK),
            ("deps", T("Alertes sur les dépendances"), ICON_PACKAGE), ("scan", T("Détection de secrets"), ICON_SHIELD)]),
    ]
    admin = acc().admin
    return [(title, [it for it in items if admin or it[0] not in ADMIN_PAGES]) for title, items in groups]


def page_url(name, key):
    if key == "scan":
        return url(name, "secrets")
    return url(name, "settings" if key == "general" else "settings/" + key)


def section_url(name, sec):
    """Page qui contient la section de formulaire « sec »."""
    key = SECTION_PAGE.get(sec, sec)
    known = {k for _, items in menu() for k, _, _ in items}
    return page_url(name, key if key in known else "general")


def _old_links(name):
    """Tout était sur une seule page : un ancien lien /-/settings#mirrors mène à la rubrique voulue."""
    pages = {k: page_url(name, k) for _, items in menu() for k, _, _ in items if k not in ("general", "scan")}
    data = json.dumps(pages).replace("<", "\\u003c")
    return (f'<script>(function(){{var p={data},h=location.hash.slice(1);'
            'if(Object.prototype.hasOwnProperty.call(p,h))location.replace(p[h]+location.search);})();</script>')


def settings_page(name, key, body, q=None):
    """Page complète : menu à gauche, rubrique à droite."""
    nav, current = "", ""
    for title, items in menu():
        links = ""
        for k, label, icon in items:
            on = k == key
            current = label if on else current
            links += f'<li><a href="{page_url(name, k)}"{" class=\"on\" aria-current=\"page\"" if on else ""}>{icon}<span>{e(label)}</span></a></li>'
        nav += (f'<h3>{e(title)}</h3>' if title else "") + f"<ul>{links}</ul>"
    html = (f'<div class="set"><nav class="setnav" aria-label="{T("Paramètres")}"><input type="checkbox" id="setmenu">'
            f'<label for="setmenu" class="btn">☰ {T("Paramètres")} · {e(current)}</label><div class="setlist">{nav}</div></nav>'
            f'<div class="setmain">{flash_from(q) if q is not None else ""}{body}</div></div>')
    if key == "general":
        html = _old_links(name) + html
    return page(f"{current} · {T('Paramètres')} · {name}", html, repo_header(name, "settings"))
