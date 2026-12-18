#!/bin/sh
# Installe (ou réinstalle) les hooks gitwebsyno dans les dépôts de Git Server.
# À lancer sur le NAS, depuis ce dossier, une fois le conteneur démarré :
#   sudo sh install-hooks.sh                → tous les dépôts
#   sudo sh install-hooks.sh novaos/app     → un seul dépôt (nom tel qu'affiché dans gitwebsyno)
#
# Les hooks sont écrits par le conteneur lui-même : rien d'autre à installer sur le NAS.
# Un hook pre-receive ou post-receive déjà présent est renommé en *.local et reste appelé.
# sudo : nécessaire pour lire data/hook-secret, la clé qui authentifie les hooks auprès de gitwebsyno.
URL="${GWS_URL:-http://127.0.0.1:8200}"
DIR=$(cd "$(dirname "$0")" && pwd)
KEY=$(cat "$DIR/data/hook-secret" 2>/dev/null)
if [ -z "$KEY" ]; then
  echo "Impossible de lire $DIR/data/hook-secret : relancez avec sudo (le conteneur doit avoir démarré une fois)." >&2
  exit 1
fi
set --  $(for r in "$@"; do printf -- '--data-urlencode repo=%s ' "$r"; done)
if ! curl -fsS -m 120 -X POST -H "X-Gitwebsyno: install" -H "X-Gitwebsyno-Key: $KEY" "$@" -d "" "$URL/api/install-hooks"; then
  echo "Impossible de joindre gitwebsyno sur $URL : le conteneur est-il démarré ?" >&2
  exit 1
fi
