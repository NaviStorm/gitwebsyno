#!/usr/bin/env python3
"""gitwebsyno : lanceur. Le code se trouve dans le dossier gws/ (un module par sujet, voir gws/__init__.py).

  python server.py                     démarre l'interface web (et le SSH intégré)
  python server.py reset-admin [nom]   nouveau mot de passe administrateur
  python server.py ssh-serve <clé>     commande forcée des clés SSH (appelée par sshd)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gws.app import cli  # noqa: E402

if __name__ == "__main__":
    cli()
