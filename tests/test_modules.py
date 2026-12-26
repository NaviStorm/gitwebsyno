"""Fonctions seules, sans serveur."""
import ast
import glob
import os
import re
import secrets
import string
import sys
import unittest

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RACINE)

from gws import ci_config, diff, i18n, keywords, secretscan, twofa  # noqa: E402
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

    def test_fichier_du_depot(self):
        with open(os.path.join(RACINE, ".gitwebsyno", "ci.ini"), encoding="utf-8") as fh:
            self.assertTrue(self.lire(fh.read()))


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
