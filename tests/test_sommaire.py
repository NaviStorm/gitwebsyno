"""Sommaire des documents Markdown : titres, ancres, volet et droits (voir gws/toc.py)."""
import html
import json
import re
import sys
import time
import unittest

from outils import Cas, Client, RACINE

sys.path.insert(0, RACINE)

from gws import toc  # noqa: E402


def titres(texte):
    return [(h["level"], h["text"], h["id"]) for h in toc.headings(texte)]


def volet(page):
    """[(niveau, texte, ancre)] du volet d'une page, ou None s'il n'y a pas de volet."""
    m = re.search(r'<nav class="sommaire".*?</nav>', page, re.S)
    return m and [(int(n), html.unescape(t), html.unescape(a))
                  for n, a, t in re.findall(r'<li class="niveau-(\d)"><a href="#([^"]*)">(.*?)</a></li>', m.group(), re.S)]


EXEMPLE = """# NovaOS

## Feuille de route

### Avant le réseau (0.27)

```sh
# ceci est un commentaire, pas un titre
```

## Choix techniques
"""


class Titres(unittest.TestCase):
    def test_exemple_du_mandat(self):
        self.assertEqual(titres(EXEMPLE), [
            (1, "NovaOS", "novaos"), (2, "Feuille de route", "feuille-de-route"),
            (3, "Avant le réseau (0.27)", "avant-le-réseau-027"), (2, "Choix techniques", "choix-techniques")])

    def test_texte_seul(self):
        for source, texte, ancre in (
                ("Été à Noël", "Été à Noël", "été-à-noël"), ("Le `code <b>` ici", "Le code <b> ici", "le-code-b-ici"),
                ("Voir [la **suite**](page_(1).md \"x\")", "Voir la suite", "voir-la-suite"), ("🚀 Départ", "🚀 Départ", "-départ"),
                ("**Gras** _it_ ~~non~~ mon_nom_long", "Gras it non mon_nom_long", "gras-it-non-mon_nom_long"),
                ("2 * 3 * 4", "2 * 3 * 4", "2--3--4"), (r"\*a\* &amp; b", "*a* & b", "a--b"), ("a <!-- c --><br>b", "a b", "a-b"),
                ("Fin ##", "Fin", "fin"), ("C#", "C#", "c"), ("[a][r] [r] [z]", "a r [z]", "a-r-z"), ("🚀", "🚀", "section"),
                ("Array<string | int>", "Array<string | int>", "arraystring--int")):
            with self.subTest(source):
                self.assertEqual(titres(f"## {source}\n\n[r]: http://x\n"), [(2, texte, ancre)])

    def test_identiques(self):
        self.assertEqual([i for _, _, i in titres("# Note\n## Note\n### Note\n# Note-1\n#### Note\n")],
                         ["note", "note-1", "note-2", "note-1-1", "note-3"])

    def test_ce_qui_n_est_pas_un_titre(self):
        for texte in ("```\n# a\n```\n", "~~~~\n# a\n~~~\n# b\n~~~~\n", "    # a\n", "#a\n", "####### a\n", "<!--\n# a\n-->\n", "<pre>\n\n# a\n</pre>\n",
                      "- x\n\n  ```\n  # a\n  ```\n", "> ```\n> # a\n> ```\n", "a\n\n---\n", "| a |\n|---|\n| # b |\n", "```\n# jamais fermé\n"):
            with self.subTest(texte):
                self.assertEqual(titres(texte), [])

    def test_soulignes_html_et_imbriques(self):
        self.assertEqual(titres("Un\n===\n\nDeux\n---\n"), [(1, "Un", "un"), (2, "Deux", "deux")])
        self.assertEqual(titres('<h1 align="center">\n<img alt="logo">Mon <b>titre</b>\n</h1>\n'), [(1, "Mon titre", "mon-titre")])
        self.assertEqual([(h["id"], h["nested"]) for h in toc.headings("> # a\n\n- ## b\n\n  ### c\n\n# d\n")],
                         [("a", True), ("b", True), ("c", True), ("d", False)])

    def test_id_reserves(self):
        self.assertEqual(titres("# gws-readme\n")[0][2], "titre-gws-readme")
        # Tout id lu par le script commun à toutes les pages doit commencer par gws-.
        from gws.web import JS
        self.assertEqual([i for i in re.findall(r"getElementById\('([^']+)'\)", JS) if not i.startswith("gws-")], [])

    def test_limite(self):
        def compte(texte):
            r = toc.document(texte, "gws-readme", "")
            return [n for n, _, _ in volet(r)], "Document très long" in r
        self.assertEqual(compte("## T\n" * 500), ([2] * 500, False))
        self.assertEqual(compte("## T\n### U\n" * 300), ([2] * 300, True))
        self.assertEqual(compte("## T\n### U\n" * 600), ([2] * 500, True))
        self.assertEqual(compte("### U\n" * 501), ([3] * 500, True))

    def test_documents_hostiles(self):
        """Aucun texte de 1 Mo ne bloque le serveur."""
        for texte in ("# " + "*a " * 330_000, ("# " + "[" * 998 + "\n") * 1000, ">" * 1_000_000, "- " * 500_000, "<div>\n" + "<h1 " * 250_000,
                      "a\n-" + " " * 999_000 + "x"):
            t = time.monotonic()
            toc.headings(texte)
            self.assertLess(time.monotonic() - t, 5, texte[:20])


