"""Discussions d'un dépôt : droits, réponse choisie, verrou, notifications, réglage."""
import re

from outils import Cas, attendre


class Discussions(Cas):
    def setUp(self):
        self.d = self.depot()
        self.base = f"/{self.d}/-/discussion"
        self.auteur, self.autre = self.compte("auteur"), self.compte("autre")
        for c in (self.auteur, self.autre):
            self.role(self.d, c, "guest")

    def ouvrir(self, client, titre="Une question", categorie="qa", texte="texte"):
        r = client.post(self.base + "s/new", title=titre, category=categorie, body=texte)
        self.assertEqual((r.status, r.erreur), (303, ""), r.texte[-500:])
        return r.lieu

    def commenter(self, client, page, texte, **champs):
        r = client.post(page + "/comment", body=texte, **champs)
        self.assertEqual((r.status, r.erreur), (303, ""), r.texte[-500:])
        return re.search(r"#c(\d+)$", r.lieu).group(1)

    def test_droits(self):
        p = self.ouvrir(self.auteur)
        etranger = self.compte()
        for chemin in (self.base + "s", p, self.base + "s/new"):
            self.assertEqual(self.autre.get(chemin).status, 200, chemin)
            self.assertEqual(etranger.get(chemin).status, 404, chemin)
        self.assertEqual(etranger.post(p + "/comment", body="x").status, 404)
        for action, champs in (("edit", {"title": "x"}), ("lock", {"on": "1"}), ("pin", {"on": "1"}), ("delete", {}),
                               ("comment", {"do": "close"}), ("unanswer", {})):
            self.assertEqual(self.autre.post(f"{p}/{action}", **champs).status, 403, action)
        self.assertEqual(self.autre.post(self.base + "s/new", title="x", category="announcements").status, 403)
        self.assertNotIn('value="announcements"', self.autre.get(self.base + "s/new").texte)
        self.assertEqual(self.auteur.post(p + "/edit", title="Nouveau titre", category="announcements").status, 403)
        self.assertEqual(self.auteur.post(p + "/edit", title="Nouveau titre", category="ideas", body="y").status, 303)
        self.assertIn("Nouveau titre", self.autre.get(self.base + "s?category=ideas").visible)
        self.assertNotIn("Nouveau titre", self.autre.get(self.base + "s?category=qa").visible)
        self.assertEqual(self.auteur.post(p + "/comment", do="close").status, 303)
        self.assertIn("Nouveau titre", self.autre.get(self.base + "s?state=closed").visible)
        self.assertEqual(self.admin.post(p + "/delete").status, 303)
        self.assertEqual(self.auteur.get(p).status, 404)

    def test_reponse_choisie(self):
        p = self.ouvrir(self.auteur)
        c = self.commenter(self.autre, p, "La solution")
        rep = self.commenter(self.auteur, p, "Merci", parent=c)
        self.assertEqual(self.autre.post(p + "/answer", id=c).status, 403)
        self.assertEqual(self.auteur.post(p + "/answer", id=rep).status, 404)
        self.assertIn("Une question", self.auteur.get(self.base + "s?state=unanswered").visible)
        self.assertEqual(self.auteur.post(p + "/answer", id=c).status, 303)
        self.assertIn("Réponse choisie", self.autre.get(p).visible)
        self.assertNotIn("Une question", self.auteur.get(self.base + "s?state=unanswered").visible)
        # Un commentaire d'une autre discussion ne peut pas servir de réponse.
        ailleurs = self.ouvrir(self.auteur, "Autre")
        self.assertEqual(self.auteur.post(ailleurs + "/answer", id=c).status, 404)
        self.assertEqual(self.auteur.post(ailleurs + "/comment", body="x", parent=c).status, 404)
        # Supprimé, le commentaire garde son fil mais n'est plus la réponse.
        self.assertEqual(self.auteur.post(p + "/comment_delete", id=c).status, 403)
        self.assertEqual(self.autre.post(p + "/comment_delete", id=c).status, 303)
        page = self.auteur.get(p).visible
        self.assertNotIn("La solution", page)
        self.assertNotIn("Réponse choisie", page)
        self.assertIn("Merci", page)

    def test_commentaires_et_verrou(self):
        p = self.ouvrir(self.auteur)
        c = self.commenter(self.autre, p, "Avant")
        self.assertEqual(self.auteur.post(p + "/comment_edit", id=c, body="Pirate").status, 403)
        self.assertEqual(self.autre.post(p + "/comment_edit", id=c, body="Après").status, 303)
        for attendu in (1, 0):
            self.assertEqual(self.auteur.post(p + "/react", eid=c, emoji="🚀").status, 303)
            self.assertEqual(self.auteur.get(p).texte.count("🚀 <span>1</span>"), attendu)
        self.assertEqual(self.admin.post(p + "/lock", on="1").status, 303)
        self.assertEqual(self.autre.post(p + "/comment", body="encore").status, 403)
        self.assertEqual(self.autre.post(p + "/comment_edit", id=c, body="encore").status, 403)
        self.assertNotIn('name="body"', self.autre.get(p).texte)
        self.commenter(self.admin, p, "Je peux")
        self.assertEqual(self.auteur.post(p + "/comment", do="close").status, 303)
        self.regler(self.d, "archive", archived="1")
        self.assertEqual(self.admin.post(p + "/comment", body="non").status, 403)
        self.assertEqual(self.auteur.get(p).status, 200)

    def test_notifications(self):
        p = self.ouvrir(self.auteur, "Sujet suivi", texte=f"Bonjour @{self.autre.nom}")
        attendre(lambda: "Sujet suivi" in self.autre.get("/-/notifications").visible)
        lien = re.search(r"/-/notifications/open\?id=\d+", self.autre.get("/-/notifications").texte).group()
        self.assertEqual(self.autre.get(lien).lieu, p)
        self.autre.post(p + "/subscribe", sub="1")
        self.auteur.post(p + "/subscribe", sub="0")
        self.commenter(self.admin, p, "Une nouvelle")
        attendre(lambda: "Sujet suivi" in self.autre.get("/-/notifications").visible)
        self.assertNotIn("Sujet suivi", self.auteur.get("/-/notifications").visible)

    def test_desactivation(self):
        p = self.ouvrir(self.auteur, "Introuvable ailleurs")
        self.commenter(self.autre, p, "un mot rare : zinzolin")
        recherche = f"/{self.d}/-/search?q=zinzolin&type=discussions"
        self.assertIn("Introuvable ailleurs", self.autre.get(recherche).visible)
        self.assertNotIn("Introuvable ailleurs", self.compte().get("/-/search?q=zinzolin&type=discussions").visible)
        self.regler(self.d, "discussions")
        for chemin in (self.base + "s", p):
            self.assertEqual(self.admin.get(chemin).status, 404)
        self.assertEqual(self.autre.post(p + "/comment", body="x").status, 404)
        self.assertNotIn("/-/discussions", self.admin.get(f"/{self.d}/-/issues").texte)
        self.assertNotIn("Introuvable ailleurs", self.admin.get("/-/search?q=zinzolin&type=discussions").visible)
        self.regler(self.d, "discussions", enabled="1")
        self.assertIn("zinzolin", self.autre.get(p).visible)
        # Un renommage garde les discussions.
        self.regler(self.d, "rename", new_name=self.d + "bis")
        self.assertIn("zinzolin", self.admin.get(p.replace(self.d, self.d + "bis")).visible)

    def test_html_neutralise(self):
        piege = "<script>alert(1)</script>"
        p = self.ouvrir(self.auteur, piege, texte=piege)
        self.commenter(self.auteur, p, piege)
        for chemin in (p, self.base + "s"):
            self.assertNotIn(piege, self.autre.get(chemin).texte)
