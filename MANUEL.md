# gitwebsyno — manuel d'utilisation

*English version: [MANUEL_EN.md](MANUEL_EN.md)*

gitwebsyno est l'interface web de tes dépôts Git Server (Synology). Elle sert à parcourir le code, à gérer des pull requests (PR), à régler chaque dépôt et, depuis cette version, à gérer **des comptes, des organisations et des équipes**, avec un accès git en **HTTPS** et en **SSH** propre à gitwebsyno.

Adresse : `http://IP_DU_NAS:8200`

> L'ancienne version (sans comptes) est sauvegardée dans `_sauvegarde_avant_utilisateurs/`, manuel compris.

---

## 1. Installer ou mettre à jour

Trois façons d'installer gitwebsyno :

| Mode | SSH intégré (port 2222) | Pour qui |
|---|---|---|
| [1.1 Docker sur le NAS](#11-avec-docker-sur-le-nas-recommandé) | Oui | Recommandé |
| [1.2 Directement sur DSM](#12-directement-sur-dsm-sans-docker) | Non | NAS sans Docker / Container Manager |
| [1.3 VM Ubuntu (ou tout Linux)](#13-dans-une-vm-ubuntu-ou-tout-linux) | Oui | Si tu préfères une VM |

Dans les trois cas, l'accès SSH DSM existant aux dépôts reste valable.

### 1.1 Avec Docker sur le NAS (recommandé)
Sur le NAS, en SSH :
```sh
cd /volume1/Documents/docker/gitwebsyno
# copier ici : server.py, les dossiers gws/ et runner/, Dockerfile, docker-compose.yml.modele, install-hooks.sh, README.md, MANUEL.md
# première installation seulement : créer ta configuration à partir du modèle, puis l'adapter
cp docker-compose.yml.modele docker-compose.yml
sudo docker compose up -d --build
sudo docker logs -f gitwebsyno        # Ctrl+C pour quitter
```
Depuis le Mac, la copie se fait par exemple avec :
```sh
scp -O -r server.py gws runner Dockerfile docker-compose.yml.modele install-hooks.sh README.md MANUEL.md \
    UTILISATEUR@IP_DU_NAS:/volume1/Documents/docker/gitwebsyno/
```
Le projet fournit `docker-compose.yml.modele` et non `docker-compose.yml` : une mise à jour n'écrase donc jamais ta configuration. Après une mise à jour, compare les deux fichiers pour reprendre les nouveaux réglages éventuels.
Les logs doivent afficher :
```
Explorateur Git : http://0.0.0.0:8080  (dépôts : /repos)
Base : /data/gitwebsyno.db
Compte administrateur theo créé avec le mot de passe : xxxxxxxx
N dépôt(s) trouvé(s), N organisation(s)
SSH intégré : port 2222 (utilisateur git)
```

### 1.2 Directement sur DSM, sans Docker
gitwebsyno n'a besoin que de Python et de git, que le NAS fournit. **Le SSH intégré n'est pas disponible dans ce mode** (il faut un sshd dédié) : on clone en HTTPS, ou avec l'accès SSH DSM habituel.

1. Installe **Python 3** (3.9 ou plus récent) depuis le Centre de paquets. git est fourni par le paquet Git Server.
2. Copie les fichiers, par exemple dans `/volume1/Documents/gitwebsyno` :
   ```sh
   scp -O -r server.py gws install-hooks.sh README.md MANUEL.md UTILISATEUR@IP_DU_NAS:/volume1/Documents/gitwebsyno/
   ```
3. Premier essai, à la main :
   ```sh
   cd /volume1/Documents/gitwebsyno
   sudo env REPOS_DIR=/volume1/git DATA_DIR=/volume1/Documents/gitwebsyno/data PORT=8200 SSH_PORT=0 \
     HOOK_URL=http://127.0.0.1:8200 ADMIN_USER=theo SITE_TITLE="Dépôts NovaOS" python3 server.py
   ```
   Ouvre `http://IP_DU_NAS:8200` : le mot de passe de `theo` s'affiche dans le terminal. Ctrl+C pour arrêter.
4. Démarrage automatique : **Panneau de configuration → Planificateur de tâches → Créer → Tâche déclenchée → Script défini par l'utilisateur**, utilisateur `root`, événement **Démarrage**, avec la même commande sans `sudo`, suivie de `>> /volume1/Documents/gitwebsyno/gitwebsyno.log 2>&1 &`.

Lancé en `root`, gitwebsyno passe outre les ACL Synology comme dans le conteneur, et rend ensuite les fichiers écrits à leur propriétaire.
Mot de passe perdu : `sudo env DATA_DIR=/volume1/Documents/gitwebsyno/data python3 server.py reset-admin`.

### 1.3 Dans une VM Ubuntu (ou tout Linux)
Tout fonctionne, SSH intégré compris. Les dépôts restent sur le NAS et sont montés en NFS dans la VM : l'accès SSH DSM continue de marcher sur les mêmes dossiers.

**Sur le NAS** : Panneau de configuration → Services de fichiers → **NFS** → activer. Puis Dossier partagé `git` → Modifier → **Autorisations NFS** → ajouter l'IP de la VM, privilège **Lecture/Écriture**, squash **« Aucun mappage »** (sinon root ne peut pas écrire dans les dépôts).

**Dans la VM** :
```sh
sudo apt install -y git openssh-server curl python3 nfs-common
sudo mkdir -p /srv/git /opt/gitwebsyno/data
echo "IP_DU_NAS:/volume1/git /srv/git nfs defaults,_netdev 0 0" | sudo tee -a /etc/fstab
sudo mount /srv/git
# compte « git » des clones SSH (même rôle que dans l'image Docker : uid 0, commandes forcées uniquement)
sudo useradd -o -u 0 -g 0 -M -N -d /run/gitwebsyno -s /bin/sh git && sudo usermod -p '*' git
# le code
sudo git clone https://github.com/NaviStorm/gitwebsyno /opt/gitwebsyno-src
sudo cp -r /opt/gitwebsyno-src/server.py /opt/gitwebsyno-src/gws /opt/gitwebsyno/
```
Service systemd, dans `/etc/systemd/system/gitwebsyno.service` :
```ini
[Unit]
Description=gitwebsyno
After=network-online.target remote-fs.target
Wants=network-online.target

[Service]
Environment=REPOS_DIR=/srv/git DATA_DIR=/opt/gitwebsyno/data PORT=8200 SSH_PORT=2222
Environment=HOOK_URL=http://IP_DE_LA_VM:8200 ADMIN_USER=theo "SITE_TITLE=Dépôts NovaOS"
Environment=SSH_CLONE_URL=ssh://git@IP_DE_LA_VM:2222
ExecStart=/usr/bin/python3 /opt/gitwebsyno/server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```
```sh
sudo systemctl daemon-reload && sudo systemctl enable --now gitwebsyno
sudo journalctl -u gitwebsyno -n 20     # mot de passe de theo, « SSH intégré : port 2222 »
```
- `HOOK_URL` doit pointer vers la VM : c'est par là que les push faits par le SSH DSM du NAS préviennent gitwebsyno.
- Le sshd habituel de la VM reste sur le port 22 pour l'administration. Celui de gitwebsyno n'écoute que sur 2222.
- Mise à jour : `cd /opt/gitwebsyno-src && sudo git pull && sudo cp -r server.py gws /opt/gitwebsyno/ && sudo systemctl restart gitwebsyno`.
- Mot de passe perdu : `sudo env DATA_DIR=/opt/gitwebsyno/data python3 /opt/gitwebsyno/server.py reset-admin`.
- À sauvegarder : `/opt/gitwebsyno/data`.

### Ce qui change par rapport à la version précédente
- **Connexion obligatoire.** Plus personne n'accède à gitwebsyno sans compte. Le nom saisi dans les formulaires disparaît : les PR, commentaires et fusions portent le compte connecté.
- **Nouveau port 2222** pour le SSH intégré (à ouvrir dans le pare-feu ou la box si tu veux y accéder de l'extérieur).
- Le code est découpé en modules dans le dossier `gws/`. `server.py` n'est plus qu'un lanceur : copie bien **le dossier `gws/`** avec lui.
- L'image Docker installe `openssh-server` et `curl` en plus de `git` (quelques Mo sur le disque, rien de plus en mémoire tant que personne ne se connecte en SSH).
- Les hooks passent en version 2 : ils sont réinstallés automatiquement au démarrage (`AUTO_HOOKS=1`). Ils s'authentifient auprès de gitwebsyno avec une clé, stockée dans `data/hook-secret`.
- **L'accès SSH DSM actuel continue de fonctionner** : `ssh://UTILISATEUR@IP_DU_NAS/volume1/git/…` reste valable, avec les mêmes branches protégées.

### Revenir en arrière
Remets les fichiers de `_sauvegarde_avant_utilisateurs/` (et supprime le dossier `gws/`), puis relance `sudo docker compose up -d --build`. La base garde ses nouvelles tables, qui sont simplement ignorées. Les hooks v2 restent dans les dépôts : ils fonctionnent, mais l'ancienne version refusera leurs appels tant que tu ne les réinstalles pas depuis ses Paramètres.

### Réglages
Avec Docker, dans `docker-compose.yml` (`environment:`). Sans Docker, en variables d'environnement (`env …` ou `Environment=` de systemd). Hors Docker, pense aussi à `REPOS_DIR` (dossier des dépôts, `/repos` par défaut), `DATA_DIR` (base et clés, `/data` par défaut) et `PORT` (8080 par défaut).

| Variable | Rôle |
|---|---|
| `SITE_TITLE` | Titre affiché |
| `SITE_TITLE_EN` | Titre affiché en anglais. Par défaut, « Dépôts NovaOS » devient « NovaOS repositories » |
| `ADMIN_USER` / `ADMIN_PASSWORD` | Compte administrateur créé au démarrage s'il n'existe pas. Sans mot de passe, un mot de passe aléatoire est écrit dans les logs |
| `SSH_PORT` | Port du SSH intégré dans le conteneur (`2222`). `0` le désactive |
| `SSH_CLONE_URL` | Début des adresses SSH affichées, ex. `ssh://git@mon-nas.example:2222` |
| `SSH_PUBLIC_PORT` | Port SSH vu depuis les postes, si `SSH_CLONE_URL` n'est pas fixé (`2222`) |
| `HTTP_CLONE_URL` | Début des adresses HTTPS affichées, ex. `https://git.mon-nas.example`. Par défaut, l'adresse du navigateur |
| `SECURE_COOKIES` | `1` : le cookie de connexion n'est envoyé qu'en HTTPS |
| `MAX_PUSH_MB` | Taille maximale d'un push en HTTP (2048 Mo par défaut) |
| `CI_FILES_MAX_MB` | Taille maximale des fichiers produits par une tâche de CI (2048 Mo par défaut) |
| `GITHUB_URL` | Adresse de GitHub pour publier l'état de la CI (`https://github.com` par défaut ; à changer pour GitHub Enterprise Server) |
| `OSV_URL` | Base de failles des alertes sur les dépendances (`https://api.osv.dev` par défaut ; vide : fonction coupée sur tout le serveur) |
| `BACKUP_DIR` | Dossier par défaut de la sauvegarde automatique (`/backup`, à monter sur un autre volume ; modifiable dans Administration → Sauvegarde) |
| `TZ` | Fuseau horaire du conteneur, par exemple `Europe/Paris` (heure de la sauvegarde) |
| `CLONE_URL_PREFIX` | Adresse SSH DSM historique, affichée seulement aux administrateurs |
| `PUBLIC_URL` | Adresse des liens affichés dans le terminal au push |
| `HOOK_URL` | Adresse par laquelle les hooks joignent gitwebsyno lors d'un push SSH DSM (`http://127.0.0.1:8200`) |
| `AUTO_HOOKS` | `1` installe ou met à jour les hooks dans les dépôts (vérification chaque minute) |

---

## 2. Comptes et connexion

### Le premier administrateur
Trois façons, au choix :
1. **`ADMIN_USER` dans `docker-compose.yml`** (recommandé) : le compte est créé au premier démarrage. Le mot de passe est `ADMIN_PASSWORD`, ou un mot de passe aléatoire affiché dans `sudo docker logs gitwebsyno`.
2. **Assistant de premier lancement** : tant qu'aucun compte n'existe, `http://IP_DU_NAS:8200` ouvre la page « Créer le compte administrateur ». Elle n'est accessible que depuis le réseau local, et disparaît dès que le compte existe.
3. **Commande de secours**, si tu perds le mot de passe (hors Docker : voir 1.2 et 1.3) :
   ```sh
   sudo docker exec gitwebsyno reset-admin           # nouveau mot de passe pour le premier administrateur
   sudo docker exec gitwebsyno reset-admin alice     # pour un compte précis (créé en admin s'il n'existe pas)
   ```
   Le nouveau mot de passe s'affiche dans le terminal, et les sessions ouvertes de ce compte sont fermées.

### Créer des comptes
**Administration → Utilisateurs → Nouvel utilisateur** : identifiant, nom complet, e-mail, mot de passe provisoire. Options :
- **Peut créer des dépôts personnels** (dans `/volume1/git/<identifiant>/`), avec un **quota** facultatif dans la fiche du compte.
- **Administrateur** : voit et gère tout (comptes, organisations, tous les dépôts).

Dans la fiche d'un compte, l'administrateur peut aussi le désactiver, changer son mot de passe, le supprimer, voir ses accès, et indiquer le **compte DSM associé** : les PR créées par un push SSH DSM de ce compte portent alors son nom gitwebsyno.

### Mon compte
Clique sur ton nom en haut à droite :
- nom complet et e-mail (utilisés pour les commits de fusion, les README initiaux et les notifications) ;
- **Me prévenir par e-mail** : à décocher pour ne plus recevoir de notifications ;
- mot de passe ;
- **clés SSH** ;
- **jetons d'accès** (lecture seule ou lecture et écriture), à utiliser comme mot de passe pour git en HTTPS et pour l'API. Un jeton n'est affiché qu'une fois, à sa création. Il **expire** au bout de 30, 90 (par défaut) ou 365 jours, ou jamais : la liste montre son échéance (« expire dans 2 mois », « expiré »). Un jeton expiré est refusé ; crée-en un nouveau et révoque l'ancien.

### Double authentification (2FA)
**Mon compte → Double authentification → Activer** : scanne le QR code avec une application d'authentification (Google Authenticator, Authy, 1Password, Bitwarden, FreeOTP…) ou saisis la clé à la main, puis tape le code à 6 chiffres affiché. Note les **10 codes de secours** montrés une seule fois.
- Connexion : mot de passe, puis le code du téléphone (ou un code de secours, chacun utilisable une fois).
- **Git en HTTPS** : le mot de passe n'est plus accepté, utilise un **jeton d'accès** (ci-dessus). Les clés SSH ne changent pas.
- **Nouveaux codes de secours** (avec un code) remplace les anciens ; **Désactiver** demande le mot de passe et un code.
- Téléphone et codes perdus : un administrateur ouvre **Administration → Utilisateurs → (nom)** et clique **Désactiver la 2FA** (noté au journal).

### Connexion par lien envoyé par e-mail
En option, la page de connexion propose **Recevoir un lien de connexion par e-mail** : tu donnes ton identifiant ou ton adresse, et gitwebsyno t'envoie un lien à usage unique, valable 15 minutes. Le lien ouvre une page avec un bouton **Se connecter**. Si la double authentification est activée sur ton compte, son code est demandé ensuite.

- L'administrateur l'active dans **Administration → E-mails → Connexion par lien envoyé par e-mail** (le serveur SMTP doit être configuré).
- Le compte doit avoir une adresse e-mail. La page répond la même chose que le compte existe ou non, et un même compte ne reçoit pas plus d'un lien par minute.
- La sécurité repose sur la boîte e-mail : qui y a accès peut se connecter. La 2FA protège contre ce risque.
- git en HTTPS n'est pas concerné : il demande toujours le mot de passe ou un jeton.

### Clés d'accès (passkeys)
Une clé d'accès te connecte sans mot de passe, avec l'empreinte, le visage ou le code de ton appareil : Touch ID, Face ID, Windows Hello, téléphone ou clé de sécurité.

- **Ajouter** : **Mon compte → Clés d'accès**, donne un nom à la clé (« MacBook »), puis **Ajouter une clé d'accès** et valide sur l'appareil. Tu peux en avoir plusieurs, une par appareil. Avec iCloud ou Google, la clé est synchronisée sur tes autres appareils.
- **Se connecter** : sur la page de connexion, **Se connecter avec une clé d'accès**, sans saisir d'identifiant.
- Quand l'appareil vérifie qu'il s'agit bien de toi (empreinte, visage, code), la clé remplace aussi le code 2FA. Sinon, par exemple avec une clé USB sans code, le code 2FA est demandé si tu l'as activée.
- **Supprimer** : bouton **Supprimer** en face de la clé. Le mot de passe reste toujours utilisable.
- ⚠ Les navigateurs n'acceptent les clés d'accès que sur une page sécurisée : gitwebsyno doit être ouvert en **HTTPS** (par exemple derrière le proxy inversé de DSM avec un certificat), pas en `http://192.168.…`.
- git en HTTPS n'est pas concerné.

### Connexion par annuaire ou fournisseur d'identité (LDAP, OpenID Connect, GitHub)
L'administrateur peut ajouter d'autres façons de se connecter dans **Administration → Connexion**. Le mot de passe local, les clés d'accès et la 2FA restent disponibles ; git en HTTPS n'est pas concerné (jetons, clés SSH ou connexion de git par le navigateur).

- **LDAP (annuaire)** : coche **Accepter le mot de passe de l'annuaire**, indique le serveur (`ldap://nas.local:389` ou `ldaps://…:636`) et le **modèle de DN**, où `{username}` est remplacé par l'identifiant saisi : `uid={username},cn=users,dc=…` pour Synology Directory Server, `{username}@domaine.local` pour Active Directory. Le bouton **Tester** vérifie un identifiant et un mot de passe. Sur la page de connexion, rien ne change : on tape son identifiant et le mot de passe de l'annuaire. Un compte gitwebsyno de même identifiant est utilisé.
- **OpenID Connect** (Synology SSO Server, Authentik, Keycloak, Google, Microsoft…) : déclare gitwebsyno chez le fournisseur avec l'URL de redirection affichée, puis renseigne l'émetteur (issuer), l'identifiant et le secret client. Un bouton **Se connecter avec …** apparaît sur la page de connexion.
- **GitHub** : crée une « OAuth App » dans GitHub → Settings → Developer settings, avec l'URL de rappel affichée, puis colle l'identifiant et le secret. Le bouton **Se connecter avec GitHub** apparaît.
- **Quel compte ?** Une identité déjà liée ouvre le compte lié ; sinon, un compte dont l'e-mail vérifié est le même (s'il n'y en a qu'un). Sinon la connexion est refusée, sauf si **Créer automatiquement un compte** est coché (à éviter avec GitHub, qui ouvrirait gitwebsyno à tout compte GitHub).
- **Lier ou délier** : **Mon compte → Comptes liés**, bouton **Lier** en face du fournisseur (tu passes par sa page de connexion), ou **Délier**.
- Si le compte a la 2FA, le code est demandé après le fournisseur.

### Notifications dans l'interface (la cloche)
La **cloche** de l'en-tête indique le nombre de notifications non lues ; elle ouvre la page **Notifications** (onglets **Non lues** / **Toutes**, **✓** pour marquer une ligne comme lue, **Tout marquer comme lu**).
- Elles concernent les mêmes personnes que les e-mails : mentions, assignation, demandes de revue (y compris CODEOWNERS), participants, abonnements. L'auteur de l'action n'est pas notifié, ni une personne sans accès (un invité ne reçoit rien sur les pull requests).
- Elles fonctionnent **même sans serveur SMTP** et sans adresse e-mail.
- Ouvrir la demande ou la pull request marque ses notifications comme lues. Les notifications lues sont effacées après 90 jours.

### E-mails et notifications (serveur SMTP externe)
Le NAS ne sait pas envoyer d'e-mails : gitwebsyno se branche sur un serveur SMTP externe. Administration → **E-mails** :

| Champ | Exemple |
|---|---|
| Serveur | `smtp.gmail.com`, `smtp-mail.outlook.com`, `ssl0.ovh.net`, `smtp-relay.brevo.com`, celui de ta box… |
| Chiffrement et port | **STARTTLS / 587** (le plus courant), **SSL/TLS / 465**, ou aucun / 25 pour un relais du réseau local |
| Identifiant, mot de passe | Le compte de messagerie. Gmail, Outlook, iCloud : crée un **mot de passe d'application** (le mot de passe habituel est refusé) |
| Adresse d'expédition | Souvent obligatoirement celle du compte SMTP |
| Nom de l'expéditeur | Affiché dans la boîte de réception (par défaut `SITE_TITLE`) |

Coche **Envoyer les notifications par e-mail**, puis **Enregistrer et envoyer un e-mail de test** (le test enregistre d'abord le formulaire) : en cas d'échec, la raison s'affiche (serveur injoignable, mauvais port, mot de passe refusé, certificat…). Le mot de passe est gardé dans `data/gitwebsyno.db` ; laisse le champ vide pour le conserver.

Qui reçoit quoi (jamais la personne qui fait l'action, seulement les comptes actifs qui ont un e-mail, la case « Me prévenir par e-mail » cochée et accès au dépôt) :
- **@mention** dans une demande, une PR, un commentaire ou un avis de revue : la personne mentionnée ;
- **commentaire ou réponse** sur une demande : son auteur, la personne assignée et ceux qui y ont déjà commenté ;
- **assignation** d'une demande : la personne assignée ;
- **commentaire, fusion, fermeture, réouverture, PR prête pour la revue** : l'auteur de la PR, les relecteurs demandés et ceux qui y ont commenté ;
- **revue demandée** : la personne, ou tous les membres de l'équipe ;
- **approbation ou modifications demandées** : l'auteur de la PR.

Les e-mails partent en arrière-plan (une page n'attend jamais le serveur de mail) et ceux d'une même demande ou PR se regroupent en un seul fil dans la messagerie. Les liens utilisent `PUBLIC_URL` (sinon la dernière adresse utilisée dans le navigateur) : règle-la si gitwebsyno est derrière le reverse proxy. Le résultat du dernier envoi est affiché sous le formulaire, et les erreurs dans les logs (« E-mail non envoyé : … »).

---

## 3. Organisations

Une organisation, c'est un dossier sous `/volume1/git` : `/volume1/git/novaos/app.git` est le dépôt `app` de l'organisation `novaos`, à l'adresse `http://IP_DU_NAS:8200/novaos/app`.

- **Créer** : Administration → Organisations → Nouvelle organisation. Si un dépôt de la racine porte déjà ce nom (ton dépôt `novaos` actuel), coche « le déplacer dans l'organisation » : il devient `novaos/novaos`.
- Un dossier qui contient des dépôts et ne correspond à aucun compte devient automatiquement une organisation.
- **Page de l'organisation** (`/novaos`) : description et dépôts, puis les onglets **Équipes**, **Membres** et **Paramètres**.
- **Paramètres** (propriétaires) : description, option « les membres en écriture peuvent créer des dépôts », renommage du dossier (les PR, équipes et droits suivent). La suppression est réservée aux administrateurs et n'est possible qu'une fois l'organisation vide.
- Les dépôts restés à la racine (`/volume1/git/outil.git`) fonctionnent comme avant. Seuls les administrateurs y ont accès, plus les personnes ou équipes ajoutées directement au dépôt.
- **Espaces personnels** : `/volume1/git/alice/…` appartient au compte `alice`, qui en est propriétaire.
- Un seul niveau : pas de sous-organisation.

L'accueil liste tes dépôts favoris, tes organisations, puis les dépôts hors organisation que tu peux voir. Une organisation n'est visible que de ses membres (directs, via une équipe, ou via un dépôt).

---

## 4. Rôles, équipes et accès aux dépôts

### Les six rôles (comme GitLab)
| Rôle | Ce qu'il permet |
|---|---|
| **Invité** | Voir les demandes et le tableau Kanban, créer des demandes, commenter, réagir. **Pas d'accès au code** (ni clone, ni PR, ni releases) |
| **Planificateur** | En plus : modifier, assigner, étiqueter, jalonner, fermer et rouvrir les demandes, déplacer les cartes du tableau |
| **Rapporteur** | En plus : voir et cloner le code, les commits, les PR, les releases et la CI. Pas de push |
| **Développeur** | En plus : pousser sur les branches non protégées, ouvrir, modifier, fermer et fusionner des PR, créer des releases |
| **Mainteneur** | En plus : paramètres du dépôt (accès, branches protégées, webhooks, modèles, clés de déploiement), sauf le rôle Propriétaire ; fusion et push sur les branches protégées réservées aux mainteneurs |
| **Propriétaire** | Tout : en plus, renommer, transférer, archiver, supprimer le dépôt, supprimer des demandes, donner le rôle Propriétaire. Sur une organisation : membres, équipes, création de dépôts |

Les anciens rôles ont été convertis automatiquement (version 2026.12.20.25) : **Lecture** et **Demandes** → **Rapporteur**, **Écriture** → **Développeur**, **Propriétaire** inchangé. Les jetons d'accès en écriture suivent le rôle de leur propriétaire ; ceux en lecture seule s'arrêtent au rôle Rapporteur.

Sur les branches protégées (**Paramètres → Branches**), « Qui peut fusionner » et « Qui peut pousser directement » proposent : développeurs, mainteneurs et propriétaires ; **mainteneurs et propriétaires** ; propriétaires seulement ; ou une équipe.

### Où donner un rôle
- **Sur toute l'organisation** : onglet **Membres** de l'organisation (un utilisateur), ou rôle d'une **équipe** « sur toute l'organisation ».
- **Sur un seul dépôt** : dépôt → **Paramètres → Accès**. On y ajoute **un utilisateur** ou **une équipe**, chacun avec son rôle. On y choisit parmi les **équipes globales** et, pour un dépôt d'organisation, les équipes de cette organisation. Le rôle (Invité à Propriétaire) se choisit équipe par équipe.
- **Depuis la fiche d'un utilisateur** : **Administration → Utilisateurs → (nom)**, section **Accès**. Chaque dépôt où il a un accès direct a un menu de rôle (le changement s'applique tout de suite) et un bouton **Retirer** ; **Donner accès** l'ajoute à un autre dépôt. Les accès venant d'une équipe y sont indiqués (« par l'équipe … ») mais se gèrent dans l'équipe. Chaque changement est noté dans le **Journal**.
- **Dans une équipe** : page de l'équipe → **Dépôts** (ajouter un dépôt avec un rôle ; administrateurs et propriétaires de l'organisation).

Quand plusieurs droits s'appliquent (membre de l'organisation, équipes, ajout direct), **c'est le plus élevé qui compte**. Un administrateur a tous les droits partout.

### Équipes
Une équipe est un groupe d'utilisateurs à qui l'on donne des droits d'un coup. Il en existe deux sortes :
- **Équipes globales**, indépendantes des organisations : menu **Équipes** en haut de page (`/-/teams`). Les administrateurs les créent (**Nouvelle équipe** : nom, description) et les suppriment. On les ajoute à n'importe quel dépôt.
- **Équipes d'organisation** : organisation → **Équipes → Nouvelle équipe**, avec en plus un rôle possible sur toute l'organisation (ou « Aucun » pour ne donner que les dépôts listés). Les propriétaires de l'organisation les gèrent.

Sur la page d'une équipe : membres (ajouter, retirer), dépôts et rôle par dépôt, modification, historique et suppression.

**Mainteneurs.** Sur la page de l'équipe, **Nommer mainteneur** à côté d'un membre. Un mainteneur gère l'équipe sans être administrateur : il ajoute et retire des membres, nomme d'autres mainteneurs, change le nom et la description. Il ne peut ni supprimer l'équipe ni lui donner des droits sur des dépôts (c'est le rôle des propriétaires des dépôts, dans Paramètres → Accès).

### Qui a accès à un dépôt
Dépôt → Paramètres → Accès → **Qui a accès** : chaque personne, son rôle effectif et d'où il vient (administrateur, dépôt personnel, membre de l'organisation, accès direct, équipe X…).

### Historique
Chaque changement de droits est enregistré avec son auteur et sa date : comptes créés, supprimés, désactivés, droits d'administrateur, membres et mainteneurs d'équipe, rôles d'organisation, accès aux dépôts, clés de déploiement, réglages des branches protégées.
- Dépôt → Paramètres → **Historique des accès** ;
- page d'une équipe → **Historique de l'équipe** (mainteneurs et gestionnaires) ;
- **Administration → Journal** : tout, les 500 derniers changements.

### Branches protégées et équipes
Dépôt → Paramètres → Branches :
- **Qui peut fusionner une PR dans une branche protégée** : tous les membres en écriture (par défaut), les propriétaires du dépôt seulement, ou **une équipe** précise.
- **Qui peut pousser directement sur une branche protégée** : personne (par défaut, pull request obligatoire), les propriétaires, ou **une équipe**. Vaut pour les pushes HTTPS et SSH (port 2222) de gitwebsyno. Les pushes par le SSH de DSM restent refusés.
- **Exiger une revue approuvée** : pour fusionner dans une branche protégée, il faut au moins une approbation et aucune demande de modifications en cours.
- **Exiger que la CI réussisse** : la fusion attend une CI ✓ sur le dernier commit de la branche source (voir la section CI).

---

## 5. Créer un dépôt
Bouton **＋ Nouveau dépôt** en haut de la page : propriétaire (ton espace personnel, une organisation, ou la racine pour un administrateur), nom, description, branche par défaut, et en option un README initial. gitwebsyno fait le `git init --bare`, installe les hooks et te donne le rôle de propriétaire.

Peuvent créer : les propriétaires d'une organisation (et ses membres en écriture si l'option est cochée), chaque utilisateur dans son espace personnel (si l'administrateur ne l'a pas désactivé), les administrateurs partout.

---

## 6. Cloner et pousser

Le bouton de clonage d'un dépôt propose plusieurs adresses (HTTPS, SSH, et SSH DSM pour les administrateurs). Le choix est mémorisé.

### En HTTPS (ou HTTP sur le réseau local)
```sh
git clone http://IP_DU_NAS:8200/novaos/app.git
```
git demande l'identifiant et le mot de passe gitwebsyno, ou un **jeton** à la place du mot de passe (conseillé). Sur Mac, le trousseau les mémorise. Les droits sont vérifiés à chaque clone et push : lecture pour cloner, écriture pour pousser. Après 10 échecs d'authentification en 10 minutes, une adresse est bloquée quelques minutes.

Pour un vrai HTTPS depuis l'extérieur, passe par le reverse proxy de DSM (Panneau de configuration → Portail de connexion → Avancé → Proxy inversé) vers `http://localhost:8200`, puis fixe `HTTP_CLONE_URL=https://git.mon-nas.example` et `SECURE_COOKIES=1`.

### Connecter git par le navigateur (comme `gh auth login`)
Plus besoin de taper un mot de passe ou de copier un jeton : au premier push, git ouvre le navigateur, tu autorises l'ordinateur sur gitwebsyno, et le jeton créé est rangé dans le trousseau. À faire une fois par ordinateur (macOS ou Linux, Python 3) ; les commandes exactes, avec l'adresse de ton NAS, sont dans **Mon compte → Connecter git par le navigateur** :
```sh
curl -fsSL https://git.mon-nas.example/-/tools/git-credential-gitwebsyno -o ~/.local/bin/git-credential-gitwebsyno
chmod +x ~/.local/bin/git-credential-gitwebsyno
~/.local/bin/git-credential-gitwebsyno setup https://git.mon-nas.example
```
- `setup` configure git pour ce serveur seulement : d'abord le trousseau (macOS : `osxkeychain`), puis la connexion par le navigateur.
- Au premier `git push`, `git pull` ou `git clone`, le terminal affiche un code (`ABCD-EFGH`) et ouvre **/-/device**. Connecte-toi si besoin (mot de passe, 2FA, clé d'accès), vérifie que le code est le même, puis **Autoriser**. git reçoit son jeton en quelques secondes.
- Le jeton (lecture et écriture, valable 1 an) apparaît dans **Mon compte → Jetons** sous le nom de l'ordinateur. Révoque-le pour couper l'accès : git effacera alors le jeton du trousseau et la connexion par le navigateur recommencera.
- `git-credential-gitwebsyno login https://…` se connecte tout de suite ; `logout` oublie le jeton du trousseau.
- Le code expire au bout de 15 minutes. Sur un autre appareil, ouvre simplement l'adresse affichée et saisis le code.

### En SSH, avec le serveur SSH de gitwebsyno
1. Ajoute ta clé publique dans **Mon compte → Clés SSH** (contenu de `~/.ssh/id_ed25519.pub`). Une clé ne peut appartenir qu'à un seul compte.
2. Clone :
   ```sh
   git clone ssh://git@mon-nas.example:2222/novaos/app.git
   ```
   Tout le monde se connecte avec l'utilisateur `git` : c'est la clé qui dit qui tu es. Test : `ssh -p 2222 git@mon-nas.example` répond « Bonjour theo ! … ».
3. Pratique, dans `~/.ssh/config` :
   ```
   Host gws
     HostName mon-nas.example
     Port 2222
     User git
   ```
   puis `git clone gws:novaos/app.git`.

Seules les commandes git passent (pas de shell ni de redirection de port).

### Clés de déploiement
Dépôt → Paramètres → **Clés de déploiement** : une clé SSH qui n'ouvre que ce dépôt, en lecture seule (par défaut) ou avec le push. Idéal pour un serveur ou une CI.

### En SSH DSM (comme avant)
`ssh://UTILISATEUR@IP_DU_NAS/volume1/git/novaos/app.git` reste valable pour les comptes DSM. Ce chemin passe par Git Server et non par gitwebsyno : les branches protégées et l'archivage s'appliquent, mais pas les rôles gitwebsyno.

### Gros fichiers : Git LFS
gitwebsyno sert de serveur Git LFS : les gros fichiers (vidéos, images sources, archives…) sont stockés à part et ne gonflent pas l'historique.

```sh
git lfs install                 # une fois par poste
git lfs track "*.psd" "*.mp4"   # dans le dépôt
git add .gitattributes
git add maquette.psd && git commit -m "Maquette" && git push
```

- Rien à régler côté serveur : le push envoie les fichiers suivis à gitwebsyno, en HTTPS (mêmes identifiants que git) comme en SSH par le serveur SSH de gitwebsyno. Lire suffit pour les télécharger, il faut pouvoir pousser pour en envoyer. Une clé de déploiement en lecture télécharge aussi les fichiers LFS.
- Dans l'interface, un fichier LFS porte le badge **LFS** et affiche sa vraie taille ; **Brut** et les aperçus d'images donnent son contenu.
- **Verrous** : `git lfs lock fichier.psd` réserve un fichier, `git lfs locks` liste les verrous, `git lfs unlock` le libère. Le contrôle est fait par git-lfs sur chaque poste : avec `git lfs track --lockable` et `git config lfs.locksverify true`, le fichier reste en lecture seule chez les autres et leur push est refusé s'ils l'ont modifié. Un mainteneur peut forcer le déverrouillage (`git lfs unlock --force`, ou Paramètres → **Git LFS**, qui montre aussi la place occupée).
- Les fichiers sont rangés dans le dossier du dépôt (`lfs/objects`), copiés dans les forks et dans les sauvegardes. Le SSH DSM (Git Server) ne sert pas LFS.
- Taille maximale d'un fichier : `MAX_PUSH_MB` (2 Go par défaut).

### Après un déplacement ou un renommage
```sh
git remote set-url origin ssh://git@mon-nas.example:2222/novaos/novaos.git
```

---

## 7. Les demandes (issues)
Onglet **Demandes** d'un dépôt : bugs, idées, tâches. Chaque demande a un numéro (`#1`, `#2`…), un titre, une description en Markdown, des commentaires, des étiquettes et une personne assignée.

- **Nouvelle demande** : titre, description, étiquettes séparées par des virgules (`bug, idée, urgent`), personne assignée (parmi celles qui ont au moins le rôle Planificateur ; un invité ne peut pas assigner).
- **Page d'une demande** (présentée comme sur GitHub) :
  - en haut, le titre et son numéro, le bouton **Modifier** (titre et description ; aussi accessible par le crayon à côté du titre et par **✎ Modifier** dans l'en-tête de la description), le bouton **Nouvelle demande**, puis l'état (Ouverte / Fermée), l'auteur et le nombre de commentaires ;
  - à gauche, la description (encadrée en bleu, comme chaque message de l'auteur de la demande), puis le fil : commentaires et événements (« X s'est assigné(e) la demande », « a changé les étiquettes », « a ajouté la demande au jalon v1.0 », « a fermé la demande »…), chacun avec son icône ;
  - en bas, **Ajouter un commentaire** : onglets **Écrire** / **Aperçu**, barre Markdown, puis les boutons **Fermer la demande** (ou **Rouvrir la demande**) et **Commenter**. Un texte saisi avant de cliquer sur Fermer est publié comme commentaire, puis la demande est fermée ;
  - à droite, une colonne : **Assignée à** (la roue dentée ouvre la liste ; lien **s'assigner** si personne n'est assigné), **Étiquettes**, **Jalon**, **Notifications**, **Participants**, puis **Copier le lien**, **Nouvelle demande** et, pour les propriétaires, **Supprimer la demande**. Sur un écran étroit, la colonne passe sous le fil.
- **Jalon** : un nom libre (`v1.0`, `Sprint 3`…), proposé parmi les jalons déjà utilisés dans le dépôt. Il s'affiche dans la liste ; un clic dessus ne montre que les demandes de ce jalon. Laisser vide pour retirer le jalon.
- **Notifications** : tu reçois les e-mails d'une demande si tu l'as ouverte, si tu y as écrit, si elle t'est assignée ou si tu y es mentionné. **S'abonner** permet de suivre une demande sans y participer ; **Se désabonner** coupe ces e-mails (une @mention ou une assignation te prévient quand même).
- **Participants** : l'auteur et toutes les personnes qui ont commenté.
- **Note privée** : case « Note privée » à la création. La demande (badge jaune **🔒 Privée**) n'est visible que par son auteur et par les **administrateurs** de gitwebsyno ; les propriétaires du dépôt et les autres membres ne la voient ni dans la liste, ni dans le compteur, ni par son adresse (page introuvable). Pas d'e-mail, pas d'@mention proposée, pas d'assignation. L'auteur (ou un administrateur) la modifie, la commente, la ferme et peut la **supprimer** lui-même ; cette suppression n'apparaît pas dans l'historique des accès. **Rendre publique** (colonne de droite, « Visibilité ») la montre à tous ceux qui ont accès au dépôt ; l'inverse n'est pas possible. Les numéros sont communs à toutes les demandes : les autres voient un trou dans la numérotation. La note n'est pas chiffrée : elle reste lisible dans la base SQLite sur le NAS.
- **Liste** : ouvertes ou fermées, filtre par texte, clic sur une étiquette ou un jalon pour ne voir que les demandes qui le portent.
- **Supprimer** (**Supprimer la demande**, en bas de la colonne de droite) : réservé aux propriétaires du dépôt. La suppression efface aussi les commentaires et reste inscrite dans l'historique des accès du dépôt.
- Dépôt archivé : les demandes restent visibles, en lecture seule.
- **Répondre** : bouton **↩ Répondre** dans l'en-tête de la description, de chaque commentaire et de chaque réponse (et en bas de chaque fil). Les réponses s'affichent en retrait, comme un fil. Répondre à une réponse ajoute au même fil et prépare `@auteur`. **Commenter** (en bas de page) ajoute un nouveau commentaire, hors fil.
- **Modifier un commentaire** : bouton **✎ Modifier** sur tes propres commentaires et réponses (quel que soit ton rôle). Le texte modifié porte la mention « (modifié) ». Seul l'auteur peut modifier un commentaire. La description de la demande se modifie avec le bouton **Modifier** en haut de page (rôle Planificateur ou plus).
- **Supprimer un commentaire** : bouton **🗑 Supprimer** (avec confirmation), visible par l'auteur du commentaire et par les administrateurs, et par personne d'autre. Un commentaire qui a des réponses est remplacé par « Commentaire supprimé… » pour garder le fil. La suppression du commentaire de quelqu'un d'autre par un administrateur est inscrite dans l'historique des accès du dépôt.

### Écrire : barre Markdown et @mentions
Toutes les zones de saisie (demandes, commentaires, réponses, pull requests) ont une barre d'icônes : titre, gras, italique, barré, citation, code, bloc de code, lien, liste à puces, liste numérotée, liste de tâches, séparateur, **tableau** (une grille permet de choisir le nombre de colonnes et de lignes), mention. Les onglets **Écrire** / **Aperçu**, à gauche de la barre, affichent le rendu avant d'envoyer ; on peut envoyer directement depuis l'aperçu. Raccourcis : Cmd/Ctrl+B (gras), Cmd/Ctrl+I (italique), Cmd/Ctrl+K (lien), Cmd/Ctrl+Entrée (envoyer).

Tape **@** : la liste s'affiche et se filtre au fil de la frappe. D'abord les **équipes** qui ont accès au dépôt (en violet), puis un séparateur, puis les **personnes**. Clic, ou flèches puis Entrée ou Tab, pour insérer ; Échap pour fermer. Dans le texte affiché, chaque `@pseudo` devient un lien vers son espace, et chaque `@équipe` (ou `@organisation/équipe`) un lien violet vers la page de l'équipe.

Mentionner une équipe envoie un e-mail à **tous ses membres** (s'ils ont une adresse et les notifications activées). Une demande peut aussi être **assignée à une équipe** qui a accès au dépôt (liste « Assignée à ») : tous ses membres sont alors prévenus. Quand l'assignation change ou est retirée, l'ancien assigné (la personne, ou chaque membre de l'équipe) reçoit aussi un e-mail.

| Action | Invité | Planificateur | Rapporteur, Développeur, Mainteneur | Propriétaire |
|---|---|---|---|---|
| Voir, créer, commenter | ✓ | ✓ | ✓ | ✓ |
| Modifier, assigner, étiqueter, jalon, fermer, rouvrir | | ✓ | ✓ | ✓ |
| Supprimer | | | | ✓ |

### Modèles de demande
**Nouvelle demande** propose d'abord de choisir un modèle (comme sur GitHub) : il pré-remplit le titre, la description et les étiquettes. **Ouvrir une demande vierge** passe outre.

- Sans réglage, deux modèles par défaut : **Signaler un bug** (étiquette `bug`, sections « Ce qui se passe », « Ce qui devrait se passer », « Pour reproduire »…) et **Proposer une évolution** (étiquette `évolution`).
- **Paramètres → Modèles** (mainteneurs et propriétaires) : ajoute tes modèles (nom, description courte, début du titre comme `[Bug] `, étiquettes, texte proposé), modifie-les ou supprime-les. Dès qu'un dépôt a ses propres modèles, ceux par défaut ne sont plus proposés. **Ne pas proposer les modèles par défaut** ouvre directement le formulaire vierge.
- Les fichiers `.github/ISSUE_TEMPLATE/*.md` (ou `.gitwebsyno/ISSUE_TEMPLATE/*.md`) de la branche par défaut sont aussi lus, avec leur en-tête habituel :

```
---
name: Question
about: Poser une question
title: "[Q] "
labels: question, aide
---
Votre question :
```

### Réactions
Sous la description et sous chaque commentaire, le bouton **☺⁺** ajoute une réaction : 👍 👎 😄 🎉 😕 ❤️ 🚀 👀. Un clic sur une réaction existante l'ajoute ou la retire ; le survol montre qui a réagi. Il suffit du rôle Invité. Les réactions n'envoient pas d'e-mail.

### Tableau Kanban
Onglet **Tableau Kanban** du dépôt, à droite de **Demandes** (ou bouton **▦ Tableau Kanban** dans la liste des demandes ; adresse `…/-/board`). Trois colonnes :

| Colonne | Demandes |
|---|---|
| **À faire** | ouvertes, pas encore commencées |
| **En cours** | ouvertes, marquées en cours |
| **Fait** | fermées (les 50 dernières) |

- **Glisse une carte** d'une colonne à l'autre, ou utilise ses flèches **←** **→** (pratique sur téléphone). Vers **Fait**, la demande est fermée ; depuis **Fait**, elle est rouverte. Chaque déplacement apparaît dans le fil de la demande (« a déplacé la demande dans « En cours » »).
- Les filtres par étiquette ou par jalon de la liste s'appliquent aussi au tableau.
- Déplacer une carte demande le rôle Planificateur (ou plus), comme fermer une demande. Avec le rôle Invité, le tableau est en lecture seule.
- Une demande fermée par un commit (`Fixes #12`) passe toute seule dans **Fait**.

### Sous-tâches
L'encadré **Sous-tâches**, sous la description d'une demande, découpe un gros travail. Une sous-tâche est une demande comme les autres, avec son numéro, sa personne assignée et ses étiquettes.

- **Ajouter** crée une demande à partir d'un titre ; **Rattacher** prend une demande existante du dépôt par son numéro ; **Détacher** la rend indépendante.
- L'encadré, la liste des demandes et le tableau montrent l'avancement (`☑ 2/5`). Fermer toutes les sous-tâches ne ferme pas la demande parente, et inversement.
- Une sous-tâche peut avoir ses propres sous-tâches, mais une seule demande parente. Si la parente est supprimée, ses sous-tâches restent, sans parente.
- Une note privée n'a ni sous-tâche ni parente.
- Il faut le rôle Planificateur (ou plus) pour les modifier.

### Suivi du temps
Colonne de droite d'une demande, rubrique **Temps** :

- la roue dentée enregistre une **estimation** (la laisser vide pour la retirer) ;
- **Ajouter du temps** note une durée, un jour et une note facultative. Écris `1h30`, `45m`, `1,5h` ou `2j` (une journée compte 8 h, une semaine `sem` 5 jours) ;
- le total compare le temps passé à l'estimation, puis ajoute celui des sous-tâches ;
- **Saisies** liste le détail. Chacun peut supprimer ses propres saisies, un administrateur toutes.

Le bouton **⏱ Temps passé** de la liste des demandes (`…/-/time`) donne les totaux par personne et par demande sur une période, le mois en cours par défaut. Saisir du temps demande le rôle Planificateur ; toute personne qui voit les demandes voit aussi les temps.

### Fermer une demande depuis un commit
Écris le numéro de la demande dans le message de commit, précédé d'un mot-clé :

```
git commit -m "Corrige l'affichage du menu (fixes #12)"
git commit -m "Nouveau formulaire, closes #3, #4"
```

- Mots-clés reconnus (majuscules ou non) : `fix`, `fixes`, `fixed`, `close`, `closes`, `closed`, `resolve`, `resolves`, `resolved`, `corrige`, `ferme`, `résout`, `résolu`. Plusieurs numéros : `fixes #3, #4` ou `fixes #3 et #4`.
- La demande est **fermée quand le commit arrive sur la branche par défaut** (push direct, ou fusion d'une PR). Son fil indique « a fermé la demande avec le commit … », avec un lien vers le commit, et les personnes qui suivent la demande reçoivent l'e-mail habituel.
- Sur une autre branche, la demande reçoit seulement une mention (« a mentionné cette demande dans le commit … ») ; elle sera fermée à la fusion.
- Un simple `#12` sans mot-clé ajoute aussi cette mention.
- Le titre et la description d'une PR fonctionnent de la même façon : `Fixes #12` dans la description ferme la demande quand la PR est fusionnée dans la branche par défaut.

### Créer ou assigner une demande au push
```
git push -o issue.title="Vérifier les traductions" -o issue.assignee=marie -o issue.labels=doc origin main
git push -o issue=12 -o issue.assignee=marie origin ma-branche
```

| Option | Effet |
|---|---|
| `issue.title=…` | crée une demande avec ce titre |
| `issue.description=…` | sa description (`\n` pour un retour à la ligne) ; sur une demande existante, ajoute un commentaire |
| `issue.labels=bug,urgent` | ses étiquettes |
| `issue.assignee=pseudo` | l'assigne (une personne qui a au moins le rôle Planificateur) |
| `issue.milestone=v1.0` | son jalon |
| `issue=12` | agit sur la demande #12 au lieu d'en créer une |

Il faut le rôle Planificateur (ou plus) sur le dépôt. Le résultat s'affiche dans le terminal (`Demande #5 créée : http://…`). Les options `pr.…` et `issue.…` peuvent être combinées dans le même push.

### Discussions
Onglet **Discussions** : questions, idées, annonces, tout ce qui n'est pas une tâche à fermer. Elles ont leur propre numérotation et suivent les droits du dépôt : toute personne qui y a accès, même Invité, les voit et peut y écrire.

- **Catégories** : Général, Idées, Questions et réponses, Annonces (publiées par les mainteneurs), Présentations. La colonne de gauche filtre par catégorie ; les onglets montrent les discussions ouvertes, fermées, ou les questions **sans réponse**.
- **Réponse choisie** : dans **Questions et réponses**, l'auteur de la question (ou un Planificateur) clique sur **✓ Choisir comme réponse** sous un commentaire. La question porte alors la mention **✓ Répondue**, avec un lien direct vers la réponse, dont l'auteur est prévenu.
- Fil de réponses, réactions, @mentions, modification et suppression d'un commentaire, **S'abonner** : comme pour les demandes. Les notifications arrivent dans la cloche et par e-mail.
- **Verrouiller** : seuls les Planificateurs et plus peuvent encore écrire. **Épingler** : la discussion reste en haut de la liste.
- La recherche a un onglet **Discussions**.
- **Désactiver** : **Paramètres → Général → Discussions**. L'onglet et les pages disparaissent, rien n'est effacé.

| Action | Invité | Planificateur, Rapporteur, Développeur | Mainteneur | Propriétaire |
|---|---|---|---|---|
| Voir, ouvrir, répondre, réagir | ✓ | ✓ | ✓ | ✓ |
| Modifier, fermer, choisir la réponse | les siennes | ✓ | ✓ | ✓ |
| Verrouiller | | ✓ | ✓ | ✓ |
| Publier une annonce, épingler | | | ✓ | ✓ |
| Supprimer | | | | ✓ |

---

## 8. Le cycle d'une pull request

```
git switch -c ma-branche   →  commits  →  git push (avec ou sans -o)  →  PR
     →  relecture / commentaires  →  nouveaux push si besoin  →  Fusionner
```

### Créer une PR au push (le plus rapide)
```sh
git switch -c feature/login
# … commits …
git push -o pr.title="Écran de login" origin feature/login
```
Réponse dans le terminal :
```
remote: gitwebsyno
remote:   PR #3 créée (feature/login → main) : http://IP_DU_NAS:8200/novaos/app/-/pull/3
```
Ça marche en HTTPS, en SSH gitwebsyno et en SSH DSM. La PR porte le nom de ton compte (ou du compte DSM associé, voir section 2).

Options disponibles, cumulables :
| Option | Effet |
|---|---|
| `-o pr` | Crée la PR, avec pour titre le message du dernier commit |
| `-o pr.title="…"` | Titre |
| `-o pr.target=develop` | Branche cible (par défaut, la branche par défaut du dépôt) |
| `-o pr.description="Ligne 1\nLigne 2"` | Description en Markdown. `\n` marque un retour à la ligne |
| `-o pr.template="…"` | Remplit la description (et le titre, s'il n'est pas donné) avec ce modèle de pull request |
| `-o pr.draft` | Crée la PR en brouillon |

> Les options ne sont lues que si le push envoie de nouveaux commits. Si git répond « Everything up-to-date », aucun hook ne s'exécute : crée alors la PR depuis le navigateur.

Astuce : un alias pour aller plus vite.
```sh
git config --global alias.pr '!f() { git push -u -o pr.title="$1" origin HEAD; }; f'
git pr "Mon titre"
```

### Créer une PR depuis le navigateur
- Dépôt → onglet **Pull requests** → **Nouvelle pull request** (rôle écriture). Choisis la **cible** et la **source**, vérifie le diff, puis saisis le titre et la description et coche éventuellement Brouillon.
- Ou clique sur le bandeau jaune « La branche X a été poussée… → Ouvrir une pull request ».
- Ou suis le lien affiché par un `git push` simple.

### Modèles de pull request
Un modèle pré-remplit la description d'une nouvelle pull request (par exemple : ce qui change, comment tester). Sans modèle, la description vient des commits, comme avant.

- **Paramètres → Modèles → Modèles de pull request** (mainteneurs et propriétaires) : nom, description courte, début du titre et texte proposé. Le début du titre s'ajoute devant le titre tiré des commits.
- Les fichiers de la branche par défaut sont aussi lus, comme sur GitHub : `PULL_REQUEST_TEMPLATE.md` et le dossier `PULL_REQUEST_TEMPLATE/*.md`, dans `.gitwebsyno/`, `.github/`, `docs/` ou à la racine (le premier emplacement qui en contient). L'en-tête `name:`, `about:`, `title:` est facultatif.
- Le premier modèle est appliqué d'office ; un menu au-dessus du titre permet d'en prendre un autre ou **Sans modèle**. Change de modèle avant d'écrire : la page est rechargée.
- `{commits}` dans le texte est remplacé par la description tirée des commits (le message du commit, ou la liste s'il y en a plusieurs).
- Au push : `git push -o pr.template="Nom du modèle"`. Sans cette option, aucun modèle n'est appliqué. Une PR proposée depuis un fork utilise les modèles du dépôt d'origine.

### Mettre à jour, relire, commenter
- Pousser de nouveaux commits sur la branche source met la PR à jour. Le diff se recalcule à chaque affichage.
- Page d'une PR : **Conversation**, **Commits**, **Fichiers modifiés** (unifié ou côte à côte).
- Tout rapporteur (ou plus) peut commenter. L'auteur de la PR et les développeurs peuvent la **modifier**, la **fermer**, la **rouvrir** ou la passer en brouillon.

### Commenter une ligne et suggérer une modification
- Onglet **Fichiers modifiés** (vue unifiée) : survole une ligne, clique le **+** bleu, écris ton commentaire, **Commenter**. Le commentaire s'affiche sous la ligne, et dans la **Conversation** avec le fichier, le numéro et le code de la ligne. Il prévient par e-mail les participants de la PR.
- **Suggérer une modification** (lignes ajoutées ou inchangées) insère un bloc :
  ````
  ```suggestion
  nouveau texte de la ligne
  ```
  ````
  Il s'affiche comme un mini-diff « avant / après ». **Appliquer la suggestion** fait le commit sur la branche source, au nom de la personne qui applique, avec l'auteur de la suggestion en `Co-authored-by` (rôle Développeur ; branche source non protégée, ou push direct autorisé). La suggestion peut tenir sur plusieurs lignes : elles remplacent la ligne commentée.
- Après de nouveaux commits, un commentaire reste sous sa ligne tant qu'elle a le même numéro et le même texte ; sinon il n'apparaît plus que dans la Conversation, marqué **ancienne version**.
- **Marquer comme résolu** replie le commentaire (l'auteur de la PR, celui du commentaire, ou un développeur). Une suggestion appliquée est résolue d'office.

### Demander une revue (à une personne ou à une équipe)
Encadré **Revues** de la PR : un membre en écriture choisit un relecteur (une personne qui a accès au dépôt, ou **une équipe**) puis **Demander une revue**. Toute personne qui a accès au dépôt, sauf l'auteur, peut ensuite **Approuver** ou **Demander des modifications**, avec un commentaire facultatif. Quand c'est un membre de l'équipe demandée qui répond, son avis vaut pour l'équipe. L'état de chaque demande (en attente, approuvée, modifications demandées) s'affiche dans l'encadré et dans la conversation. Si le dépôt exige une revue approuvée, le bouton Fusionner n'apparaît qu'une fois la PR approuvée.

### CODEOWNERS : relecteurs automatiques
Un fichier `CODEOWNERS` sur la branche cible (à la racine, ou dans `.github/`, `.gitlab/`, `docs/` ou `.gitwebsyno/`) désigne les propriétaires du code, comme sur GitHub :
```
# motif            propriétaires
*                  @theo
/docs/             @documentation        # équipe globale (ou @organisation/équipe)
*.py               @alice bob@exemple.fr # pseudo ou e-mail d'un compte
```
- La **dernière** règle qui correspond à un fichier l'emporte. Les motifs suivent `.gitignore` : `*`, `**`, `/` en tête = depuis la racine, `/` en fin = un dossier.
- À l'ouverture d'une PR (hors brouillon), quand elle passe « prête », et à chaque push, les propriétaires des fichiers modifiés reçoivent une **demande de revue** (badge **CODEOWNERS**, e-mail). L'auteur de la PR n'est jamais sollicité.
- **Paramètres → Branches** : « Exiger l'approbation d'un propriétaire du code » bloque la fusion dans une branche protégée tant qu'aucun propriétaire concerné (une personne citée, ou un membre d'une équipe citée) n'a approuvé.

### Fusionner
Rôle écriture requis (et, pour une branche protégée, la règle « Qui peut fusionner » du dépôt, plus une revue approuvée si le dépôt l'exige).
| Méthode | Résultat sur la cible |
|---|---|
| Commit de fusion | Un commit « Fusion de la PR #n » avec deux parents, qui garde tout l'historique |
| Squash | Un seul commit « Titre (#n) » qui liste les commits fusionnés |
| Rebase | Les commits de la PR sont rejoués un par un au-dessus de la cible (historique linéaire, sans commit de fusion). Les auteurs sont gardés ; en cas de conflit, la fusion est refusée |
| Avance rapide | La cible avance jusqu'à la source, sans commit de fusion. Proposée seulement si c'est possible |

Le commit de fusion porte ton nom complet et ton e-mail (Mon compte). La case **Supprimer la branche source** est cochée par défaut (voir **Branches fusionnées** plus bas). Ensuite, sur le Mac :
```sh
git switch main && git pull
git branch -d feature/login
git fetch --prune
```

### Branches fusionnées
- **Paramètres → Branches → Supprimer la branche source après la fusion d'une PR** : règle la case de la page de la PR (on peut toujours la changer pour une fusion) et vaut pour une fusion par l'API qui ne précise pas `delete_branch`. Tant que ces réglages n'ont jamais été enregistrés, la case est cochée et l'API garde la branche.
- **Branches → Branches fusionnées** (rôle Développeur) : la liste des branches dont tout le contenu est déjà dans la branche par défaut, PR en squash ou rebase comprises. Décoche celles à garder, puis **Supprimer les branches cochées**.
- Ne sont jamais proposées : la branche par défaut, les branches protégées, celle du site statique, celles d'une PR ouverte et celles qui ont reçu des commits après leur fusion. Un squash fait hors de gitwebsyno n'est pas reconnu : sa branche reste.
- L'**Historique des accès** garde le nom et le commit de chaque branche supprimée : `git push origin COMMIT:refs/heads/NOM` depuis un clone qui a encore ce commit la recrée.
- Sur un **miroir entrant**, la suppression est désactivée : la branche reviendrait à la synchronisation suivante. Supprime-la sur l'autre serveur.

### File de fusion
Deux PR peuvent réussir la CI chacune de leur côté et casser la branche une fois fusionnées toutes les deux. La file de fusion l'évite : elle teste chaque PR **telle qu'elle sera une fois fusionnée**, puis la fusionne toute seule si la CI réussit.

1. Active-la : **Paramètres → Branches → File de fusion**. La CI du dépôt doit être active.
2. Dans la PR, le bouton **Fusionner** devient **Mettre dans la file de fusion** (rôle Développeur, et les règles de la branche protégée ; la CI de la branche source n'a pas besoin d'être finie).
3. Suis l'avancement dans la PR, ou sur la page **File de fusion** (bouton de la liste des PR).

- Il y a une file par branche cible. Chaque PR est testée avec celles placées devant elle, jusqu'à trois à la fois, et elles sont fusionnées dans l'ordre. Le commit testé est exactement celui qui arrive sur la branche.
- La PR **sort de la file**, avec la raison dans sa conversation et une notification, si la CI échoue ou est annulée, s'il y a un conflit avec la cible, si sa branche reçoit un nouveau push, si elle repasse en brouillon, ou si les règles de fusion ne sont plus remplies. Les suivantes sont alors retestées sans elle.
- Un push direct sur la branche cible fait aussi retester la file.
- **Retirer de la file** : l'auteur de la PR ou un développeur. **Fusionner sans attendre** (mainteneurs et propriétaires) contourne la file, par exemple quand l'exécuteur est arrêté ; les règles de la branche protégée restent valables.
- Dans une tâche de CI, `GWS_BRANCH` vaut `merge-queue/<cible>/pr-<n>` pour ces essais, et les variables secrètes ne sont pas données.
- Sur un dépôt recopié par un miroir entrant, toute fusion faite ici est écrasée à la synchronisation suivante : fusionne sur le serveur d'origine.

### Conflits
La boîte de fusion liste les fichiers en conflit. Résous-les en local :
```sh
git switch feature/login
git pull
git merge origin/main
# corriger les fichiers, puis
git add … && git commit
git push                           # la PR se met à jour et redevient fusionnable
```

### Fusions faites hors de gitwebsyno
- Si tu fusionnes en local puis pousses la cible, la PR passe toute seule à **Fusionnée**.
- Si tu supprimes la branche source (`git push origin --delete feature/login`), la PR est **fermée**.

---

## 9. Paramètres d'un dépôt
Dépôt → onglet **Paramètres** (mainteneurs et propriétaires). Le menu de gauche a une page par rubrique :

- **Général** : nom, description, branche par défaut, wiki, discussions, et la **zone danger** (transférer, archiver, supprimer). Le nom et la zone danger sont réservés aux propriétaires ;
- **Droits** : accès, historique des accès ;
- **Code et automatisation** : branches, modèles, CI, exécuteurs de CI (administrateurs), webhooks, miroirs, import GitHub, Git LFS, pages statiques, hooks Git ;
- **Sécurité** : clés de déploiement, variables secrètes de la CI, alertes sur les dépendances, détection de secrets (administrateurs).

Chaque rubrique a son adresse, par exemple `/mon-depot/-/settings/mirrors`. Les anciens liens (`/-/settings#mirrors`) mènent à la bonne page.

| Réglage | Effet |
|---|---|
| Description | Texte affiché sur les cartes du dépôt |
| Renommer | Change le nom dans la même organisation. Les PR, droits et clés suivent |
| Branche par défaut | Branche affichée à l'ouverture du dépôt et visée par les nouvelles PR (page **Général**) |
| Branches | Branches protégées (`main, release/*` : on passe par une PR), qui peut y fusionner, qui peut y pousser directement, revue approuvée exigée, file de fusion, interdiction des force-push, suppression de la branche source après une fusion |
| Accès | Utilisateurs et équipes ajoutés directement au dépôt, avec leur rôle |
| Qui a accès | Rôle effectif de chaque personne et d'où il vient |
| Historique des accès | Qui a donné ou retiré quels droits sur ce dépôt, et quand |
| Clés de déploiement | Clés SSH limitées à ce dépôt (lecture seule ou push) |
| Modèles | Modèles proposés à la création d'une demande (voir Les demandes) ou d'une pull request (voir Le cycle d'une pull request) |
| Miroirs | Copie automatique vers un autre serveur (GitHub…) ou depuis un autre serveur (voir Miroirs) |
| Import GitHub | Copie les demandes et les PR d'un dépôt GitHub (propriétaires ; voir Miroirs) |
| Webhooks | Messages vers Slack, Discord ou une URL (voir la section Webhooks) |
| Wiki | Activer ou désactiver le wiki (les pages sont conservées) |
| Discussions | Activer ou désactiver les discussions (elles sont conservées) |
| Détection de secrets | Chercher les secrets déjà présents dans l'historique (administrateurs ; voir Les hooks) |
| Alertes sur les dépendances | Signaler les dépendances qui ont une faille connue ; envoie leur nom et leur version à OSV (voir Les hooks) |
| Hooks Git | État des hooks, bouton pour (ré)installer |
| Transférer | Déplace le dépôt vers une autre organisation, ton espace personnel ou la racine (admin). Les équipes de l'ancienne organisation perdent leur accès (les équipes globales le gardent) |
| Archiver | Refuse tous les push et désactive la fusion |
| Supprimer | Tape le nom complet du dépôt pour confirmer. Le dépôt part dans `/volume1/git/#recycle/gitwebsyno/` |

Message reçu en poussant sur une branche protégée :
```
remote: gitwebsyno : la branche main est protégée. Poussez une autre branche et ouvrez une pull request.
 ! [remote rejected] main -> main (pre-receive hook declined)
```

---

## 10. Les hooks
Chaque dépôt reçoit deux fichiers :
- `hooks/pre-receive` : branches protégées et dépôt archivé (il lit la config du dépôt : cela fonctionne même si gitwebsyno est arrêté), puis détection de secrets (voir plus bas).
- `hooks/post-receive` : création et mise à jour des PR. Il appelle gitwebsyno avec `curl` et sa clé (`data/hook-secret`). Si gitwebsyno ne répond pas, le push réussit quand même.

Si un hook existait déjà, il est renommé en `*.local` et reste exécuté.

Pour réinstaller les hooks, sur le NAS :
```sh
cd /volume1/Documents/docker/gitwebsyno
sudo sh install-hooks.sh                # tous les dépôts
sudo sh install-hooks.sh novaos/app     # un seul dépôt
```
`sudo` est nécessaire pour lire `data/hook-secret` (le script cherche `data/` à côté de lui ; ailleurs, utilise l'interface). Si gitwebsyno n'écoute pas sur `http://127.0.0.1:8200` (VM), précise l'adresse : `sudo GWS_URL=http://IP_DE_LA_VM:8200 sh install-hooks.sh`. Tu peux aussi passer par Paramètres → Hooks Git → Réinstaller.

### Détection de secrets
Chaque push est analysé par le hook `pre-receive`, **avant** que git enregistre les commits dans le dépôt. Les lignes ajoutées par chaque nouveau commit sont lues : un secret ajouté puis effacé dans le commit suivant est donc trouvé aussi. Les fichiers et les pages de wiki enregistrés depuis le navigateur, et les suggestions appliquées, passent par le même contrôle.

| Résultat | Cas |
|---|---|
| **Refusé** | Clés privées (SSH, TLS, PGP) ; jetons GitHub, GitLab, AWS, Slack, Stripe, Anthropic, OpenAI, npm, PyPI et gitwebsyno (`gws_…`) ; mot de passe dans une URL (`postgres://theo:…@nas/db`) ; mot de passe ou clé d'aspect aléatoire dans un fichier de configuration (`.env`, `docker-compose.yml`, `.ini`, `.json`…) |
| **Avertissement** | Cas douteux : `password = "soleil"`, valeur aléatoire dans du code, fichiers d'exemple (`.env.example`) ou de tests, URL vers `localhost` |
| **Rien** | Valeurs vides, `changeme`, `xxxx`, `<mot de passe>`, `${DB_PASS}`, `os.environ["DB_PASS"]` |

```
remote:   Push refusé : secret détecté
remote:     config.py:12  jeton GitHub (ghp_…x9Qz)  [commit a1b2c3d]
```

- **Corriger** : retire le secret du commit (`git commit --amend`, ou `git rebase -i` s'il est plus ancien), puis repousse.
- **Fausse alerte, une fois** : `git push -o secret.allow origin ma-branche`, ou la case « Fausse alerte » dans l'éditeur. L'exception est notée dans le journal. Utile aussi pour importer un dépôt existant dont l'historique contient déjà des secrets.
- **Fausse alerte, toujours** : un fichier `.gitwebsyno-secrets` à la racine du dépôt, avec un motif par ligne : `tests/` (tout un dossier), `*.pem` (un nom de fichier), `docs/*.md` (un chemin).
- **Secrets déjà présents** : **Paramètres → Détection de secrets → Analyser l'historique** (administrateurs seulement). La liste montre le fichier, le commit et l'auteur ; le secret n'y est jamais écrit en entier. Un secret trouvé là doit être **révoqué** : l'effacer du dépôt ne suffit pas.
- **Limites** : un mot de passe simple sans contexte, comme `connect("theo", "soleil")`, passe inaperçu. Les fichiers binaires ou de plus de 20 Mo, Git LFS, les paquets, les miroirs entrants et les textes des demandes et des PR ne sont pas analysés. Si gitwebsyno est arrêté, si `curl` manque sur le NAS (push DSM) ou si l'analyse dépasse 100 secondes, le push passe avec un avertissement.

### Alertes sur les dépendances vulnérables
gitwebsyno peut comparer les dépendances d'un dépôt à [OSV](https://osv.dev), la base publique de failles de Google. **C'est désactivé par défaut** : **Paramètres → Alertes sur les dépendances** (Mainteneur) l'active pour un dépôt.

> **Ce qui sort du serveur** : le nom et la version de chaque dépendance, envoyés à `api.osv.dev`, même pour un dépôt privé. Les noms de tes paquets internes partent aussi s'ils figurent dans les fichiers lus. Le code, le nom du dépôt et les comptes ne sont pas envoyés. Pour couper la fonction sur tout le serveur : `OSV_URL=` (vide) dans `docker-compose.yml`.

- **Où** : onglet **Dépendances** du dépôt, à partir du rôle Développeur. Une ligne par faille : gravité, numéro CVE, version corrigée ; en tête de chaque paquet, la version à installer.
- **Quand** : dès l'activation, dans la minute qui suit un changement des fichiers de dépendances sur la branche par défaut, puis une fois par jour pour les failles publiées depuis. **Analyser maintenant** relance tout de suite.
- **Prévenir** : les mainteneurs et les propriétaires reçoivent une notification (la cloche) quand de nouvelles failles apparaissent. Pas d'e-mail.
- **Ignorer** une alerte demande une raison (code non utilisé, risque accepté, fausse alerte) ; elle reste dans **Alertes ignorées**, où on peut la rétablir. C'est noté dans l'historique du dépôt.
- **Fichiers lus** : `requirements*.txt`, `poetry.lock`, `uv.lock`, `pdm.lock`, `Pipfile.lock` (Python) ; `package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml` (JavaScript) ; `go.mod` ; `Cargo.lock` (Rust) ; `composer.lock` (PHP) ; `Gemfile.lock` (Ruby) ; `gradle.lockfile` (Java) ; `packages.lock.json` (.NET). Les dossiers `node_modules` et `vendor` sont ignorés.
- **Limites** : seules les versions exactes sont vérifiées. `flask>=2` ou un `package.json` sans fichier de verrouillage ne le sont pas, et la page le signale. `pom.xml` n'est pas lu. Les paquets venant d'un dossier local ou d'un dépôt git sont laissés de côté.

---

## 11. API (scripts)
Authentification par jeton (Mon compte → Jetons d'accès) :
```sh
# Créer une PR (jeton avec écriture)
curl -u theo:gws_xxxxx -H "X-Gitwebsyno: cli" -d repo=novaos/app -d source=feature/login -d target=main \
     --data-urlencode "title=Écran de login" http://IP_DU_NAS:8200/api/pr
# → {"number": 3, "created": true, "url": "http://…/novaos/app/-/pull/3"}

# Lister les PR (state = open | closed | all)
curl -u theo:gws_xxxxx "http://IP_DU_NAS:8200/api/prs?repo=novaos/app&state=open"
```
L'en-tête `X-Gitwebsyno` est obligatoire pour les requêtes POST. Sans authentification, l'API répond 401.


### API REST v1
Une API JSON complète, documentée dans gitwebsyno sur **/-/api** (lien **Documentation de l'API** dans Mon compte → Jetons), avec sa description OpenAPI 3 sur `/api/v1/openapi.json`. Elle donne accès aux dépôts, branches, tags, commits, fichiers, demandes, pull requests (création, commentaire, fusion), releases et forks.
```sh
curl -H "Authorization: Bearer gws_xxxxx" http://IP_DU_NAS:8200/api/v1/repos
curl -H "Authorization: Bearer gws_xxxxx" "http://IP_DU_NAS:8200/api/v1/repos/novaos/app/issues?state=all"
curl -H "Authorization: Bearer gws_xxxxx" -H "Content-Type: application/json" \
     -d '{"title": "Bug", "labels": ["bug"]}' http://IP_DU_NAS:8200/api/v1/repos/novaos/app/issues
curl -H "Authorization: Bearer gws_xxxxx" -d method=squash http://IP_DU_NAS:8200/api/v1/repos/novaos/app/pulls/12/merge
```
- Les droits sont ceux du compte, dépôt par dépôt. Un jeton en lecture seule ne permet que les `GET`.
- Les écritures passent par les mêmes règles que l'interface : branches protégées, revue exigée, CI, notifications, webhooks.
- Erreurs : code HTTP et `{"message": "…"}`.

---

## 12. Recherche
Champ **Rechercher…** en haut de chaque page (tous les dépôts que tu peux voir), et champ **Rechercher dans ce dépôt** dans l'en-tête d'un dépôt. Cinq onglets :

- **Code** : contenu et noms des fichiers de la **branche par défaut** (sans tenir compte des majuscules). Chaque fichier montre jusqu'à trois lignes trouvées ; un clic sur un numéro ouvre le fichier à cette ligne.
- **Demandes** : titre, description et commentaires. Les notes privées n'apparaissent que pour leur auteur et les administrateurs.
- **Pull requests** : titre, description, nom de branche et commentaires.
- **Discussions** : titre, texte et commentaires.
- **Commits** : messages de commit de toutes les branches.

Le texte cherché est surligné. Au plus 100 résultats par onglet ; précise la recherche si la liste indique « premiers seulement ».

---

## 13. Releases
Onglet **Releases** d'un dépôt (et lien « N releases » au-dessus du code). Une release ajoute à un tag un **titre**, des **notes de version** en Markdown et des **archives** du code.

- **Nouvelle release** (rôle Développeur) : choisis un tag existant, ou tape un nouveau nom (`v1.2.0`) et la branche à marquer ; le tag annoté est alors créé par gitwebsyno, à ton nom.
- **Notes générées** : laisse les notes vides et gitwebsyno les écrit pour toi, à partir des pull requests fusionnées et des commits depuis le tag précédent. Tu peux les modifier ensuite (**✎ Modifier**).
- **Préversion** : case à cocher pour une bêta ou une release candidate. La release la plus récente qui n'est pas une préversion porte le badge **Dernière version**.
- **Fichiers** : chaque release propose le **code source** en `zip` et en `tar.gz`, produit à la demande par `git archive` (dossier `depot-1.2.0/`). Les tags sans release sont listés plus bas, avec les mêmes archives et un bouton **Créer une release**.
- **Comparer avec v1.1.0** ouvre la comparaison avec le tag précédent.
- **Supprimer** retire la release mais garde le tag.
- L'archive de n'importe quelle branche ou commit : `…/-/archive?ref=main&format=zip`.

---

## 14. Webhooks
**Paramètres → Webhooks** d'un dépôt (mainteneurs et propriétaires) : gitwebsyno envoie un message à **Slack**, **Discord** ou à l'adresse de ton choix quand il se passe quelque chose dans le dépôt.

1. Crée l'adresse de réception : dans Slack, une application avec « Incoming Webhooks » (`https://hooks.slack.com/services/…`) ; dans Discord, Paramètres du salon → Intégrations → Webhooks → **Copier l'URL**.
2. Dans gitwebsyno, colle l'URL, choisis le **format** (Slack, Discord ou JSON générique), la **langue des messages** et les **événements**, puis **Ajouter le webhook**.
3. Clique sur **Tester** : le résultat (`200`, `HTTP 404`, `erreur : …`) s'affiche à côté du webhook, comme celui du dernier envoi.

| Événement | Messages |
|---|---|
| **Push** | « theo a poussé 3 commits sur main », avec les derniers commits |
| **Demandes** | ouverte, fermée (y compris par un commit `Fixes #12`), rouverte, commentée, assignée. Jamais les notes privées. |
| **Pull requests** | ouverte, fusionnée, fermée, rouverte, commentée, approuvée, modifications demandées, prête pour la revue |
| **Releases** | release publiée |

- **Format JSON** : corps `{"event", "action", "repository", "sender", "text", "url", …}` (plus `commits` pour un push, `number`, `title`, `state` pour une demande ou une PR, `tag` pour une release) et en-tête `X-Gitwebsyno-Event`. Avec un **secret**, l'en-tête `X-Gitwebsyno-Signature-256: sha256=…` contient la signature HMAC-SHA256 du corps, comme chez GitHub.
- Les envois partent en arrière-plan (délai maximal de 10 secondes) : un service lent ou injoignable ne ralentit ni les push ni les pages.
- **Désactiver** suspend un webhook sans le supprimer. L'ajout et la suppression sont inscrits dans l'historique des accès du dépôt.
- Les liens des messages utilisent l'adresse publique de gitwebsyno (`PUBLIC_URL`, sinon la dernière adresse vue dans le navigateur).

---

## 15. CI
À chaque push, gitwebsyno peut lancer des tâches (compiler, tester…) et afficher **✓** ou **✗** à côté des commits, des branches et dans les pull requests. Les tâches légères tournent sur le NAS, les autres sur ton Mac ou un PC Linux, par un **exécuteur**.

La même aide, en plus court, est dans l'interface : lien **Aide de la CI** de l'onglet CI et des paramètres (`/-/help/ci`).

1. Un **administrateur** active la CI du dépôt : **Paramètres → CI**, avec le délai maximal d'une tâche (10 minutes par défaut, 720 au plus) et la durée de garde des fichiers produits (30 jours par défaut).
2. Ajoute au dépôt un fichier `.gitwebsyno/ci.ini` :

```ini
[vérifier]
script = python3 -m compileall -q .

[compiler]
machine  = linux
script   = make all
fichiers = build/novaos.img

[tester]
après   = compiler
machine = linux
délai   = 20
script  =
    ./tests/qemu.sh
    ./tests/autres.sh
```

3. Pousse : le terminal affiche `CI lancée : http://…/-/ci/12`. La page montre chaque tâche, son journal en direct, sa durée et ses fichiers à télécharger, avec les boutons **Annuler** et **↻ Relancer**. La pull request affiche un résultat par tâche.

### Le fichier ci.ini
Une section par tâche. Les accents et les majuscules des clés sont facultatifs. Une erreur d'écriture s'affiche au push et sur la page de la CI, avec son numéro de ligne.

| Clé | En anglais | Rôle |
|---|---|---|
| `script` | `script` | Commandes, obligatoire. Sur plusieurs lignes, écris-les en retrait. Lancées par `sh -e` : la première commande qui échoue arrête la tâche |
| `machine` | `runner` | Où lancer la tâche : `nas` (par défaut), `linux`, `macos`, `arm64`, `x86_64`, le nom d'un exécuteur, ou une étiquette à toi. Avec plusieurs (`linux, qemu`), l'exécuteur doit toutes les avoir |
| `après` | `after` | Tâches qui doivent réussir avant celle-ci. Leurs fichiers sont remis à la même place. Si l'une échoue, celle-ci est ignorée |
| `fichiers` | `files` | Fichiers à garder : chemins ou motifs (`*`, `**`, `?`), séparés par des virgules. Un dossier compte en entier. Ils sont gardés aussi quand la tâche échoue |
| `délai` | `timeout` | Minutes avant l'arrêt forcé, dans la limite réglée par l'administrateur |
| `quand` | `when` | Heure fixe au lieu du push : voir « Tâches planifiées » |

- Sans `ci.ini`, l'ancien script `.gitwebsyno/ci.sh` continue de marcher comme avant, sur le NAS. Si les deux existent, seul `ci.ini` compte.
- Chaque tâche part d'une **copie neuve du code du commit** (sans dossier `.git` ; un fichier Git LFS y est un pointeur), avec les variables `CI=true`, `GWS_REPO`, `GWS_BRANCH`, `GWS_SHA`, `GWS_PUSHER`, `GWS_JOB`, `GWS_RUN` et `GWS_EVENT` (`push` ou `schedule`).
- Code de sortie 0 : ✓ ; autre chose : ✗. À la fin, tout ce que le script a laissé tourner est arrêté.
- Le journal garde 500 000 caractères par tâche : au-delà, le milieu est retiré, le début et la fin restent.
- **Fichiers produits** : 2 Go et 500 fichiers au plus par tâche (`CI_FILES_MAX_MB`). Ils sont dans `data/ci-files/`, s'effacent à leur date d'expiration et ne font pas partie de la sauvegarde automatique. Les liens symboliques sont ignorés. Pour garder un fichier, publie-le dans une release ou un paquet.

### Tâches planifiées
Avec `quand`, une tâche part à heure fixe et non plus au push :

```ini
[nuit]
quand   = tous les jours à 03:00
machine = linux
script  = ./tests/longs.sh
```

- Autres écritures : `lundi, jeudi à 3h30`, `chaque jour à 8:00, 20:00`, `every day at 03:00`, `monday at 3:30`. L'heure est celle du conteneur gitwebsyno (`TZ`).
- Seul le `ci.ini` de la **branche par défaut** compte. La tâche tourne sur le dernier commit de cette branche.
- La page **CI** du dépôt donne la prochaine heure de chaque tâche, avec un bouton **Lancer maintenant** pour l'essayer (rôle Développeur ou plus).
- `après` lance d'abord les tâches citées, même celles du push. L'inverse est refusé : une tâche du push ne peut pas attendre une tâche planifiée.
- Exécuteur éteint : la tâche attend qu'il revienne, et une seule attend à la fois. gitwebsyno éteint à l'heure dite : la tâche part au redémarrage, si le retard est de moins de 24 heures.
- Une tâche nouvelle ou dont l'heure change attend sa prochaine échéance.
- Le résultat ne change ni le ✓ ou ✗ du commit, ni la fusion des PR, ni l'état publié sur GitHub.

### Variables secrètes
Pour un mot de passe ou un jeton dont un script a besoin : **Paramètres → Variables secrètes de la CI** (rôle Mainteneur ou plus). Donne un nom, `JETON_SERVEUR` par exemple, puis utilise `$JETON_SERVEUR` dans le script.

- Elles ne sont données qu'aux tâches d'une **branche protégée** (**Paramètres → Branches**), planifiées ou non, et à condition que le commit en fasse toujours partie. Une autre branche, une PR ou un fork ne les reçoit jamais : la variable y est vide, et le journal le dit.
- Dans les journaux, la valeur est remplacée par `***`, de même que chacune de ses lignes et ses écritures en base64 et dans une URL. Une ligne de moins de 8 caractères n'est pas cachée. **Un script peut toujours transformer une valeur autrement, l'envoyer ailleurs ou l'écrire dans un fichier produit** : relis ce qui entre dans une branche protégée.
- La valeur est chiffrée dans la base et ne s'affiche plus jamais. La clé est dans `data/ci-key`, que la sauvegarde automatique ne copie pas : une sauvegarde seule ne révèle rien, mais après une restauration sans ce fichier, il faut saisir les valeurs de nouveau. Un administrateur du NAS peut lire les deux.
- Sur un exécuteur sans `--docker`, une autre tâche du même compte pourrait lire ces valeurs pendant que la tâche tourne : préfère `--docker`.
- Un exécuteur installé avant cette version marche encore, mais avec `--docker` il montre les valeurs dans la liste des processus de sa machine : mets-le à jour.

### Tâches sur le NAS
Elles tournent **dans le conteneur gitwebsyno**, une à la fois : `sh`, `python3`, `git` et `curl` sont disponibles, pas les compilateurs. Le script est lancé sous le compte `nobody` (sans droits), ou sous un autre compte sans droits quand il reçoit des variables secrètes, sans les variables d'environnement de gitwebsyno ; le dossier `data/` (base, clés) lui est fermé. Un redémarrage de gitwebsyno interrompt la tâche en cours sur le NAS ; celles qui attendent et celles des exécuteurs continuent.

### Ajouter un exécuteur (Mac ou PC Linux)
L'exécuteur est un petit programme Python. Il vient chercher le travail : aucun port n'est à ouvrir sur sa machine.

1. **Administration → Exécuteurs → Ajouter un exécuteur** : donne-lui un nom et coche les dépôts qu'il sert. Le jeton s'affiche une seule fois, avec les commandes à copier. Tu peux aussi l'ajouter depuis le dépôt : **Paramètres → Exécuteurs de CI**, où tu coches les machines qui le servent. Cette partie n'est visible que par les administrateurs de gitwebsyno, pas par les propriétaires du dépôt.
2. Sur la machine (Python 3.8 ou plus, `tar`) :

```sh
mkdir -p ~/.local/bin
curl -fsSL https://MON-NAS/-/tools/gitwebsyno-runner -o ~/.local/bin/gitwebsyno-runner
chmod +x ~/.local/bin/gitwebsyno-runner
~/.local/bin/gitwebsyno-runner setup https://MON-NAS     # demande le jeton
~/.local/bin/gitwebsyno-runner run                       # Ctrl+C pour arrêter
```

- **Démarrage automatique** : `gitwebsyno-runner service` écrit le fichier launchd (macOS) ou systemd (Linux) et affiche la commande qui l'active.
- **Dans un conteneur** : `setup https://MON-NAS --docker IMAGE` lance chaque tâche dans un conteneur Docker neuf de cette image, qui doit contenir tes outils (compilateur, QEMU…).
  L'exécuteur lui-même reste installé sur la machine, qui doit avoir la commande `docker`.
  Ses étiquettes restent celles de la machine : sur un Mac, `macos` et `arm64`. Pour servir aussi `machine = linux`, ajoute-lui l'étiquette `linux`.
- Les outils sont cherchés dans le `PATH` du terminal où tu as lancé `setup` : relance `setup` s'il change.
- Un exécuteur fait **une tâche à la fois**. Machine éteinte : la tâche attend. Exécuteur muet pendant 3 minutes : la tâche passe en erreur, relance-la.
- Un jeton par machine. Pour deux exécuteurs sur la même machine, crée deux jetons et donne au second un autre dossier : `gitwebsyno-runner --dir ~/.gitwebsyno-runner2 setup …`, puis `… run`.
- **Mise à jour** : refais le `curl` ci-dessus et redémarre l'exécuteur.

### L'exécuteur dans Docker (NAS, Mac ou PC)
L'exécuteur peut aussi tourner lui-même dans un conteneur, y compris **sur le NAS**, à côté de gitwebsyno : c'est le moyen de compiler sans rien installer sur la machine. Son image est à part, avec les outils que tu choisis.

1. Crée l'exécuteur dans **Administration → Exécuteurs** et copie son jeton.
2. Copie le dossier `runner/` de gitwebsyno sur la machine (deux fichiers, rien d'autre). Dedans : `cp docker-compose.yml.modele docker-compose.yml`, puis indique l'adresse (`GWS_URL`), le jeton et les paquets Ubuntu utiles, par exemple `PAQUETS: build-essential nasm qemu-system-x86`.
3. `sudo docker compose up -d --build`

- Les tâches tournent **dans ce conteneur**, sous un compte sans droits, l'une après l'autre. Le code est effacé entre deux tâches, mais le conteneur reste le même. `--docker` (un conteneur neuf par tâche) ne marche pas depuis cet exécuteur-là.
- Pour `machine`, un tel exécuteur compte comme `linux`, même sur un Mac. Une tâche `macos` demande l'exécuteur installé directement sur le Mac.
- Sur un NAS modeste, compiler peut ralentir le reste : le modèle montre comment limiter la mémoire et le processeur.

### Sécurité
- Les scripts viennent du dépôt : toute personne qui peut y pousser choisit ce qui s'exécute. C'est pourquoi seul un administrateur active la CI et choisit les dépôts d'un exécuteur.
- **Sans `--docker`, une tâche a tous les droits du compte qui a démarré l'exécuteur** (tes fichiers, tes clés SSH, le jeton de l'exécuteur). Réserve-le à tes dépôts de confiance, ou utilise `--docker`, un compte dédié ou une machine virtuelle.
- Une PR venue d'un **fork** ne part pas sur tes machines si son auteur ne peut pas pousser dans le dépôt : relis le code, puis clique sur **↻ Relancer** pour l'autoriser.
- Utilise l'adresse HTTPS : en HTTP, le jeton et le code circulent en clair.
- **Protection de branches** : dans **Paramètres → Branches**, la case « Exiger que la CI réussisse sur le dernier commit » bloque la fusion d'une PR dans une branche protégée tant que toutes les tâches ne sont pas ✓ sur le dernier commit de la branche source.

---

## 16. Sauvegarde automatique
**Administration → Sauvegarde** : chaque jour, à l'heure choisie, gitwebsyno sauvegarde **tous les dépôts et la base** dans un dossier d'**un autre volume** du NAS.

1. Crée le dossier de destination sur un autre volume (ou un disque USB), par exemple `/volume2/sauvegardes/gitwebsyno`.
2. Dans `docker-compose.yml`, ajoute-le aux volumes, et règle le fuseau horaire :
   ```yaml
       environment:
         - TZ=Europe/Paris
       volumes:
         - /volume2/sauvegardes/gitwebsyno:/backup
   ```
   puis `sudo docker compose up -d`. Sans Docker : variable `BACKUP_DIR=/volume2/sauvegardes/gitwebsyno`.
3. Dans **Administration → Sauvegarde**, vérifie le **Dossier de destination** (`/backup` par défaut), coche « Sauvegarder chaque jour », choisis l'heure (3 h par défaut) et le nombre de sauvegardes gardées (7 par défaut), puis **Enregistrer**. **Sauvegarder maintenant** en fait une tout de suite.

Chaque sauvegarde est un dossier `gitwebsyno-AAAAMMJJ-HHMMSS/` :

| Contenu | Rôle |
|---|---|
| `data/gitwebsyno.db` | la base (comptes, PR, demandes, releases, webhooks…), copiée sans arrêter gitwebsyno |
| `data/hook-secret`, `data/ssh/` | clé des hooks et clés d'hôte SSH |
| `repos/NOM.bundle` | le dépôt, toutes branches et tags (`git bundle`) |
| `repos/NOM.lfs/` | ses fichiers Git LFS (un fichier inchangé est un lien vers la sauvegarde précédente : pas de place en plus) |
| `repos/NOM.packages/` | ses paquets (même principe) |
| `repos/NOM.config`, `repos/NOM.description` | ses réglages (branches protégées, CI…) et sa description |
| `LISEZMOI.txt` | comment restaurer |

- **Changer de dossier** : modifie le champ **Dossier de destination** puis **Enregistrer**. C'est le chemin vu par gitwebsyno : avec Docker, c'est le chemin *dans le conteneur* (à droite du `:` dans `volumes:`), par exemple ajoute `- /volumeUSB1/usbshare/gitwebsyno:/backup-usb` puis indique `/backup-usb`. Vide = `/backup` (ou `BACKUP_DIR`). Les sauvegardes déjà faites restent dans l'ancien dossier.
- Au-delà du nombre gardé, les plus anciennes sont supprimées. La page liste les sauvegardes présentes avec leur taille, et le résultat de la dernière.
- En cas d'échec, les administrateurs qui ont un e-mail sont prévenus (si l'envoi d'e-mails est configuré).
- **Restaurer un dépôt** : `git clone --mirror repos/NOM.bundle /volume1/git/NOM.git`, recopier `NOM.config` en `config` et `NOM.description` en `description` dans ce dossier, puis Paramètres → Hooks Git → Réinstaller les hooks. Avec Git LFS : `cp -R repos/NOM.lfs /volume1/git/NOM.git/lfs/objects`. Avec des paquets : `cp -R repos/NOM.packages /volume1/git/NOM.git/packages` (leur liste est dans la base).
- **Restaurer la base** : arrêter le conteneur, remettre `data/gitwebsyno.db` (et `data/hook-secret`) dans le dossier `data/` de gitwebsyno, redémarrer.
- Une sauvegarde sur le même volume ne protège pas d'une panne de ce volume : préfère un autre volume, un disque USB, ou synchronise ensuite ce dossier ailleurs (Hyper Backup).

---

## 17. Parcourir et modifier le code

- **Favoris** : clique sur l'étoile d'un dépôt (en haut de ses pages, ou sur sa carte) pour le retrouver en tête de l'accueil, même s'il est dans une organisation. Tes favoris ne sont visibles que de toi et suivent un dépôt renommé ou déplacé.
- **Commits** (onglet du dépôt) : commits groupés par jour, avec l'auteur et l'ancienneté. En haut, le menu de la branche ou du tag, puis les filtres **auteur** et **période** (7 jours, 30 jours, 12 mois ou dates au choix) ; ils se combinent. À droite de chaque commit : son hash court, un bouton pour **copier le hash complet** et un bouton **<>** pour parcourir le code à ce commit.
- **Historique** (sur un fichier) : les commits qui l'ont modifié.
- **Blame** (sur un fichier) : pour chaque ligne, le dernier commit qui l'a modifiée, avec son auteur et sa date. Les lignes consécutives du même commit sont regroupées ; un clic sur le commit l'ouvre. Pas de blame pour un fichier binaire ou trop volumineux.
- **Brut** : le fichier tel quel.
- **Sommaire** (README et fichiers `.md`) : à partir de 3 titres, un volet à gauche liste les titres de niveau 1 à 3 et suit la section en cours de lecture. Un clic y mène et change l'adresse (`#nom-du-titre`), à copier pour partager une section. **«** le replie (choix gardé dans le navigateur). Sur téléphone ou petite fenêtre, le bouton **Sommaire** l'ouvre par-dessus le document. Rien à ajouter dans les documents. Les ancres suivent la règle de GitHub (`## Feuille de route` donne `#feuille-de-route`, puis `-1`, `-2` pour les titres identiques) ; seule exception, un titre dont l'ancre commencerait par `gws-`, réservé à l'interface, reçoit `titre-` devant. Les titres d'une citation ou d'une liste et ceux de niveau 4 à 6 ont une ancre mais ne sont pas dans le volet. Au-delà de 500 titres, seuls les niveaux 1 et 2 sont listés.
- **Comparer** (onglet du dépôt) : choisis deux branches, tags ou commits, dans n'importe quelle combinaison, sans ouvrir de pull request. Un commit se saisit par son hash (court ou complet) en bas de chaque menu ; **⇄** inverse les deux côtés. La page liste les commits en plus et les fichiers modifiés. Si les deux côtés ont avancé, **Depuis l'ancêtre commun** ne montre que les changements du côté comparé (comme une pull request) et **Entre les deux versions** montre toutes les différences. Entre deux branches, **Ouvrir une pull request** est proposé. Les boutons **Comparer** des pages Branches, Tags et d'un commit mènent au même endroit.

### Modifier dans le navigateur (rôle Développeur ou plus)
- **✎ Modifier** (sur un fichier) : éditeur texte (Tab insère 4 espaces). Le chemin peut être changé pour **renommer ou déplacer** le fichier. Message du commit (proposé par défaut), description facultative, puis **Enregistrer les changements**.
- **＋ Nouveau fichier** (dans un dossier) : chemin (les dossiers manquants sont créés, ex. `docs/guide.md`) et contenu.
- **Supprimer** (sur un fichier) : un commit qui retire le fichier, après confirmation.
- **Committer directement** sur la branche, ou **créer une nouvelle branche** (nom proposé `pseudo-patch-…`) : la page de nouvelle pull request s'ouvre alors. Sur une **branche protégée**, seule la seconde voie est possible, sauf pour ceux que la règle « Qui peut pousser directement » autorise.
- Le commit est à ton nom, et traité comme un push : PR mises à jour, `Fixes #12` ferme la demande, webhooks et CI. Si la branche a bougé entre-temps, l'enregistrement est refusé (recharge la page). Fichiers binaires ou trop gros : non modifiables ici.

### Extraits de code partagés
**Extraits**, en haut de chaque page : un bout de code, une commande, un journal à garder ou à montrer, sans créer de dépôt (l'équivalent de Gist). Un extrait appartient à ton compte et contient un ou plusieurs fichiers texte (20 fichiers et 1 million de caractères au plus), avec coloration, boutons **Copier** et **Brut**, et téléchargement en ZIP.

| Visibilité | Qui peut le lire |
|---|---|
| 🔒 **Privé** (par défaut) | toi seul ; les administrateurs ne le voient pas dans l'interface |
| 👥 **Comptes choisis** | toi et les comptes cochés (onglet **Partagés avec moi** chez eux) |
| 🏠 **Tous les comptes** | toute personne qui a un compte (onglet **Ouverts à tous**) |
| 🌍 **Public** | toute personne qui a le lien, **sans se connecter** ; les comptes le voient aussi dans **Ouverts à tous** |

- Passer en **Public** demande de cocher une confirmation. Si une clé, un jeton ou un mot de passe est repéré, l'enregistrement est refusé, sauf si tu confirmes la fausse alerte. L'extrait public affiche ton identifiant et demande aux moteurs de recherche de ne pas l'indexer.
- Repasser un extrait en **Privé** coupe aussitôt l'accès par le lien. Désactiver un compte coupe ses liens publics ; le supprimer efface ses extraits.
- Seul l'auteur modifie un extrait. Un administrateur peut supprimer un extrait ouvert à tous ou public.
- Les extraits sont dans la base SQLite (donc dans les sauvegardes), sans chiffrement : n'y range pas de mot de passe.
- Les anciennes versions ne sont pas gardées, et un extrait ne se clone pas avec git.

---

## 18. Miroirs
**Paramètres → Miroirs** (rôle Mainteneur) copie un dépôt automatiquement vers un autre serveur Git, ou depuis un autre serveur.

- **Sortant** : après chaque push ou fusion, gitwebsyno pousse les branches et les tags vers l'URL (par exemple une copie de sauvegarde sur GitHub). La destination devient identique : les branches supprimées ici y sont supprimées aussi. Le wiki n'est pas copié.
- **Entrant** : toutes les N minutes (5 au minimum, 60 par défaut), gitwebsyno récupère les branches et les tags de l'URL et remplace les siens. Les PR, la CI et les webhooks réagissent comme à un push. Ne pousse pas directement dans un dépôt recopié : tes changements seraient écrasés à la synchronisation suivante. Un dépôt n'a qu'un miroir entrant.
- **URL** en `https://` (ou `http://`). Mets l'identifiant et le jeton dans leurs champs, pas dans l'URL. Ils restent dans la base de gitwebsyno et ne sont jamais affichés.
- **Pour GitHub** : crée un jeton *fine-grained* limité au dépôt de destination, avec le droit **Contents : Read and write**. Mets ton identifiant GitHub dans **Identifiant** et le jeton dans **Jeton ou mot de passe**.
- Chaque miroir affiche sa dernière synchronisation et l'erreur éventuelle. Il propose aussi **Synchroniser maintenant**, **Désactiver** et **Supprimer**. Un miroir en échec réessaie toutes les 15 minutes.

### Afficher la CI sur les PR de GitHub
Quand un dépôt est recopié de GitHub (miroir **entrant**) et que sa CI est activée, gitwebsyno peut publier le résultat de chaque CI sur le commit correspondant de GitHub : en attente, réussie ou échouée, avec un lien vers la page de la CI. Il apparaît en bas des pull requests, sous le nom `gitwebsyno`.

1. Sur GitHub : **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Dans **Repository access**, choisis **Only select repositories** et ce seul dépôt. Dans les droits du dépôt, ajoute **Commit statuses : Read and write**, et rien d'autre (GitHub ajoute **Metadata : Read-only** tout seul).
2. Dans gitwebsyno : **Paramètres → Miroirs**, sous le miroir entrant, colle le jeton dans **Jeton GitHub**, puis **Enregistrer**. La dernière CI est publiée aussitôt : recharge la page pour voir **publié** ou l'erreur.

- Ce jeton est distinct de celui de la copie. Il reste dans la base de gitwebsyno (et dans ses sauvegardes) et n'est jamais affiché. **Retirer le jeton** arrête la publication.
- Le commit doit d'abord être recopié : l'état apparaît donc sur GitHub après la synchronisation du miroir.
- Une publication en échec ne gêne pas la CI. Elle est retentée chaque minute après une panne, toutes les 15 minutes après un refus de GitHub (jeton expiré, droit manquant), pendant 7 jours. **Synchroniser maintenant** relance l'envoi sans attendre, par exemple après avoir ajouté un droit au jeton.
- Sur un dépôt GitHub public, tout le monde voit l'état et l'adresse du lien. La page de la CI, elle, garde les droits d'accès de gitwebsyno.
- Une CI annulée apparaît comme une erreur. Pour interdire la fusion sans CI réussie, exige la vérification `gitwebsyno` dans les règles de branche de GitHub.

### Importer les demandes et les PR de GitHub
Un miroir ne copie que le code. **Paramètres → Import GitHub** (rôle Propriétaire) copie le reste : demandes et pull requests, avec titres, textes, commentaires, étiquettes, états, auteurs et dates, plus les jalons, les avis de revue et les commentaires sur les lignes.

1. Recopie d'abord le code avec un miroir entrant : les PR ouvertes ont besoin de leur branche.
2. Sur GitHub, crée un jeton *fine-grained* limité à ce dépôt, avec **Issues**, **Pull requests** et **Contents** en **Read-only**. Il est indispensable pour un dépôt privé. Pour un dépôt public, il évite la limite de 60 appels par heure.
3. Dans **Import GitHub**, vérifie l'adresse, colle le jeton, indique les comptes correspondants (`octocat = theo`, un par ligne), puis **Importer**. La page montre l'avancement et un bouton **Arrêter**.

- **Personne n'est prévenu** : ni e-mail, ni notification, ni webhook pour l'ancien contenu.
- **Relancer** ajoute les nouveautés sans doublon et reporte ce qui a changé sur GitHub. Ce que tu as modifié ici reste, sauf si le même champ a aussi changé sur GitHub. Ce que tu as supprimé ici n'est pas recréé. Rien n'est envoyé vers GitHub.
- **Numéros** : ceux de GitHub sont gardés. S'ils sont déjà pris ici, un autre est donné ; la pastille **GitHub #12** mène toujours à l'original.
- **Auteurs** : une personne sans compte correspondant s'affiche `nom@github`. Un compte lié à GitHub (connexion par GitHub) est reconnu tout seul. Une correspondance ajoutée plus tard vaut aussi pour ce qui est déjà importé, après une relance. L'assignation n'est reprise que vers un compte d'ici (un seul).
- **PR** : leurs commits sont copiés, les diffs s'affichent donc même si la branche a disparu. Une PR ouverte depuis un fork se lit ici, mais se fusionne sur GitHub. Les avis de GitHub apparaissent dans la conversation et ne comptent pas comme une revue approuvée d'ici.
- **Non repris** : réactions, étiquettes et assignation des PR, étiquettes au-delà de dix, état « résolu » des commentaires de ligne, commentaires supprimés sur GitHub après un import, changements d'étiquettes ou d'assignation dans l'historique, discussions, projets, releases et wiki. Les images restent hébergées par GitHub.
- Si GitHub limite les appels, l'import attend puis reprend seul. Après un redémarrage de gitwebsyno, relance-le.
- Le jeton est chiffré dans la base et n'est jamais affiché. **Retirer le jeton** l'efface. Après la restauration d'une sauvegarde, il faut le saisir de nouveau.

---

## 19. Statistiques
- **Dépôt** : lien **📈 Statistiques** sur la page Code (rôle Rapporteur ou plus). On y trouve, pour la branche par défaut :
  - les chiffres clés : commits, contributeurs, PR ouvertes et fusionnées, demandes ouvertes et fermées sur 30 jours ;
  - les **commits par semaine** sur 12 mois ;
  - les **langages**, d'après la taille des fichiers ;
  - les **contributeurs** : commits, lignes ajoutées et retirées, date du dernier commit.
- **Personne** : la page d'un compte (`/theo`) affiche le **graphe des contributions** sur un an, à la manière de GitHub. Il compte les commits, les PR et les demandes ouvertes par cette personne. Les commits sont reconnus par l'adresse e-mail du compte ou par son nom ; renseigne ton e-mail dans Mon compte, identique à celui de `git config user.email`. Chacun ne voit que les contributions faites dans les dépôts auxquels il a accès.
- Survole une barre ou une case pour voir le détail. **Voir en tableau** donne les chiffres en clair.

---

## 20. Forks
Un fork est ta copie d'un dépôt, dans ton espace personnel ou une organisation : tu y pousses librement, puis tu proposes tes changements au dépôt d'origine par une pull request. Il suffit d'avoir le rôle Rapporteur sur le dépôt d'origine (et le droit de créer un dépôt là où tu le places).

- **Créer** : bouton **Fork** en haut du dépôt, choisis le propriétaire et le nom. Le chiffre à côté du bouton ouvre la liste des forks. Le fork affiche « Fork de … » sous son nom ; tu en es propriétaire.
- **Proposer un changement** : pousse une branche sur ton fork, puis **Pull requests → Nouvelle** et choisis le dépôt d'origine dans la liste de la cible. La PR est ouverte dans le dépôt d'origine ; la branche y est copiée sous `fork/<ton-fork>/<branche>`. Chaque nouveau push sur ta branche met la PR à jour ; supprimer la branche ferme la PR. Revue, CI, CODEOWNERS et fusion se passent comme pour une PR interne.
- **Rester à jour** : quand une branche du fork est en retard sur l'origine, la page Code propose **Mettre à jour depuis l'origine** (avance rapide). Si elle a des commits en plus, le bandeau propose **Proposer à l'origine**.
- Renommer ou transférer le dépôt d'origine garde le lien. Le supprimer rend ses forks indépendants.

---

## 21. Wiki
Chaque dépôt a un onglet **Wiki** : des pages de documentation en Markdown (guides, notes, décisions), avec leur historique.

- **Lire** : rôle Rapporteur ou plus. **Créer, modifier, renommer, supprimer** : rôle Développeur ou plus (pas sur un dépôt archivé).
- **Première page** : un wiki vide propose **Créer la première page** (`Home`, la page d'accueil du wiki).
- **Liens entre pages** : `[[Guide d'installation]]` ou `[[le guide|Guide d'installation]]`. Un lien vers une page qui n'existe pas encore est suivi d'un « ? » ; un clic dessus ouvre la création de la page.
- **Renommer** : changez le titre dans l'éditeur. **Supprimer** : bouton **Supprimer la page** dans l'éditeur.
- **Historique** : sous le titre, le lien « N révisions » liste les modifications ; **Voir** ouvre une ancienne version, le numéro du commit montre le diff. **Historique du wiki** liste toutes les modifications.
- **Toutes les pages** : liste des pages, avec une recherche dans les titres et le texte.
- Deux personnes peuvent modifier deux pages différentes en même temps. Si quelqu'un a changé la même page entre-temps, l'enregistrement est refusé : rechargez la page.

Les pages sont stockées dans le dépôt lui-même, sur une référence à part (`refs/gws/wiki`) qui n'apparaît pas dans les branches et n'est pas récupérée par un `git clone`. Elles suivent donc le dépôt (renommage, transfert, sauvegardes). Pour travailler sur le wiki avec Git :
```bash
git fetch origin refs/gws/wiki:refs/heads/wiki
git checkout wiki            # une page = un fichier « Titre-de-la-page.md »
git push origin wiki:refs/gws/wiki
```
Le wiki se désactive dans **Paramètres → Général → Fonctionnalités** : l'onglet disparaît, les pages restent.

---

## 22. Pages statiques (site web)
Un dépôt peut publier un site statique, comme GitHub Pages : documentation, page d'un projet, rapport HTML…

- **Activer** : **Paramètres → Pages statiques**, coche **Publier un site statique**, choisis la **branche** (par défaut `gh-pages` si elle existe, sinon la branche principale) et le **dossier** (`/` ou `/docs`), puis **Enregistrer**. Un lien **🌐 Site** apparaît sur la page du code.
- **Adresse** : `https://NAS/organisation/depot/-/pages/`. Le site est servi tel quel (HTML, CSS, JavaScript, images, fichiers Git LFS compris) : `index.html` pour un dossier, `a-propos` trouve `a-propos.html`, et `404.html` s'affiche pour une page absente. Les fichiers et dossiers qui commencent par un point ne sont pas servis. Il n'y a pas de génération (Jekyll, Hugo…) : pousse le site déjà construit, par exemple depuis la CI.
- **Qui le voit** : par défaut, ceux qui peuvent lire le dépôt (rôle Rapporteur ou plus). L'adresse s'ouvre avec un lien à jeton valable 12 heures, lié à ton compte : ne le partage pas. Un propriétaire peut cocher **Site public** : le site s'ouvre alors sans compte, à l'adresse `…/-/site/public/`.
- **Sécurité** : le site s'ouvre dans un bac à sable (en-tête `Content-Security-Policy: sandbox`) : son JavaScript fonctionne mais ne peut ni lire ta session, ni appeler gitwebsyno en ton nom. En contrepartie, `localStorage` et les cookies ne sont pas disponibles pour le site.

---

## 23. Paquets
Chaque dépôt peut publier des **paquets génériques** : des fichiers versionnés (binaires compilés, archives, installeurs…), comme les « Generic packages » de GitLab. Un paquet a un nom, des versions, et des fichiers dans chaque version.

- **Publier** (rôle Développeur, jeton en écriture) :
  ```sh
  curl --user theo:JETON --upload-file outil-linux.tar.gz \
    https://NAS/api/packages/organisation/depot/generic/outil/1.0.0/outil-linux.tar.gz
  ```
  Les noms acceptent lettres, chiffres, `.` `_` `+` `-`. Une version publiée ne se modifie pas : envoyer un fichier déjà présent est refusé (409), publie une nouvelle version.
- **Télécharger** (rôle Rapporteur) : la même URL en GET, par exemple `curl --user theo:JETON -O URL`, ou le lien sur la page du paquet.
- **Lister** : `GET /api/packages/organisation/depot/generic` (JSON : version, fichier, taille, SHA-256, auteur, date), ou `…/generic/outil/1.0.0` pour une version.
- **Page Paquets** : lien **📦 N paquets** sur la page du code (`/organisation/depot/-/packages`) ; elle rappelle les commandes.
- **Supprimer** (rôle Mainteneur) : bouton **Supprimer** d'une version sur la page Paquets, ou `curl -X DELETE` sur l'URL d'un fichier ou d'une version.
- Les fichiers sont rangés dans le dossier du dépôt (`packages/`) : ils suivent ses renommages et sont copiés dans les sauvegardes. Taille maximale : `MAX_PUSH_MB`.

---

## 24. Dépannage
La version installée est affichée en bas à droite de chaque page (`gitwebsyno 2026.12.20`). Si elle ne correspond pas à la dernière version, l'image n'a pas été reconstruite : `sudo docker compose up -d --build`.


| Symptôme | Cause probable / solution |
|---|---|
| Mot de passe administrateur perdu | `sudo docker exec gitwebsyno reset-admin` (sans Docker : voir 1.2 ou 1.3) |
| « Aucun compte » et la page de création refuse l'accès | Elle n'est ouverte que depuis le réseau local. Sinon, mets `ADMIN_USER` dans `docker-compose.yml` et relance |
| `ssh: connect to host … port 2222: Connection refused` | Port 2222 absent de `ports:` dans `docker-compose.yml`, `SSH_PORT=0`, ou pare-feu DSM. Logs : la ligne « SSH intégré : port 2222 » doit apparaître |
| `Permission denied (publickey)` sur le port 2222 | Clé non enregistrée dans Mon compte, compte désactivé, ou mauvaise clé envoyée : `ssh -v -p 2222 git@…` |
| Avertissement « REMOTE HOST IDENTIFICATION HAS CHANGED » sur 2222 | Les clés d'hôte sont dans `data/ssh/` : si ce dossier a été perdu, supprime l'ancienne ligne de `~/.ssh/known_hosts` |
| `dépôt introuvable ou accès refusé` | Le dépôt n'existe pas sous ce nom (pense à l'organisation : `novaos/app`), ou tu n'as aucun rôle dessus |
| `accès en lecture seule … push refusé` | Il te faut le rôle écriture, ou un jeton/une clé de déploiement avec écriture |
| `Authentication failed` en HTTPS | Mauvais mot de passe ou jeton révoqué. Sur Mac, efface l'entrée dans Trousseau d'accès |
| `the receiving end does not support push options` | Hooks absents sur ce dépôt : Paramètres → Hooks Git → Installer |
| `clé des hooks absente ou invalide` au push | Anciens hooks (v1) : ils sont mis à jour automatiquement dans la minute, ou Paramètres → Hooks Git → Réinstaller |
| `Push refusé : secret détecté` | Voir Les hooks → Détection de secrets. Fausse alerte : `git push -o secret.allow …` |
| `recherche de secrets impossible` au push | gitwebsyno arrêté ou injoignable depuis le NAS, ou `curl` absent (push DSM). Le push est passé sans contrôle |
| Aucune ligne `remote: gitwebsyno` au push | Push sans nouveau commit, `curl` absent du NAS (push DSM), ou gitwebsyno arrêté |
| « Échec : Permission denied » dans Paramètres ou à la fusion | ACL Synology : le conteneur doit tourner en `user: "0:0"` |
| Push DSM refusé après un push HTTPS/SSH gitwebsyno (`insufficient permission … objects`) | Des fichiers appartiennent à root : `sudo chown -R UTILISATEUR:users /volume1/git/depot.git` (normalement gitwebsyno s'en charge après chaque push) |
| Aucun e-mail reçu | Administration → E-mails → Enregistrer et envoyer un e-mail de test. Vérifie les indésirables, la case « Me prévenir par e-mail » et l'adresse dans Mon compte, et que la personne a accès au dépôt |
| E-mail de test : « Serveur injoignable » | Mauvais serveur ou port, ou le NAS ne peut pas sortir sur ce port (certaines box bloquent le 25 : utilise 587 ou 465) |
| E-mail de test : « Identifiant ou mot de passe refusé » | Gmail, Outlook, iCloud : il faut un mot de passe d'application |
| Push refusé : « branche protégée » ou « dépôt archivé » alors que gitwebsyno est arrêté | `git config --unset gitwebsyno.protected` / `gitwebsyno.archived` dans le dépôt |

Logs : `sudo docker logs --tail 100 gitwebsyno` (DSM sans Docker : `gitwebsyno.log` ; VM : `sudo journalctl -u gitwebsyno -n 100`)
Sauvegarde : le dossier `data/` (base `gitwebsyno.db` avec PR, comptes, organisations et clés ; clés d'hôte SSH dans `data/ssh/`), conteneur arrêté ou via Hyper Backup, ou la sauvegarde automatique intégrée (Administration → Sauvegarde).

---

## 25. Sécurité
- Toutes les pages demandent une connexion, sauf les extraits de code que leur auteur a rendus publics et les sites statiques publics. Les mots de passe sont hachés (PBKDF2-SHA256), les sessions et jetons sont stockés hachés dans la base. Le cookie de session est `HttpOnly` et `SameSite=Lax`, et les formulaires sont protégés contre les requêtes venant d'un autre site.
- Les échecs de connexion répétés (web, HTTPS) bloquent l'adresse quelques minutes.
- Le SSH intégré n'accepte que les clés enregistrées, sans mot de passe, sans shell ni redirection : chaque clé est liée à une commande forcée qui vérifie les droits avant de lancer git. Le compte `git` du conteneur a les droits de root, comme le reste du conteneur, à cause des ACL Synology.
- Pour exposer gitwebsyno sur Internet, passe par le reverse proxy HTTPS de DSM et mets `SECURE_COOKIES=1`. Le port 8200 en HTTP simple ne devrait pas être ouvert vers l'extérieur. Le port 2222 peut l'être (SSH chiffré, clés uniquement).
- La page de création du premier compte n'est ouverte que depuis le réseau local et tant qu'aucun compte n'existe.

---

## 26. Organisation du code
`server.py` lance l'application, qui vit dans `gws/` :

| Module | Contenu |
|---|---|
| `config.py` | Réglages (variables d'environnement), exceptions, petits utilitaires |
| `db.py` | Base SQLite : schéma et connexion |
| `gitrepo.py` | Commandes git, recherche des dépôts, hooks |
| `accounts.py` | Comptes, sessions, jetons, organisations, équipes, droits, création et déplacement de dépôts |
| `keys.py` | Clés SSH et lancement du sshd intégré |
| `transport.py` | git en SSH (commande forcée) et en HTTP (`git http-backend`) |
| `prs.py` | Pull requests, fusion, API appelée par les hooks |
| `mergequeue.py`, `pages_queue.py` | File de fusion : essais, ordre, fusion ; sa page |
| `branches.py` | Branches déjà fusionnées : lesquelles supprimer sans rien perdre |
| `keywords.py` | Mots-clés des commits (`Fixes #12`) et options de push des demandes |
| `pages_tasks.py` | Sous-tâches et suivi du temps des demandes |
| `stars.py` | Dépôts favoris |
| `templates.py` | Modèles de demande et de pull request (par défaut, enregistrés, fichiers du dépôt) |
| `ci.py`, `pages_ci.py` | CI : file d'attente, tâches sur le NAS, journal, pastilles ✓ ✗ |
| `ci_config.py`, `ci_files.py`, `ci_schedule.py`, `ci_secrets.py` | Lecture de `.gitwebsyno/ci.ini` ; fichiers produits, tâches planifiées et variables secrètes de la CI |
| `runners.py`, `tools/gitwebsyno-runner` | Exécuteurs : API et administration ; programme à installer sur l'autre machine |
| `pages_help.py`, `help/` | Page d'aide de la CI ; son texte, en français et en anglais, est dans `help/` |
| `secretscan.py`, `pages_secrets.py` | Détection de secrets : règles, analyse des commits, page de l'historique |
| `deps.py`, `depfiles.py`, `osv.py` | Alertes sur les dépendances : analyse et page, lecture des fichiers, client de la base OSV |
| `backup.py` | Sauvegarde automatique des dépôts et de la base |
| `webhooks.py` | Webhooks vers Slack, Discord ou une URL |
| `mail.py` | Envoi d'e-mails par un serveur SMTP externe et notifications |
| `diff.py` | Analyse et affichage des diffs |
| `pages_compare.py` | Page Comparer (branches, tags, commits) |
| `web.py` | Gabarit HTML, styles, icônes, composants communs |
| `toc.py` | Sommaire des documents Markdown : titres, ancres et volet |
| `static/` | Icône de gitwebsyno (onglet, en-tête, écran d'accueil) |
| `pages_code.py`, `pages_pulls.py`, `pages_issues.py`, `pages_discussions.py`, `pages_snippets.py`, `pages_settings.py`, `settings_menu.py`, `pages_orgs.py`, `pages_account.py`, `pages_search.py`, `pages_board.py`, `pages_releases.py`, `pages_edit.py`, `linecomments.py`, `codeowners.py`, `notifications.py`, `twofa.py`, `wiki.py`, `forks.py`, `magiclink.py`, `passkeys.py`, `devicelogin.py`, `stats.py`, `restapi.py`, `mirrors.py`, `github_status.py`, `github_import.py`, `extauth.py`, `lfs.py`, `sitepages.py`, `packages.py` | Les pages |
| `app.py` | Routage, serveur HTTP, démarrage |

### Tests
```sh
python3 -m unittest discover -s tests        # ajoute -v pour voir le nom de chaque test
```

Il faut Python 3.12 ou plus, `git` et `curl`. Les tests lancent un vrai gitwebsyno dans un dossier temporaire : connexion, pages en français et en anglais, droits, push, détection de secrets, fusions, API, CI et exécuteur. Un seul test se choisit par son nom : `python3 -m unittest discover -s tests -k test_conflit`.

- Le test du SSH intégré demande `openssh-server` et un compte ordinaire ; il est ignoré ailleurs, en particulier avec un exécuteur `--docker`.
- `.gitwebsyno/ci.ini` les lance à chaque push vers gitwebsyno, sur un exécuteur `linux`. Avec `--docker`, l'image `python:3.12` suffit.
