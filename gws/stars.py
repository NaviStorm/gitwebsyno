"""Dépôts favoris : propres à chaque compte, affichés en tête de l'accueil."""
from urllib.parse import quote

from .i18n import T
from .config import redirect, REQ, url
from .db import _db_write, db

ICON_STAR = ('<svg class="ico star{cls}" viewBox="0 0 16 16"><path stroke-linejoin="round" '
             'd="M8 1.4l2 4.2 4.6.6-3.4 3.2.9 4.6L8 11.8 3.9 14l.9-4.6L1.4 6.2 6 5.6Z"/></svg>')


def stars():
    """Noms des dépôts favoris de la personne connectée (droits non vérifiés)."""
    user = getattr(REQ, "user", None)
    if not user:
        return set()
    with db() as con:
        return {r["repo"] for r in con.execute("SELECT repo FROM stars WHERE user_id=?", (user["id"],))}


def star_button(name, starred, back, label=False):
    """Étoile à cocher. back : page où revenir ; label : avec le mot « Favori » à côté."""
    title = T("Retirer des favoris") if starred else T("Ajouter aux favoris")
    icon = ICON_STAR.replace("{cls}", " on" if starred else "")
    return (f'<form method="post" action="{url(name, "star")}" class="starform"><input type="hidden" name="on" value="{"0" if starred else "1"}">'
            f'<input type="hidden" name="back" value="{back}"><button class="{"btn small" if label else "iconbtn"}" title="{title}" '
            f'aria-label="{title}" aria-pressed="{"true" if starred else "false"}">{icon}{" " + T("Favori") if label else ""}</button></form>')


def post_star(name, f):
    """Ajoute ou retire un favori (le droit de voir le dépôt est déjà vérifié)."""
    with _db_write, db() as con:
        if f.get("on") == "1":
            con.execute("INSERT OR IGNORE INTO stars(user_id,repo) VALUES(?,?)", (REQ.user["id"], name))
        else:
            con.execute("DELETE FROM stars WHERE user_id=? AND repo=?", (REQ.user["id"], name))
    back = {"home": "/", "ns": "/" + quote(name.split("/")[0])}
    return redirect(back.get(f.get("back"), url(name)))
