"""Alertes sur les dépendances vulnérables : lecture des fichiers, faux OSV, page, droits et réglage."""
import json
import sys
import unittest

from outils import attendre, Cas, FauxOSV, RACINE

sys.path.insert(0, RACINE)

from gws import depfiles, osv  # noqa: E402

FICHIERS = {
    "requirements.txt": ("Jinja2==3.1.2 ; python_version > '3' \\\n    --hash=sha256:abc\nrequests[socks] == 2.31.0  # note\nflask>=2\ndjango==4.*\n"
                         "-r autre.txt\n-e .\n./local\nmoi @ git+https://x.example/moi\n",
                         {("PyPI", "jinja2", "3.1.2"), ("PyPI", "requests", "2.31.0")}, 2),
    "uv.lock": ('[[package]]\nname = "Ruamel_Yaml"\nversion = "0.18.1"\nsource = { registry = "https://pypi.org/simple" }\n'
                '[[package]]\nname = "moi"\nversion = "1.0"\nsource = { editable = "." }\n', {("PyPI", "ruamel-yaml", "0.18.1")}, 0),
    "poetry.lock": ('[[package]]\nname = "idna"\nversion = "3.6"\n[[package]]\nname = "moi"\nversion = "1"\n[package.source]\ntype = "git"\nurl = "x"\n',
                    {("PyPI", "idna", "3.6")}, 0),
    "Pipfile.lock": ('{"default": {"a": {"version": "==1.0"}, "b": {"git": "x"}}, "develop": {"c": {"version": "==2.0"}}}',
                     {("PyPI", "a", "1.0"), ("PyPI", "c", "2.0")}, 0),
    "package-lock.json": (json.dumps({"packages": {
        "": {"name": "moi", "version": "1.0.0"}, "outils/x": {"name": "x", "version": "1.0.0"}, "node_modules/x": {"link": True, "resolved": "outils/x"},
        "node_modules/a/node_modules/@b/c": {"version": "4.17.15"}, "node_modules/alias": {"name": "vrai", "version": "2.0.0"},
        "node_modules/g": {"version": "1.0.0", "resolved": "git+ssh://git@x.example/g.git#abc"}}}), {("npm", "@b/c", "4.17.15"), ("npm", "vrai", "2.0.0")}, 0),
    "npm-shrinkwrap.json": ('{"dependencies": {"a": {"version": "1.0.0", "dependencies": {"b": {"version": "npm:c@2.0.0"}}}}}',
                            {("npm", "a", "1.0.0"), ("npm", "c", "2.0.0")}, 0),
    "yarn.lock": ('# yarn lockfile v1\n"@b/c@^7.0.0", "@b/c@^7.1.0":\n  version "7.1.0"\n  dependencies:\n    d "^1.0"\nx@npm:vrai@^1:\n  version "1.2.0"\n'
                  '"e@npm:^3.0.0":\n  version: 3.0.1\n  resolution: "e@npm:3.0.1"\n"moi@workspace:.":\n  version: 0.0.0-use.local\n',
                  {("npm", "@b/c", "7.1.0"), ("npm", "vrai", "1.2.0"), ("npm", "e", "3.0.1")}, 0),
    "pnpm-lock.yaml": ("importers:\n  .:\n    x: 1\npackages:\n  /a/1.0.0:\n    dev: true\n  /@b/c@2.0.0(d@3.0.0):\n    x: 1\n  '@b/e@4.0.0':\n    x: 1\n"
                       "snapshots:\n  z@9.0.0:\n    x: 1\n", {("npm", "a", "1.0.0"), ("npm", "@b/c", "2.0.0"), ("npm", "@b/e", "4.0.0")}, 0),
    "Cargo.lock": ('version = 3\n[[package]]\nname = "moi"\nversion = "0.1.0"\n[[package]]\nname = "smallvec"\nversion = "1.6.0"\n'
                   'source = "registry+https://github.com/rust-lang/crates.io-index"\n', {("crates.io", "smallvec", "1.6.0")}, 0),
    "go.mod": ("module x.example/moi\ngo 1.21\nrequire golang.org/x/net v0.20.0\nrequire (\n\ta.example/b v1.0.0 // indirect\n\tc.example/d v2.0.0+incompatible\n"
               "\te.example/f v1.0.0\n)\nreplace a.example/b => ../b\nreplace e.example/f v1.0.0 => g.example/h v1.1.0\n",
               {("Go", "golang.org/x/net", "0.20.0"), ("Go", "c.example/d", "2.0.0"), ("Go", "g.example/h", "1.1.0")}, 0),
    "composer.lock": ('{"packages": [{"name": "a/b", "version": "v1.2.0"}, {"name": "a/c", "version": "dev-main"}], "packages-dev": null}',
                      {("Packagist", "a/b", "1.2.0")}, 0),
    "Gemfile.lock": ("PATH\n  remote: .\n  specs:\n    moi (0.1)\n\nGEM\n  remote: https://rubygems.org/\n  specs:\n    nokogiri (1.16.0-x86_64-linux)\n"
                     "      racc (~> 1.4)\n    rack (2.2.3)\n", {("RubyGems", "nokogiri", "1.16.0"), ("RubyGems", "rack", "2.2.3")}, 0),
    "gradle.lockfile": ("# commentaire\norg.a:b:1.0=runtimeClasspath\nempty=\n", {("Maven", "org.a:b", "1.0")}, 0),
    "packages.lock.json": ('{"dependencies": {"net8.0": {"A.B": {"type": "Direct", "resolved": "13.0.1"}, "moi": {"type": "Project"}}}}',
                           {("NuGet", "A.B", "13.0.1")}, 0)}


