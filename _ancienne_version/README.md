# gitwebsyno

Explorateur web façon GitHub, en lecture seule, pour les dépôts de Git Server (Synology).

## Installation

1. Copier ce dossier sur le NAS, par ex. `/volume1/Documents/docker/gitwebsyno`.
2. Container Manager → Projet → Créer → chemin de ce dossier → « Utiliser le docker-compose.yml existant ».
   Ou en SSH : `cd /volume1/Documents/docker/gitwebsyno && sudo docker compose up -d --build`
3. Ouvrir `http://IP_DU_NAS:8200`

## Réglages (docker-compose.yml)

- `SITE_TITLE` : titre affiché.
- `CLONE_URL_PREFIX` : préfixe de l'URL de clonage affichée (vide = bouton masqué).
- `8200` : port d'accès.

## Mise à jour après modification de server.py

`sudo docker compose up -d --build`

Les nouveaux dépôts apparaissent automatiquement (rescan toutes les 20 s).
Coloration syntaxique et rendu Markdown chargés depuis cdnjs ; sans Internet, le texte brut s'affiche.
