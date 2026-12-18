# gitwebsyno — manuel d'utilisation

gitwebsyno est l'interface web de tes dépôts Git Server (Synology). Elle sert à parcourir le code, à gérer des pull requests (PR) et à régler chaque dépôt.

Adresse : `http://IP_DU_NAS:8200`

---

## 1. Installer ou mettre à jour

### Mise à jour du conteneur existant
Sur le NAS, en SSH :
```sh
cd /volume1/Documents/docker/gitwebsyno
# copier ici les nouveaux fichiers : server.py, docker-compose.yml, install-hooks.sh, README.md, MANUEL.md
sudo docker compose up -d --build
sudo docker logs -f gitwebsyno        # Ctrl+C pour quitter
```
Les logs doivent afficher :
```
Explorateur Git : http://0.0.0.0:8080  (dépôts : /repos)
Pull requests : /data/gitwebsyno.db
Hooks installés dans /repos/xxx.git
N dépôt(s) trouvé(s)
```

### Ce qui change par rapport à l'ancienne version
- `/volume1/git` est monté **en écriture**, ce qui est nécessaire pour la fusion, les paramètres et les hooks.
- Un dossier `data/` apparaît à côté de `docker-compose.yml`. Il contient la base des PR et doit être sauvegardé.
- Des hooks `pre-receive` et `post-receive` sont ajoutés dans chaque dépôt.

### Revenir en arrière
Remets les fichiers de `_ancienne_version/`, puis relance `sudo docker compose up -d --build`. Les hooks restent dans les dépôts mais ne gênent pas : si gitwebsyno ne répond pas, ils ne bloquent rien. La seule exception est une branche protégée ou un dépôt archivé, voir la section 6.

### Réglages (`docker-compose.yml`)
| Variable | Rôle |
|---|---|
| `SITE_TITLE` | Titre affiché |
| `CLONE_URL_PREFIX` | Préfixe de l'URL de clonage affichée |
| `PUBLIC_URL` | Adresse des liens affichés dans le terminal au push. Sans valeur, c'est la dernière adresse utilisée dans le navigateur |
| `HOOK_URL` | Adresse par laquelle les hooks joignent gitwebsyno depuis le NAS (`http://127.0.0.1:8200`) |
| `AUTO_HOOKS` | `1` installe les hooks dans les nouveaux dépôts (vérification chaque minute). `0` désactive cette installation |

---

## 2. Le cycle d'une pull request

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
remote:   PR #3 créée (feature/login → main) : http://IP_DU_NAS:8200/novaos/-/pull/3
```

Options disponibles, cumulables :
| Option | Effet |
|---|---|
| `-o pr` | Crée la PR, avec pour titre le message du dernier commit |
| `-o pr.title="…"` | Titre |
| `-o pr.target=develop` | Branche cible (par défaut, la branche par défaut du dépôt) |
| `-o pr.description="Ligne 1\nLigne 2"` | Description en Markdown. `\n` marque un retour à la ligne |
| `-o pr.draft` | Crée la PR en brouillon |

Exemple complet :
```sh
git push -u -o pr.title="Refonte du menu" -o pr.target=develop \
         -o pr.description="Nouveau menu\n- icônes\n- raccourcis" -o pr.draft origin feature/menu
