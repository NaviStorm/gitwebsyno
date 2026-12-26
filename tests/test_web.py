"""Pages, connexion, droits et API."""
import html
import re
from urllib.parse import urlencode

from outils import Cas, Client, MDP


class Connexion(Cas):
    def test_anonyme(self):
        depot = self.depot()
        c = Client(self.s)
        for chemin in ("/", f"/{depot}", f"/{depot}/-/raw?path=README.md", "/-/admin"):
            r = c.get(chemin)
            self.assertEqual(r.status, 303, chemin)
            self.assertTrue(r.lieu.startswith("/-/login"), chemin)
        self.assertEqual(c.get("/api/v1/repos").status, 401)
        self.assertEqual(c.get("/-/login").status, 200)
        self.assertEqual(c.get("/-/static/icon.svg").status, 200)

    def test_mot_de_passe(self):
        c = self.compte()
        autre = Client(self.s)
        self.assertEqual(autre.connecter(c.nom, MDP + "x").status, 401)
        self.assertEqual(autre.cookie, "")
        self.assertEqual(c.get("/").status, 200)
        ancien = c.cookie
        self.assertEqual(c.post("/-/logout").status, 303)
        self.assertEqual(c.get("/", Cookie=ancien).status, 303)

    def test_formulaire_venu_d_un_autre_site(self):
        nom = self.nom("pirate")
        r = self.admin.post("/-/new", {"Origin": "https://autre.example"}, name=nom, branch="main")
        self.assertEqual(r.status, 403)
        self.assertEqual(self.admin.get(f"/{nom}").status, 404)


RUBRIQUES = ("access", "audit", "branches", "templates", "ci", "runners", "webhooks", "mirrors", "import", "lfs", "pages", "hooks", "deploy", "secrets", "deps")


