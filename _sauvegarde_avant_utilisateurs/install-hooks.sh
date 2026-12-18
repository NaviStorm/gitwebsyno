#!/bin/sh
# Installe (ou réinstalle) les hooks gitwebsyno dans les dépôts de Git Server.
# À lancer sur le NAS, une fois le conteneur démarré :
#   sh install-hooks.sh              → tous les dépôts
#   sh install-hooks.sh novaos       → un seul dépôt (nom tel qu'affiché dans gitwebsyno)
#
# Les hooks sont écrits par le conteneur lui-même : rien d'autre à installer sur le NAS.
# Un hook pre-receive ou post-receive déjà présent est renommé en *.local et reste appelé.
URL="${GWS_URL:-http://127.0.0.1:8200}"
set --  $(for r in "$@"; do printf -- '--data-urlencode repo=%s ' "$r"; done)
if ! curl -fsS -m 120 -X POST -H "X-Gitwebsyno: install" "$@" -d "" "$URL/api/install-hooks"; then
  echo "Impossible de joindre gitwebsyno sur $URL : le conteneur est-il démarré ?" >&2
  exit 1
fi
