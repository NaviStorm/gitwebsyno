# gitwebsyno

[Français](#français) · [English](#english)

---

## Français

Interface web façon GitHub pour les dépôts de Git Server (Synology) : navigation dans le code, **pull requests**, **paramètres de dépôt**, **comptes, organisations et équipes**, et accès git en **HTTPS** et en **SSH** avec contrôle des droits.

Sans dépendance Python : la bibliothèque standard et `git` suffisent (plus `openssh-server` pour le SSH intégré, et `curl` pour les hooks).

Le mode d'emploi complet est dans [MANUEL.md](MANUEL.md).

### Fonctions
- **Favoris** : une étoile sur un dépôt le place en tête de l'accueil.
- **Code** : arborescence, fichiers avec coloration, README, sommaire des documents Markdown, commits, branches, tags, comparaison de branches, tags ou commits, diff unifié ou côte à côte.
- **Pull requests** : création dans le navigateur ou au push (`git push -o pr.title="…"`), commentaires Markdown, brouillons, revues demandées à une personne ou à une équipe, fusion (commit de fusion, squash, avance rapide), détection des conflits.
- **Releases** : notes de version (générées à partir des PR et des commits si on le souhaite) et archives zip / tar.gz liées aux tags.
- **Sauvegarde automatique** quotidienne des dépôts (`git bundle`) et de la base vers un autre volume, avec rotation.
- **CI** : plusieurs tâches par push (`.gitwebsyno/ci.ini`), sur le NAS ou sur un Mac ou un PC Linux par un exécuteur, journal en direct, fichiers produits à télécharger, tâches planifiées, variables secrètes réservées aux branches protégées, ✓ ou ✗ sur les commits, branches et PR, fusion bloquée si la CI échoue (option).
- **Détection de secrets** : un push qui contient une clé privée, un jeton ou un mot de passe quasi certain est refusé ; analyse de l'historique pour les administrateurs.
- **Alertes sur les dépendances vulnérables** (à activer par dépôt) : les versions des fichiers de verrouillage sont comparées à la base publique OSV.
- **Webhooks** vers Slack, Discord ou une URL (JSON signé) : push, demandes, pull requests, releases.
- **Import depuis GitHub** : demandes et pull requests avec commentaires, étiquettes, auteurs et dates ; relançable sans doublon.
- **Recherche** : code de la branche par défaut, demandes, pull requests et commits, dans tous les dépôts ou dans un seul.
- **Comptes** : connexion, jetons d'accès (avec date d'expiration), clés SSH, administrateur initial, commande `reset-admin`.
- **Organisations** : un dossier sous `/volume1/git` = une organisation (`novaos/app.git` → `/novaos/app`). Les dépôts de la racine et les espaces personnels fonctionnent aussi.
- **Demandes** (issues) : étiquettes, assignation, commentaires et réponses, @mentions, barre Markdown avec aperçu, fermeture ; suppression réservée aux propriétaires. Modèles (bug, évolution) et réactions 👍. Tableau Kanban (À faire, En cours, Fait). Fermeture par commit (`Fixes #12`) et création ou assignation au push (`git push -o issue.title="…"`).
- **Discussions** : questions avec réponse choisie, idées, annonces ; désactivables par dépôt.
- **Extraits de code** (comme Gist) : privés par défaut, partagés avec des comptes choisis, tous les comptes, ou par un lien public.
- **E-mails** : notifications (@mentions, réponses, revues demandées, assignations, fusions) envoyées par un serveur SMTP externe (Gmail, OVH, box…), configuré dans Administration → E-mails avec un bouton de test.
- **Rôles** lecture / demandes / écriture / propriétaire, sur une organisation ou sur un dépôt, donnés à un utilisateur ou à une équipe. Le plus élevé l'emporte.
- **Équipes** : globales (indépendantes des organisations) ou d'organisation, avec des mainteneurs qui gèrent les membres. Vue « Qui a accès » par dépôt et historique de tous les changements de droits.
- **Paramètres de dépôt** : branches protégées, qui peut fusionner ou pousser directement (par exemple une équipe), revue approuvée exigée, force-push, accès, clés de déploiement, renommage, transfert, archivage, suppression.
- **Accès git** : HTTPS (mot de passe ou jeton), SSH intégré sur le port 2222 (clés par compte, clés de déploiement), et l'accès SSH DSM historique, qui reste valable.

### Installation
Trois possibilités, détaillées dans le manuel (section 1) :

| Mode | SSH intégré (2222) | Pour qui |
|---|---|---|
| **Docker** sur le NAS (Container Manager) | Oui | Recommandé |
| **Directement sur DSM** (paquet Python 3) | Non | NAS sans Docker |
| **VM Ubuntu** (ou tout Linux), dépôts montés en NFS | Oui | Si tu préfères une VM |

