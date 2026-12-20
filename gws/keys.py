"""Clés SSH et serveur SSH intégré (sshd dans le conteneur)."""
import base64
import hashlib
import os
import shlex
import struct
import subprocess
import sys

from .i18n import T
from .config import APP_PATH, DATA_DIR, FormError, SSH_PORT, SSH_RUN, SSH_USER
from .db import _db_write, db, now_iso


KEY_TYPES = ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
             "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")


def parse_pubkey(text):
    """Renvoie (clé normalisée, empreinte SHA256, commentaire) ou lève FormError."""
    parts = (text or "").strip().split()
    if len(parts) < 2 or parts[0] not in KEY_TYPES:
        raise FormError(T("Clé invalide : collez le contenu de votre fichier .pub (ssh-ed25519 AAAA… ou ssh-rsa AAAA…)."))
    try:
        blob = base64.b64decode(parts[1], validate=True)
        n = struct.unpack(">I", blob[:4])[0]
        if blob[4:4 + n].decode("ascii") != parts[0]:
            raise ValueError
    except (ValueError, struct.error, UnicodeDecodeError):
        raise FormError(T("Clé invalide : contenu illisible.")) from None
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"{parts[0]} {parts[1]}", fp, " ".join(parts[2:])[:100]


def add_ssh_key(text, title="", user_id=None, repo=None, write=True):
    key, fp, comment = parse_pubkey(text)
    with db() as con:
        if con.execute("SELECT 1 FROM ssh_keys WHERE fingerprint=?", (fp,)).fetchone():
            raise FormError(T("Cette clé est déjà enregistrée (sur ce compte ou un autre)."))
    with _db_write, db() as con:
        con.execute("INSERT INTO ssh_keys(user_id,repo,title,key,fingerprint,write,created) VALUES(?,?,?,?,?,?,?)",
                    (user_id, repo, (title or comment or T("clé")).strip()[:80], key, fp, 1 if write else 0, now_iso()))
    write_authorized_keys()
    return fp


def ssh_enabled():
    return SSH_PORT > 0 and os.path.isdir(SSH_RUN) and os.access(SSH_RUN, os.W_OK)


def write_authorized_keys():
    if not ssh_enabled():
        return
    lines = []
    with db() as con:
        for r in con.execute("SELECT k.id, k.key FROM ssh_keys k LEFT JOIN users u ON u.id=k.user_id "
                             "WHERE k.user_id IS NULL OR u.active=1 ORDER BY k.id"):
            lines.append(f'command="{SSH_RUN}/serve {r["id"]}",restrict {r["key"]}\n')
    tmp = os.path.join(SSH_RUN, "authorized_keys.tmp")
    with open(tmp, "w", encoding="ascii") as fh:
        fh.writelines(lines)
    os.chmod(tmp, 0o600)
    os.replace(tmp, os.path.join(SSH_RUN, "authorized_keys"))


SSHD_CONFIG = """# Généré par gitwebsyno à chaque démarrage.
Port {port}
HostKey {run}/ssh_host_ed25519_key
HostKey {run}/ssh_host_rsa_key
PidFile {run}/sshd.pid
AllowUsers {user}
AuthenticationMethods publickey
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin forced-commands-only
AuthorizedKeysFile {run}/authorized_keys
UsePAM no
PermitTTY no
DisableForwarding yes
PermitUserEnvironment no
PermitUserRC no
PrintMotd no
AcceptEnv GIT_PROTOCOL
LogLevel INFO
"""


def ssh_start():
    """Lance le sshd intégré (utilisateur « git », clés lues dans la base). Renvoie le processus ou None."""
    if SSH_PORT <= 0:
        return None
    sshd = "/usr/sbin/sshd"
    if not os.path.exists(sshd):
        print("SSH intégré : sshd absent de l'image, accès SSH désactivé.", flush=True)
        return None
    try:
        os.makedirs(SSH_RUN, mode=0o700, exist_ok=True)
        os.chmod(SSH_RUN, 0o700)
        try:
            os.makedirs("/run/sshd", mode=0o755, exist_ok=True)
        except OSError:
            pass
        keydir = os.path.join(DATA_DIR, "ssh")
        os.makedirs(keydir, exist_ok=True)
        for kind in ("ed25519", "rsa"):
            src = os.path.join(keydir, f"ssh_host_{kind}_key")
            if not os.path.exists(src):
                subprocess.run(["ssh-keygen", "-q", "-N", "", "-t", kind, "-f", src], check=True, timeout=120,
                               capture_output=True)
            # Copie locale en 600 : les ACL Synology du volume /data peuvent afficher d'autres droits.
            for suffix in ("", ".pub"):
                dst = os.path.join(SSH_RUN, f"ssh_host_{kind}_key{suffix}")
                with open(src + suffix, "rb") as fi, open(dst, "wb") as fo:
                    fo.write(fi.read())
                os.chmod(dst, 0o600 if not suffix else 0o644)
        env_lines = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in os.environ.items()
                            if k in ("REPOS_DIR", "DATA_DIR", "PORT", "SITE_TITLE", "SITE_TITLE_EN", "MERGE_EMAIL", "PUBLIC_URL", "HOOK_URL",
                                     "SSH_PORT", "SSH_RUN_DIR", "PATH", "LANG"))
        serve = os.path.join(SSH_RUN, "serve")
        with open(serve, "w", encoding="utf-8") as fh:
            fh.write(f"#!/bin/sh\n{env_lines}exec {shlex.quote(sys.executable)} {shlex.quote(APP_PATH)} ssh-serve \"$1\"\n")
        os.chmod(serve, 0o755)
        conf = os.path.join(SSH_RUN, "sshd_config")
        with open(conf, "w", encoding="utf-8") as fh:
            fh.write(SSHD_CONFIG.format(port=SSH_PORT, run=SSH_RUN, user=SSH_USER))
        write_authorized_keys()
        p = subprocess.Popen([sshd, "-D", "-e", "-f", conf])
        print(f"SSH intégré : port {SSH_PORT} (utilisateur {SSH_USER})", flush=True)
        return p
    except Exception as ex:  # noqa: BLE001
        print(f"SSH intégré non démarré : {ex}", flush=True)
        return None