```

> Les options ne sont lues que si le push envoie de nouveaux commits. Si git répond « Everything up-to-date », aucun hook ne s'exécute : crée alors la PR depuis le navigateur.

Astuce : un alias pour aller plus vite.
```sh
git config --global alias.pr '!f() { git push -u -o pr.title="$1" origin HEAD; }; f'
git pr "Mon titre"
```

### Créer une PR depuis le navigateur
- Dépôt → onglet **Pull requests** → **Nouvelle pull request**. Choisis la **cible** et la **source**, vérifie le diff, puis saisis le titre et la description et coche éventuellement Brouillon.
- Ou bien clique sur le bandeau jaune « La branche X a été poussée… → Ouvrir une pull request ». Il s'affiche pour les branches poussées depuis moins de 3 jours.
- Ou suis le lien affiché par un `git push` simple :
  ```
  remote:   Créer une pull request pour feature/login :
  remote:     http://IP_DU_NAS:8200/novaos/-/pulls/new?source=feature%2Flogin
  ```

### Mettre à jour une PR
Il suffit de pousser de nouveaux commits sur la branche source :
```
remote:   PR #3 mise à jour : http://…/novaos/-/pull/3
```
Le diff se recalcule à chaque affichage. Les push et les force-push apparaissent dans la conversation.

### Relire une PR
Page d'une PR, en trois onglets :
- **Conversation** : description, historique, commentaires en Markdown et boîte de fusion.
- **Commits** : les commits de la source absents de la cible.
- **Fichiers modifiés** : le diff `cible...source`. Le bouton **Unifié / Côte à côte**, en haut à droite, affiche l'ancienne et la nouvelle version en deux colonnes, avec les caractères modifiés surlignés. Le choix est mémorisé et vaut aussi pour les pages Comparer et Commit.

Actions possibles : **Modifier** (titre, description, branche cible), **Fermer**, **Rouvrir**, **Repasser en brouillon** ou **Prête pour la revue**.

Ton nom, saisi dans les formulaires, est mémorisé dans un cookie du navigateur. Il n'y a pas de comptes.

### Fusionner
Dans la boîte de fusion, en bas de la conversation :
| Méthode | Résultat sur la cible |
|---|---|
| Commit de fusion | Un commit « Fusion de la PR #n » avec deux parents, qui garde tout l'historique |
| Squash | Un seul commit « Titre (#n) » qui liste les commits fusionnés |
| Avance rapide | La cible avance jusqu'à la source, sans commit de fusion. Proposée seulement si c'est possible |

La case **Supprimer la branche source** est cochée par défaut. Ensuite, sur le Mac :
```sh
git switch main && git pull
git branch -d feature/login        # supprime la branche locale
git fetch --prune                  # nettoie les branches distantes supprimées
```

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
- Si tu fusionnes en local puis pousses la cible (`git merge feature/login && git push`), la PR passe toute seule à **Fusionnée**.
- Si tu supprimes la branche source (`git push origin --delete feature/login`), la PR est **fermée**.

---

## 3. Paramètres d'un dépôt
Dépôt → onglet **Paramètres**.

| Réglage | Effet |
|---|---|
| Description | Texte affiché sur la page d'accueil |
| Renommer | Déplace le dépôt, et les PR suivent. Sur chaque Mac : `git remote set-url origin ssh://…/volume1/git/nouveau-nom.git` |
| Branche par défaut | Branche affichée et cible par défaut des PR (`HEAD` du dépôt) |
| Branches protégées | Liste séparée par des virgules, motifs acceptés (`main, release/*`). Les push directs sont refusés, il faut passer par une PR. La fusion depuis gitwebsyno reste possible |
| Interdire les force-push | Refuse les `git push --force` sur tout le dépôt |
| Hooks Git | Indique si les hooks sont installés, avec un bouton pour (ré)installer |
| Archiver | Refuse tous les push et désactive la fusion. Un bouton permet de désarchiver |
| Supprimer | Tape le nom du dépôt pour confirmer. Le dépôt est déplacé dans `/volume1/git/#recycle/gitwebsyno/` et reste récupérable depuis File Station |

Message reçu en poussant sur une branche protégée :
```
remote: gitwebsyno : la branche main est protégée. Poussez une autre branche et ouvrez une pull request.
 ! [remote rejected] main -> main (pre-receive hook declined)
```

---

