"""File de fusion : essais sur le résultat de la fusion, ordre, échecs, conflits, droits."""
import os
import re

from outils import attendre, Cas


class FileDeFusion(Cas):
    def preparer(self, script="true"):
        """Dépôt avec la CI et la file ; les essais de la file attendent lacher()."""
        self.depot_ = self.depot()
        self.garde = os.path.join(self.dossier(), "ok")
        os.chmod(os.path.dirname(self.garde), 0o755)
        self.regler(self.depot_, "ci", enabled="1", timeout="2", keep="1")
        self.regler(self.depot_, "branches", merge_queue="1")
        self.c = self.cloner(self.depot_)
        self.c.commit("CI", {".gitwebsyno/ci.ini": f"[a]\nscript =\n    case $GWS_BRANCH in merge-queue/*) while ! test -e {self.garde}; do sleep 0.1; done;; esac\n    {script}\n"})
        self.c.git("push", "-q", "origin", "main")

    def lacher(self):
        open(self.garde, "w").close()

    def pr(self, branche, fichiers):
        self.c.git("checkout", "-q", "-B", branche, "origin/main")
        self.c.commit(f"Travail {branche}", fichiers)
        sortie = self.c.git("push", "-o", f"pr.title=PR {branche}", "origin", branche)
        return int(re.search(r"PR #(\d+)", sortie).group(1))

    def filer(self, n, qui=None, **champs):
        return (qui or self.admin).post(f"/{self.depot_}/-/pull/{n}/queue", **{"method": "merge", **champs}).erreur

    def etat(self, n):
        return re.sub(r"<[^>]+>", "", self.admin.get(f"/{self.depot_}/-/pull/{n}").visible)

    def attendre_texte(self, n, texte):
        return attendre(lambda: texte in self.etat(n), 60, lambda: f"« {texte} » absent :\n{self.etat(n)[-3000:]}")

    def main(self):
        self.c.git("fetch", "-q", "origin")
        return self.c.sha("origin/main")

    def essai(self, n):
        """Commit d'essai de la PR, vu depuis la page de son exécution."""
        def lire():
            m = re.search(r'href="([^"]+/-/ci/\d+)"[^>]*>[^<]*CI', self.admin.get(f"/{self.depot_}/-/pull/{n}").texte.partition('class="mergebox')[2])
            return m and re.search(r"/commit/([0-9a-f]{40})", self.admin.get(m.group(1)).texte).group(1)
        return attendre(lire, 30, "pas d'essai")

    def test_ordre_et_commit_teste(self):
        """Deux PR vertes sont fusionnées dans l'ordre ; main devient exactement le commit testé en dernier."""
        self.preparer()
        a, b = self.pr("a", {"a": "1"}), self.pr("b", {"b": "1"})
        self.assertEqual((self.filer(a), self.filer(b, method="squash", delete_branch="1")), ("", ""))
        essai = self.essai(b)
        self.assertIn("position 2", self.etat(b))
        self.assertEqual(self.admin.get(f"/{self.depot_}/-/queue").visible.count("Retirer de la file"), 2)
        avant = self.main()
        self.lacher()
        self.attendre_texte(b, "Fusionnée dans main")
        self.assertIn("Fusionnée dans main", self.etat(a))
        self.assertEqual(self.main(), essai)
        self.assertEqual(self.c.git("log", "--first-parent", "--reverse", "--format=%s", f"{avant}..origin/main").splitlines(),
                         [f"Fusion de la PR #{a} depuis a", f"PR b (#{b})"])
        self.assertNotIn("refs/heads/b\n", self.c.git("ls-remote", "origin"))
        self.assertNotIn("refs/gws/queue", self.c.git("ls-remote", "origin"))
        self.assertIn("Aucune pull request en file", self.admin.get(f"/{self.depot_}/-/queue").visible)

    def test_vertes_separement_rouges_ensemble(self):
        """Le cas pour lequel la file existe : b passe seule, mais pas avec a. Elle sort, et c, derrière, est fusionnée."""
        self.preparer("! { test -e a && test -e b; }")
        a, b, c = self.pr("a", {"a": "1"}), self.pr("b", {"b": "1"}), self.pr("c", {"c": "1"})
        for n in (a, b, c):
            self.assertEqual(self.filer(n), "")
        self.lacher()
        self.attendre_texte(c, "Fusionnée dans main")
        self.assertIn("échouée sur le résultat de la fusion", self.etat(b))
        self.assertIn("Aucun conflit", self.etat(b))
        self.main()
        self.assertEqual(sorted(self.c.git("ls-tree", "--name-only", "origin/main").split()), [".gitwebsyno", "README.md", "a", "c"])

    def test_conflit_avec_une_pr_devant(self):
        self.preparer()
        a, b = self.pr("a", {"x": "1"}), self.pr("b", {"x": "2"})
        self.assertEqual((self.filer(a), self.filer(b)), ("", ""))
        self.attendre_texte(b, "en conflit avec une PR placée devant")
        self.lacher()
        self.attendre_texte(b, "conflits avec la branche cible")
        self.assertIn("Fusionnée dans main", self.etat(a))
        self.assertIn("Conflits", self.filer(b))

    def test_push_et_retrait(self):
        self.preparer()
        a, b = self.pr("a", {"a": "1"}), self.pr("b", {"b": "1"})
        self.filer(a)
        self.filer(b)
        vieux = self.essai(b)
        self.c.git("checkout", "-q", "a")
        self.c.commit("Encore", {"a": "2"})
        self.c.git("push", "-q", "origin", "a")
        self.attendre_texte(a, "la branche source a changé")
        attendre(lambda: self.essai(b) != vieux, 30, "b n'est pas retestée sans a")
        self.assertEqual(self.filer(b, do="remove"), "")
        self.assertIn("a retiré la pull request de la file", self.etat(b))
        self.assertTrue(self.filer(b, do="remove"))
        avant = self.main()
        self.lacher()
        self.assertEqual(self.main(), avant)

    def test_cible_qui_bouge(self):
        self.preparer()
        a = self.pr("a", {"a": "1"})
        self.filer(a)
        vieux = self.essai(a)
        self.c.git("checkout", "-q", "-B", "main", "origin/main")
        direct = self.c.commit("Direct", {"d": "1"})
        self.c.git("push", "-q", "origin", "main")
        attendre(lambda: self.essai(a) != vieux, 30, "pas de nouvel essai")
        self.lacher()
        self.attendre_texte(a, "Fusionnée dans main")
        self.main()
        self.assertEqual(self.c.sha("origin/main^1"), direct)

    def test_droits(self):
        self.preparer()
        self.regler(self.depot_, "branches", merge_queue="1", protected="main", require_ci="1", require_review="1")
        a = self.pr("a", {"a": "1"})
        dev, lecteur = self.compte(), self.compte()
        self.role(self.depot_, dev, "developer")
        self.role(self.depot_, lecteur, "reporter")
        self.assertIn("revue approuvée", self.filer(a, dev))
        self.assertEqual(lecteur.post(f"/{self.depot_}/-/pull/{a}/queue", method="merge").status, 403)
        self.assertEqual(dev.post(f"/{self.depot_}/-/pull/{a}/review", do="approve").status, 303)
        self.assertIn("file de fusion", dev.post(f"/{self.depot_}/-/pull/{a}/merge", method="merge").erreur)
        self.assertEqual(self.filer(a, dev), "")
        # L'avis change pendant l'attente : la règle est revue au moment de fusionner.
        dev.post(f"/{self.depot_}/-/pull/{a}/review", do="changes")
        self.lacher()
        self.attendre_texte(a, "Des modifications ont été demandées")
        self.assertNotIn("Fusionnée dans", self.etat(a))

    def test_sans_tache_de_ci(self):
        self.preparer()
        self.c.git("rm", "-q", ".gitwebsyno/ci.ini")
        a = self.pr("a", {"a": "1"})
        self.assertEqual(self.filer(a), "")
        self.attendre_texte(a, "aucune tâche de CI")

    def test_desactivee(self):
        depot = self.depot_ = self.depot()
        self.c = self.cloner(depot)
        a = self.pr("a", {"a": "1"})
        self.assertIn("pas activée", self.filer(a))
        self.assertNotIn("file de fusion", self.etat(a))

    def test_api(self):
        self.preparer()
        a = self.pr("a", {"a": "1"})
        self.admin.jeton = self.admin.creer_jeton()
        self.assertEqual(self.admin.api(f"/repos/{self.depot_}/pulls/{a}/queue", method="rebase").json()["queue_position"], 1)
        self.assertIsNone(self.admin.api(f"/repos/{self.depot_}/pulls/{a}/queue", remove=True).json()["queue_position"])
