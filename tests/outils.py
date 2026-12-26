"""Outils des tests : un vrai gitwebsyno lancé dans un dossier temporaire, un navigateur et un git minimaux.

Un seul serveur sert à toute la suite ; chaque test y crée ses propres dépôts. Rien n'est lu ni écrit en dehors du
dossier temporaire, et aucune adresse extérieure n'est appelée.
"""
import atexit
import functools
import html
import http.client
import http.server
import itertools
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, quote, urlencode, urlsplit

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SSHD = "/usr/sbin/sshd"
MDP = "Test-" + secrets.token_urlsafe(12)
_numero = itertools.count(1)
_etat = {}


def port_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def attendre(test, delai=30, message="délai dépassé"):
    """Première valeur vraie de test(), ou échec après « delai » secondes."""
    fin = time.monotonic() + delai
    while True:
        res = test()
        if res:
            return res
        if time.monotonic() > fin:
            raise AssertionError(message() if callable(message) else message)
        time.sleep(0.1)


def sans_ssh(dossier):
    """Pourquoi le SSH intégré ne peut pas être testé ici ("" : il peut l'être)."""
    if sys.platform != "linux" or not os.path.exists(SSHD):
        return "openssh-server n'est pas installé"
    try:
        pwd.getpwuid(os.getuid())
    except KeyError:
        return "le compte qui lance les tests n'a pas de nom (conteneur lancé par --docker)"
    while dossier != "/":  # sshd refuse des clés rangées sous un dossier où tout le monde peut écrire
        if os.stat(dossier).st_mode & 0o022:
            return f"sshd refuse le dossier {dossier} (choisir un autre TMPDIR)"
        dossier = os.path.dirname(dossier)
    return ""


class FauxGitHub(http.server.SimpleHTTPRequestHandler):
    """Un GitHub minimal : dépôts à cloner (fichiers statiques), API des états de commit et lecture des demandes et des PR."""
    JETON = "github_pat_" + secrets.token_hex(20)
    recus = []  # (chemin, corps) des états acceptés
    sans_droit = set()  # jetons à refuser faute de droit

    def log_message(self, *args):
        pass

    api = {}  # {"compte/depot/issues": liste, "compte/depot": dépôt…}
    prives = set()  # dépôts invisibles sans jeton
    limites = []  # une limite d'appels à annoncer par élément
    appels = []

    def do_GET(self):
        if not self.path.startswith("/api/v3/repos/"):
            return super().do_GET()
        u = urlsplit(self.path)
        chemin, q = u.path.removeprefix("/api/v3/repos/"), {k: v[0] for k, v in parse_qs(u.query).items()}
        depot, entetes, code = "/".join(chemin.split("/")[:2]), {}, 200
        self.appels.append(chemin)
        if depot in self.prives and self.headers["Authorization"] != "Bearer " + self.JETON:
            code, rep = 404, {"message": "Not Found"}
        elif self.limites:
            self.limites.pop()
            code, rep, entetes = 403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()))}
        elif chemin == depot or chemin not in self.api:
            rep = self.api.get(chemin, [])
        else:  # pages de 2 éléments
            tri = {"updated": "updated_at", "created": "created_at"}.get(q.get("sort"))
            rep = [x for x in self.api[chemin] if x.get("updated_at", "") >= q.get("since", "")]
            if tri:
                rep = sorted(rep, key=lambda x: x[tri], reverse=q.get("direction") == "desc")
            n = int(q.get("page", 1))
            if len(rep) > 2 * n:
                suite = urlencode({**q, "page": n + 1})
                entetes["Link"] = f'<http://{self.headers["Host"]}{u.path}?{suite}>; rel="next", <http://x/>; rel="last"'
            rep = rep[2 * n - 2:2 * n]
        rep = json.dumps(rep).encode()
        self.send_response(code)
        for k, v in {**entetes, "Content-Length": str(len(rep))}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(rep)

    def do_POST(self):
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        jeton = self.headers["Authorization"].removeprefix("Bearer ")
        ok = jeton.startswith(self.JETON) and jeton not in self.sans_droit
        if ok:
            self.recus.append((self.path, corps))
        code, message = (201, "") if ok else (403, "Resource not accessible by personal access token") if jeton in self.sans_droit else (401, "Bad credentials")
        rep = json.dumps({"message": message}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(rep)))
        self.end_headers()
        self.wfile.write(rep)


