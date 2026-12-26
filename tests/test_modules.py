"""Fonctions seules, sans serveur."""
import ast
import base64
import glob
import os
import re
import secrets
import string
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RACINE)

from gws import ci_config, ci_schedule, ci_secrets, diff, i18n, keywords, secretscan, twofa  # noqa: E402
from gws.config import REQ  # noqa: E402
from gws.lang_en import EN  # noqa: E402


class CiIni(unittest.TestCase):
    def lire(self, texte, maxi=60):
        return ci_config.parse(texte, maxi)

    def test_taches(self):
        a, b = self.lire("# commentaire\n[compiler]\nmachine = Linux, amd64\nscript = make\nfichiers = ./build/a.img, dist/**\n"
                         "[tester]\nAprès = compiler\nDélai = 500\nscript =\n    if true; then\n        ./t.sh\n    fi\n")
        self.assertEqual((a["machine"], a["files"], a["timeout"]), (["linux", "x86_64"], ["build/a.img", "dist/**"], 60))
        self.assertEqual((b["machine"], b["after"], b["timeout"]), (["nas"], ["compiler"], 60))
        self.assertEqual(b["script"], "if true; then\n    ./t.sh\nfi\n")

    def test_erreurs(self):
        for texte, attendu in (("", "aucune tâche"), ("[a]\nmachine = linux\n", "script"), ("[a]\nscrip = x\n", "ligne 2"),
                               ("script = x\n", "ligne 1"), ("[a]\nscript = x\n[a]\nscript = y\n", "deux fois"),
                               ("[a]\nscript = x\naprès = b\n", "inconnue"), ("[a]\nscript = x\nfichiers = ../b\n", "chemin relatif"),
                               ("[a]\nscript = x\nmachine = nas, linux\n", "seul"), ("[a]\nscript = x\ndélai = 0\n", "minutes"),
                               ("[a]\nscript = x\naprès = b\n[b]\nscript = x\naprès = a\n", "l'une l'autre")):
            with self.subTest(texte), self.assertRaisesRegex(ci_config.ConfigError, attendu):
                self.lire(texte)

    def test_quand(self):
        for texte, jours, heures in (("tous les jours à 03:00", list(range(7)), [(3, 0)]), ("Lundi,  jeudi à 3h30, 15h", [0, 3], [(3, 30), (15, 0)]),
                                     ("les lundis et mardis a 8:05 et 20:00", [0, 1], [(8, 5), (20, 0)]), ("every monday at 23:59", [0], [(23, 59)])):
            with self.subTest(texte):
                self.assertEqual(ci_config.parse_when(texte), (jours, heures))
        for texte in ("", "03:00", "tous les jours", "lundo à 3:00", "lundi à 24:00", "lundi à 3:60", "lundi à 3", "à 03:00", "lundi à ²:00"):
            with self.subTest(texte), self.assertRaisesRegex(ci_config.ConfigError, "quand"):
                self.lire(f"[a]\nscript = x\nquand = {texte}\n")
        with self.assertRaisesRegex(ci_config.ConfigError, "planifiée"):
            self.lire("[a]\nscript = x\nquand = lundi à 3h00\n[b]\nscript = x\naprès = a\n")
        taches = self.lire("[a]\nscript = x\n[b]\nscript = x\n[c]\nscript = x\naprès = a\nquand = lundi à 3h00\n")
        self.assertEqual([j["name"] for j in ci_config.select(taches, ["c"])], ["a", "c"])

    def test_echeances(self):
        def t(*a):
            return datetime(*a).timestamp()
        quand = ci_config.parse_when("lundi, jeudi à 3h30, 15:00")  # le 5 janvier 2026 est un lundi
        self.assertEqual(ci_schedule.next_time(quand, t(2026, 1, 5, 3, 30)), t(2026, 1, 5, 15))
        self.assertEqual(ci_schedule.last_time(quand, t(2026, 1, 5, 3, 30)), t(2026, 1, 5, 3, 30))
        self.assertEqual(ci_schedule.next_time(quand, t(2026, 1, 8, 16)), t(2026, 1, 12, 3, 30))
        self.assertEqual(ci_schedule.last_time(quand, t(2026, 1, 5, 3)), t(2026, 1, 1, 15))

    def test_fichier_du_depot(self):
        with open(os.path.join(RACINE, ".gitwebsyno", "ci.ini"), encoding="utf-8") as fh:
            self.assertTrue(self.lire(fh.read()))


