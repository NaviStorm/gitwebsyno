# Exécuteur de CI dans un conteneur : les tâches tournent dans ce conteneur, avec les outils installés ici.
FROM ubuntu:24.04
# Outils de vos tâches (paquets Ubuntu), à choisir dans docker-compose.yml
ARG PAQUETS="build-essential"
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 git curl ca-certificates $PAQUETS \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m ci
USER ci
WORKDIR /home/ci
# Le programme vient de votre gitwebsyno à chaque démarrage : il a donc toujours la bonne version.
CMD ["sh", "-c", "curl -fsSL \"$GWS_URL/-/tools/gitwebsyno-runner\" -o runner.py && exec python3 runner.py run"]