class FauxOSV(http.server.BaseHTTPRequestHandler):
    """Un OSV minimal : jinja2 avant 3.1.3 a une faille (deux fiches), « pagine » répond en deux pages."""
    recus = []  # corps des recherches
    en_panne = False
    CVSS = [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:U/C:L/I:L/A:N"}]
    FICHES = {
        "GHSA-h5c8-rqwp-cp95": {"aliases": ["CVE-2024-22195", "PYSEC-2026-1473"], "database_specific": {"severity": "MODERATE"}},
        "PYSEC-2026-1473": {"aliases": ["CVE-2024-22195", "GHSA-h5c8-rqwp-cp95"], "severity": CVSS}, "TEST-1": {}, "TEST-2": {}}

    def log_message(self, *args):
        pass

    def repondre(self, code, corps):
        rep = json.dumps(corps).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(rep)))
        self.end_headers()
        self.wfile.write(rep)

    def chercher(self, q):
        if (q["package"]["name"], q["version"]) == ("jinja2", "3.1.2"):
            return {"vulns": [{"id": i, "modified": "2026-01-01T00:00:00Z"} for i in self.FICHES if i[:4] != "TEST"]}
        if q["package"]["name"] == "pagine":
            page = {"vulns": [{"id": "TEST-2" if "page_token" in q else "TEST-1", "modified": "x"}]}
            return page if "page_token" in q else dict(page, next_page_token="suite")
        return {}

    def do_POST(self):
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.recus.append(corps)
        if self.en_panne:
            return self.repondre(503, {})
        self.repondre(200, {"results": [self.chercher(q) for q in corps["queries"]]})

    def do_GET(self):
        i = self.path.rpartition("/")[2]
        plages = [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "3.1.3"}]}]
        self.repondre(200, {"id": i, "summary": f"Faille {i}", "affected": [{"package": {"ecosystem": "PyPI", "name": "jinja2"}, "ranges": plages}],
                            **self.FICHES[i]})


