"""Réglages, exceptions et petits utilitaires communs.

Variables d'environnement :
  REPOS_DIR         dossier des dépôts (défaut /repos)
  PORT              port d'écoute (défaut 8080)
  SITE_TITLE        titre affiché (défaut « Dépôts Git »)
  SITE_TITLE_EN     titre affiché en anglais (défaut : « Dépôts X » devient « X repositories »)
  CLONE_URL_PREFIX  préfixe des URL de clonage, ex. ssh://user@nas/volume1/git/
  DATA_DIR          dossier de la base SQLite des pull requests (défaut /data)
  PUBLIC_URL        URL de l'interface affichée par les hooks (défaut : dernière adresse vue)
  HOOK_URL          URL utilisée par les hooks pour joindre gitwebsyno (défaut http://127.0.0.1:8200)
  AUTO_HOOKS        1 = installe les hooks dans les dépôts qui n'en ont pas (défaut 1)
  MERGE_EMAIL       e-mail des commits de fusion (défaut gitwebsyno@localhost)
  ADMIN_USER        compte administrateur créé au démarrage s'il n'existe pas
  ADMIN_PASSWORD    son mot de passe (vide : mot de passe aléatoire affiché dans les logs)
  SSH_PORT          port du serveur SSH intégré dans le conteneur (défaut 2222, 0 = désactivé)
  SSH_PUBLIC_PORT   port SSH vu depuis les postes (défaut 2222)
  SSH_CLONE_URL     début des URL SSH affichées, ex. ssh://git@mon-nas.example:2222
  HTTP_CLONE_URL    début des URL HTTPS affichées, ex. https://git.mon-nas.example (défaut : PUBLIC_URL)
  SECURE_COOKIES    1 = cookie de session réservé au HTTPS
  MAX_PUSH_MB       taille maximale d'un push HTTP (défaut 2048)
  CI_FILES_MAX_MB   taille maximale des fichiers produits par une tâche de CI (défaut 2048)
  GITHUB_URL        adresse de GitHub (défaut https://github.com ; à changer pour GitHub Enterprise Server)
  OSV_URL           base de failles des alertes sur les dépendances (défaut https://api.osv.dev ; vide : fonction coupée partout)
  BACKUP_DIR        dossier par défaut de la sauvegarde automatique (/backup ; modifiable dans Administration → Sauvegarde)
"""
import html
import os
import threading
from urllib.parse import quote, urlencode


VERSION = "2026.12.26.56"
REPOS_DIR = os.path.abspath(os.environ.get("REPOS_DIR", "/repos"))
PORT = int(os.environ.get("PORT", "8080"))
SITE_TITLE = os.environ.get("SITE_TITLE", "Dépôts Git")
SITE_TITLE_EN = os.environ.get("SITE_TITLE_EN", "")
CLONE_PREFIX = os.environ.get("CLONE_URL_PREFIX", "")
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", "/data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
HOOK_URL = os.environ.get("HOOK_URL", "http://127.0.0.1:8200").rstrip("/")
GITHUB_URL = os.environ.get("GITHUB_URL", "").rstrip("/") or "https://github.com"
OSV_URL = os.environ.get("OSV_URL", "https://api.osv.dev").strip().rstrip("/")
AUTO_HOOKS = os.environ.get("AUTO_HOOKS", "1") not in ("0", "false", "no", "")
MERGE_EMAIL = os.environ.get("MERGE_EMAIL", "gitwebsyno@localhost")
ADMIN_USER = os.environ.get("ADMIN_USER", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SSH_PORT = int(os.environ.get("SSH_PORT", "2222") or 0)
SSH_PUBLIC_PORT = os.environ.get("SSH_PUBLIC_PORT", "2222")
SSH_CLONE_URL = os.environ.get("SSH_CLONE_URL", "").rstrip("/")
HTTP_CLONE_URL = os.environ.get("HTTP_CLONE_URL", "").rstrip("/")
SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "0").lower() in ("1", "true", "yes", "oui")
MAX_PUSH = int(os.environ.get("MAX_PUSH_MB", "2048") or 2048) * 1024 * 1024
APP_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server.py")
MAX_BLOB = 1_000_000      # au-delà : pas d'affichage du contenu
MAX_DIFF = 1_500_000      # au-delà : diff tronqué
PER_PAGE = 30

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_COUNT="2",
    GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*",
    GIT_CONFIG_KEY_1="core.quotePath", GIT_CONFIG_VALUE_1="false",
    GIT_TERMINAL_PROMPT="0",
    LC_ALL="C.UTF-8",
)

MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
        "juil.", "août", "sept.", "oct.", "nov.", "déc."]


class NotFound(Exception):
    pass


class GitError(Exception):
    pass


e = html.escape


class PRError(Exception):
    pass


# --------------------------------------------------------------------------- html helpers

def url(name, action=None, **params):
    u = "/" + "/".join(quote(p) for p in name.split("/"))
    if action:
        u += "/-/" + action
    params = {k: v for k, v in params.items() if v not in (None, "")}
    if params:
        u += "?" + urlencode(params)
    return u


# --------------------------------------------------------------------------- pages : pull requests

REQ = threading.local()


def redirect(location, headers=None):
    return 303, "text/plain; charset=utf-8", b"", dict(Location=location, **(headers or {}))


class FormError(Exception):
    pass


class AuthRequired(Exception):
    pass


# --------------------------------------------------------------------------- SSH intégré

SSH_RUN = os.environ.get("SSH_RUN_DIR", "/run/gitwebsyno")
SSH_USER = os.environ.get("SSH_USER", "git")


# --------------------------------------------------------------------------- routing

HTML = "text/html; charset=utf-8"


def trim_memory():
    """Rend au système la mémoire libérée par Python mais gardée par malloc (glibc uniquement)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass
