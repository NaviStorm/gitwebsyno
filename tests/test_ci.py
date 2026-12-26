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

    def test_variables_secretes(self):
        script = 'script =\n    echo "Vu [$JETON]"\n    test -z "$JETON" || printf %s "$JETON" | wc -c\n    printf %s "$JETON" | cut -c1-5 | tr -d "\\n"; sleep 1; printf %s "$JETON" | cut -c6-\n'
        depot, c, sortie = self.pousser(f"[a]\n{script}")
        self.assertIn("Vu []", self.attendre_fin(self.page(depot, sortie)))
        valeur = "valeur-tres-secrete"

        def regler(qui, **champs):
            return qui.post(f"/{depot}/-/settings", section="secrets", **champs)
        for champs in ({"name": "PATH", "value": valeur}, {"name": "GWS_X", "value": valeur}, {"name": "jeton", "value": valeur}, {"name": "JETON", "value": "court"}):
            self.assertTrue(regler(self.admin, do="set", **champs).erreur, champs)
        dev = self.compte()
        self.role(depot, dev, "developer")
        self.assertNotEqual(regler(dev, do="set", name="JETON", value=valeur).status, 303)
        self.assertEqual(regler(self.admin, do="set", name="JETON", value=valeur).erreur, "")
        r = self.admin.get(f"/{depot}/-/settings/secrets")
        self.assertIn("JETON", r.visible)
        self.assertNotIn(valeur, r.texte)

        def relancer(branche):
            c.commit("Encore", {"n": self.nom("n")})
            texte = self.attendre_fin(self.page(depot, c.git("push", "origin", f"HEAD:refs/heads/{branche}")))
            self.assertNotIn(valeur, texte)
            return texte
        texte = relancer("main")
        self.assertIn("non données", texte)
        self.assertIn("Vu []", texte)
        self.regler(depot, "branches", default="main", protected="main, fork/*", pushers="owners")
        texte = relancer("main")
        self.assertIn("Variables secrètes données : JETON", texte)
        self.assertIn("Vu [***]", texte)
        self.assertIn(str(len(valeur)), texte)
        self.assertNotIn("valeu", texte)
        for branche in ("travail", "fork/x"):
            self.assertIn("Vu []", relancer(branche))
        self.regler(depot, "secrets", do="del", name="JETON")
        self.assertIn("Vu []", relancer("main"))

    def test_tache_planifiee(self):
        depot, c, sortie = self.pousser("[a]\nscript = echo au push $GWS_EVENT\n[b]\nscript = echo jamais\n"
                                        "[nuit]\naprès = a\nquand = tous les jours à 03:00\nscript = echo la nuit $GWS_EVENT\n")
        texte = self.attendre_fin(self.page(depot, sortie))
        self.assertIn("au push push", texte)
        self.assertNotIn("nuit", texte)
        attendre(lambda: "tous les jours à 03:00" in self.admin.get(f"/{depot}/-/ci").visible, 90, "tâche planifiée absente de la page")
        self.assertNotEqual(self.compte().post(f"/{depot}/-/ci/plan", job="nuit").status, 303)
        self.assertTrue(self.admin.post(f"/{depot}/-/ci/plan", job="b").erreur)
        r = self.admin.post(f"/{depot}/-/ci/plan", job="nuit")
        self.attendre_fin(r.lieu)
        lien = re.search(r'href="([^"]+)">nuit</a>', self.admin.get(r.lieu).texte).group(1)
        texte = self.admin.get(lien).visible
        self.assertIn("planifiée : nuit", texte)
        self.assertIn("la nuit schedule", texte)
        self.assertNotIn("jamais", texte)

    def test_jeton_d_executeur_inconnu(self):
        r = self.admin.requete("POST", "/api/ci/claim", "{}", {"Authorization": "Bearer gwr_inconnu", "Cookie": ""})
        self.assertEqual(r.status, 401)