class Serveur:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="gws-tests-")
        os.chmod(self.tmp, 0o755)  # sous root, les tâches de CI tournent sous le compte nobody
        atexit.register(self.arreter)
        self.port, self.port_ssh = port_libre(), port_libre()
        self.url = f"http://127.0.0.1:{self.port}"
        self.depots = self.dossier("depots")
        self.sans_ssh = sans_ssh(os.path.realpath(self.tmp))
        self.github = self.dossier("github")
        faux = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(FauxGitHub, directory=self.github))
        self.url_github = f"http://127.0.0.1:{faux.server_port}"
        threading.Thread(target=faux.serve_forever, daemon=True).start()
        faux_osv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FauxOSV)
        threading.Thread(target=faux_osv.serve_forever, daemon=True).start()
        # Environnement neuf : la CI fournit des variables GWS_… que gitwebsyno et ses hooks liraient.
        self.env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": self.dossier("home"), "TMPDIR": self.dossier("tmp"),
                    "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        env = dict(self.env, REPOS_DIR=self.depots, DATA_DIR=self.dossier("data"), BACKUP_DIR=self.dossier("sauvegardes"),
                   PORT=str(self.port), PUBLIC_URL=self.url, HOOK_URL=self.url, ADMIN_USER="admin", ADMIN_PASSWORD=MDP,
                   SSH_PORT="0", PYTHONUNBUFFERED="1", GITHUB_URL=self.url_github,
                   OSV_URL=f"http://127.0.0.1:{faux_osv.server_port}")
        if not self.sans_ssh:
            self.compte_ssh = pwd.getpwuid(os.getuid()).pw_name
            env.update(SSH_PORT=str(self.port_ssh), SSH_RUN_DIR=os.path.join(self.tmp, "ssh"), SSH_USER=self.compte_ssh)
        self.journal = os.path.join(self.tmp, "serveur.log")
        with open(self.journal, "wb") as fh:
            self.p = subprocess.Popen([sys.executable, os.path.join(RACINE, "server.py")], env=env, cwd=self.tmp,
                                      stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        attendre(self.pret, 30, lambda: "gitwebsyno ne démarre pas :\n" + self.lire_journal())

    def dossier(self, nom):
        p = os.path.join(self.tmp, nom)
        os.makedirs(p, exist_ok=True)
        return p

    def lire_journal(self):
        with open(self.journal, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def pret(self):
        if self.p.poll() is not None:
            raise AssertionError("gitwebsyno s'est arrêté :\n" + self.lire_journal())
        try:
            socket.create_connection(("127.0.0.1", self.port), 1).close()
            return True
        except OSError:
            return False

    def arreter(self):
        p = getattr(self, "p", None)
        if p:
            try:
                os.killpg(p.pid, 15)  # avec le sshd qu'il a lancé
                p.wait(10)
            except (OSError, subprocess.TimeoutExpired):
                p.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Reponse:
    def __init__(self, r):
        self.status, self.entetes, self.brut = r.status, r.headers, r.read()

    @property
    def texte(self):
        return self.brut.decode("utf-8", "replace")

    @property
    def visible(self):
        """Contenu de la page, sans les styles, les scripts ni les caractères échappés."""
        t = self.texte.partition("</head>")[2] or self.texte
        return html.unescape(re.sub(r"<(script|style)\b.*?</\1>", "", t, flags=re.S))

    @property
    def lieu(self):
        return self.entetes.get("Location", "")

    @property
    def erreur(self):
        """Message d'erreur passé dans l'adresse de redirection (?err=…)."""
        return parse_qs(urlsplit(self.lieu).query).get("err", [""])[0]

    def json(self):
        return json.loads(self.brut)


class Client:
    """Un navigateur : garde le cookie de session, ne suit pas les redirections."""

    def __init__(self, serveur, langue="fr"):
        self.serveur, self.langue, self.cookie, self.nom, self.jeton = serveur, langue, "", "", ""

    def requete(self, methode, chemin, corps=None, entetes=None):
        c = http.client.HTTPConnection("127.0.0.1", self.serveur.port, timeout=60)
        h = {"Accept-Language": self.langue}
        if self.cookie:
            h["Cookie"] = self.cookie
        h.update(entetes or {})
        try:
            c.request(methode, chemin, corps, h)
            r = Reponse(c.getresponse())
        finally:
            c.close()
        m = re.search(r"gws_session=[^;]+", r.entetes.get("Set-Cookie") or "")
        if m:
            self.cookie = m.group()
        return r

    def get(self, chemin, **entetes):
        return self.requete("GET", chemin, entetes=entetes)

    def post(self, chemin, entetes=None, **champs):
        h = {"Content-Type": "application/x-www-form-urlencoded", "Origin": self.serveur.url}
        return self.requete("POST", chemin, urlencode(champs), dict(h, **(entetes or {})))

    def api(self, chemin, **champs):
        """API v1 avec un jeton : GET, ou POST si des champs sont donnés."""
        h = {"Authorization": "Bearer " + self.jeton, "Content-Type": "application/json", "Cookie": ""}
        return self.requete("POST" if champs else "GET", "/api/v1" + chemin, json.dumps(champs) if champs else None, h)

    def connecter(self, nom, mdp=None):
        r = self.post("/-/login", username=nom, password=mdp or MDP)
        if r.status == 303:
            self.nom = nom
        return r

    def creer_jeton(self, ecriture=True):
        r = self.post("/-/profile", do="add_token", name="test", **({"write": "1"} if ecriture else {}))
        m = re.search(r"gws_[A-Za-z0-9_-]{40}", html.unescape(r.texte))
        if not m:
            raise AssertionError(f"jeton non créé : {r.status} {r.lieu}")
        return m.group()


class Clone:
    """Une copie de travail et les commandes git de la personne."""

    def __init__(self, serveur, dossier, env=None):
        self.dossier, self.env = dossier, dict(serveur.env, **(env or {}))

    def git(self, *args, ok=True):
        """Sortie de git (messages compris). ok=False : la commande doit échouer ; None : peu importe."""
        p = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "credential.helper=", *args],
                           cwd=self.dossier, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        out = p.stdout.decode("utf-8", "replace")
        if ok is not None and (p.returncode == 0) != ok:
            raise AssertionError(f"git {' '.join(args)} : code {p.returncode}\n{out}")
        return out

    def commit(self, message, fichiers):
        for nom, texte in fichiers.items():
            p = os.path.join(self.dossier, nom)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(texte)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.sha()

    def sha(self, ref="HEAD"):
        return self.git("rev-parse", ref).strip()


def serveur():
    if "s" not in _etat:
        _etat["s"] = Serveur()
    return _etat["s"]


class Cas(unittest.TestCase):
    """Base des tests qui parlent au serveur."""

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.s = serveur()
        if "admin" not in _etat:
            c = Client(cls.s)
            if c.connecter("admin").status != 303:
                raise AssertionError("connexion de l'administrateur impossible :\n" + cls.s.lire_journal())
            _etat["admin"] = c
        cls.admin = _etat["admin"]

    def nom(self, debut):
        return f"{debut}{next(_numero)}"

    def compte(self, debut="user"):
        """Nouveau compte ordinaire, connecté."""
        nom = self.nom(debut)
        r = self.admin.post("/-/admin/users", username=nom, password=MDP, personal="1")
        self.assertEqual((r.status, r.erreur), (303, ""))
        c = Client(self.s)
        self.assertEqual(c.connecter(nom).status, 303)
        return c

    def depot(self, debut="depot", client=None):
        """Nouveau dépôt avec un README, dans l'espace personnel du compte (à la racine pour l'administrateur)."""
        client = client or self.admin
        nom = self.nom(debut)
        proprio = "" if client is self.admin else client.nom
        r = client.post("/-/new", owner=proprio, name=nom, branch="main", readme="1")
        self.assertEqual(r.status, 303, r.texte[-2000:])
        return f"{proprio}/{nom}" if proprio else nom

    def role(self, depot, client, role):
        r = self.admin.post(f"/{depot}/-/settings", section="access", do="add_user", user=client.nom, role=role)
        self.assertEqual((r.status, r.erreur), (303, ""))

    def regler(self, depot, section, **champs):
        r = self.admin.post(f"/{depot}/-/settings", section=section, **champs)
        self.assertEqual((r.status, r.erreur), (303, ""))

    def adresse(self, depot, client=None, mdp=None):
        qui = client.nom if client else "admin"
        return f"http://{qui}:{quote(mdp or MDP)}@127.0.0.1:{self.s.port}/{depot}.git"

    def dossier(self):
        d = tempfile.mkdtemp(dir=self.s.tmp)
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d

    def cloner(self, depot, client=None, mdp=None):
        d = self.dossier()
        c = Clone(self.s, d)
        c.git("clone", "-q", self.adresse(depot, client, mdp), ".")
        return c