class Pages(Cas):
    def test_toutes_les_pages(self):
        depot = self.depot()
        c = self.cloner(depot)
        sha = c.commit("Ajoute du code", {"src/a.py": "print('bonjour')\n"})
        c.git("tag", "v1")
        c.git("push", "-q", "origin", "main", "v1")
        r = self.admin.post(f"/{depot}/-/issues/new", title="Une demande", body="texte")
        self.assertEqual(r.status, 303)
        pages = ["", "/-/tree?ref=main&path=src", "/-/blob?ref=main&path=src/a.py", "/-/blame?ref=main&path=src/a.py", "/-/commits", f"/-/commit/{sha}",
                 "/-/branches", "/-/branches/merged", "/-/tags", "/-/compare", "/-/pulls", "/-/pulls/new", "/-/issues", "/-/issues/new", "/-/issue/1", "/-/board", "/-/discussions", "/-/discussions/new",
                 "/-/releases", "/-/releases/new", "/-/wiki", "/-/packages", "/-/stats", "/-/deps", "/-/secrets", "/-/ci", "/-/forks", "/-/settings",
                 *(f"/-/settings/{r}" for r in RUBRIQUES),
                 "/-/search?q=bonjour", "/-/new-file?ref=main", "/-/edit?ref=main&path=src/a.py"]
        generales = ["/", "/-/new", "/-/profile", "/-/admin", "/-/admin/orgs", "/-/admin/audit", "/-/admin/mail", "/-/admin/backup",
                     "/-/admin/runners", "/-/admin/auth", "/-/admin/users/admin", "/-/notifications", "/-/search?q=bonjour", "/-/api", "/-/teams", "/-/help/ci", "/-/snippets", "/-/snippets/new"]
        for langue in ("fr", "en"):
            for chemin in [f"/{depot}{p}" for p in pages] + generales:
                with self.subTest(langue=langue, page=chemin):
                    r = self.admin.get(chemin, **{"Accept-Language": langue})
                    self.assertEqual(r.status, 200, r.texte[-1500:])
                    self.assertIn("</html>", r.texte)
        self.assertEqual(self.admin.get(f"/{depot}/-/raw?ref=main&path=src/a.py").brut, b"print('bonjour')\n")
        for chemin in ("/inconnu", f"/{depot}/-/inconnu", f"/{depot}/-/commit/{'0' * 40}", f"/{depot}/-/blob?ref=main&path=absent"):
            self.assertEqual(self.admin.get(chemin).status, 404, chemin)

    def test_menu_des_parametres(self):
        depot = self.depot()
        racine = f"/{depot}/-/settings"

        def liens(qui):
            nav = re.search(r'<nav class="setnav".*?</nav>', qui.get(racine).texte, re.S).group()
            return re.findall(r'href="([^"]+)"', nav)
        self.assertEqual(sorted(liens(self.admin)), sorted([racine, f"/{depot}/-/secrets", *(f"{racine}/{r}" for r in RUBRIQUES)]))
        chef = self.compte()
        self.role(depot, chef, "maintainer")
        self.assertEqual(sorted(liens(chef)), sorted([racine, *(f"{racine}/{r}" for r in RUBRIQUES if r != "runners")]))
        self.assertNotIn('value="delete"', chef.get(racine).texte)
        self.assertIn('value="delete"', self.admin.get(racine).texte)
        self.assertEqual(chef.get(racine + "/runners").status, 403)
        self.assertEqual(self.admin.get(racine + "/inconnu").status, 404)
        dev = self.compte()
        self.role(depot, dev, "developer")
        for r in RUBRIQUES:
            self.assertEqual(dev.get(f"{racine}/{r}").status, 403, r)
        # Un ancien lien vers une ancre garde sa cible, et un formulaire ramène à sa rubrique.
        self.assertIn(f'"mirrors": "{racine}/mirrors"', self.admin.get(racine).texte)
        for section, page in (("branches", "/branches"), ("wiki", ""), ("hooks", "/hooks"), ("general", "")):
            r = self.admin.post(racine, section=section, enabled="1", protected="main")
            self.assertEqual(r.lieu.partition("?")[0], racine + page)

    def test_branche_par_defaut(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.git("push", "-q", "origin", "main:autre")
        self.regler(depot, "branches", protected="main", require_review="1")
        self.regler(depot, "default", default="autre")
        r = self.admin.get(f"/{depot}/-/settings/branches").texte
        self.assertRegex(r, r'name="protected"[^>]* value="main"')
        self.assertRegex(r, r'name="require_review" value="1" checked')
        self.assertRegex(self.admin.get(f"/{depot}/-/settings").texte, r'<option[^>]* selected[^>]*>autre<')

    def test_comparer(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.git("tag", "v1")
        c.git("checkout", "-q", "-b", "idée")
        idee = c.commit("Une idée", {"idee.txt": "idée\n"})
        c.git("checkout", "-q", "main")
        c.commit("Autre chose", {"autre.txt": "autre\n"})
        c.git("checkout", "-q", "--orphan", "seule")
        c.commit("Sans parent", {"seule.txt": "seule\n"})
        c.git("push", "-q", "origin", "main", "idée", "seule", "v1")

        def voir(base, head, qui=self.admin, **plus):
            r = qui.get(f"/{depot}/-/compare?" + urlencode(dict(base=base, head=head, **plus)))
            self.assertEqual(r.status, 200, r.texte[-1500:])
            return r.texte
        ouvrir = "/-/pulls/new?"
        t = voir("main", "idée")
        self.assertIn("idee.txt", t)
        self.assertNotIn("autre.txt", t)  # changé dans la base seulement
        self.assertIn("1 commit en sens inverse", t)
        self.assertIn(ouvrir, t)
        self.assertIn("autre.txt", voir("main", "idée", direct="1"))
        for base, head in (("v1", idee[:8]), (idee[:8] + "~1", "idée"), ("v1", "idée")):
            t = voir(base, head)
            self.assertIn("idee.txt", t)
            self.assertNotIn(ouvrir, t)
        self.assertIn("autre.txt", voir(idee, "main"))
        self.assertIn("Aucun ancêtre commun", voir("main", "seule"))
        self.assertIn("désignent le même commit", voir("v1", c.sha("v1")))
        self.assertIn("introuvable", voir("main", "absente"))
        for ref in ("--output=x", "main..v1", "<script>x</script>"):
            t = voir("main", ref)
            self.assertIn('class="flash err"', t)
            self.assertNotIn("<script>x", t)
        lecteur = self.compte()
        self.role(depot, lecteur, "reporter")
        self.assertNotIn(ouvrir, voir("main", "idée", lecteur))
        r = self.admin.post(f"/{depot}/-/pulls/new", source="idée", target="main", title="Idée")
        self.assertEqual((r.status, r.erreur), (303, ""))
        self.assertIn("Voir la pull request #1", voir("main", "idée"))

    def test_modeles_de_pull_request(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.git("checkout", "-q", "-b", "travail")
        c.commit("Un écran\n\nLe détail", {"a.txt": "a\n"})
        c.git("push", "-q", "origin", "travail")

        def formulaire(modele="", langue="fr"):
            t = self.admin.get(f"/{depot}/-/pulls/new?" + urlencode(dict(source="travail", target="main", template=modele)), **{"Accept-Language": langue}).texte
            corps = html.unescape(re.search(r'<textarea name="body"[^>]*>(.*?)</textarea>', t, re.S).group(1))
            return html.unescape(re.search(r'name="title"[^>]* value="([^"]*)"', t).group(1)), corps, t
        titre, corps, page = formulaire()
        self.assertEqual((titre, corps), ("Un écran", "Le détail"))
        self.assertNotIn("Sans modèle", page)

        c.git("checkout", "-q", "main")
        c.commit("Modèles", {".github/pull_request_template.md": "## Fichier\n",
                             ".github/PULL_REQUEST_TEMPLATE/été.md": "---\nname: Correctif\ntitle: \"[Fix] \"\n---\nCorrige : {commits}\n"})
        c.git("push", "-q", "origin", "main")
        self.assertEqual(formulaire()[:2], ("Un écran", "## Fichier\n"))
        self.assertIn("Repository template", formulaire(langue="en")[2])
        self.assertEqual(formulaire("file:.github/PULL_REQUEST_TEMPLATE/été.md")[:2], ("[Fix] Un écran", "Corrige : Le détail\n"))

        self.regler(depot, "templates", do="add", kind="pull", name="Maison", body="## Pourquoi\r\n{commits}")
        self.assertEqual(formulaire()[:2], ("Un écran", "## Pourquoi\nLe détail"))
        self.assertEqual(formulaire("none")[1], "Le détail")
        self.assertNotIn("Maison", self.admin.get(f"/{depot}/-/issues/new").texte)
        self.assertIn("Signaler un bug", self.admin.get(f"/{depot}/-/issues/new").texte)
        reglages = self.admin.get(f"/{depot}/-/settings/templates").texte
        for texte in ("Maison", "Correctif", "Modèle du dépôt"):
            self.assertIn(texte, reglages)

        c.git("checkout", "-q", "-b", "pousse")
        c.commit("Au push", {"b.txt": "b\n"})
        sortie = c.git("push", "-o", "pr.template=correctif", "origin", "pousse")
        self.assertIn("PR #1", sortie)
        self.assertIn("[Fix] Au push", self.admin.get(f"/{depot}/-/pull/1").texte)
        c.git("checkout", "-q", "-b", "inconnu")
        c.commit("Encore", {"c.txt": "c\n"})
        self.assertIn("introuvable", c.git("push", "-o", "pr.template=absent", "origin", "inconnu"))

    def test_favoris(self):
        c, autre = self.compte(), self.compte()
        depot = self.depot(client=c)
        etoile = f"/{depot}/-/star"

        def favoris(qui=c):
            m = re.search(r"<h2>Favoris .*?</div></div></div>", qui.get("/").texte, re.S)
            return re.findall(r'<h3>.*?<a href="/([^"]+)">', m.group()) if m else []
        self.assertEqual(favoris(), [])
        for _ in range(2):  # deux fois de suite : pas d'erreur
            self.assertEqual(c.post(etoile, on="1", back="home").lieu, "/")
        self.assertEqual(favoris(), [depot])
        self.assertIn('aria-pressed="true"', c.get(f"/{depot}").texte)
        self.assertEqual(autre.post(etoile, on="1").status, 404)
        # Un invité peut choisir ses favoris ; sans accès, le dépôt disparaît de sa liste.
        r = c.post(f"/{depot}/-/settings", section="access", do="add_user", user=autre.nom, role="guest")
        self.assertEqual((r.status, r.erreur), (303, ""))
        self.assertEqual(favoris(autre), [])
        self.assertEqual(autre.post(etoile, on="1", back="//ailleurs.example").lieu, f"/{depot}")
        self.assertEqual(favoris(autre), [depot])
        c.post(f"/{depot}/-/settings", section="access", do="del_user", user=autre.nom)
        self.assertEqual(favoris(autre), [])
        nouveau = self.nom("renomme")
        r = c.post(f"/{depot}/-/settings", section="rename", new_name=nouveau)
        self.assertEqual((r.status, r.erreur), (303, ""))
        self.assertEqual(favoris(), [f"{c.nom}/{nouveau}"])
        self.assertEqual(c.post(f"/{c.nom}/{nouveau}/-/star", on="0", back="ns").lieu, f"/{c.nom}")
        self.assertEqual(favoris(), [])

    def test_aide_de_la_ci(self):
        fr = self.admin.get("/-/help/ci")
        en = self.admin.get("/-/help/ci?lang=en")
        self.assertIn("Une tâche reste en attente", fr.visible)
        self.assertIn("A job stays pending", en.visible)
        self.assertIn(f"setup {self.s.url}", fr.visible)
        rubriques = [re.findall(r'<h[23] id="(\w+)"', r.texte) for r in (fr, en)]
        self.assertEqual(*rubriques)
        for r in (fr, en):
            self.assertLessEqual(set(re.findall(r'href="#(\w+)"', r.texte)), set(rubriques[0]))
        self.assertEqual(Client(self.s).get("/-/help/ci").status, 303)

    def test_html_neutralise(self):
        depot = self.depot()
        piege = "<script>alert(1)</script>"
        self.admin.post(f"/{depot}/-/issues/new", title=piege, body=piege + "\n\n[x](javascript:alert(1))")
        for chemin in (f"/{depot}/-/issue/1", f"/{depot}/-/issues"):
            texte = self.admin.get(chemin).texte
            self.assertIn("&lt;script&gt;", texte)
            self.assertNotIn(piege, texte)

    def test_modifier_dans_le_navigateur(self):
        depot = self.depot()
        base = self.cloner(depot).sha()
        r = self.admin.post(f"/{depot}/-/edit", ref="main", base=base, path="docs/guide.md", content="Guide\n", mode="direct")
        self.assertEqual((r.status, r.erreur), (303, ""))
        self.assertEqual(self.admin.get(f"/{depot}/-/raw?ref=main&path=docs/guide.md").texte, "Guide\n")
        r = self.admin.post(f"/{depot}/-/edit", ref="main", base=base, path="autre.md", content="x\n", mode="direct")
        self.assertIn("a changé", r.erreur)


class Droits(Cas):
    def test_roles(self):
        depot = self.depot()
        c = self.compte()
        self.assertEqual(c.get(f"/{depot}").status, 404)
        self.assertNotIn(depot, c.get("/").texte)
        attendu = {  # rôle : (code, demandes, nouveau fichier, paramètres)
            "guest": (303, 200, 403, 403), "reporter": (200, 200, 403, 403),
            "developer": (200, 200, 200, 403), "owner": (200, 200, 200, 200)}
        for role, codes in attendu.items():
            self.role(depot, c, role)
            vus = tuple(c.get(f"/{depot}{p}").status for p in ("", "/-/issues", "/-/new-file?ref=main", "/-/settings"))
            self.assertEqual(vus, codes, role)
        self.assertEqual(c.get(f"/{depot}/-/raw?ref=main&path=README.md").status, 200)

    def test_administration_fermee(self):
        c = self.compte()
        for chemin in ("/-/admin", "/-/admin/audit", "/-/admin/runners", "/-/admin/backup", "/-/admin/auth"):
            self.assertEqual(c.get(chemin).status, 403, chemin)
        self.assertEqual(c.post("/-/admin/users", username=self.nom("x"), password=MDP).status, 403)

    def test_demande_privee(self):
        depot = self.depot()
        auteur, autre = self.compte(), self.compte()
        for c in (auteur, autre):
            self.role(depot, c, "guest")
        self.assertEqual(auteur.post(f"/{depot}/-/issues/new", title="Confidentiel", body="x", private="1").status, 303)
        self.assertEqual(auteur.get(f"/{depot}/-/issue/1").status, 200)
        self.assertNotEqual(autre.get(f"/{depot}/-/issue/1").status, 200)
        self.assertNotIn("Confidentiel", autre.get(f"/{depot}/-/issues").texte)


class Api(Cas):
    def test_lecture_et_ecriture(self):
        c = self.compte()
        depot = self.depot(client=c)
        c.jeton = c.creer_jeton()
        self.assertEqual(c.api("/user").json()["username"], c.nom)
        self.assertEqual([r["name"] for r in c.api("/repos").json()], [depot])
        self.assertEqual(c.api(f"/repos/{depot}/contents?path=README.md").json()["type"], "file")
        r = c.api(f"/repos/{depot}/issues", title="Par l'API", body="x", labels=["bug"])
        self.assertEqual((r.status, r.json()["number"], r.json()["labels"]), (201, 1, ["bug"]))
        self.assertEqual(c.api(f"/repos/{depot}/issues/1/comments", body="Vu").json()["comments"][0]["body"], "Vu")
        self.assertEqual(c.api(f"/repos/{depot}/issues/1/state", state="closed").json()["state"], "closed")
        self.assertEqual(c.api(f"/repos/{depot}/issues").json(), [])
        self.assertEqual(c.api("/repos/inconnu").status, 404)

    def test_jeton_en_lecture(self):
        c = self.compte()
        depot = self.depot(client=c)
        c.jeton = c.creer_jeton(ecriture=False)
        self.assertEqual(c.api(f"/repos/{depot}").status, 200)
        self.assertEqual(c.api(f"/repos/{depot}/issues", title="Non").status, 403)