class VariablesSecretes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.object(ci_secrets, "KEY_FILE", os.path.join(d.name, "ci-key"))
        p.start()
        self.addCleanup(p.stop)

    def test_chiffrement(self):
        a, b = (ci_secrets.encrypt("JETON", "valeur é " * 20) for _ in range(2))
        self.assertNotEqual(a, b)
        self.assertEqual(ci_secrets.decrypt("JETON", a), "valeur é " * 20)
        self.assertEqual(os.stat(ci_secrets.KEY_FILE).st_mode & 0o777, 0o600)
        with self.assertRaises(ci_secrets.Unreadable):
            ci_secrets.decrypt("AUTRE", a)
        os.unlink(ci_secrets.KEY_FILE)
        with self.assertRaises(ci_secrets.Unreadable):
            ci_secrets.decrypt("JETON", a)

    def test_masquage(self):
        """Le résultat est le même où que le journal soit coupé."""
        valeurs = ["motdepasse", "motdepasse123", "ligne-une\nligne/deux"]
        texte = "a motdepasse motdepasse123 ligne-une\nx ligne/deux ligne%2Fdeux bW90ZGVwYXNzZQ== motdep fin motdepa"
        attendu = "a *** *** ***\nx *** *** ***== motdep fin motdepa"
        for pas in range(1, len(texte) + 1):
            ci_secrets._masks[1] = ci_secrets._pattern(valeurs)
            sortie = "".join(ci_secrets.mask(None, 1, "", texte[i:i + pas]) for i in range(0, len(texte), pas))
            self.assertEqual(sortie + ci_secrets.mask(None, 1, "", "", final=True), attendu, pas)
        for i in range(4):
            ci_secrets._masks[1] = ci_secrets._pattern(["un-jeton-assez-long"])
            self.assertIn("***", ci_secrets.mask(None, 1, "", base64.b64encode(b"x" * i + b"un-jeton-assez-long\n").decode(), final=True))
        self.assertFalse(ci_secrets._masks or ci_secrets._held)


class Secrets(unittest.TestCase):
    """Les faux secrets sont fabriqués ici : écrits en clair, ils feraient refuser le push de ce fichier."""

    def niveaux(self, chemin, ligne):
        return [n for n, _, _ in secretscan.scan_line(*secretscan._kind(chemin), ligne)]

    def test_bloque(self):
        alea = "".join(secrets.choice(string.ascii_letters) for _ in range(32)) + "aB3x"
        self.assertEqual(self.niveaux("a.py", "x = 'gh" + "p_" + alea + "'"), ["block"])
        self.assertIn("block", self.niveaux("prod.env", "DB_PASS" + "WORD=x9Kq2!vLp7Zr"))

    def test_laisse_passer(self):
        for ligne in ("password = os.environ['X']", "PASSWORD=${DB_PASSWORD}", "password: changeme", "bonjour"):
            with self.subTest(ligne):
                self.assertEqual(self.niveaux("prod.yml", ligne), [])

    def test_jamais_affiche_en_entier(self):
        self.assertNotIn("milieu", secretscan.mask("debut-milieu-du-secret-fin"))
        self.assertEqual(secretscan.mask("court"), "…")


class Divers(unittest.TestCase):
    def test_mots_cles(self):
        self.assertEqual(keywords.parse_refs("Fixes #12, voir #3 et #12"), ([12], [3]))
        self.assertEqual(keywords.parse_refs(""), ([], []))

    def test_diff(self):
        f, = diff.parse_diff("diff --git a/x.txt b/x.txt\nindex 1..2 100644\n--- a/x.txt\n+++ b/x.txt\n@@ -1,2 +1,2 @@\n un\n-deux\n+DEUX\n")
        self.assertEqual((f["name"], f["add"], f["rem"]), ("x.txt", 1, 1))
        self.assertIn(("add", "+DEUX", None, 2), f["lines"])
        self.assertNotIn("<b>", "".join(diff.intraline("<b>un</b>", "<b>une</b>")))

    def test_double_authentification(self):
        secret = "GEZDGNBVGY3TQOJQ" * 2  # vecteur de test de la RFC 6238 (59 s : 94287082)
        self.assertEqual(twofa.check_code(secret, "287082", now=59), 1)
        self.assertEqual(twofa.check_code(secret, "287082", last=1, now=59), 0)
        self.assertEqual(twofa.check_code(secret, "287082", now=590), 0)

    def test_langue_du_navigateur(self):
        self.assertEqual([i18n.browser_lang(h) for h in ("fr-FR,fr;q=0.9,en;q=0.8", "en-US", "de", "en;q=0.2,fr;q=0.9")],
                         ["fr", "en", "en", "fr"])
        REQ.lang = "en"
        self.addCleanup(setattr, REQ, "lang", "fr")
        self.assertEqual(i18n.T("Lecture"), "Read")

    def test_traductions(self):
        """Chaque texte écrit dans T("…") a sa traduction anglaise, avec les mêmes {champs}."""
        manquants = []
        for p in sorted(glob.glob(os.path.join(RACINE, "gws", "*.py"))):
            with open(p, encoding="utf-8") as fh:
                arbre = ast.parse(fh.read(), p)
            for n in ast.walk(arbre):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "T" and n.args:
                    a = n.args[0]
                    for x in (a.body, a.orelse) if isinstance(a, ast.IfExp) else (a,):
                        if isinstance(x, ast.Constant) and isinstance(x.value, str) and x.value not in EN:
                            manquants.append(f"{os.path.basename(p)}:{x.lineno} {x.value}")
        self.assertEqual(manquants, [])

        def champs(s):
            return sorted(set(re.findall(r"{(\w+)}", s)))
        self.assertEqual([fr for fr, en in EN.items() if champs(fr) != champs(en)], [])