## 4. Les hooks
Chaque dépôt reçoit deux fichiers :
- `hooks/pre-receive` : branches protégées et dépôt archivé. Ce hook fonctionne sans gitwebsyno, car il lit la config du dépôt.
- `hooks/post-receive` : création et mise à jour des PR. Il appelle gitwebsyno avec `curl`, et si gitwebsyno ne répond pas, le push réussit quand même.

Si un hook existait déjà, il est renommé en `*.local` et reste exécuté.

Pour réinstaller les hooks, sur le NAS :
```sh
cd /volume1/Documents/docker/gitwebsyno
sh install-hooks.sh            # tous les dépôts
sh install-hooks.sh novaos     # un seul dépôt
```
Tu peux aussi passer par Paramètres → Hooks Git → Réinstaller.

Pour désinstaller : supprime `hooks/pre-receive` et `hooks/post-receive` dans le dépôt, renomme les éventuels `*.local` et mets `AUTO_HOOKS=0`.

---

## 5. API (scripts)
```sh
# Créer une PR
curl -H "X-Gitwebsyno: cli" -d repo=novaos -d source=feature/login -d target=main \
     --data-urlencode "title=Écran de login" http://IP_DU_NAS:8200/api/pr
# → {"number": 3, "created": true, "url": "http://…/novaos/-/pull/3"}

# Lister les PR (state = open | closed | all)
curl "http://IP_DU_NAS:8200/api/prs?repo=novaos&state=open"
```
L'en-tête `X-Gitwebsyno` est obligatoire pour les requêtes POST.

---

## 6. Dépannage

| Symptôme | Cause probable / solution |
|---|---|
| `the receiving end does not support push options` | Les hooks ne sont pas installés sur ce dépôt : lance Paramètres → Hooks Git → Installer, ou `sh install-hooks.sh` |
| Aucune ligne `remote: gitwebsyno` au push | Vérifie d'abord que le push contenait de nouveaux commits. Sinon, `curl` est absent du NAS ou gitwebsyno est arrêté : `sudo docker ps`, puis `curl http://127.0.0.1:8200/` sur le NAS |
| Les liens du terminal pointent vers `127.0.0.1` | Ouvre gitwebsyno une fois dans le navigateur, ou fixe `PUBLIC_URL` dans `docker-compose.yml` |
| Bandeau « montés en lecture seule » | Le volume `/repos` a encore `:ro` : retire-le, puis relance `docker compose up -d --build` |
| « Échec : Permission denied » dans Paramètres ou à la fusion | Les ACL Synology refusent l'écriture. Vérifie que le conteneur tourne en `user: "0:0"`, et les droits du dossier partagé `git` dans DSM |
| Push refusé après une fusion web (`insufficient permission … objects`) | Des fichiers appartiennent à root. Sur le NAS : `sudo chown -R UTILISATEUR:users /volume1/git/depot.git` (normalement gitwebsyno s'en charge déjà) |
| Push refusé : « branche protégée » ou « dépôt archivé » alors que gitwebsyno est arrêté | Le hook `pre-receive` lit la config du dépôt : retire la protection dans Paramètres, ou `git config --unset gitwebsyno.protected` / `gitwebsyno.archived` dans le dépôt |
| PR « La branche X n'existe plus » | La branche source ou cible a été supprimée sans passer par le hook : ferme la PR |
| Nouveau dépôt sans hooks | Ils sont ajoutés dans la minute qui suit. Pour ne pas attendre, utilise le bouton Installer |

Logs : `sudo docker logs --tail 100 gitwebsyno`
Sauvegarde des PR : le fichier `data/gitwebsyno.db`, à copier conteneur arrêté ou à inclure dans Hyper Backup.

---

## 7. Sécurité
gitwebsyno n'a ni comptes ni mot de passe. Toute personne qui peut ouvrir la page peut commenter, fusionner, renommer ou supprimer un dépôt. Laisse le port 8200 fermé vers Internet. Pour un accès à distance, passe par un VPN (par exemple le VPN Server de Synology).
