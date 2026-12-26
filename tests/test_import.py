"""Import des demandes et des PR depuis un faux GitHub."""
import copy
import os
import re

from outils import attendre, Cas, Clone, FauxGitHub

MOI, ELLE = {"id": 1, "login": "Octo"}, {"id": 2, "login": "lea"}


def jour(n, heure=10):
    return f"2024-01-{n:02}T{heure:02}:00:00Z"


class Import(Cas):
    def setUp(self):
        self.chez = f"moi/{self.nom('projet')}"
        self.addCleanup(FauxGitHub.prives.discard, self.chez)

    def api(self, liste, valeur=None):
        cle = f"{self.chez}/{liste}" if liste else self.chez
        if valeur is not None:
            FauxGitHub.api[cle] = valeur
        return FauxGitHub.api[cle]

    def github(self):
        """Dépôt GitHub : demandes 1 et 4, PR 2 (fusionnée par squash, branche supprimée) et 3 (ouverte, depuis un fork)."""
        nu = os.path.join(self.s.github, self.chez + ".git")
        c = Clone(self.s, self.dossier())
        c.git("init", "-q", "-b", "main")
        base = c.commit("Départ", {"a.txt": "un\n"})
        c.git("switch", "-q", "-c", "travail")
        tete = c.commit("Travail", {"a.txt": "un\ndeux\n"})
        c.git("switch", "-q", "main")
        fusion = c.commit("Travail (#2)", {"a.txt": "un\ndeux\n"})
        c.git("switch", "-q", "-c", "fork", base)
        tete3 = c.commit("Depuis un fork", {"b.txt": "b\n"})
        c.git("clone", "-q", "--bare", "--branch", "main", "--single-branch", ".", nu)
        c.git("push", "-q", nu, f"{tete}:refs/pull/2/head", f"{tete3}:refs/pull/3/head")
        c.git("--git-dir", nu, "update-server-info")

        def demande(n, titre, **k):
            return {"number": n, "title": titre, "body": f"Texte {n}", "state": "open", "user": MOI, "assignees": [], "labels": [], "milestone": None,
                    "created_at": jour(n), "updated_at": jour(n), "closed_at": None, "closed_by": None, **k}

        def pr(n, titre, sha, depot, ref, **k):
            return {**demande(n, titre), "merged_at": None, "merge_commit_sha": None, "draft": False, "base": {"ref": "main", "sha": base},
                    "head": {"ref": ref, "sha": sha, "user": ELLE, "repo": {"full_name": depot}}, **k}
        fini = {"state": "closed", "closed_at": jour(6), "merged_at": jour(6), "merge_commit_sha": fusion, "updated_at": jour(6), "user": ELLE}
        self.api("", {"id": 1000 + len(FauxGitHub.api), "full_name": self.chez})
        self.api("pulls", [pr(2, "PR fusionnée", tete, self.chez, "travail", **fini), pr(3, "PR ouverte", tete3, "lea/projet", "main")])
        self.api("issues", [
            demande(1, "Bug <b>gras</b>", state="closed", closed_at=jour(7), closed_by=ELLE, updated_at=jour(7), assignees=[ELLE, MOI],
                    labels=[{"name": "bug"}, {"name": "à voir, vite"}], milestone={"title": "v1"}),
            {"number": 2, "pull_request": {}, "created_at": jour(2), "updated_at": jour(6)}, {"number": 3, "pull_request": {}, "created_at": jour(3), "updated_at": jour(3)},
            demande(4, "Idée", user=None)])
        self.api("issues/comments", [
            {"id": 11, "issue_url": "x/issues/1", "user": ELLE, "body": "Vu, @admin ?", "created_at": jour(5), "updated_at": jour(5)},
            {"id": 12, "issue_url": "x/issues/1", "user": MOI, "body": "Corrigé", "created_at": jour(6), "updated_at": jour(6, 12)},
            {"id": 13, "issue_url": "x/issues/2", "user": MOI, "body": "Merci", "created_at": jour(5), "updated_at": jour(5)}])
        self.api("pulls/comments", [
            {"id": 11, "pull_request_url": "x/pulls/2", "user": MOI, "body": "Pourquoi deux ?", "created_at": jour(4), "updated_at": jour(4), "path": "a.txt",
             "side": "RIGHT", "line": 2, "original_line": 2, "commit_id": tete, "original_commit_id": tete, "diff_hunk": "@@ -1 +1,2 @@\n un\n+deux"}])
        self.api("pulls/2/reviews", [
            {"id": 21, "user": MOI, "state": "APPROVED", "body": "Parfait", "submitted_at": jour(5, 11)},
            {"id": 22, "user": MOI, "state": "COMMENTED", "body": "", "submitted_at": jour(5, 12)}])
        self.api("issues/events", [
            {"id": 34, "event": "closed", "actor": ELLE, "created_at": jour(7), "issue": {"number": 1}},
            {"id": 33, "event": "closed", "actor": MOI, "created_at": jour(6), "issue": {"number": 2, "pull_request": {"merged_at": jour(6)}}},
            {"id": 32, "event": "merged", "actor": MOI, "created_at": jour(6), "commit_id": fusion, "issue": {"number": 2, "pull_request": {"merged_at": jour(6)}}},
            {"id": 31, "event": "renamed", "actor": MOI, "created_at": jour(2), "rename": {"from": "Boum", "to": "Bug"}, "issue": {"number": 1}},
            {"id": 30, "event": "subscribed", "actor": MOI, "created_at": jour(1), "issue": {"number": 1}}])

    def lancer(self, depot, client=None, **champs):
        r = (client or self.admin).post(f"/{depot}/-/settings", section="import", do="start",
                                        **{"url": f"{self.s.url_github}/{self.chez}", "issues": "1", "pulls": "1", **champs})
        self.assertEqual((r.status, r.erreur), (303, ""))
        return self.fin(depot)

    def fin(self, depot):
        def page():
            t = self.page(depot)
            return "http-equiv" not in t and t
        return attendre(page, 60, "l'import ne finit pas")

    def page(self, depot):
        return self.admin.get(f"/{depot}/-/settings/import").texte

    def demandes(self, depot):
        return [(i["number"], i["title"]) for i in sorted(self.admin.api(f"/repos/{depot}/issues?state=all").json(), key=lambda i: i["number"])]

    def voir(self, chemin):
        r = self.admin.get(chemin)
        self.assertEqual(r.status, 200, r.texte[-1500:])
        return r.visible

    def test_import(self):
        self.github()
        depot, theo = self.depot(), self.compte("theo")
        self.role(depot, theo, "developer")
        self.admin.jeton = self.admin.jeton or self.admin.creer_jeton()
        FauxGitHub.limites.append(1)
        page = self.lancer(depot, people=f"octo = {theo.nom}")
        self.assertIn("Import terminé", page)
        self.assertNotIn("flash warn", page)
        self.assertRegex(page, r"2 demandes · 2 pull requests · 5 commentaires")
        self.assertRegex(page, r">lea, ghost</span>")
        self.assertEqual(self.demandes(depot), [(1, "Bug <b>gras</b>"), (4, "Idée")])
        i = self.admin.api(f"/repos/{depot}/issues/1").json()
        self.assertEqual((i["state"], i["author"], i["assignee"], i["labels"], i["created"], i["closed_at"]),
                         ("closed", theo.nom, theo.nom, ["bug", "à voir vite"], "2024-01-01T10:00:00+00:00", "2024-01-07T10:00:00+00:00"))
        p = self.admin.api(f"/repos/{depot}/pulls/2").json()
        self.assertEqual((p["state"], p["author"], p["merged_by"], p["closed_at"]), ("merged", "lea@github", theo.nom, "2024-01-06T10:00:00+00:00"))
        self.assertEqual([(c["author"], c["body"]) for c in i["comments"]], [("lea@github", "Vu, @admin ?"), (theo.nom, "Corrigé")])
        t = self.voir(f"/{depot}/-/issue/1")
        self.assertLess(t.index("a changé le titre"), t.index("Vu, @admin"))
        self.assertLess(t.index("Corrigé"), t.index("a fermé la demande"))
        self.assertIn(f'{self.s.url_github}/{self.chez}/issues/1', t)
        self.assertNotIn('href="/lea', t)
        self.assertIn(">v1</a>", t)
        self.assertIn("ghost@github", self.voir(f"/{depot}/-/issue/4"))
        # PR fusionnée : son diff s'affiche bien que sa branche ait disparu ; l'avis est dans la conversation.
        t = self.voir(f"/{depot}/-/pull/2")
        for texte in ("Fusionnée", "a approuvé", "Parfait", "Merci", "Pourquoi deux ?", "a.txt:2"):
            self.assertIn(texte, t)
        self.assertNotIn("a fermé cette pull request", t)
        t = self.voir(f"/{depot}/-/pull/2?tab=files")
        self.assertIn("+deux", t)
        self.assertIn("Pourquoi deux ?", t)
        # PR d'un fork : ouverte, jamais confondue avec la branche main d'ici.
        t = self.voir(f"/{depot}/-/pull/3")
        self.assertIn("lea:main", t)
        self.assertIn("n'existe plus", t)
        self.assertIn("b.txt", self.voir(f"/{depot}/-/pull/3?tab=files"))
        # Personne n'est prévenu, même mentionné ou assigné.
        for c in (self.admin, theo):
            self.assertNotIn(depot, re.sub(r"<header.*?</header>", "", c.get("/-/notifications").texte, flags=re.S))

    def test_relancer(self):
        self.github()
        depot = self.depot()
        self.admin.jeton = self.admin.jeton or self.admin.creer_jeton()
        self.lancer(depot)
        # Ici : une demande modifiée, une supprimée, une nouvelle (qui reprend l'identifiant de la supprimée).
        self.admin.post(f"/{depot}/-/issue/1/edit", title="Titre d'ici", body="Texte 1")
        self.assertEqual(self.admin.post(f"/{depot}/-/issue/4/delete").status, 303)
        self.admin.post(f"/{depot}/-/issues/new", title="Demande d'ici", body="")
        self.admin.post(f"/{depot}/-/issues/new", title="Autre d'ici", body="")
        locales = self.demandes(depot)
        # Sur GitHub : étiquette changée, commentaire modifié, nouvelle demande dont le numéro est pris ici.
        futur = "2099-01-01T00:00:00Z"
        issues = copy.deepcopy(self.api("issues"))
        issues[0].update(labels=[{"name": "fini"}], updated_at=futur)
        issues[3].update(title="Idée changée", updated_at=futur)
        issues.append({**issues[3], "number": locales[-1][0], "title": "Nouvelle sur GitHub", "created_at": futur})
        self.api("issues", issues)
        com = copy.deepcopy(self.api("issues/comments"))
        com[0].update(body="Vu et revu", updated_at=futur)
        self.api("issues/comments", com)
        for _ in range(2):
            page = self.lancer(depot)
        self.assertIn("0 demandes · 0 pull requests · 0 commentaires", page)
        self.assertEqual([t for _, t in self.demandes(depot)], ["Titre d'ici", "Demande d'ici", "Autre d'ici", "Nouvelle sur GitHub"])
        i = self.admin.api(f"/repos/{depot}/issues/1").json()
        self.assertEqual((i["labels"], [c["body"] for c in i["comments"]]), (["fini"], ["Vu et revu", "Corrigé"]))
        self.assertIn("(modifié)", self.voir(f"/{depot}/-/issue/1"))
        # Une correspondance ajoutée après coup vaut pour ce qui est déjà importé.
        self.lancer(depot, people="lea = admin")
        self.assertEqual(self.admin.api(f"/repos/{depot}/issues/1").json()["comments"][0]["author"], "admin")

    def test_jeton(self):
        """Dépôt privé : le jeton est nécessaire, n'est jamais montré, et peut être retiré."""
        self.github()
        FauxGitHub.prives.add(self.chez)
        depot = self.depot()
        self.assertIn("un jeton est nécessaire", self.lancer(depot))
        self.assertIn("Dépôt introuvable avec ce jeton", self.lancer(depot, token="github_pat_" + "0" * 40))
        page = self.lancer(depot, token=FauxGitHub.JETON)
        self.assertIn("Import terminé", page)
        self.assertIn("Import terminé", self.lancer(depot))
        self.assertNotIn(FauxGitHub.JETON, page + self.admin.get(f"/{depot}/-/settings/audit").texte + self.s.lire_journal())
        for nom in os.listdir(os.path.join(self.s.tmp, "data")):
            p = os.path.join(self.s.tmp, "data", nom)
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    self.assertNotIn(FauxGitHub.JETON.encode() + b"\"", fh.read())
        self.regler(depot, "import", do="forget")
        self.assertIn("un jeton est nécessaire", self.lancer(depot))
        # Supprimer le dépôt efface aussi le jeton : un nouveau dépôt du même nom repart de zéro.
        self.lancer(depot, token=FauxGitHub.JETON)
        self.assertEqual(self.admin.post(f"/{depot}/-/settings", section="delete", confirm=depot).status, 303)
        self.assertEqual(self.admin.post("/-/new", owner="", name=depot, branch="main", readme="1").status, 303)
        self.assertNotIn("Import terminé", self.page(depot))

    def test_reserve(self):
        depot, chef = self.depot(), self.compte()
        self.role(depot, chef, "maintainer")
        self.assertNotIn('name="token"', chef.get(f"/{depot}/-/settings/import").texte)
        u = f"{self.s.url_github}/{self.chez}"
        self.assertEqual(chef.post(f"/{depot}/-/settings", section="import", do="start", url=u, issues="1").status, 403)
        for champs, erreur in (({"url": "https://exemple.fr/a/b"}, "Adresse attendue"), ({"people": "octo"}, "Ligne incomprise"),
                               ({"people": "octo = personne"}, "n'existe pas"), ({"issues": ""}, "Choisissez"), ({"token": "a b"}, "pas un jeton")):
            r = self.admin.post(f"/{depot}/-/settings", section="import", do="start", **{"url": u, "issues": "1", **champs})
            self.assertIn(erreur, r.erreur)
