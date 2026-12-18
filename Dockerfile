FROM python:3.12-slim
# git : dépôts et git http-backend · openssh-server : SSH intégré (port 2222) · curl : hooks
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-server curl \
 && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
 # Compte « git » des clones SSH. Même uid que root, comme le reste du conteneur (ACL Synology) :
 # sshd n'accepte que les clés enregistrées dans gitwebsyno, avec une commande forcée (pas de shell).
 && useradd -o -u 0 -g 0 -M -N -d /run/gitwebsyno -s /bin/sh git \
 && usermod -p '*' git \
 && printf '#!/bin/sh\nexec python /app/server.py reset-admin "$@"\n' > /usr/local/bin/reset-admin \
 && chmod 755 /usr/local/bin/reset-admin
WORKDIR /app
COPY server.py .
COPY gws ./gws
# MALLOC_ARENA_MAX : limite la mémoire gardée par malloc pour chaque thread de requête.
ENV REPOS_DIR=/repos PORT=8080 SSH_PORT=2222 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2
EXPOSE 8080 2222
CMD ["python", "/app/server.py"]
