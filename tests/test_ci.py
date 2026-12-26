"""CI : tâches sur le NAS et par un exécuteur, fichiers produits, fusion bloquée."""
import os
import re
import signal
import subprocess
import sys

from outils import attendre, Cas, RACINE


class Ci(Cas):
    def pousser(self, ini, branche="main"):
        depot = self.depot()
        self.regler(depot, "ci", enabled="1", timeout="2", keep="1")
        c = self.cloner(depot)
        c.git("checkout", "-q", "-B", branche)
        c.commit("CI", {".gitwebsyno/ci.ini": ini})
        sortie = c.git("push", "origin", branche)
        return depot, c, sortie

    def page(self, depot, sortie):
        n = re.search(r"/-/ci/(\d+)", sortie)
        self.assertTrue(n, sortie)
        return f"/{depot}/-/ci/{n.group(1)}"

    def attendre_fin(self, page):
        """Texte de la page une fois l'exécution terminée (la page active se recharge toute seule)."""
        def finie():
            r = self.admin.get(page)
            return r.visible if 'http-equiv="refresh"' not in r.texte else ""
        return attendre(finie, 60, "la CI ne se termine pas")

    def test_sur_le_nas(self):
        depot, _, sortie = self.pousser("[a]\nscript =\n    echo Bonjour $GWS_JOB\n    echo $((6*7)) > r.txt\n    test ! -d .git\nfichiers = r.txt\n"
                                        "[b]\naprès = a\nscript = test \"$(cat r.txt)\" = 42 && echo recu\n")
        page = self.page(depot, sortie)
        texte = self.attendre_fin(page)
        self.assertIn("réussie", texte)
        self.assertIn("Bonjour a", texte)
        lien = re.search(r'href="([^"]+/files/\d+)"', texte).group(1)
        self.assertEqual(self.admin.get(lien).texte, "42\n")
        self.assertNotEqual(self.compte().get(lien).status, 200)

    def test_echec(self):
        depot, _, sortie = self.pousser("[a]\nscript =\n    false\n    echo jamais\n[b]\naprès = a\nscript = echo jamais\n")
        texte = self.attendre_fin(self.page(depot, sortie))
        self.assertIn("échouée", texte)
        self.assertIn("ignorée", texte)
        self.assertNotIn("jamais", texte)

    def test_fichier_mal_ecrit(self):
        _, _, sortie = self.pousser("[a]\nscrip = x\n")
        self.assertIn("ligne 2", sortie)

    def test_desactivee_par_defaut(self):
        c = self.cloner(self.depot())
        c.commit("CI", {".gitwebsyno/ci.ini": "[a]\nscript = true\n"})
        self.assertNotIn("/-/ci/", c.git("push", "origin", "main"))

    def test_fusion_bloquee(self):
        depot, c, sortie = self.pousser("[a]\nscript = test -f ok\n", "travail")
        self.regler(depot, "branches", default="main", protected="main", require_ci="1")
        self.attendre_fin(self.page(depot, sortie))
        self.assertEqual(self.admin.post(f"/{depot}/-/pulls/new", source="travail", target="main", title="PR").status, 303)

        def fusionner():
            return self.admin.post(f"/{depot}/-/pull/1/merge", method="merge").erreur
        self.assertIn("CI", fusionner())
        c.commit("Répare", {"ok": ""})
        self.attendre_fin(self.page(depot, c.git("push", "origin", "travail")))
        self.assertEqual(fusionner(), "")

    def test_executeur(self):
        """Le vrai programme runner, lancé comme dans son conteneur."""
        nom = self.nom("pc")
        depot, _, sortie = self.pousser(f"[a]\nmachine = {nom}\nscript =\n    echo Par $GWS_JOB\n    echo produit > r.txt\nfichiers = r.txt\n")
        page = self.page(depot, sortie)
        self.assertIn("Aucun exécuteur", self.admin.get(page).visible)
        r = self.admin.post("/-/admin/runners", **{"do": "add", "name": nom, "labels": "", f"repo:{depot}": "1"})
        jeton = re.search(r"gwr_[A-Za-z0-9_-]+", r.texte).group()
        outil = os.path.join(self.dossier(), "runner.py")
        with open(outil, "wb") as fh:
            fh.write(self.admin.get("/-/tools/gitwebsyno-runner").brut)
        with open(os.path.join(RACINE, "gws", "tools", "gitwebsyno-runner"), "rb") as fh, open(outil, "rb") as gh:
            self.assertEqual(fh.read(), gh.read())
        p = subprocess.Popen([sys.executable, outil, "--dir", self.dossier(), "run"], stderr=subprocess.DEVNULL,
                             env=dict(self.s.env, GWS_URL=self.s.url, GWS_RUNNER_TOKEN=jeton))
        try:
            texte = self.attendre_fin(page)
        finally:
            p.send_signal(signal.SIGTERM)
            p.wait(30)
        self.assertIn("réussie", texte)
        self.assertIn("Par a", texte)
        self.assertEqual(self.admin.get(re.search(r'href="([^"]+/files/\d+)"', texte).group(1)).texte, "produit\n")

    def test_jeton_d_executeur_inconnu(self):
        r = self.admin.requete("POST", "/api/ci/claim", "{}", {"Authorization": "Bearer gwr_inconnu", "Cookie": ""})
        self.assertEqual(r.status, 401)