class Fichiers(unittest.TestCase):
    def test_lecture(self):
        for nom, (texte, attendu, sans_version) in FICHIERS.items():
            with self.subTest(nom):
                self.assertEqual(depfiles.parse("sous/" + nom, texte), (attendu, sans_version))
        self.assertLessEqual(set(depfiles.READERS), {*FICHIERS, "pdm.lock"})

    def test_illisible(self):
        for nom, texte in (("package-lock.json", "{"), ("package-lock.json", "[]"), ("uv.lock", "= ="), ("composer.lock", '{"packages": [1]}')):
            with self.subTest(nom, texte=texte), self.assertRaises(ValueError):
                depfiles.parse(nom, texte)

    def test_choix(self):
        lus = ["requirements.txt", "a/dev-requirements.txt", "requirements/prod.txt", "x/go.mod"]
        self.assertEqual([p for p in [*lus, "notes.txt", "node_modules/a/package-lock.json", "vendor/x/go.mod"] if depfiles.reader(p)], lus)


class Failles(unittest.TestCase):
    def test_cvss(self):
        for vecteur, score in (("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8), ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1),
                               ("CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0), ("CVSS:3.1/AV:L/AC:H/PR:H/UI:R/S:U/C:N/I:N/A:N", 0), ("n'importe quoi", 0)):
            with self.subTest(vecteur):
                self.assertEqual(osv.cvss3(vecteur), score)

    def test_version_corrigee(self):
        f = {"fixed": [["PyPI", "a-b", ["1.4.2"]], ["PyPI", "a-b", ["2.0.0rc1", "2.0.1", "10.0"]], ["PyPI", "autre", ["1.9"]]]}
        for version, attendu in (("1.0", "1.4.2"), ("1.4.2", "2.0.0rc1"), ("2.0.0", "2.0.1"), ("9.9", "10.0"), ("10.0.0", "")):
            with self.subTest(version):
                self.assertEqual(osv.fix_for(("PyPI", "a-b", version), f), attendu)

    def test_regroupement(self):
        def fiche(alias, gravite="unknown", retiree=False):
            return {"summary": "s", "aliases": alias, "severity": gravite, "withdrawn": retiree, "fixed": []}
        v = {"PYSEC-1": fiche(["CVE-1"]), "GHSA-1": fiche(["CVE-1"], "high"), "GHSA-2": fiche(["CVE-2"], "critical"), "GHSA-3": fiche([], "high", True)}
        self.assertEqual([(a["id"], a["cve"], a["severity"]) for a in osv.group(("PyPI", "a", "1"), list(v), v)],
                         [("GHSA-2", "CVE-2", "critical"), ("GHSA-1", "CVE-1", "high")])


class Alertes(Cas):
    def pousser(self, depot, fichiers):
        c = self.cloner(depot)
        c.commit("Dépendances", fichiers)
        c.git("push", "-q", "origin", "main")

    def page(self, depot, client=None):
        return (client or self.admin).get(f"/{depot}/-/deps").visible

    def fini(self, depot, texte):
        return attendre(lambda: (p := self.page(depot)) and "en cours" not in p and texte in p and p, 30, lambda: self.page(depot))

    def test_rien_ne_part_sans_accord(self):
        depot, paquet = self.depot(), self.nom("prive")
        self.pousser(depot, {"requirements.txt": f"{paquet}==1.0\n"})
        self.assertIn("ne sont pas activées", self.page(depot))
        self.assertNotIn("/-/deps", self.admin.get(f"/{depot}").texte)
        self.assertNotIn(paquet, str(FauxOSV.recus))
        reglage = self.admin.get(f"/{depot}/-/settings/deps").visible
        self.assertIn("Des informations sortent de votre serveur", reglage)
        self.regler(depot, "deps", enabled="1")
        self.fini(depot, "Aucune faille connue")
        envoi, = [r for r in FauxOSV.recus if paquet in str(r)]
        self.assertEqual(envoi, {"queries": [{"package": {"ecosystem": "PyPI", "name": paquet}, "version": "1.0"}]})

    def test_alertes(self):
        depot = self.depot()
        chef, dev, lecteur = (self.compte() for _ in range(3))
        for c, role in ((chef, "maintainer"), (dev, "developer"), (lecteur, "reporter")):
            self.role(depot, c, role)
        self.pousser(depot, {"requirements.txt": "Jinja2==3.1.2\nflask>=2\n", "web/package.json": "{}"})
        self.regler(depot, "deps", enabled="1")
        p = self.fini(depot, "jinja2")
        for texte in ("CVE-2024-22195", "GHSA-h5c8-rqwp-cp95", "Modérée", "Mettre à jour en 3.1.3 ou plus", "1 sans version exacte", "fichier de verrouillage"):
            self.assertIn(texte, p)
        self.assertEqual(p.count("corrigée en 3.1.3"), 1)  # la fiche PYSEC est la même faille
        self.assertIn("Moderate", self.admin.get(f"/{depot}/-/deps", **{"Accept-Language": "en"}).visible)
        # Droits
        self.assertIn("jinja2", self.page(depot, dev))
        self.assertEqual(lecteur.get(f"/{depot}/-/deps").status, 403)
        self.assertNotIn("/-/deps", lecteur.get(f"/{depot}").texte)
        self.assertEqual(lecteur.post(f"/{depot}/-/deps", do="scan").status, 403)
        self.assertEqual(dev.post(f"/{depot}/-/settings", section="deps").status, 403)
        # Cloche : les mainteneurs, pas les développeurs
        self.assertIn("nouvelles failles connues", chef.get("/-/notifications").visible)
        self.assertNotIn("nouvelles failles connues", dev.get("/-/notifications").visible)
        chef.get(f"/{depot}/-/deps")
        self.assertNotIn("nouvelles failles connues", chef.get("/-/notifications").visible)
        # Ignorer, rétablir
        alerte = {"eco": "PyPI", "package": "jinja2", "vuln": "GHSA-h5c8-rqwp-cp95"}
        self.assertIn("raison", dev.post(f"/{depot}/-/deps", do="ignore", **alerte).erreur)
        self.assertEqual(dev.post(f"/{depot}/-/deps", do="ignore", reason="risk", **alerte).erreur, "")
        p = self.page(depot)
        self.assertIn("Aucune faille connue à traiter", p)
        self.assertIn("Risque accepté", p)
        self.assertIn("a ignoré l'alerte", self.admin.get(f"/{depot}/-/settings/audit").visible)
        dev.post(f"/{depot}/-/deps", do="restore", **alerte)
        self.assertIn("Mettre à jour", self.page(depot))
        # Correction poussée
        self.pousser(depot, {"requirements.txt": "Jinja2==3.1.3\n"})
        self.admin.post(f"/{depot}/-/deps", do="scan")
        self.assertNotIn("CVE-2024-22195", self.fini(depot, "Aucune faille connue"))
        # Renommage, puis désactivation
        nouveau = self.nom("renomme")
        self.regler(depot, "rename", new_name=nouveau)
        self.assertIn("Aucune faille connue", self.page(nouveau))
        self.regler(nouveau, "deps")
        self.assertIn("ne sont pas activées", self.page(nouveau))

    def test_panne(self):
        """OSV injoignable : l'erreur s'affiche et les derniers résultats restent."""
        depot = self.depot()
        self.pousser(depot, {"requirements.txt": "jinja2==3.1.2\n"})
        self.regler(depot, "deps", enabled="1")
        self.fini(depot, "CVE-2024-22195")
        FauxOSV.en_panne = True
        self.addCleanup(setattr, FauxOSV, "en_panne", False)
        self.admin.post(f"/{depot}/-/deps", do="scan")
        p = self.fini(depot, "a échoué : HTTP 503")
        self.assertIn("CVE-2024-22195", p)

    def test_pagination(self):
        depot = self.depot()
        self.pousser(depot, {"requirements.txt": "pagine==1.0\n"})
        self.regler(depot, "deps", enabled="1")
        p = self.fini(depot, "pagine")
        self.assertIn("TEST-1", p)
        self.assertIn("TEST-2", p)

