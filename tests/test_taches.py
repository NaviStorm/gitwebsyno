"""Sous-tâches et suivi du temps des demandes."""
import re
import sys
import unittest
from datetime import date, timedelta

from outils import Cas, RACINE

sys.path.insert(0, RACINE)
from gws.pages_tasks import duration, parse_duration  # noqa: E402


class Durees(unittest.TestCase):
    def test_lecture(self):
        for texte, n in (("1h30", 90), ("1 h 30 min", 90), ("45m", 45), ("45 min", 45), ("1,5h", 90), ("2j", 960), ("1d 2h", 600), ("1sem", 2400), ("0h05", 5), ("1h 30", 90)):
            self.assertEqual(parse_duration(texte), n, texte)
        for texte in ("", "90", "h", "1x", "-1h", "1h30x", "0m", "2000h", None, "1.h"):
            with self.subTest(texte), self.assertRaises(ValueError):
                parse_duration(texte)
        self.assertEqual([duration(n) for n in (0, 5, 60, 90)], ["0 min", "5 min", "1 h", "1 h 30 min"])
        for n in (5, 60, 90, 1445):
            self.assertEqual(parse_duration(duration(n)), n)


class Taches(Cas):
    def setUp(self):
        self.d = self.depot()

    def demande(self, titre="Demande", qui=None, **champs):
        r = (qui or self.admin).post(f"/{self.d}/-/issues/new", title=titre, **champs)
        return int(re.search(r"/issue/(\d+)", r.lieu).group(1))

    def agir(self, n, action, qui=None, **champs):
        return (qui or self.admin).post(f"/{self.d}/-/issue/{n}/{action}", **champs)

    def texte(self, chemin, qui=None, **entetes):
        return re.sub(r"<[^>]+>", "", (qui or self.admin).get(f"/{self.d}/-/{chemin}", **entetes).visible)

    def test_sous_taches(self):
        a, b, c = self.demande("Alpha"), self.demande("Beta"), self.demande("Gamma")
        self.assertEqual(self.agir(a, "subtask", title="Neuve").erreur, "")
        self.assertEqual(self.agir(a, "subtask_link", number=f"#{b}").erreur, "")
        self.assertEqual(self.agir(b, "subtask_link", number=c).erreur, "")
        self.assertIn("propre sous-tâche", self.agir(c, "subtask_link", number=a).erreur)
        self.assertIn("propre sous-tâche", self.agir(a, "subtask_link", number=a).erreur)
        self.assertIn("déjà", self.agir(a, "subtask_link", number=c).erreur)
        self.assertIn("introuvable", self.agir(a, "subtask_link", number=99).erreur)
        self.agir(b, "comment", do="close")
        self.assertIn("Sous-tâches 1/2", self.texte(f"issue/{a}"))
        self.assertIn("Sous-tâche de Alpha", self.texte(f"issue/{b}"))
        for page in ("issues", "board"):
            self.assertIn("☑ 1/2", self.texte(page))
        self.agir(a, "subtask_unlink", number=b)
        self.assertNotIn("Sous-tâche de", self.texte(f"issue/{b}"))
        self.agir(b, "delete")
        self.assertNotIn("Sous-tâche de", self.texte(f"issue/{c}"))

    def test_note_privee(self):
        a, p = self.demande("Alpha"), self.demande("Cachée", private="1")
        self.assertIn("introuvable", self.agir(a, "subtask_link", number=p).erreur)
        self.assertIn("privée", self.agir(p, "subtask", title="x").erreur)
        self.assertIn("privée", self.agir(p, "subtask_link", number=a).erreur)
        self.agir(p, "time", duration="7h")
        autre = self.compte()
        self.role(self.d, autre, "owner")
        self.assertIn("7 h", self.texte("time"))
        self.assertNotIn("7 h", self.texte("time", autre))

    def test_temps(self):
        a, b = self.demande("Alpha"), self.demande("Beta")
        self.agir(a, "subtask_link", number=b)
        self.assertEqual(self.agir(a, "estimate", estimate="4h").erreur, "")
        self.assertEqual(self.agir(a, "time", duration="1h30", note="Analyse").erreur, "")
        self.assertEqual(self.agir(b, "time", duration="45m", day=(date.today() - timedelta(days=400)).isoformat()).erreur, "")
        t = self.texte(f"issue/{a}")
        for attendu in ("1 h 30 min sur 4 h estimées", "Avec les sous-tâches : 2 h 15 min sur 4 h", "a ajouté 1 h 30 min de travail", "Analyse"):
            self.assertIn(attendu, t)
        self.assertIn("1 h 30 min of 4 h estimated", self.texte(f"issue/{a}", **{"Accept-Language": "en"}))
        self.assertIn("Total : 1 h 30 min", self.texte("time"))
        self.assertIn("Total : 2 h 15 min", self.texte("time?from=2000-01-01"))
        self.assertIn("Durée non comprise", self.agir(a, "time", duration="90").erreur)
        self.assertIn("futur", self.agir(a, "time", duration="1h", day="2999-01-01").erreur)
        self.assertIn("Date", self.agir(a, "time", duration="1h", day="hier").erreur)
        ident = re.search(r'time_delete".*?name="id" value="(\d+)"', self.admin.get(f"/{self.d}/-/issue/{a}").texte).group(1)
        plan = self.compte()
        self.role(self.d, plan, "planner")
        self.assertEqual(self.agir(a, "time_delete", plan, id=ident).status, 403)
        self.assertTrue(self.agir(b, "time_delete", id=ident).erreur)
        self.assertEqual(self.agir(a, "time_delete", id=ident).erreur, "")
        self.assertEqual(self.agir(a, "estimate", estimate="").erreur, "")
        self.assertNotIn("estimées", self.texte(f"issue/{a}"))

    def test_droits(self):
        a, invite = self.demande("Alpha"), self.compte()
        self.role(self.d, invite, "guest")
        for action, champs in (("subtask", {"title": "x"}), ("time", {"duration": "1h"}), ("estimate", {"estimate": "1h"})):
            self.assertEqual(self.agir(a, action, invite, **champs).status, 403, action)
        self.assertEqual(invite.get(f"/{self.d}/-/time").status, 200)
        self.assertNotIn("Ajouter du temps", self.texte(f"issue/{a}", invite))

    def test_api(self):
        a = self.demande("Alpha")
        self.admin.jeton = self.admin.creer_jeton()
        base = f"/repos/{self.d}/issues"
        self.assertEqual(self.admin.api(f"{base}/{a}/subtasks", title="Fille").status, 201)
        self.assertEqual(self.admin.api(f"{base}/{a}/time", duration="2h").json()["spent_minutes"], 120)
        self.assertEqual(self.admin.api(f"{base}/{a}/estimate", estimate="1j").json()["estimate_minutes"], 480)
        self.assertEqual(self.admin.api(f"{base}/{a + 1}").json()["parent"], a)
        self.assertEqual(self.admin.api(f"{base}/{a}/time", duration="x").status, 400)
