"""État de la CI publié sur GitHub : un faux GitHub sert le dépôt à recopier et reçoit les états."""
import os
import re

from outils import attendre, Cas, Clone, FauxGitHub


class EtatSurGitHub(Cas):
    def recopier(self, script):
        """Dépôt recopié du faux GitHub, CI activée. Renvoie (dépôt, nom sur GitHub, commit)."""
        depot, chez = self.depot(), f"moi/{self.nom('projet')}"
        nu = os.path.join(self.s.github, chez + ".git")
        c = Clone(self.s, self.dossier())
        c.git("init", "-q", "-b", "main")
        sha = c.commit("CI", {".gitwebsyno/ci.ini": f"[a]\nscript = {script}\n"})
        c.git("clone", "-q", "--bare", ".", nu)
        c.git("--git-dir", nu, "update-server-info")
        self.regler(depot, "ci", enabled="1", timeout="2", keep="1")
        self.regler(depot, "mirrors", do="add", direction="pull", url=f"{self.s.url_github}/{chez}.git", interval="60")
        attendre(lambda: re.search(r"/-/ci/\d+", self.admin.get(f"/{depot}/-/ci").texte), 30, "la copie n'a pas lancé la CI")
        return depot, chez, sha

    def miroir(self, depot):
        return re.search(r'name="do" value="sync">.*?name="id" value="(\d+)"', self.reglages(depot)).group(1)

    def reglages(self, depot):
        return self.admin.get(f"/{depot}/-/settings/mirrors").texte

    def etats(self, chez, sha):
        return [corps for chemin, corps in FauxGitHub.recus if chemin == f"/api/v3/repos/{chez}/statuses/{sha}"]

    def test_publication(self):
        for script, attendu in (("sleep 3", "success"), ("false", "failure")):
            with self.subTest(script):
                depot, chez, sha = self.recopier(script)
                self.regler(depot, "mirrors", do="status", id=self.miroir(depot), token=FauxGitHub.JETON)
                etats = attendre(lambda: [x for x in self.etats(chez, sha) if x["state"] == attendu] and self.etats(chez, sha), 60, "état jamais publié")
                self.assertLessEqual({x["state"] for x in etats}, {"pending", attendu})
                self.assertEqual(etats[-1]["context"], "gitwebsyno")
                self.assertRegex(etats[-1]["target_url"], rf"^{self.s.url}/{depot}/-/ci/\d+$")
                attendre(lambda: "publié" in self.reglages(depot).replace("non publié", ""), 10)
                self.assertNotIn(FauxGitHub.JETON, self.reglages(depot))
        self.assertNotIn(FauxGitHub.JETON, self.s.lire_journal())

    def test_jeton_refuse(self):
        """Le refus s'affiche, la CI continue, et un bon jeton publie aussitôt."""
        depot, chez, sha = self.recopier("true")
        mid, mauvais = self.miroir(depot), "github_pat_" + "0" * 40
        self.regler(depot, "mirrors", do="status", id=mid, token=mauvais)
        attendre(lambda: "jeton refusé ou expiré" in self.reglages(depot), 30, "refus non affiché")
        self.assertNotIn(mauvais, self.reglages(depot))
        attendre(lambda: "réussie" in self.admin.get(f"/{depot}/-/ci").visible, 30, "la CI ne se termine pas")
        self.assertEqual(self.etats(chez, sha), [])
        self.regler(depot, "mirrors", do="status", id=mid, token=FauxGitHub.JETON)
        attendre(lambda: [x["state"] for x in self.etats(chez, sha)] == ["success"], 30, "état jamais publié")

    def test_droit_ajoute(self):
        """Droit ajouté au jeton sur GitHub après un refus : « Synchroniser maintenant » relance l'envoi."""
        depot, chez, sha = self.recopier("true")
        mid, jeton = self.miroir(depot), FauxGitHub.JETON + "b"
        FauxGitHub.sans_droit.add(jeton)
        self.regler(depot, "mirrors", do="status", id=mid, token=jeton)
        attendre(lambda: "droit Commit statuses en écriture" in self.reglages(depot), 30, "refus non affiché")
        FauxGitHub.sans_droit.discard(jeton)
        self.regler(depot, "mirrors", do="sync", id=mid)
        attendre(lambda: "success" in [x["state"] for x in self.etats(chez, sha)], 60, "état jamais publié")
        self.assertRegex(self.reglages(depot), r"synchronisé <time ")

    def test_reglage_reserve(self):
        depot = self.depot()
        self.regler(depot, "mirrors", do="add", direction="pull", url=self.s.url + "/ailleurs.git")
        r = self.admin.post(f"/{depot}/-/settings", section="mirrors", do="status", id=self.miroir(depot), token=FauxGitHub.JETON)
        self.assertIn("miroir entrant de GitHub", r.erreur)
        self.assertNotIn('value="status"', self.reglages(depot))
