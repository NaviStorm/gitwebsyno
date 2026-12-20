"""Double authentification (2FA) par code à usage unique (TOTP, RFC 6238), compatible avec les applications
d'authentification (Google Authenticator, Authy, 1Password, Bitwarden, FreeOTP…), et codes de secours.

Une fois activée, la connexion demande le code après le mot de passe. Pour git en HTTPS, le mot de passe n'est
plus accepté : il faut un jeton d'accès (comme sur GitHub). Les clés SSH ne changent pas.
"""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from urllib.parse import quote

from .db import _db_write, db

STEP, DIGITS, WINDOW = 30, 6, 1
_pending = {}          # jeton de connexion en attente du code → (user_id, échéance)
_pending_lock = threading.Lock()
PENDING_SECONDS = 300


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    n = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(n).zfill(DIGITS)


def check_code(secret, code, last=0, now=None):
    """Compteur TOTP accepté (± WINDOW pas de 30 s), ou 0. Un code déjà utilisé (compteur <= last) est refusé."""
    code = "".join(c for c in (code or "") if c.isdigit())
    if len(code) != DIGITS or not secret:
        return 0
    t = int((now or time.time()) // STEP)
    for c in range(t - WINDOW, t + WINDOW + 1):
        if c > last and hmac.compare_digest(_code(secret, c), code):
            return c
    return 0


def uri(secret, username, issuer):
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP}"


def new_recovery_codes(n=10):
    codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(n)]
    return codes, json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes])


def enabled(u):
    return bool(u and u.get("totp_secret"))


def enable(uid, secret, counter=0):
    """counter : compteur du code de confirmation, qui ne pourra pas resservir."""
    codes, stored = new_recovery_codes()
    with _db_write, db() as con:
        con.execute("UPDATE users SET totp_secret=?, totp_recovery=?, totp_last=? WHERE id=?", (secret, stored, counter, uid))
    return codes


def disable(uid):
    with _db_write, db() as con:
        con.execute("UPDATE users SET totp_secret='', totp_recovery='', totp_last=0 WHERE id=?", (uid,))


def regenerate_recovery(uid):
    codes, stored = new_recovery_codes()
    with _db_write, db() as con:
        con.execute("UPDATE users SET totp_recovery=? WHERE id=?", (stored, uid))
    return codes


def verify(u, code):
    """Code TOTP ou code de secours (à usage unique). True si accepté."""
    with _db_write, db() as con:
        r = con.execute("SELECT totp_secret, totp_recovery, totp_last FROM users WHERE id=?", (u["id"],)).fetchone()
        if not r or not r["totp_secret"]:
            return False
        c = check_code(r["totp_secret"], code, r["totp_last"] or 0)
        if c:
            con.execute("UPDATE users SET totp_last=? WHERE id=?", (c, u["id"]))
            return True
        code = (code or "").strip().lower()
        try:
            hashes = json.loads(r["totp_recovery"] or "[]")
        except ValueError:
            hashes = []
        h = hashlib.sha256(code.encode()).hexdigest()
        if h in hashes:
            hashes.remove(h)
            con.execute("UPDATE users SET totp_recovery=? WHERE id=?", (json.dumps(hashes), u["id"]))
            return True
    return False


def recovery_left(u):
    try:
        return len(json.loads(u.get("totp_recovery") or "[]"))
    except ValueError:
        return 0


def pending_create(uid):
    tok = secrets.token_urlsafe(24)
    with _pending_lock:
        now = time.time()
        for k in [k for k, (_, exp) in _pending.items() if exp < now]:
            del _pending[k]
        _pending[tok] = (uid, now + PENDING_SECONDS)
    return tok


def pending_get(tok, consume=False):
    with _pending_lock:
        v = _pending.get(tok or "")
        if not v or v[1] < time.time():
            _pending.pop(tok or "", None)
            return None
        if consume:
            del _pending[tok]
        return v[0]
