# gitwebsyno

Explorateur web façon GitHub pour les dépôts de Git Server (Synology), avec **pull requests** et **paramètres de dépôt**.

## Installation et mise à jour

1. Copier ce dossier sur le NAS, par ex. `/volume1/Documents/docker/gitwebsyno`.
2. En SSH : `cd /volume1/Documents/docker/gitwebsyno && sudo docker compose up -d --build`
   (ou Container Manager → Projet → Créer → « Utiliser le docker-compose.yml existant »).
3. Ouvrir `http://IP_DU_NAS:8200`.

Au démarrage, gitwebsyno installe ses hooks dans chaque dépôt (puis vérifie chaque minute les nouveaux dépôts).
Pour forcer une réinstallation : `sh install-hooks.sh` sur le NAS, ou Paramètres → Hooks Git dans l'interface.

## Réglages (docker-compose.yml)

- `SITE_TITLE` : titre affiché.
- `CLONE_URL_PREFIX` : préfixe de l'URL de clonage affichée (vide = bouton masqué).
- `PUBLIC_URL` : adresse des liens affichés dans le terminal au push. Sans réglage, gitwebsyno reprend la dernière adresse utilisée dans le navigateur.
- `HOOK_URL` : adresse par laquelle les hooks joignent gitwebsyno depuis le NAS (`http://127.0.0.1:8200`).
- `AUTO_HOOKS` : `1` installe les hooks automatiquement, `0` les laisse à `install-hooks.sh`.
- Volume `/volume1/git:/repos` : en écriture pour la fusion, les paramètres et les hooks. Avec `:ro`, tout reste consultable mais ces fonctions sont désactivées.
- Volume `./data:/data` : base SQLite des pull requests (`data/gitwebsyno.db`), à inclure dans les sauvegardes.

## Pull requests

### Depuis le navigateur
Onglet **Pull requests** → **Nouvelle pull request**, ou le bandeau « La branche X a été poussée… Ouvrir une pull request » qui apparaît après un push.
Après un simple `git push origin ma-branche`, le terminal affiche aussi le lien de création.

### Directement au push
```sh
git push -o pr.title="Mon titre" origin ma-branche
git push -o pr.title="Mon titre" -o pr.target=develop -o pr.description="Ligne 1\nLigne 2" -o pr.draft origin ma-branche
git push -o pr origin ma-branche          # titre = message du dernier commit
```
Le terminal répond avec l'URL de la PR. Les options ne sont lues que si le push envoie de nouveaux commits (git n'exécute aucun hook sur un push « Everything up-to-date »).

### Cycle de vie
- Chaque nouveau push sur la branche source met la PR à jour (le diff est recalculé à chaque affichage : `cible...source`).
- **Fusionner** depuis la PR : commit de fusion, squash, ou avance rapide. Option pour supprimer la branche source.
- Un merge fait en local puis poussé sur la cible marque la PR comme fusionnée. Supprimer la branche source ferme la PR.
- En cas de conflit, la PR indique les fichiers concernés et les commandes pour fusionner en local.
- Diff en mode unifié ou côte à côte (deux colonnes, caractères modifiés surlignés), aussi dans Comparer et Commit.
- Commentaires en Markdown, brouillons, fermeture et réouverture, modification du titre, de la description et de la cible.

Il n'y a pas de comptes : le nom saisi dans les formulaires est mémorisé dans un cookie. Les PR créées au push portent le nom de l'utilisateur SSH.
gitwebsyno n'a pas d'authentification : ne l'exposez pas hors du réseau local.

### API (pour un futur script `gws`)
```sh
curl -H "X-Gitwebsyno: cli" -d repo=novaos -d source=ma-branche -d target=main \
     --data-urlencode "title=Mon titre" http://IP_DU_NAS:8200/api/pr
curl "http://IP_DU_NAS:8200/api/prs?repo=novaos&state=open"
```

## Paramètres du dépôt
Onglet **Paramètres** :
- **Description** du dépôt.
- **Renommer** (les PR suivent ; mettre à jour les clones avec `git remote set-url`).
- **Branche par défaut**.
- **Branches protégées** (`main`, `release/*`…) : les pushes directs sont refusés, on passe par une PR. La fusion depuis gitwebsyno reste possible.
- **Interdire les force-push** (`receive.denyNonFastForwards`).
- **Archiver** : tous les pushes sont refusés.
- **Supprimer** : le dépôt est déplacé dans `/volume1/git/#recycle/gitwebsyno/`, récupérable depuis File Station.

La protection des branches et l'archivage reposent sur le hook `pre-receive` ; la création au push sur `post-receive`.

## Désinstaller les hooks
Supprimer `hooks/pre-receive` et `hooks/post-receive` dans les dépôts concernés (et renommer les éventuels `*.local` à leur place), puis mettre `AUTO_HOOKS=0`.
