"""Pages d'aide de l'interface. Le texte de chaque page est dans help/<page>.<langue>.html ; {{URL}} y devient l'adresse du site."""
import os
import re

from .i18n import lang, lang_as, LANGS, T
from .config import e
from .db import public_url
from .web import page

HELP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "help")
CI = "/-/help/ci"
STYLE = """<style>
.help{display:grid;grid-template-columns:220px minmax(0,1fr);gap:32px;max-width:1080px}
.help nav{position:sticky;top:16px;align-self:start;display:flex;flex-direction:column;gap:8px;padding-top:28px}
.help .markdown{padding:0}.help .markdown pre{overflow-wrap:normal}.help th{text-align:left}.help td{vertical-align:top}
.help td:first-child{min-width:110px}.help h2{margin-top:36px}.help li{margin:4px 0}
@media (max-width:800px){.help{display:block}.help nav{position:static;padding:0 0 8px}}
</style>"""


def help_link(anchor=""):
    """Lien vers l'aide de la CI, à une rubrique donnée."""
    return f'<a href="{CI}{"#" + anchor if anchor else ""}">{T("Aide de la CI")}</a>'


def page_help_ci(q):
    """Aide dans la langue de l'interface, ou celle de ?lang= pour lire l'autre version."""
    with lang_as(q["lang"] if q.get("lang") in LANGS else lang()):
        with open(os.path.join(HELP_DIR, f"ci.{lang()}.html"), encoding="utf-8") as fh:
            text = fh.read().replace("{{URL}}", e(public_url().rstrip("/")))
        toc = "".join(f'<a href="#{i}">{t}</a>' for i, t in re.findall(r'<h2 id="(\w+)">(.*?)</h2>', text))
        others = " · ".join(f'<a href="{CI}?lang={k}" lang="{k}">{v}</a>' for k, v in LANGS.items() if k != lang())
        return page(T("Aide de la CI"),
                    f'{STYLE}<div class="bar"><h2 style="margin:0">{T("Aide de la CI")}</h2><span class="grow"></span>{others}</div>'
                    f'<div class="help"><nav>{toc}</nav><div class="markdown">{text}</div></div>')
