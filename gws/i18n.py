"""Traduction de l'interface (français d'origine, anglais).

Les textes restent écrits en français dans le code et passent par T() :
T("Bonjour {name}", name=x). En anglais, la traduction est cherchée dans lang_en.EN
(clé = texte français) ; un texte absent du dictionnaire reste en français.

Langue d'une requête : celle choisie dans « Mon compte », sinon celle du navigateur
(en-tête Accept-Language), sinon l'anglais si le navigateur ne demande pas le français.
"""
from contextlib import contextmanager

from .config import REQ
from .lang_en import EN

LANGS = {"fr": "Français", "en": "English"}
DEFAULT_LANG = "en"
TABLES = {"en": EN}


def lang():
    return getattr(REQ, "lang", None) or "fr"


def T(s, **kw):
    """Texte traduit dans la langue de la requête ; kw remplit les {champs}."""
    tr = TABLES.get(lang())
    if tr:
        s = tr.get(s, s)
    return s.format(**kw) if kw else s


class TDict(dict):
    """Dictionnaire de libellés français traduits à la lecture (constantes de module)."""

    def __getitem__(self, k):
        return T(dict.__getitem__(self, k))

    def get(self, k, default=None):
        return self[k] if k in self else default

    def items(self):
        return [(k, self[k]) for k in self]

    def values(self):
        return [self[k] for k in self]


class TList(list):
    """Liste de libellés français traduits à la lecture (noms des mois)."""

    def __getitem__(self, i):
        return T(list.__getitem__(self, i))


def browser_lang(header):
    """Première langue prise en charge de l'en-tête Accept-Language (poids q respectés)."""
    best, best_q = None, -1.0
    for i, part in enumerate((header or "").split(",")):
        code, _, params = part.strip().partition(";")
        code = code.strip().lower().split("-")[0]
        q = 1.0
        for p in params.split(";"):
            k, _, v = p.strip().partition("=")
            if k == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if code in LANGS and q > best_q:
            best, best_q = code, q
    return best or DEFAULT_LANG


def user_lang(user, header=""):
    """Langue d'un compte : son choix, sinon celle du navigateur (header), sinon la langue par défaut."""
    pref = (user or {}).get("lang") if user else ""
    if pref in LANGS:
        return pref
    if header:
        return browser_lang(header)
    return (user or {}).get("browser_lang") or DEFAULT_LANG


@contextmanager
def lang_as(code):
    """Bascule temporairement la langue (ex. e-mail dans la langue du destinataire)."""
    old = getattr(REQ, "lang", None)
    REQ.lang = code if code in LANGS else DEFAULT_LANG
    try:
        yield
    finally:
        REQ.lang = old
