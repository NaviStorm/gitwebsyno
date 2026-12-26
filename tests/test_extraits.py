"""Extraits de code : visibilité, page publique, contenu brut, garde-fous."""
import io
import re
import secrets
import string
import zipfile
from urllib.parse import urlencode

from outils import Cas, Client

BASE = "/-/snippets"


class Extraits(Cas):
    def setUp(self):
        self.auteur, self.autre = self.compte("auteur"), self.compte("autre")
        self.anonyme = Client(self.s)

    def envoyer(self, client, chemin, fichiers=(("a.py", "print('bonjour')\n"),), **champs):
        corps = [(k, v) for nom, texte in fichiers for k, v in (("fname", nom), ("ftext", texte))] + list(champs.items())
        return client.requete("POST", chemin, urlencode(corps),
                              {"Content-Type": "application/x-www-form-urlencoded", "Origin": self.s.url})

    def creer(self, **champs):
        r = self.envoyer(self.auteur, BASE + "/new", **champs)
        self.assertEqual(r.status, 303, r.visible[-800:])
        return r.lieu.partition("?")[0]

    def numero(self, client):
        page = self.auteur.get(BASE + "/new").texte
        return re.search(rf'name="share" value="(\d+)"[^/]*?<span[^>]*>[^<]*</span> {client.nom}<', page).group(1)

    def codes(self, p):
        return tuple(c.get(p).status for c in (self.auteur, self.autre, self.admin, self.anonyme))

    def test_visibilite(self):
        p = self.creer(title="Mon extrait")  # sans choix : privé
        self.assertEqual(self.codes(p), (200, 404, 404, 303))
        self.assertEqual(self.codes(p + "/raw/0"), (200, 404, 404, 303))
        # Sans connexion, un extrait privé répond comme un extrait inexistant.
        self.assertTrue(self.anonyme.get(p).lieu.startswith("/-/login"))
        self.assertTrue(self.anonyme.get(BASE + "/" + "0" * 32).lieu.startswith("/-/login"))
        self.assertEqual(self.anonyme.get(BASE).status, 303)
        for c in (self.autre, self.admin):
            self.assertEqual(self.envoyer(c, p + "/edit").status, 404)
            self.assertEqual(c.post(p + "/delete").status, 404)
        self.envoyer(self.auteur, p + "/edit", title="Mon extrait", visibility="shared", share=self.numero(self.autre))
        self.assertEqual(self.codes(p), (200, 200, 404, 303))
        self.assertIn("Mon extrait", self.autre.get(BASE + "?tab=shared").visible)
        self.assertEqual(self.autre.get(p + "/edit").status, 404)
        self.assertEqual(self.envoyer(self.autre, p + "/edit").status, 403)
        self.assertEqual(self.autre.post(p + "/delete").status, 403)
        self.envoyer(self.auteur, p + "/edit", title="Mon extrait", visibility="internal")
        self.assertEqual(self.codes(p), (200, 200, 200, 303))
        self.assertIn("Mon extrait", self.autre.get(BASE + "?tab=all").visible)
        self.assertNotIn("Mon extrait", self.autre.get(BASE + "?tab=shared").visible)
        self.assertEqual(self.admin.post(p + "/delete").status, 303)
        self.assertEqual(self.auteur.get(p).status, 404)

    def test_public(self):
        p = self.creer()
        r = self.envoyer(self.auteur, p + "/edit", visibility="public")
        self.assertEqual(r.status, 422)
        self.assertIn("confirmation", r.visible)
        self.assertEqual(self.anonyme.get(p).status, 303)
        self.envoyer(self.auteur, p + "/edit", visibility="public", confirm_public="1")
        r = self.anonyme.get(p)
        self.assertEqual((r.status, r.entetes["X-Robots-Tag"]), (200, "noindex"))
        self.assertNotIn(self.autre.nom, r.texte)
        self.assertNotIn("/edit", r.texte)
        self.assertEqual(self.anonyme.get(p + "/raw/0").brut, b"print('bonjour')\n")
        self.assertEqual(self.anonyme.get(p + "/raw/1").status, 404)
        self.assertEqual(self.anonyme.get(p + "/edit").status, 404)
        self.assertEqual(self.anonyme.post(p + "/delete").lieu, "/-/login")
        # Une nouvelle modification ne redemande rien ; le retour au privé ferme le lien.
        self.assertEqual(self.envoyer(self.auteur, p + "/edit", visibility="public").status, 303)
        self.envoyer(self.auteur, p + "/edit", visibility="private")
        self.assertEqual(self.codes(p), (200, 404, 404, 303))

    def test_secret_refuse_en_public(self):
        jeton = "gh" + "p_" + "".join(secrets.choice(string.ascii_letters) for _ in range(32)) + "aB3x"
        f = (("a.py", f"x = '{jeton}'\n"),)
        r = self.envoyer(self.auteur, BASE + "/new", f, visibility="public", confirm_public="1")
        self.assertEqual(r.status, 422)
        self.assertIn("secret_allow", r.texte)
        self.assertEqual(self.envoyer(self.auteur, BASE + "/new", f).status, 303)
        self.assertEqual(self.envoyer(self.auteur, BASE + "/new", f, visibility="public", confirm_public="1", secret_allow="1").status, 303)

    def test_fichiers(self):
        fichiers = (("é \"x\".md", "\n# Titre\r\n</textarea><script>alert(1)</script>"), ("", "sans nom"), ("", ""))
        p = self.creer(fichiers=fichiers)
        attendu = "\n# Titre\n</textarea><script>alert(1)</script>"
        r = self.auteur.get(p + "/raw/0")
        self.assertEqual(r.texte, attendu)
        self.assertTrue(r.entetes["Content-Type"].startswith("text/plain"))
        for chemin in (p, p + "/edit"):
            self.assertNotIn("<script>alert(1)", self.auteur.get(chemin).texte)
        z = zipfile.ZipFile(io.BytesIO(self.auteur.get(p + "/zip").brut))
        self.assertEqual(z.namelist(), ["é \"x\".md", "extrait2.txt"])
        for mauvais in ((("../a", "x"),), (("a", "x"), ("A", "y")), (("a", "  "),), ((("a" * 101), "x"),), [(f"f{i}", "x") for i in range(21)]):
            self.assertEqual(self.envoyer(self.auteur, BASE + "/new", mauvais).status, 422)

    def test_compte_desactive_ou_supprime(self):
        p = self.creer(visibility="public", confirm_public="1")
        self.assertEqual(self.anonyme.get(p).status, 200)
        r = self.admin.post(f"/-/admin/users/{self.auteur.nom}", do="update", personal="1")
        self.assertEqual((r.status, r.erreur), (303, ""))
        self.assertEqual(self.anonyme.get(p).status, 303)
        self.admin.post(f"/-/admin/users/{self.auteur.nom}", do="delete")
        self.assertEqual(self.admin.get(p).status, 404)