Avec Docker :
1. Copier ce dossier (dont `gws/`) sur le NAS, par ex. `/volume1/Documents/docker/gitwebsyno`.
2. Copier `docker-compose.yml.modele` en `docker-compose.yml` (première installation seulement : les mises à jour ne l'écrasent pas), puis y renseigner `ADMIN_USER` (et éventuellement `ADMIN_PASSWORD`) et `SSH_CLONE_URL`.
3. `cd /volume1/Documents/docker/gitwebsyno && sudo docker compose up -d --build`
4. Ouvrir `http://IP_DU_NAS:8200`. Sans `ADMIN_PASSWORD`, le mot de passe est dans `sudo docker logs gitwebsyno`.

Mot de passe perdu : `sudo docker exec gitwebsyno reset-admin`.

### Utilisation rapide
```sh
git clone http://IP_DU_NAS:8200/novaos/app.git              # identifiant + mot de passe ou jeton
git clone ssh://git@IP_DU_NAS:2222/novaos/app.git           # clé ajoutée dans « Mon compte »
git push -o pr.title="Mon titre" origin ma-branche          # crée la pull request
```

### Code
`server.py` est le lanceur. Le code est découpé en modules dans `gws/` (voir la fin du manuel). Les anciennes versions se trouvent dans `_ancienne_version/` (explorateur seul) et `_sauvegarde_avant_utilisateurs/` (avec PR, sans comptes).

---

## English

A GitHub-style web interface for Synology Git Server repositories: code browsing, **pull requests**, **repository settings**, **accounts, organizations and teams**, and git access over **HTTPS** and **SSH** with permission checks.

No Python dependencies: the standard library and `git` are enough (plus `openssh-server` for the built-in SSH server, and `curl` for the hooks).

The full user guide is in [MANUEL_EN.md](MANUEL_EN.md) (French: [MANUEL.md](MANUEL.md)). The user interface is in French.

### Features
- **Code**: file tree, syntax-highlighted files, README, table of contents for Markdown documents, commits, branches, tags, compare, unified or side-by-side diff.
- **Pull requests**: created in the browser or on push (`git push -o pr.title="…"`), Markdown comments, drafts, review requests to a person or a team, merge (merge commit, squash, fast-forward), conflict detection.
- **Releases**: release notes (optionally generated from PRs and commits) and zip / tar.gz archives tied to tags.
- **Automatic daily backup** of repositories (`git bundle`) and database to another volume, with rotation.
- **CI**: several jobs per push (`.gitwebsyno/ci.ini`), on the NAS or on a Mac or Linux PC through a runner, live log, artifacts to download, scheduled jobs, secret variables for protected branches only, ✓ or ✗ on commits, branches and PRs, merge blocked when CI fails (optional).
- **Secret detection**: a push containing a private key, a token or a near-certain password is refused; history scan for administrators.
- **Vulnerable dependency alerts** (turned on per repository): versions from lock files are compared with the public OSV database.
- **Webhooks** to Slack, Discord or any URL (signed JSON): pushes, issues, pull requests, releases.
- **Import from GitHub**: issues and pull requests with comments, labels, authors and dates; can be run again without duplicates.
- **Search**: code on the default branch, issues, pull requests and commits, across all repositories or in one.
- **Accounts**: sign-in, access tokens (with an expiry date), SSH keys, initial administrator, `reset-admin` command.
- **Organizations**: a folder under `/volume1/git` is an organization (`novaos/app.git` → `/novaos/app`). Top-level repositories and personal spaces work too.
- **Issues** (« Demandes »): labels, assignee, comments and replies, @mentions, Markdown toolbar with preview, closing; deletion reserved to owners. Templates (bug, enhancement) and 👍 reactions. Kanban board (To do, In progress, Done). Closing from a commit (`Fixes #12`) and creating or assigning on push (`git push -o issue.title="…"`).
- **Discussions**: questions with a chosen answer, ideas, announcements; can be turned off per repository.
- **Code snippets** (like Gist): private by default, shared with chosen accounts, all accounts, or through a public link.
- **Email**: notifications (@mentions, replies, review requests, assignments, merges) sent through an external SMTP server (Gmail, OVH, your ISP…), set up in Administration → E-mails with a test button.
- **Roles**: read / issues / write / owner, on an organization or on a single repository, granted to a user or to a team. The highest one wins.
- **Teams**: global (independent of organizations) or per organization, with maintainers who manage members. A "who has access" view per repository and a history of every permission change.
- **Repository settings**: protected branches, who may merge or push directly (a team, for instance), approved review required, force-push, access, deploy keys, rename, transfer, archive, delete.
- **Git access**: HTTPS (password or token), built-in SSH on port 2222 (per-account keys, deploy keys), and the existing DSM SSH access, which keeps working.

### Installation
Three options, described in the guide (section 1):

| Mode | Built-in SSH (2222) | When to use |
|---|---|---|
| **Docker** on the NAS (Container Manager) | Yes | Recommended |
| **Directly on DSM** (Python 3 package) | No | NAS without Docker |
| **Ubuntu VM** (or any Linux), repositories mounted over NFS | Yes | If you prefer a VM |

With Docker:
1. Copy this folder (including `gws/`) to the NAS, e.g. `/volume1/Documents/docker/gitwebsyno`.
2. Copy `docker-compose.yml.modele` to `docker-compose.yml` (first install only: updates never overwrite it), then set `ADMIN_USER` (and optionally `ADMIN_PASSWORD`) and `SSH_CLONE_URL`.
3. `cd /volume1/Documents/docker/gitwebsyno && sudo docker compose up -d --build`
4. Open `http://NAS_IP:8200`. Without `ADMIN_PASSWORD`, the password is printed in `sudo docker logs gitwebsyno`.

Lost password: `sudo docker exec gitwebsyno reset-admin`.

### Quick start
```sh
git clone http://NAS_IP:8200/novaos/app.git                 # user name + password or token
git clone ssh://git@NAS_IP:2222/novaos/app.git              # key added under "Mon compte" (My account)
git push -o pr.title="My title" origin my-branch            # opens the pull request
```

### Code
`server.py` is the launcher. The code is split into modules in `gws/` (see the end of the guide). Earlier versions are kept in `_ancienne_version/` (browser only) and `_sauvegarde_avant_utilisateurs/` (with PRs, no accounts).
