"""Variables secrètes de la CI : saisies dans les paramètres du dépôt, données aux tâches des branches protégées.

- Valeurs chiffrées dans la base ; la clé est dans DATA_DIR/ci-key, hors de la base et des sauvegardes automatiques.
  La bibliothèque standard n'a pas d'AES : flux HMAC-SHA256 en mode compteur, puis sceau HMAC (encrypt-then-MAC).
- Une tâche ne les reçoit que si son exécution vient d'une branche protégée et si son commit en fait partie. Jamais
  pour une branche recopiée d'un fork, même si un motif de protection la couvre.
- Elles sont remplacées par *** dans le journal avant son enregistrement, même coupées entre deux envois.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
from urllib.parse import quote

from .i18n import T
from .config import DATA_DIR, e
from .db import _db_write, db, now_iso
from .gitrepo import branch_sha, gconf, is_ancestor, is_protected

KEY_FILE = os.path.join(DATA_DIR, "ci-key")
MIN, MAX, MAX_COUNT = 8, 8192, 50
NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
# Noms qui changeraient le comportement du shell, de docker ou de la CI elle-même.
RESERVED = re.compile(r"(GWS|LD|DYLD|LC|GIT|DOCKER)_.*|PYTHON.*|GITWEBSYNO|CI|PATH|HOME|LANG|TMPDIR|USER|LOGNAME|SHELL|ENV|IFS|BASH_ENV")
_masks = {}   # {id de tâche: expression des valeurs à cacher}
_held = {}    # {id de tâche: fin de journal qui pourrait être le début d'une valeur}


class Unreadable(Exception):
    """Clé absente ou différente de celle qui a chiffré la valeur."""


# --------------------------------------------------------------------------- chiffrement

def _key():
    try:
        with open(KEY_FILE, "rb") as fh:
            return bytes.fromhex(fh.read().decode("ascii").strip())
    except FileNotFoundError:
        pass
    tmp = f"{KEY_FILE}.{secrets.token_hex(4)}"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as fh:
        fh.write(secrets.token_hex(32) + "\n")
    try:
        os.link(tmp, KEY_FILE)  # sans effet si un autre fil vient de la créer
    except FileExistsError:
        pass
    finally:
        os.unlink(tmp)
    return _key()


def _mac(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def _stream(key, nonce, data):
    k = _mac(key, b"chiffrement")
    flow = b"".join(_mac(k, nonce + i.to_bytes(4, "big")) for i in range(len(data) // 32 + 1))
    return bytes(a ^ b for a, b in zip(data, flow))


def _seal(key, name, nonce, data):
    return _mac(_mac(key, b"sceau"), nonce + len(name).to_bytes(2, "big") + name.encode() + data)


def encrypt(name, value):
    key, nonce = _key(), secrets.token_bytes(16)
    data = _stream(key, nonce, value.encode("utf-8"))
    return base64.b64encode(nonce + _seal(key, name, nonce, data) + data).decode("ascii")


def decrypt(name, text):
    raw, key = base64.b64decode(text), _key()
    nonce, seal, data = raw[:16], raw[16:48], raw[48:]
    if not hmac.compare_digest(seal, _seal(key, name, nonce, data)):
        raise Unreadable(name)
    return _stream(key, nonce, data).decode("utf-8")


# --------------------------------------------------------------------------- remise aux tâches

def _rows(con, name):
    return [dict(r) for r in con.execute("SELECT * FROM ci_secrets WHERE repo=? ORDER BY name", (name,))]


def allowed(repo, branch, sha):
    """La branche est protégée, et ce commit en fait bien partie."""
    if branch.startswith("fork/") or not is_protected(repo, branch):
        return False
    tip = branch_sha(repo, branch)
    return bool(tip) and is_ancestor(repo, sha, tip)


def give(job, repo):
    """{nom: valeur} pour une tâche qui démarre. Note dans son journal ce qui a été donné ou refusé."""
    with db() as con:
        rows = _rows(con, job["repo"])
    if not rows:
        return {}
    out, names = {}, ", ".join(r["name"] for r in rows)
    if not allowed(repo, job["branch"], job["sha"]):
        note = T("Variables secrètes non données : « {branch} » n'est pas une branche protégée.", branch=job["branch"])
    else:
        try:
            out = {r["name"]: decrypt(r["name"], r["value"]) for r in rows}
            note = T("Variables secrètes données : {names}", names=names)
        except Unreadable as ex:
            out, note = {}, T("Variables secrètes non données : {name} est illisible, saisissez-la de nouveau.", name=ex)
    with _db_write, db() as con:
        if out:
            _masks[job["id"]] = _pattern(out.values())
        con.execute("UPDATE ci_jobs SET secrets=?, log=? || log WHERE id=?", (int(bool(out)), note + "\n", job["id"]))
    return out


# --------------------------------------------------------------------------- masquage

def _pattern(values):
    """Les valeurs, leurs lignes, et leurs écritures en base64 et dans une URL."""
    words = set()
    for v in values:
        for w in (v, *v.splitlines()):
            raw = w.encode()
            words |= {w, w.strip(), quote(w, safe=""), base64.b64encode(raw).decode().rstrip("=")}
            for i in range(3):  # au milieu d'un texte plus long (« nom:jeton », retour à la ligne) : les groupes entiers de 3 octets
                words.add(base64.b64encode(raw[i:i + (len(raw) - i) // 3 * 3]).decode())
    return sorted((w for w in words if len(w) >= MIN), key=len, reverse=True)


def _known(con, job_id, repo):
    if job_id not in _masks:  # gitwebsyno a redémarré pendant la tâche
        vals = []
        for r in _rows(con, repo):
            try:
                vals.append(decrypt(r["name"], r["value"]))
            except Unreadable:
                pass
        _masks[job_id] = _pattern(vals)
    return _masks[job_id]


def mask(con, job_id, repo, text, final=False):
    """Texte à écrire au journal. La fin qui ressemble au début d'une valeur est gardée pour l'appel suivant."""
    words = _known(con, job_id, repo)
    text = _held.pop(job_id, "") + text
    if final:
        _masks.pop(job_id, None)
    if not words or not text:
        return text
    found = re.compile("|".join(map(re.escape, words)))
    cut = len(text)
    if not final:
        cut -= max((n for w in words for n in range(1, min(len(w) - 1, len(text)) + 1) if text.endswith(w[:n])), default=0)
        for m in found.finditer(text):  # ne pas couper une valeur entière en deux
            if m.start() < cut < m.end():
                cut = m.start()
        if cut < len(text):
            _held[job_id] = text[cut:]
    return found.sub("***", text[:cut])


# --------------------------------------------------------------------------- Paramètres → Variables secrètes

def settings_box(name, repo, act):
    from .web import mini_form, when
    with db() as con:
        rows = _rows(con, name)
    items = "".join(
        f'<tr><td><b class="mono">{e(r["name"])}</b> <span class="muted small">· {e(r["author"])} · {when(r["updated"])}</span></td><td class="right">'
        + mini_form(act, {"section": "secrets", "do": "del", "name": r["name"]}, "", T("Supprimer"), "btn small red",
                    T("Supprimer la variable {name} ?", name=r["name"])) + "</td></tr>" for r in rows)
    warn = ("" if gconf(repo, "gitwebsyno.protected") else
            f'<div class="flash warn">{T("Aucune branche n’est protégée dans ce dépôt : ces variables ne seront données à aucune tâche. Protégez une branche dans « Branches ».")}</div>')
    return (f'<div class="box setting" id="secrets"><div class="boxhead"><b>{T("Variables secrètes de la CI")}</b></div>'
            + (f'<table class="list"><tbody>{items}</tbody></table>' if items else "")
            + f'<form method="post" action="{act}" class="pad"><input type="hidden" name="section" value="secrets"><input type="hidden" name="do" value="set">{warn}'
              f'<p class="muted small">{T("Données aux tâches comme variables d’environnement, seulement sur les branches protégées. La valeur est chiffrée, cachée dans les journaux, et ne s’affiche plus ici une fois enregistrée. Reprendre un nom remplace sa valeur.")}</p>'
              f'<label class="lbl">{T("Nom")}</label><input type="text" name="name" class="wide mono" required maxlength="64" pattern="[A-Z][A-Z0-9_]*" placeholder="JETON_SERVEUR" autocomplete="off">'
              f'<label class="lbl">{T("Valeur")}</label><textarea name="value" class="mono" rows="2" required autocomplete="off" spellcheck="false"></textarea>'
              f'<div class="bar" style="margin:0"><span class="grow"></span><button class="btn green">{T("Enregistrer")}</button></div></form></div>')


def post_settings(name, f, done):
    """Droits (Mainteneur) déjà vérifiés par la page des paramètres."""
    from .accounts import audit, me
    key = f.get("name", "").strip()
    if f.get("do") == "del":
        with _db_write, db() as con:
            if con.execute("DELETE FROM ci_secrets WHERE repo=? AND name=?", (name, key)).rowcount:
                audit(con, "a supprimé la variable secrète {name} de {repo}", repo=name, name=key)
        return done(T("Variable {name} supprimée.", name=key))
    value = f.get("value", "").replace("\r\n", "\n").strip("\n")
    if not NAME_RE.fullmatch(key):
        return done(err=T("Nom invalide : majuscules sans accent, chiffres et _ ; 64 caractères au plus."))
    if RESERVED.fullmatch(key):
        return done(err=T("Le nom {name} est réservé.", name=key))
    if len(value.strip()) < MIN or len(value) > MAX or "\0" in value:
        return done(err=T("La valeur doit faire entre {a} et {b} caractères : plus courte, elle ne pourrait pas être cachée dans les journaux.", a=MIN, b=MAX))
    sealed = encrypt(key, value)
    with _db_write, db() as con:
        n = con.execute("SELECT COUNT(*) FROM ci_secrets WHERE repo=? AND name!=?", (name, key)).fetchone()[0]
        if n >= MAX_COUNT:
            return done(err=T("{n} variables au plus par dépôt.", n=MAX_COUNT))
        con.execute("INSERT OR REPLACE INTO ci_secrets(repo,name,value,author,updated) VALUES(?,?,?,?,?)", (name, key, sealed, me(), now_iso()))
        audit(con, "a enregistré la variable secrète {name} de {repo}", repo=name, name=key)
    return done(T("Variable {name} enregistrée.", name=key))