class Volet(Cas):
    def lire(self, depot, chemin, client=None):
        r = (client or self.admin).get(f"/{depot}/-/blob?ref=main&path={chemin}")
        self.assertEqual(r.status, 200)
        return r.texte

    def test_pages(self):
        depot = self.depot()
        c = self.cloner(depot)
        mechant = "## <script>alert(1)</script> <img src=x onerror=alert(2)> `<b>x</b>`\n"
        c.commit("Documents", {
            "README.md": EXEMPLE + "\n> ## Citation\n\n#### Détail\n", "vide.md": "Du texte.\n", "deux.md": "# Un\n\n## Deux\n\n> # Cité\n",
            "mechant.md": mechant * 3, "code.py": "# un\n# deux\n# trois\n"})
        c.git("push", "-q", "origin", "main")
        attendu = [(1, "NovaOS", "novaos"), (2, "Feuille de route", "feuille-de-route"),
                   (3, "Avant le réseau (0.27)", "avant-le-réseau-027"), (2, "Choix techniques", "choix-techniques")]
        for page in (self.admin.get(f"/{depot}").texte, self.lire(depot, "README.md")):
            self.assertEqual(volet(page), attendu)
            # Sans JavaScript : chaque ancre est dans le texte brut, y compris hors du volet, et une seule fois.
            for ancre in [a for _, _, a in attendu] + ["citation", "détail"]:
                self.assertEqual(page.count(f'<span id="{ancre}"></span>'), 1, ancre)
        for nom in ("vide.md", "deux.md", "code.py"):
            page = self.lire(depot, nom)
            self.assertIsNone(volet(page), nom)
            self.assertNotIn('<div class="document"', page)
        page = self.lire(depot, "mechant.md")
        self.assertEqual(volet(page), [(2, "<b>x</b>", "bxb"), (2, "<b>x</b>", "bxb-1"), (2, "<b>x</b>", "bxb-2")])
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<img src=x", page)
        ancres = json.loads(re.search(r"data-titres>(.*?)</script>", page, re.S).group(1))
        self.assertEqual([a[1] for a in ancres], ["bxb", "bxb-1", "bxb-2"])

    def test_depot_prive(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.commit("Secret", {"README.md": "# Alpha\n## Projet-Zeta\n## Gamma\n"})
        c.git("push", "-q", "origin", "main")
        self.assertIn("projet-zeta", self.admin.get(f"/{depot}").texte)
        for client in (Client(self.s), self.compte()):  # sans connexion, puis connecté sans droit sur le dépôt
            for chemin in (f"/{depot}", f"/{depot}/-/blob?ref=main&path=README.md"):
                r = client.get(chemin)
                self.assertNotEqual(r.status, 200, chemin)
                self.assertNotIn("zeta", r.texte.lower())
