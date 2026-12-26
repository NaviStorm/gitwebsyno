"""git en HTTP et en SSH, hooks, pull requests."""
import os
import re
import subprocess
from urllib.parse import urlencode

from outils import Cas, Clone


class Push(Cas):
    def test_clone_et_push(self):
        depot = self.depot()
        c = self.cloner(depot)
        sha = c.commit("Accents é ü", {"dossier é/fichier à lire.txt": "contenu\n"})
        c.git("push", "-q", "origin", "main")
        self.assertEqual(self.cloner(depot).sha(), sha)

    def test_droits(self):
        depot = self.depot()
        lecteur, inconnu = self.compte(), self.compte()
        self.role(depot, lecteur, "reporter")
        c = self.cloner(depot, lecteur)
        c.commit("Non", {"a": "a\n"})
        self.assertIn("403", c.git("push", "origin", "main", ok=False))
        self.assertNotIn("a", self.cloner(depot).git("ls-files").split())
        Clone(self.s, self.dossier()).git("clone", self.adresse(depot, inconnu), "x", ok=False)
        self.role(depot, lecteur, "developer")
        c.git("push", "-q", "origin", "main")

    def test_jeton_en_lecture(self):
        p = self.compte()
        depot = self.depot(client=p)
        c = self.cloner(depot, p, p.creer_jeton(ecriture=False))
        c.commit("Non", {"a": "a\n"})
        c.git("push", "origin", "main", ok=False)
        c.git("push", "-q", self.adresse(depot, p, p.creer_jeton()), "main")

    def test_branche_protegee(self):
        depot = self.depot()
        self.regler(depot, "branches", default="main", protected="main, version/*")
        c = self.cloner(depot)
        c.commit("Direct", {"a": "a\n"})
        self.assertIn("main", c.git("push", "origin", "main", ok=False))
        c.git("push", "origin", "HEAD:version/1", ok=False)
        c.git("push", "-q", "origin", "HEAD:travail")

    def test_depot_archive(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.commit("Trop tard", {"a": "a\n"})
        self.regler(depot, "archive", archived="1")
        self.assertIn("archiv", c.git("push", "origin", "main", ok=False))
        self.regler(depot, "archive", archived="0")
        c.git("push", "-q", "origin", "main")

    def test_secret_refuse(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.commit("Oups", {"prod.env": "DB_PASS" + "WORD=x9Kq2!vLp7Zr\n"})
        c.commit("Retire le secret", {"prod.env": "\n"})
        sortie = c.git("push", "origin", "main", ok=False)
        self.assertIn("prod.env:1", sortie)
        self.assertNotIn("x9Kq2!vLp7Zr", sortie)
        c.git("push", "-q", "-o", "secret.allow", "origin", "main")

    def test_ssh(self):
        if self.s.sans_ssh:
            self.skipTest(self.s.sans_ssh)
        p = self.compte()
        depot = self.depot(client=p)
        d = self.dossier()
        cle = os.path.join(d, "cle")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", cle], check=True)
        ssh = {"GIT_SSH_COMMAND": f"ssh -F /dev/null -i {cle} -p {self.s.port_ssh} -o IdentitiesOnly=yes -o BatchMode=yes "
                                  "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"}
        base = f"{self.s.compte_ssh}@127.0.0.1:"
        c = Clone(self.s, self.dossier(), ssh)
        c.git("clone", base + depot, ".", ok=False)
        with open(cle + ".pub", encoding="ascii") as fh:
            self.assertEqual(p.post("/-/profile", do="add_key", title="test", key=fh.read()).erreur, "")
        c.git("clone", "-q", base + depot, ".")
        sha = c.commit("Par SSH", {"a": "a\n"})
        c.git("push", "-q", "origin", "main")
        self.assertEqual(self.cloner(depot, p).sha(), sha)
        c.git("clone", base + self.depot(), "autre", ok=False)


class CasPR(Cas):
    def ouvrir(self, fichiers, *options):
        """Dépôt, copie de travail et PR n° 1 créée au push."""
        depot = self.depot()
        c = self.cloner(depot)
        c.git("checkout", "-q", "-b", "travail")
        c.commit("Un changement", fichiers)
        sortie = c.git("push", "-o", "pr.title=Ma PR", *options, "origin", "travail")
        self.assertIn(f"/{depot}/-/pull/1", sortie)
        return depot, c

    def pr(self, depot, n=1):
        self.admin.jeton = self.admin.jeton or self.admin.creer_jeton()
        return self.admin.api(f"/repos/{depot}/pulls/{n}").json()

    def fusionner(self, depot, method="merge", **champs):
        return self.admin.post(f"/{depot}/-/pull/1/merge", method=method, **champs)


class PullRequests(CasPR):
    def test_fusions(self):
        for method, commits in (("merge", 3), ("squash", 2), ("rebase", 2), ("ff", 2)):
            with self.subTest(method):
                depot, c = self.ouvrir({"a.txt": "a\n"})
                self.assertEqual(self.admin.get(f"/{depot}/-/pull/1").status, 200)
                r = self.fusionner(depot, method, delete_branch="1")
                self.assertEqual((r.status, r.erreur), (303, ""))
                self.assertEqual(self.pr(depot)["state"], "merged")
                c.git("fetch", "-q", "--prune")
                self.assertEqual(c.git("show", "origin/main:a.txt"), "a\n")
                self.assertEqual(c.git("rev-list", "--count", "origin/main").strip(), str(commits))
                self.assertNotIn("origin/travail", c.git("branch", "-r"))

    def test_conflit(self):
        depot, c = self.ouvrir({"README.md": "version de la branche\n"})
        c.git("checkout", "-q", "main")
        avant = c.commit("Autre version", {"README.md": "version de main\n"})
        c.git("push", "-q", "origin", "main")
        self.assertIn("Conflits", self.fusionner(depot).erreur)
        self.assertEqual(self.pr(depot)["state"], "open")
        c.git("fetch", "-q")
        self.assertEqual(c.sha("origin/main"), avant)

    def test_brouillon(self):
        depot, _ = self.ouvrir({"a.txt": "a\n"}, "-o", "pr.draft")
        self.assertIn("brouillon", self.fusionner(depot).erreur)

    def test_fusion_faite_en_dehors(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        c.git("push", "-q", "origin", "travail:main")
        self.assertEqual(self.pr(depot)["state"], "merged")

    def test_branche_supprimee(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        c.git("push", "-q", "origin", ":travail")
        self.assertEqual(self.pr(depot)["state"], "closed")

    def test_commit_ferme_une_demande(self):
        depot = self.depot()
        self.admin.post(f"/{depot}/-/issues/new", title="Un bug", body="x")
        c = self.cloner(depot)
        c.commit("Corrige\n\nFixes #1", {"a": "a\n"})
        c.git("push", "-q", "origin", "main")
        self.admin.jeton = self.admin.jeton or self.admin.creer_jeton()
        self.assertEqual(self.admin.api(f"/repos/{depot}/issues/1").json()["state"], "closed")


class BranchesFusionnees(CasPR):
    def branches(self, c):
        c.git("fetch", "-q", "--prune")
        return {b.strip().removeprefix("origin/") for b in c.git("branch", "-r").splitlines() if "->" not in b}

    def proposees(self, depot, qui=None):
        r = (qui or self.admin).get(f"/{depot}/-/branches/merged")
        self.assertEqual(r.status, 200)
        return dict(reversed(v.split(" ", 1)) for v in re.findall(r'name="branch" value="([^"]+)"', r.texte))

    def supprimer(self, depot, branches, qui=None):
        corps = urlencode([("branch", f"{sha} {nom}") for nom, sha in branches.items()])
        qui = qui or self.admin
        return qui.requete("POST", f"/{depot}/-/branches/merged", corps,
                           {"Content-Type": "application/x-www-form-urlencoded", "Origin": self.s.url})

    def test_liste_et_suppression(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        for nom in ("contenue", "gardee", "version/1", "site", "cible"):
            c.git("push", "-q", "origin", f"origin/main:refs/heads/{nom}")
        c.git("checkout", "-q", "-b", "seule", "origin/main")
        c.commit("Pas fusionné", {"seule.txt": "x\n"})
        c.git("push", "-q", "origin", "seule")
        self.regler(depot, "branches", protected="version/*")
        self.regler(depot, "pages", enabled="1", branch="site", dir="")
        self.assertNotIn("travail", self.proposees(depot))
        self.assertEqual(self.fusionner(depot, "squash").erreur, "")
        c.git("push", "-q", "-o", "pr.title=Autre", "-o", "pr.target=cible", "origin", "seule:refs/heads/ouverte")
        vues = self.proposees(depot)
        self.assertEqual(set(vues), {"travail", "contenue", "gardee"})
        # Une branche non proposée, ou qui a bougé depuis l'affichage, n'est pas supprimée.
        c.git("push", "-q", "origin", "seule:contenue")
        essai = {"travail": vues["travail"], "contenue": vues["contenue"], "main": c.sha("origin/main"), "seule": c.sha("seule")}
        r = self.supprimer(depot, essai)
        self.assertIn("travail", r.erreur)
        self.assertEqual(self.branches(c), {"main", "contenue", "gardee", "version/1", "site", "cible", "seule", "ouverte"})
        self.assertIn(vues["travail"][:12], self.admin.get(f"/{depot}/-/settings/audit").visible)

    def test_commit_apres_un_squash(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        self.fusionner(depot, "squash")
        c.commit("Oublié", {"b.txt": "b\n"})
        c.git("push", "-q", "origin", "travail")
        self.assertEqual(self.proposees(depot), {})

    def test_fusion_dans_une_autre_branche(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.git("push", "-q", "origin", "main:dev")
        c.git("checkout", "-q", "-b", "travail")
        c.commit("Un changement", {"a.txt": "a\n"})
        c.git("push", "-q", "-o", "pr.title=Ma PR", "-o", "pr.target=dev", "origin", "travail")
        self.assertEqual(self.fusionner(depot, "squash").erreur, "")
        self.assertEqual(self.proposees(depot), {})

    def test_droits_et_miroir(self):
        depot = self.depot()
        c = self.cloner(depot)
        c.git("push", "-q", "origin", "main:vieille")
        lecteur, dev = self.compte(), self.compte()
        self.role(depot, lecteur, "reporter")
        self.role(depot, dev, "developer")
        vieille = {"vieille": c.sha("main")}
        self.assertEqual(lecteur.get(f"/{depot}/-/branches/merged").status, 403)
        self.assertEqual(self.supprimer(depot, vieille, lecteur).status, 403)
        self.assertEqual(self.proposees(depot, dev), vieille)
        source = os.path.join(self.s.github, self.nom("source") + ".git")
        c.git("clone", "-q", "--bare", self.adresse(depot), source)
        c.git("--git-dir", source, "update-server-info")
        self.regler(depot, "mirrors", do="add", direction="pull", url=f"{self.s.url_github}/{os.path.basename(source)}")
        self.assertEqual(self.proposees(depot, dev), {})
        self.assertIn("miroir entrant", self.supprimer(depot, vieille, dev).erreur)
        self.assertIn("vieille", self.branches(c))

    def test_reglage(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        case = r'name="delete_branch" value="1" checked'
        self.assertRegex(self.admin.get(f"/{depot}/-/pull/1").texte, case)
        self.regler(depot, "branches")
        page = self.admin.get(f"/{depot}/-/pull/1").texte
        self.assertIn('name="delete_branch"', page)
        self.assertNotRegex(page, case)
        self.regler(depot, "branches", delete_merged="1")
        self.pr(depot)  # crée le jeton
        self.assertEqual(self.admin.api(f"/repos/{depot}/pulls/1/merge", method="squash").json()["state"], "merged")
        self.assertEqual(self.branches(c), {"main"})

    def test_api_sans_reglage(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        self.pr(depot)
        self.admin.api(f"/repos/{depot}/pulls/1/merge", method="merge")
        self.assertIn("travail", self.branches(c))

    def test_source_gardee_a_la_fusion(self):
        depot, c = self.ouvrir({"a.txt": "a\n"})
        self.regler(depot, "branches", protected="trav*", delete_merged="1")
        self.assertNotIn('name="delete_branch"', self.admin.get(f"/{depot}/-/pull/1").texte)
        self.assertEqual(self.fusionner(depot, delete_branch="1").erreur, "")
        self.assertIn("travail", self.branches(c))
