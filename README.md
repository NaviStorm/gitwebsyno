# gitwebsyno

Interface web façon GitHub pour les dépôts de Git Server (Synology) : navigation dans le code, **pull requests**, **paramètres de dépôt**, **comptes, organisations et équipes**, et accès git en **HTTPS** et en **SSH** (port 2222) avec contrôle des droits.
Sans dépendance Python : bibliothèque standard, `git`, `openssh-server` et `curl` dans l'image.

Le mode d'emploi complet est dans [MANUEL.md](MANUEL.md).

## Installation et mise à jour

1. Copier ce dossier (dont le sous-dossier `gws/`) sur le NAS, par ex. `/volume1/Documents/docker/gitwebsyno`.
2. Dans `docker-compose.yml`, mettre `ADMIN_USER` (et éventuellement `ADMIN_PASSWORD`) et `SSH_CLONE_URL`.
3. En SSH : `cd /volume1/Documents/docker/gitwebsyno && sudo docker compose up -d --build`.
4. Ouvrir `http://IP_DU_NAS:8200` et se connecter (mot de passe aléatoire dans `sudo docker logs gitwebsyno` si `ADMIN_PASSWORD` est vide).

Mot de passe perdu : `sudo docker exec gitwebsyno reset-admin`.

## En bref

- **Organisations** = dossiers sous `/volume1/git` (`novaos/app.git` → `/novaos/app`). Les dépôts de la racine continuent de marcher.
- **Rôles** lecture / écriture / propriétaire, sur une organisation ou sur un dépôt, donnés à un utilisateur ou à une équipe. Le plus élevé l'emporte.
- **Cloner** : `git clone http://IP_DU_NAS:8200/novaos/app.git` (mot de passe ou jeton) ou `git clone ssh://git@mon-nas.example:2222/novaos/app.git` (clé ajoutée dans Mon compte). L'accès SSH DSM historique reste valable.
- **PR au push** : `git push -o pr.title="Mon titre" origin ma-branche`.
- Base SQLite et clés d'hôte SSH dans `./data` : à sauvegarder.

## Code

`server.py` est le lanceur ; le code est découpé en modules dans `gws/` (voir la fin du manuel).
L'ancienne version sans comptes est sauvegardée dans `_sauvegarde_avant_utilisateurs/`.
