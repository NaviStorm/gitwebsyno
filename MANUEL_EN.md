# gitwebsyno — user guide

*Version française : [MANUEL.md](MANUEL.md)*

gitwebsyno is a web interface for your Synology Git Server repositories. It lets you browse code, manage pull requests (PRs), configure each repository and, since this version, manage **accounts, organizations and teams**, with gitwebsyno's own git access over **HTTPS** and **SSH**.

Address: `http://NAS_IP:8200`

The user interface is in French. Menu and button names are given below in French, with a translation in parentheses.

> The previous version (without accounts) is kept in `_sauvegarde_avant_utilisateurs/`, including its guide.

---

## 1. Install or upgrade

Three ways to install gitwebsyno:

| Mode | Built-in SSH (port 2222) | When to use |
|---|---|---|
| [1.1 Docker on the NAS](#11-with-docker-on-the-nas-recommended) | Yes | Recommended |
| [1.2 Directly on DSM](#12-directly-on-dsm-without-docker) | No | NAS without Docker / Container Manager |
| [1.3 Ubuntu VM (or any Linux)](#13-in-an-ubuntu-vm-or-any-linux) | Yes | If you prefer a VM |

In every case, the existing DSM SSH access to the repositories keeps working.

### 1.1 With Docker on the NAS (recommended)
On the NAS, over SSH:
```sh
cd /volume1/Documents/docker/gitwebsyno
# copy here: server.py, the gws/ and runner/ folders, Dockerfile, docker-compose.yml.modele, install-hooks.sh, README.md, MANUEL.md
# first install only: create your configuration from the template, then edit it
cp docker-compose.yml.modele docker-compose.yml
sudo docker compose up -d --build
sudo docker logs -f gitwebsyno        # Ctrl+C to exit
```
From a Mac, you can copy the files with:
```sh
scp -O -r server.py gws runner Dockerfile docker-compose.yml.modele install-hooks.sh README.md MANUEL.md \
    USER@NAS_IP:/volume1/Documents/docker/gitwebsyno/
```
The project ships `docker-compose.yml.modele` (template), not `docker-compose.yml`, so an update never overwrites your configuration. After an update, compare the two files to pick up any new settings.
The logs should show:
```
Explorateur Git : http://0.0.0.0:8080  (dépôts : /repos)
Base : /data/gitwebsyno.db
Compte administrateur theo créé avec le mot de passe : xxxxxxxx
N dépôt(s) trouvé(s), N organisation(s)
SSH intégré : port 2222 (utilisateur git)
```

### 1.2 Directly on DSM, without Docker
gitwebsyno only needs Python and git, which the NAS provides. **The built-in SSH server is not available in this mode** (it needs a dedicated sshd): clone over HTTPS, or with the usual DSM SSH access.

1. Install **Python 3** (3.9 or later) from Package Center. git comes with the Git Server package.
2. Copy the files, for example to `/volume1/Documents/gitwebsyno`:
   ```sh
   scp -O -r server.py gws install-hooks.sh README.md MANUEL.md USER@NAS_IP:/volume1/Documents/gitwebsyno/
   ```
3. First run, by hand:
   ```sh
   cd /volume1/Documents/gitwebsyno
   sudo env REPOS_DIR=/volume1/git DATA_DIR=/volume1/Documents/gitwebsyno/data PORT=8200 SSH_PORT=0 \
     HOOK_URL=http://127.0.0.1:8200 ADMIN_USER=theo SITE_TITLE="My repositories" python3 server.py
   ```
   Open `http://NAS_IP:8200`: the password for `theo` is printed in the terminal. Press Ctrl+C to stop.
4. Start at boot: **Control Panel → Task Scheduler → Create → Triggered Task → User-defined script**, user `root`, event **Boot-up**. Use the same command without `sudo`, followed by `>> /volume1/Documents/gitwebsyno/gitwebsyno.log 2>&1 &`.

Running as `root`, gitwebsyno gets past Synology ACLs as it does in the container, then gives the files it wrote back to their owner.
Lost password: `sudo env DATA_DIR=/volume1/Documents/gitwebsyno/data python3 server.py reset-admin`.

### 1.3 In an Ubuntu VM (or any Linux)
Everything works, including the built-in SSH server. The repositories stay on the NAS and are mounted in the VM over NFS, so DSM SSH access keeps working on the same folders.

**On the NAS**: Control Panel → File Services → **NFS** → enable. Then Shared Folder `git` → Edit → **NFS Permissions** → add the VM's IP, privilege **Read/Write**, squash **"No mapping"** (otherwise root cannot write to the repositories).

**In the VM**:
```sh
sudo apt install -y git openssh-server curl python3 nfs-common
sudo mkdir -p /srv/git /opt/gitwebsyno/data
echo "NAS_IP:/volume1/git /srv/git nfs defaults,_netdev 0 0" | sudo tee -a /etc/fstab
sudo mount /srv/git
# "git" account for SSH clones (same role as in the Docker image: uid 0, forced commands only)
sudo useradd -o -u 0 -g 0 -M -N -d /run/gitwebsyno -s /bin/sh git && sudo usermod -p '*' git
# the code
sudo git clone https://github.com/NaviStorm/gitwebsyno /opt/gitwebsyno-src
sudo cp -r /opt/gitwebsyno-src/server.py /opt/gitwebsyno-src/gws /opt/gitwebsyno/
```
systemd service, in `/etc/systemd/system/gitwebsyno.service`:
```ini
[Unit]
Description=gitwebsyno
After=network-online.target remote-fs.target
Wants=network-online.target

[Service]
Environment=REPOS_DIR=/srv/git DATA_DIR=/opt/gitwebsyno/data PORT=8200 SSH_PORT=2222
Environment=HOOK_URL=http://VM_IP:8200 ADMIN_USER=theo "SITE_TITLE=My repositories"
Environment=SSH_CLONE_URL=ssh://git@VM_IP:2222
ExecStart=/usr/bin/python3 /opt/gitwebsyno/server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```
```sh
sudo systemctl daemon-reload && sudo systemctl enable --now gitwebsyno
sudo journalctl -u gitwebsyno -n 20     # theo's password, "SSH intégré : port 2222"
```
- `HOOK_URL` must point to the VM: that is how pushes made through the NAS's DSM SSH notify gitwebsyno.
- The VM's own sshd stays on port 22 for administration. gitwebsyno's sshd only listens on 2222.
- Upgrade: `cd /opt/gitwebsyno-src && sudo git pull && sudo cp -r server.py gws /opt/gitwebsyno/ && sudo systemctl restart gitwebsyno`.
- Lost password: `sudo env DATA_DIR=/opt/gitwebsyno/data python3 /opt/gitwebsyno/server.py reset-admin`.
- Back up: `/opt/gitwebsyno/data`.

### What changed since the previous version
- **Sign-in is required.** Nobody can use gitwebsyno without an account. The name field in forms is gone: PRs, comments and merges carry the signed-in account.
- **New port 2222** for the built-in SSH server (open it in your firewall or router if you want access from outside).
- The code is split into modules in the `gws/` folder. `server.py` is now just a launcher: make sure you copy **the `gws/` folder** with it.
- The Docker image installs `openssh-server` and `curl` besides `git` (a few MB on disk, nothing more in memory until someone connects over SSH).
- Hooks move to version 2: they are reinstalled automatically at startup (`AUTO_HOOKS=1`). They authenticate to gitwebsyno with a key stored in `data/hook-secret`.
- **Existing DSM SSH access keeps working**: `ssh://USER@NAS_IP/volume1/git/…` is still valid, with the same protected branches.

### Rolling back
Put back the files from `_sauvegarde_avant_utilisateurs/` (and delete the `gws/` folder), then run `sudo docker compose up -d --build` again. The database keeps its new tables, which are simply ignored. The v2 hooks stay in the repositories: they still run, but the old version rejects their calls until you reinstall them from its settings.

### Settings
With Docker, in `docker-compose.yml` (`environment:`). Without Docker, as environment variables (`env …` or systemd `Environment=`). Outside Docker, also set `REPOS_DIR` (repositories folder, default `/repos`), `DATA_DIR` (database and keys, default `/data`) and `PORT` (default 8080).

| Variable | Purpose |
|---|---|
| `SITE_TITLE` | Title shown |
| `SITE_TITLE_EN` | Title shown in English. By default, “Dépôts NovaOS” becomes “NovaOS repositories” |
| `ADMIN_USER` / `ADMIN_PASSWORD` | Administrator account created at startup if it does not exist. Without a password, a random one is written to the logs |
| `SSH_PORT` | Port of the built-in SSH server (`2222`). `0` disables it |
| `SSH_CLONE_URL` | Start of the SSH addresses shown, e.g. `ssh://git@my-nas.example:2222` |
| `SSH_PUBLIC_PORT` | SSH port as seen from client machines, if `SSH_CLONE_URL` is not set (`2222`) |
| `HTTP_CLONE_URL` | Start of the HTTPS addresses shown, e.g. `https://git.my-nas.example`. Defaults to the browser's address |
| `SECURE_COOKIES` | `1`: the sign-in cookie is only sent over HTTPS |
| `MAX_PUSH_MB` | Maximum size of an HTTP push (default 2048 MB) |
| `CI_FILES_MAX_MB` | Maximum size of the artifacts of a CI job (2048 MB by default) |
| `GITHUB_URL` | GitHub address used to publish the CI status (`https://github.com` by default; change it for GitHub Enterprise Server) |
| `OSV_URL` | Vulnerability database used by dependency alerts (`https://api.osv.dev` by default; empty: feature off for the whole server) |
| `BACKUP_DIR` | Default automatic backup folder (`/backup`, mount it from another volume; can be changed in Administration → Backup) |
| `TZ` | Container time zone, for example `Europe/Paris` (backup time) |
| `CLONE_URL_PREFIX` | Legacy DSM SSH address, shown to administrators only |
| `PUBLIC_URL` | Address of the links printed in the terminal on push |
| `HOOK_URL` | Address hooks use to reach gitwebsyno during a DSM SSH push (`http://127.0.0.1:8200`) |
| `AUTO_HOOKS` | `1` installs or updates the hooks in repositories (checked every minute) |

---

## 2. Accounts and sign-in

### The first administrator
Three ways, pick one:
1. **`ADMIN_USER` in `docker-compose.yml`** (recommended): the account is created at first startup. The password is `ADMIN_PASSWORD`, or a random password printed in `sudo docker logs gitwebsyno`.
2. **First-run wizard**: as long as no account exists, `http://NAS_IP:8200` opens the "Créer le compte administrateur" (create the administrator account) page. It is only reachable from the local network, and it disappears once the account exists.
3. **Recovery command**, if you lose the password (outside Docker: see 1.2 and 1.3):
   ```sh
   sudo docker exec gitwebsyno reset-admin           # new password for the first administrator
   sudo docker exec gitwebsyno reset-admin alice     # for a given account (created as admin if missing)
   ```
   The new password is printed in the terminal, and that account's open sessions are closed.

### Creating accounts
**Administration → Utilisateurs (Users) → Nouvel utilisateur (New user)**: user name, full name, email, temporary password. Options:
- **Peut créer des dépôts personnels** (may create personal repositories, in `/volume1/git/<user name>/`), with an optional **quota** in the account page.
- **Administrateur** (administrator): sees and manages everything (accounts, organizations, all repositories).

On an account's page, an administrator can also disable it, change its password, delete it, see its access, and set the **linked DSM account**: PRs created by a DSM SSH push from that account then carry its gitwebsyno name.

### My account
Click your name at the top right ("Mon compte"):
- full name and email (used for merge commits, initial READMEs and notifications);
- **Me prévenir par e-mail** (email me): untick it to stop receiving notifications;
- password;
- **SSH keys** ("Clés SSH");
- **access tokens** ("Jetons d'accès", read-only or read-write), used as the password for git over HTTPS and for the API. A token is only shown once, when it is created. It **expires** after 30, 90 (default) or 365 days, or never: the list shows when (“expires in 2 months”, “expired”). An expired token is refused; create a new one and revoke the old one.

### Two-factor authentication (2FA)
**My account → Two-factor authentication → Enable**: scan the QR code with an authenticator app (Google Authenticator, Authy, 1Password, Bitwarden, FreeOTP…) or enter the key by hand, then type the 6-digit code it shows. Write down the **10 recovery codes** shown only once.
- Sign-in: password, then the code from your phone (or a recovery code, each usable once).
- **Git over HTTPS**: the password is no longer accepted, use an **access token** (above). SSH keys are unchanged.
- **New recovery codes** (with a code) replaces the old ones; **Disable** asks for the password and a code.
- Lost phone and codes: an administrator opens **Administration → Users → (name)** and clicks **Disable 2FA** (logged).

### Sign-in link sent by email
As an option, the sign-in page offers **Email me a sign-in link**: enter your username or address, and gitwebsyno sends you a one-time link valid for 15 minutes. The link opens a page with a **Sign in** button. If two-factor authentication is on for your account, its code is asked next.

- The administrator turns it on in **Administration → Email → Sign-in link sent by email** (the SMTP server must be set up).
- The account needs an email address. The page gives the same answer whether the account exists or not, and one account gets at most one link per minute.
- Security relies on the mailbox: anyone with access to it can sign in. 2FA protects against that.
- Git over HTTPS is not affected: it still asks for the password or a token.

### Passkeys
A passkey signs you in without a password, using your device's fingerprint, face or PIN: Touch ID, Face ID, Windows Hello, phone or security key.

- **Add**: **My account → Passkeys**, name the key ("MacBook"), then **Add a passkey** and confirm on the device. You can have several, one per device. With iCloud or Google, the key syncs to your other devices.
- **Sign in**: on the sign-in page, **Sign in with a passkey**, without typing a username.
- When the device verifies it is you (fingerprint, face, PIN), the passkey also replaces the 2FA code. Otherwise, for example with a USB key without a PIN, the 2FA code is asked if you turned it on.
- **Delete**: **Delete** button next to the key. The password always keeps working.
- ⚠ Browsers only accept passkeys on a secure page: gitwebsyno must be opened over **HTTPS** (for example behind the DSM reverse proxy with a certificate), not `http://192.168.…`.
- Git over HTTPS is not affected.

### Sign-in with a directory or identity provider (LDAP, OpenID Connect, GitHub)
The administrator can add other ways to sign in under **Administration → Sign in**. Local passwords, passkeys and 2FA remain available; git over HTTPS is not affected (tokens, SSH keys or git browser sign-in).

- **LDAP (directory)**: tick **Accept the directory password**, enter the server (`ldap://nas.local:389` or `ldaps://…:636`) and the **DN template**, where `{username}` is replaced by the username entered: `uid={username},cn=users,dc=…` for Synology Directory Server, `{username}@domain.local` for Active Directory. The **Test** button checks a username and password. The sign-in page does not change: type your username and directory password. The gitwebsyno account with the same username is used.
- **OpenID Connect** (Synology SSO Server, Authentik, Keycloak, Google, Microsoft…): register gitwebsyno with the provider using the redirect URL shown, then fill in the issuer, client ID and client secret. A **Sign in with …** button appears on the sign-in page.
- **GitHub**: create an “OAuth App” in GitHub → Settings → Developer settings with the callback URL shown, then paste the client ID and secret. The **Sign in with GitHub** button appears.
- **Which account?** An identity already linked opens the linked account; otherwise the account with the same verified e-mail (if there is exactly one). Otherwise sign-in is refused, unless **Automatically create an account** is ticked (avoid it with GitHub, which would open gitwebsyno to any GitHub account).
- **Link or unlink**: **My account → Linked accounts**, **Link** next to the provider (you go through its sign-in page), or **Unlink**.
- If the account has 2FA, the code is asked after the provider.

### In-app notifications (the bell)
The **bell** in the header shows the number of unread notifications; it opens the **Notifications** page (**Unread** / **All** tabs, **✓** to mark a line as read, **Mark all as read**).
- They go to the same people as emails: mentions, assignment, review requests (including CODEOWNERS), participants, subscriptions. The person who acted isn't notified, nor anyone without access (a guest gets nothing about pull requests).
- They work **even without an SMTP server** and without an email address.
- Opening the issue or pull request marks its notifications as read. Read notifications are deleted after 90 days.

### Emails and notifications (external SMTP server)
The NAS cannot send email, so gitwebsyno connects to an external SMTP server. Administration → **E-mails**:

| Field | Example |
|---|---|
| Server ("Serveur") | `smtp.gmail.com`, `smtp-mail.outlook.com`, `ssl0.ovh.net`, `smtp-relay.brevo.com`, your ISP's server… |
| Encryption and port | **STARTTLS / 587** (most common), **SSL/TLS / 465**, or none / 25 for a relay on the local network |
| User name, password | The mail account. Gmail, Outlook, iCloud: create an **app password** (the usual password is refused) |
| Sender address | Often has to be the SMTP account's own address |
| Sender name | Shown in the inbox (defaults to `SITE_TITLE`) |

Tick **Envoyer les notifications par e-mail** (send notifications by email), then **Enregistrer et envoyer un e-mail de test** (save and send a test email; the form is saved first): on failure, the reason is shown (server unreachable, wrong port, password refused, certificate…). The password is kept in `data/gitwebsyno.db`; leave the field empty to keep it.

Who gets what (never the person who acted; only active accounts that have an email, the "email me" box ticked and access to the repository):
- **@mention** in an issue, a PR, a comment or a review: the person mentioned;
- **comment or reply** on an issue: its author, the assignee and earlier commenters;
- **assigning** an issue: the assignee;
- **comment, merge, close, reopen, PR ready for review**: the PR author, requested reviewers and earlier commenters;
- **review requested**: the person, or every member of the team;
- **approval or changes requested**: the PR author.

Emails are sent in the background (a page never waits for the mail server), and all the emails of one issue or PR are grouped into one thread in the mail client. Links use `PUBLIC_URL` (otherwise the last address used in the browser): set it if gitwebsyno is behind the reverse proxy. The result of the last send is shown below the form, and errors go to the logs ("E-mail non envoyé : …").

---

## 3. Organizations

An organization is a folder under `/volume1/git`: `/volume1/git/novaos/app.git` is the `app` repository of the `novaos` organization, at `http://NAS_IP:8200/novaos/app`.

- **Create**: Administration → Organisations → Nouvelle organisation (new organization). If a top-level repository already has that name, tick "le déplacer dans l'organisation" (move it into the organization): `novaos` becomes `novaos/novaos`.
- A folder that contains repositories and does not match any account automatically becomes an organization.
- **Organization page** (`/novaos`): description and repositories, then the **Équipes** (Teams), **Membres** (Members) and **Paramètres** (Settings) tabs.
- **Settings** (owners): description, option "les membres en écriture peuvent créer des dépôts" (members with write access may create repositories), folder rename (PRs, teams and permissions follow). Deletion is reserved for administrators and only possible once the organization is empty.
- Repositories left at the top level (`/volume1/git/tool.git`) work as before. Only administrators can access them, plus people or teams added directly to the repository.
- **Personal spaces**: `/volume1/git/alice/…` belongs to the `alice` account, which owns it.
- One level only: no sub-organizations.

The home page lists your favorite repositories, your organizations, then the repositories outside organizations that you can see. An organization is only visible to its members (direct, through a team, or through a repository).

---

## 4. Roles, teams and repository access

### The six roles (as in GitLab)
| Role | What it allows |
|---|---|
| **Invité** (Guest) | View issues and the Kanban board, create issues, comment, react. **No code access** (no clone, PRs or releases) |
| **Planificateur** (Planner) | Also: edit, assign, label, set milestones, close and reopen issues, move board cards |
| **Rapporteur** (Reporter) | Also: view and clone the code, commits, PRs, releases and CI. No push |
| **Développeur** (Developer) | Also: push to unprotected branches, open, edit, close and merge PRs, create releases |
| **Mainteneur** (Maintainer) | Also: repository settings (access, protected branches, webhooks, templates, deploy keys), except the Owner role; merge and push on protected branches reserved to maintainers |
| **Propriétaire** (Owner) | Everything: also rename, transfer, archive, delete the repository, delete issues, grant the Owner role. On an organization: members, teams, creating repositories |

Former roles were converted automatically (version 2026.12.20.25): **Lecture** (read) and **Demandes** (issues) → **Reporter**, **Écriture** (write) → **Developer**, **Owner** unchanged. Write access tokens follow their owner's role; read-only ones stop at Reporter.

On protected branches (**Paramètres → Branches**), "who may merge" and "who may push directly" offer: developers, maintainers and owners; **maintainers and owners**; owners only; or a team.

### Where to grant a role
- **On the whole organization**: the organization's **Membres** tab (one user), or a **team** role "sur toute l'organisation" (on the whole organization).
- **On a single repository**: repository → **Paramètres → Accès** (Settings → Access). Add **a user** or **a team** there, each with its own role. You pick among the **global teams** and, for an organization repository, that organization's teams. The role (read, write, owner) is chosen team by team.
- **From a user's page**: **Administration → Users → (name)**, **Access** section. Each repository where they have direct access has a role menu (the change applies at once) and a **Remove** button; **Grant access** adds them to another repository. Access coming from a team is shown there (“through team …”) but is managed in the team. Every change is recorded in the **Log**.
- **In a team**: team page → **Dépôts** (repositories: add a repository with a role; administrators and organization owners).

When several permissions apply (organization member, teams, direct grant), **the highest one wins**. An administrator has every permission everywhere.

### Teams
A team is a group of users you grant permissions to all at once. There are two kinds:
- **Global teams**, independent of organizations: the **Équipes** (Teams) menu at the top of the page (`/-/teams`). Administrators create them (**Nouvelle équipe**, new team: name, description) and delete them. They can be added to any repository.
- **Organization teams**: organization → **Équipes → Nouvelle équipe**, which can also have a role on the whole organization (or "Aucun" (none) to grant only the listed repositories). Organization owners manage them.

On a team page: members (add, remove), repositories and per-repository role, editing, history and deletion.

**Maintainers.** On the team page, **Nommer mainteneur** (make maintainer) next to a member. A maintainer manages the team without being an administrator: adds and removes members, appoints other maintainers, changes the name and description. A maintainer can neither delete the team nor grant it access to repositories (that is up to repository owners, in Settings → Access).

### Who has access to a repository
Repository → Paramètres → Accès → **Qui a accès** (who has access): each person, their effective role and where it comes from (administrator, personal repository, organization member, direct access, team X…).

### History
Every permission change is recorded with its author and date: accounts created, deleted or deactivated, administrator rights, team members and maintainers, organization roles, repository access, deploy keys, protected-branch settings.
- Repository → Paramètres → **Historique des accès** (access history);
- team page → **Historique de l'équipe** (team history, for maintainers and managers);
- **Administration → Journal** (log): everything, the last 500 changes.

### Protected branches and teams
Repository → Paramètres → Branches:
- **Who may merge a PR into a protected branch**: all members with write access (default), repository owners only, or **one specific team**.
- **Who may push directly to a protected branch**: nobody (default, a pull request is required), owners, or **a team**. Applies to gitwebsyno's HTTPS and SSH (port 2222) pushes. Pushes through DSM's SSH are still refused.
- **Require an approved review**: merging into a protected branch needs at least one approval and no pending change request.
- **Require CI to pass**: merging waits for a ✓ CI on the source branch's latest commit (see the CI section).

---

## 5. Creating a repository
**＋ Nouveau dépôt** (new repository) button at the top of the page: owner (your personal space, an organization, or the top level for an administrator), name, description, default branch, and optionally an initial README. gitwebsyno runs `git init --bare`, installs the hooks and makes you owner.

Who can create: organization owners (and members with write access if the option is enabled), every user in their personal space (unless the administrator disabled it), administrators anywhere.

---

## 6. Cloning and pushing

A repository's clone button offers several addresses (HTTPS, SSH, and DSM SSH for administrators). Your choice is remembered.

### Over HTTPS (or HTTP on the local network)
```sh
git clone http://NAS_IP:8200/novaos/app.git
```
git asks for your gitwebsyno user name and password, or a **token** instead of the password (recommended). On a Mac, the keychain remembers them. Permissions are checked on every clone and push: read to clone, write to push. After 10 failed authentications in 10 minutes, an address is blocked for a few minutes.

For real HTTPS from outside, use DSM's reverse proxy (Control Panel → Login Portal → Advanced → Reverse Proxy) to `http://localhost:8200`, then set `HTTP_CLONE_URL=https://git.my-nas.example` and `SECURE_COOKIES=1`.

### Connect git through the browser (like `gh auth login`)
No more typing a password or copying a token: on the first push, git opens the browser, you authorize the computer on gitwebsyno, and the new token is stored in the keychain. Do this once per computer (macOS or Linux, Python 3); the exact commands, with your NAS address, are in **My account → Connect git through the browser**:
```sh
curl -fsSL https://git.my-nas.example/-/tools/git-credential-gitwebsyno -o ~/.local/bin/git-credential-gitwebsyno
chmod +x ~/.local/bin/git-credential-gitwebsyno
~/.local/bin/git-credential-gitwebsyno setup https://git.my-nas.example
```
- `setup` configures git for this server only: the keychain first (macOS: `osxkeychain`), then browser sign-in.
- On the first `git push`, `git pull` or `git clone`, the terminal shows a code (`ABCD-EFGH`) and opens **/-/device**. Sign in if needed (password, 2FA, passkey), check that the code matches, then **Authorize**. git gets its token within seconds.
- The token (read and write, valid for 1 year) shows up in **My account → Tokens** under the computer's name. Revoke it to cut access: git then erases the token from the keychain and browser sign-in starts again.
- `git-credential-gitwebsyno login https://…` signs in right away; `logout` forgets the token from the keychain.
- The code expires after 15 minutes. On another device, just open the address shown and enter the code.

### Over SSH, with gitwebsyno's SSH server
1. Add your public key in **Mon compte → Clés SSH** (My account → SSH keys): the content of `~/.ssh/id_ed25519.pub`. A key can belong to only one account.
2. Clone:
   ```sh
   git clone ssh://git@my-nas.example:2222/novaos/app.git
   ```
   Everyone connects as the `git` user: the key tells gitwebsyno who you are. Test: `ssh -p 2222 git@my-nas.example` answers "Bonjour theo ! …".
3. Handy, in `~/.ssh/config`:
   ```
   Host gws
     HostName my-nas.example
     Port 2222
     User git
   ```
   then `git clone gws:novaos/app.git`.

Only git commands go through (no shell, no port forwarding).

### Deploy keys
Repository → Paramètres → **Clés de déploiement** (deploy keys): an SSH key that only opens this repository, read-only (default) or with push. Ideal for a server or CI.

### Over DSM SSH (as before)
`ssh://USER@NAS_IP/volume1/git/novaos/app.git` still works for DSM accounts. This path goes through Git Server, not gitwebsyno: protected branches and archiving apply, but gitwebsyno roles do not.

### Large files: Git LFS
gitwebsyno is a Git LFS server: large files (videos, source images, archives…) are stored separately and do not bloat the history.

```sh
git lfs install                 # once per computer
git lfs track "*.psd" "*.mp4"   # in the repository
git add .gitattributes
git add mockup.psd && git commit -m "Mockup" && git push
```

- Nothing to configure on the server: pushing sends the tracked files to gitwebsyno, over HTTPS (same credentials as git) or over SSH through gitwebsyno's SSH server. Read access is enough to download them; push access is needed to upload. A read-only deploy key also downloads LFS files.
- In the interface, an LFS file shows the **LFS** badge and its real size; **Raw** and image previews give its content.
- **Locks**: `git lfs lock file.psd` reserves a file, `git lfs locks` lists the locks, `git lfs unlock` releases it. git-lfs enforces them on each computer: with `git lfs track --lockable` and `git config lfs.locksverify true`, the file stays read-only for others and their push is refused if they changed it. A maintainer can force an unlock (`git lfs unlock --force`, or Settings → **Git LFS**, which also shows the space used).
- Files are kept in the repository folder (`lfs/objects`), copied into forks and into backups. DSM SSH (Git Server) does not serve LFS.
- Maximum file size: `MAX_PUSH_MB` (2 GB by default).

### After a move or rename
```sh
git remote set-url origin ssh://git@my-nas.example:2222/novaos/novaos.git
```

---

## 7. Issues (« Demandes »)
A repository's **Demandes** (issues) tab: bugs, ideas, tasks. Each issue has a number (`#1`, `#2`…), a title, a Markdown description, comments, labels and an assignee.

- **Nouvelle demande** (new issue): title, description, comma-separated labels (`bug, idea, urgent`), assignee (among people with at least the Demandes role).
- **Issue page** (laid out like GitHub):
  - at the top, the title and its number, the **Modifier** (edit) button for the title and description (also reachable from the pencil next to the title and from **✎ Modifier** in the description header), the **Nouvelle demande** (new issue) button, then the state (Ouverte / Fermée, open / closed), the author and the number of comments;
  - on the left, the description (framed in blue, like every message from the issue's author), then the thread: comments and events ("X s'est assigné(e) la demande" (assigned themselves), label changes, "a ajouté la demande au jalon v1.0" (added to milestone v1.0), closing…), each with its icon;
  - at the bottom, **Ajouter un commentaire** (add a comment): **Écrire** / **Aperçu** (write / preview) tabs, the Markdown toolbar, then the **Fermer la demande** (close; or **Rouvrir la demande**, reopen) and **Commenter** (comment) buttons. Text typed before clicking Close is posted as a comment, then the issue is closed;
  - on the right, a sidebar: **Assignée à** (assignee; the gear opens the list, and a **s'assigner** (assign yourself) link appears when nobody is assigned), **Étiquettes** (labels), **Jalon** (milestone), **Notifications**, **Participants**, then **Copier le lien** (copy link), **Nouvelle demande** and, for owners, **Supprimer la demande** (delete). On a narrow screen the sidebar moves below the thread.
- **Milestone** (Jalon): a free name (`v1.0`, `Sprint 3`…), suggested from the milestones already used in the repository. It shows in the list; clicking it shows only that milestone's issues. Leave it empty to remove the milestone.
- **Notifications**: you get an issue's e-mails if you opened it, wrote in it, are assigned to it or are mentioned in it. **S'abonner** (subscribe) follows an issue without taking part; **Se désabonner** (unsubscribe) stops those e-mails (an @mention or an assignment still reaches you).
- **Participants**: the author and everyone who commented.
- **Private note**: "Note privée" checkbox when creating an issue. The issue (yellow **🔒 Privée** badge) is visible only to its author and to gitwebsyno **administrators**; repository owners and other members don't see it in the list, in the counter, or at its address (page not found). No e-mail, no @mention suggestions, no assignee. The author (or an administrator) edits, comments, closes and can **delete** it; that deletion is not recorded in the access history. **Rendre publique** (make public; right-hand sidebar, "Visibilité") shows it to everyone with access to the repository; it can't be made private again. Numbers are shared by all issues, so others see a gap in the numbering. The note isn't encrypted: it stays readable in the SQLite database on the NAS.
- **List**: open or closed, text filter, click a label or a milestone to show only the issues that carry it.
- **Delete** (**Supprimer la demande**, at the bottom of the right-hand sidebar): repository owners only. Deleting also removes the comments and is recorded in the repository's access history.
- Archived repository: issues stay visible, read-only.
- **Replying**: **↩ Répondre** (reply) button in the header of the description, of each comment and of each reply (and at the bottom of each thread). Replies are shown indented, as a thread. Replying to a reply adds to the same thread and pre-fills `@author`. **Commenter** (comment, at the bottom of the page) adds a new comment, outside any thread.
- **Editing a comment**: **✎ Modifier** (edit) button on your own comments and replies (whatever your role). The edited text is marked "(modifié)" (edited). Only the author can edit a comment. The issue description is edited with the **Modifier** button at the top of the page (Demandes role or higher).
- **Deleting a comment**: **🗑 Supprimer** (delete) button (with confirmation), shown to the comment's author and to administrators, and to nobody else. A comment that has replies is replaced by "Commentaire supprimé…" (comment deleted) so the thread is kept. When an administrator deletes someone else's comment, it is recorded in the repository's access history.

### Writing: Markdown toolbar and @mentions
Every text box (issues, comments, replies, pull requests) has an icon toolbar: heading, bold, italic, strikethrough, quote, code, code block, link, bulleted list, numbered list, task list, divider, **table** (a grid lets you pick the number of columns and rows), mention. The **Écrire** / **Aperçu** (write / preview) tabs, on the left of the toolbar, show the result before sending; you can send straight from the preview. Shortcuts: Cmd/Ctrl+B (bold), Cmd/Ctrl+I (italic), Cmd/Ctrl+K (link), Cmd/Ctrl+Enter (send).

Type **@**: the list appears and narrows as you type. First the **teams** with access to the repository (in purple), then a separator, then the **people**. Click, or arrows then Enter or Tab, to insert; Esc to close. In displayed text, each `@username` becomes a link to their space, and each `@team` (or `@organization/team`) a purple link to the team page.

Mentioning a team emails **all its members** (if they have an address and notifications on). An issue can also be **assigned to a team** with access to the repository (the "Assignée à" list): all its members are then notified. When the assignment changes or is removed, the previous assignee (the person, or each member of the team) is emailed too.

| Action | Guest | Planner | Reporter, Developer, Maintainer | Owner |
|---|---|---|---|---|
| View, create, comment | ✓ | ✓ | ✓ | ✓ |
| Edit, assign, label, milestone, close, reopen | | ✓ | ✓ | ✓ |
| Delete | | | | ✓ |

### Issue templates
**New issue** first offers a choice of templates (as on GitHub): a template prefills the title, description and labels. **Open a blank issue** skips it.

- Out of the box, two default templates: **Report a bug** (`bug` label, sections “What happens”, “What should happen”, “Steps to reproduce”…) and **Suggest an improvement** (`enhancement` label).
- **Settings → Templates** (maintainers and owners): add your own templates (name, short description, title prefix such as `[Bug] `, labels, suggested text), edit or delete them. As soon as a repository has templates of its own, the default ones are no longer offered. **Don't offer the default templates** opens the blank form directly.
- The default branch's `.github/ISSUE_TEMPLATE/*.md` (or `.gitwebsyno/ISSUE_TEMPLATE/*.md`) files are read too, with their usual header:

```
---
name: Question
about: Ask a question
title: "[Q] "
labels: question, help
---
Your question:
```

### Reactions
Under the description and under each comment, the **☺⁺** button adds a reaction: 👍 👎 😄 🎉 😕 ❤️ 🚀 👀. Clicking an existing reaction adds or removes yours; hovering shows who reacted. The Guest role is enough. Reactions don't send email.

### Kanban board
The repository's **Board** tab, right of **Issues** (or the **▦ Board** button in the issue list; address `…/-/board`). Three columns:

| Column | Issues |
|---|---|
| **To do** | open, not started yet |
| **In progress** | open, marked in progress |
| **Done** | closed (the 50 most recent) |

- **Drag a card** from one column to another, or use its **←** **→** arrows (handy on a phone). Moving it to **Done** closes the issue; moving it out of **Done** reopens it. Each move shows up in the issue's timeline (“moved this issue to “In progress””).
- The list's label and milestone filters also apply to the board.
- Moving a card needs the Planner role (or higher), like closing an issue. With the Guest role, the board is read-only.
- An issue closed by a commit (`Fixes #12`) moves to **Done** by itself.

### Sub-tasks
The **Sub-tasks** box, below an issue's description, splits up a large piece of work. A sub-task is an ordinary issue, with its own number, assignee and labels.

- **Add** creates an issue from a title; **Attach** takes an existing issue of the repository by number; **Detach** makes it independent.
- The box, the issue list and the board show progress (`☑ 2/5`). Closing every sub-task does not close the parent issue, and vice versa.
- A sub-task can have its own sub-tasks, but only one parent. If the parent is deleted, its sub-tasks remain, without a parent.
- A private note has neither sub-tasks nor a parent.
- The Planner role (or higher) is needed to change them.

### Time tracking
Right column of an issue, **Time** section:

- the gear saves an **estimate** (leave it empty to remove it);
- **Add time** logs a duration, a day and an optional note. Write `1h30`, `45m`, `1.5h` or `2d` (a day counts as 8 h, a week `w` as 5 days);
- the total compares time spent with the estimate, then adds that of the sub-tasks;
- **Entries** lists the details. Everyone can delete their own entries, an administrator all of them.

The **⏱ Time spent** button of the issue list (`…/-/time`) gives totals by person and by issue over a period, the current month by default. Logging time requires the Planner role; anyone who can see the issues can also see the times.

### Closing an issue from a commit
Write the issue number in the commit message, after a keyword:

```
git commit -m "Fix the menu layout (fixes #12)"
git commit -m "New form, closes #3, #4"
```

- Recognized keywords (any case): `fix`, `fixes`, `fixed`, `close`, `closes`, `closed`, `resolve`, `resolves`, `resolved`, and the French `corrige`, `ferme`, `résout`, `résolu`. Several numbers: `fixes #3, #4` or `fixes #3 and #4`.
- The issue is **closed when the commit reaches the default branch** (direct push, or merge of a PR). Its timeline shows “closed this issue with commit …”, linking to the commit, and people following the issue get the usual email.
- On another branch, the issue only gets a mention (“mentioned this issue in commit …”); it will be closed on merge.
- A plain `#12` without a keyword also adds that mention.
- A PR's title and description work the same way: `Fixes #12` in the description closes the issue when the PR is merged into the default branch.

### Creating or assigning an issue on push
```
git push -o issue.title="Check the translations" -o issue.assignee=marie -o issue.labels=doc origin main
git push -o issue=12 -o issue.assignee=marie origin my-branch
```

| Option | Effect |
|---|---|
| `issue.title=…` | creates an issue with this title |
| `issue.description=…` | its description (`\n` for a line break); on an existing issue, adds a comment |
| `issue.labels=bug,urgent` | its labels |
| `issue.assignee=username` | assigns it (a person with at least the Planner role) |
| `issue.milestone=v1.0` | its milestone |
| `issue=12` | acts on issue #12 instead of creating one |

You need the Planner role (or higher) on the repository. The result is shown in the terminal (`Issue #5 created: http://…`). `pr.…` and `issue.…` options can be combined in the same push.

### Discussions
**Discussions** tab: questions, ideas, announcements, anything that is not a task to close. They have their own numbering and follow the repository's permissions: anyone with access, even Guest, can see them and post.

- **Categories**: General, Ideas, Q&A, Announcements (posted by maintainers), Show and tell. The left column filters by category; the tabs show open discussions, closed ones, or **unanswered** questions.
- **Chosen answer**: in **Q&A**, the author of the question (or a Planner) clicks **✓ Mark as answer** under a comment. The question is then marked **✓ Answered**, with a direct link to the answer, whose author is notified.
- Reply threads, reactions, @mentions, editing and deleting a comment, **Subscribe**: same as issues. Notifications show up in the bell and by email.
- **Lock**: only Planners and above can still post. **Pin**: the discussion stays at the top of the list.
- Search has a **Discussions** tab.
- **Turn off**: **Settings → General → Discussions**. The tab and pages disappear, nothing is deleted.

| Action | Guest | Planner, Reporter, Developer | Maintainer | Owner |
|---|---|---|---|---|
| See, start, reply, react | ✓ | ✓ | ✓ | ✓ |
| Edit, close, choose the answer | their own | ✓ | ✓ | ✓ |
| Lock | | ✓ | ✓ | ✓ |
| Post an announcement, pin | | | ✓ | ✓ |
| Delete | | | | ✓ |

---

## 8. The pull request cycle

```
git switch -c my-branch   →  commits  →  git push (with or without -o)  →  PR
     →  review / comments  →  more pushes if needed  →  Merge
```

### Creating a PR on push (fastest)
```sh
git switch -c feature/login
# … commits …
git push -o pr.title="Login screen" origin feature/login
```
Terminal output:
```
remote: gitwebsyno
remote:   PR #3 créée (feature/login → main) : http://NAS_IP:8200/novaos/app/-/pull/3
```
This works over HTTPS, gitwebsyno SSH and DSM SSH. The PR carries your account name (or the linked DSM account's, see section 2).

Available options, combinable:
| Option | Effect |
|---|---|
| `-o pr` | Creates the PR, titled with the last commit message |
| `-o pr.title="…"` | Title |
| `-o pr.target=develop` | Target branch (defaults to the repository's default branch) |
| `-o pr.description="Line 1\nLine 2"` | Markdown description. `\n` is a line break |
| `-o pr.template="…"` | Fills in the description (and the title, if not given) from this pull request template |
| `-o pr.draft` | Creates the PR as a draft |

> Options are only read when the push sends new commits. If git answers "Everything up-to-date", no hook runs: create the PR from the browser instead.

Tip: an alias to go faster.
```sh
git config --global alias.pr '!f() { git push -u -o pr.title="$1" origin HEAD; }; f'
git pr "My title"
```

### Creating a PR from the browser
- Repository → **Pull requests** tab → **Nouvelle pull request** (write role). Pick the **target** and **source**, check the diff, then enter the title and description, and tick Brouillon (draft) if needed.
- Or click the yellow banner "La branche X a été poussée… → Ouvrir une pull request" (branch X was pushed… → open a pull request).
- Or follow the link printed by a plain `git push`.

### Pull request templates
A template prefills the description of a new pull request (for example: what changes, how to test). Without a template, the description comes from the commits, as before.

- **Settings → Templates → Pull request templates** (maintainers and owners): name, short description, title prefix and suggested text. The prefix goes before the title taken from the commits.
- Files on the default branch are read too, as on GitHub: `PULL_REQUEST_TEMPLATE.md` and the `PULL_REQUEST_TEMPLATE/*.md` folder, in `.gitwebsyno/`, `.github/`, `docs/` or at the root (the first place that has any). The `name:`, `about:`, `title:` header is optional.
- The first template is applied by default; a menu above the title offers the others or **No template**. Switch templates before writing: the page reloads.
- `{commits}` in the text is replaced with the description taken from the commits (the commit message, or the list if there are several).
- On push: `git push -o pr.template="Template name"`. Without this option, no template is applied. A PR proposed from a fork uses the original repository's templates.

### Updating, reviewing, commenting
- Pushing new commits to the source branch updates the PR. The diff is recomputed on each view.
- PR page: **Conversation**, **Commits**, **Fichiers modifiés** (files changed, unified or side by side).
- Any reporter (or higher) can comment. The PR author and developers can **edit**, **close**, **reopen** it or turn it back into a draft.

### Commenting on a line and suggesting a change
- **Fichiers modifiés** (Files changed) tab, unified view: hover a line, click the blue **+**, write your comment, **Comment**. The comment shows under the line, and in the **Conversation** with the file, line number and code. PR participants are emailed.
- **Suggest a change** (added or unchanged lines) inserts a block:
  ````
  ```suggestion
  new text of the line
  ```
  ````
  It shows as a small "before / after" diff. **Apply suggestion** commits to the source branch, in the name of the person applying, with the suggestion's author as `Co-authored-by` (Developer role; source branch not protected, or direct push allowed). A suggestion may span several lines: they replace the commented line.
- After new commits, a comment stays under its line as long as it keeps the same number and text; otherwise it only shows in the Conversation, marked **outdated**.
- **Resolve** collapses the comment (the PR author, the comment's author, or a developer). An applied suggestion is resolved automatically.

### Requesting a review (from a person or a team)
The PR's **Revues** (reviews) box: a member with write access picks a reviewer (a person with access to the repository, or **a team**) then **Demander une revue** (request a review). Anyone with access to the repository, except the author, can then **Approuver** (approve) or **Demander des modifications** (request changes), with an optional comment. When a member of the requested team answers, their review counts for the team. Each request's status (pending, approved, changes requested) shows in the box and in the conversation. If the repository requires an approved review, the merge button only appears once the PR is approved.

### CODEOWNERS: automatic reviewers
A `CODEOWNERS` file on the target branch (at the root, or in `.github/`, `.gitlab/`, `docs/` or `.gitwebsyno/`) names the code owners, as on GitHub:
```
# pattern          owners
*                  @theo
/docs/             @documentation        # global team (or @organization/team)
*.py               @alice bob@example.com # username or an account's email
```
- The **last** rule matching a file wins. Patterns follow `.gitignore`: `*`, `**`, leading `/` = from the root, trailing `/` = a folder.
- When a PR is opened (not as a draft), marked ready, and on each push, the owners of the changed files get a **review request** (**CODEOWNERS** badge, email). The PR author is never asked.
- **Paramètres → Branches** (Settings → Branches): "Require approval from a code owner" blocks merging into a protected branch until an owner concerned (a listed person, or a member of a listed team) has approved.

### Merging
Developer role required (and, for a protected branch, the repository's "who may merge" rule, plus an approved review if the repository requires one).
| Method | Result on the target |
|---|---|
| Commit de fusion (merge commit) | A "Fusion de la PR #n" commit with two parents, keeping the full history |
| Squash | A single "Title (#n)" commit listing the merged commits |
| Rebase | The PR commits are replayed one by one on top of the target (linear history, no merge commit). Authors are kept; on a conflict, the merge is refused |
| Avance rapide (fast-forward) | The target moves up to the source, without a merge commit. Only offered when possible |

The merge commit carries your full name and email (My account). The **Supprimer la branche source** (delete source branch) box is ticked by default (see **Merged branches** below). Then, on your Mac:
```sh
git switch main && git pull
git branch -d feature/login
git fetch --prune
```

### Merged branches
- **Settings → Branches → Delete the source branch after merging a PR**: sets the box on the PR page (you can still change it for one merge) and applies to API merges that don't give `delete_branch`. Until these settings are saved for the first time, the box is ticked and the API keeps the branch.
- **Branches → Merged branches** (Developer role): the list of branches whose content is all in the default branch already, including squashed or rebased PRs. Untick the ones to keep, then **Delete ticked branches**.
- Never offered: the default branch, protected branches, the static site's branch, branches of an open PR, and branches that received commits after being merged. A squash done outside gitwebsyno is not recognized: its branch stays.
- The **access history** keeps the name and commit of each deleted branch: `git push origin COMMIT:refs/heads/NAME`, from a clone that still has that commit, recreates it.
- On a **pull mirror**, deletion is disabled: the branch would come back at the next sync. Delete it on the other server.

### Merge queue
Two PRs can each pass CI on their own and still break the branch once both are merged. The merge queue prevents that: it tests each PR **as it will be once merged**, then merges it automatically if CI succeeds.

1. Turn it on: **Settings → Branches → Merge queue**. The repository's CI must be enabled.
2. On the PR, the **Merge** button becomes **Add to merge queue** (Developer role, plus the protected branch rules; CI on the source branch does not have to be finished).
3. Follow progress on the PR, or on the **Merge queue** page (button in the PR list).

- There is one queue per target branch. Each PR is tested together with those ahead of it, up to three at a time, and they are merged in order. The tested commit is exactly the one that lands on the branch.
- The PR **leaves the queue**, with the reason in its conversation and a notification, if CI fails or is cancelled, if it conflicts with the target, if its branch gets a new push, if it goes back to draft, or if the merge rules are no longer met. The following ones are then tested again without it.
- A direct push to the target branch also makes the queue test again.
- **Remove from queue**: the PR author or a developer. **Merge without waiting** (maintainers and owners) bypasses the queue, for example when the runner is stopped; the protected branch rules still apply.
- In a CI job, `GWS_BRANCH` is `merge-queue/<target>/pr-<n>` for these test runs, and secret variables are not given.
- In a repository copied by an incoming mirror, any merge made here is overwritten at the next sync: merge on the original server.

### Conflicts
The merge box lists conflicting files. Resolve them locally:
```sh
git switch feature/login
git pull
git merge origin/main
# fix the files, then
git add … && git commit
git push                           # the PR updates and becomes mergeable again
```

### Merges done outside gitwebsyno
- If you merge locally then push the target, the PR switches to **Fusionnée** (merged) by itself.
- If you delete the source branch (`git push origin --delete feature/login`), the PR is **closed**.

---

## 9. Repository settings
Repository → **Settings** tab (maintainers and owners). The menu on the left has one page per topic:

- **General**: name, description, default branch, wiki, discussions, and the **danger zone** (transfer, archive, delete). The name and the danger zone are for owners only;
- **Permissions**: access, access history;
- **Code and automation**: branches, templates, CI, CI runners (administrators), webhooks, mirrors, GitHub import, Git LFS, static pages, Git hooks;
- **Security**: deploy keys, CI secret variables, dependency alerts, secret detection (administrators).

Each topic has its own address, for example `/my-repo/-/settings/mirrors`. Old links (`/-/settings#mirrors`) lead to the right page.

| Setting | Effect |
|---|---|
| Description | Text shown on the repository cards |
| Renommer (rename) | Changes the name within the same organization. PRs, permissions and keys follow |
| Default branch | Branch shown when the repository is opened and targeted by new PRs (**General** page) |
| Branches | Protected branches (`main, release/*`: go through a PR), who may merge into them, who may push directly to them, approved review required, merge queue, no force-push, source branch deletion after a merge |
| Accès (access) | Users and teams added directly to the repository, with their role |
| Qui a accès (who has access) | Each person's effective role and where it comes from |
| Historique des accès (access history) | Who granted or removed which permissions on this repository, and when |
| Clés de déploiement (deploy keys) | SSH keys limited to this repository (read-only or push) |
| Mirrors | Automatic copy to another server (GitHub…) or from another server (see Mirrors) |
| GitHub import | Copies the issues and PRs of a GitHub repository (owners; see Mirrors) |
| Webhooks | Messages to Slack, Discord or any URL (see the Webhooks section) |
| Modèles (templates) | Templates offered when creating an issue (see Issues) or a pull request (see The pull request cycle) |
| Wiki | Turn the wiki on or off (pages are kept) |
| Dependency alerts | Report dependencies with a known vulnerability; sends their name and version to OSV (see Hooks) |
| Discussions | Turn discussions on or off (they are kept) |
| Secret detection | Look for secrets already in the history (administrators; see Hooks) |
| Hooks Git | Hook status, button to (re)install |
| Transférer (transfer) | Moves the repository to another organization, your personal space or the top level (admin). Teams from the old organization lose their access (global teams keep it) |
| Archiver (archive) | Refuses every push and disables merging |
| Supprimer (delete) | Type the full repository name to confirm. The repository goes to `/volume1/git/#recycle/gitwebsyno/` |

Message when pushing to a protected branch:
```
remote: gitwebsyno : la branche main est protégée. Poussez une autre branche et ouvrez une pull request.
 ! [remote rejected] main -> main (pre-receive hook declined)
```

---

## 10. Hooks
Each repository gets two files:
- `hooks/pre-receive`: protected branches and archived repository (it reads the repository config, so this works even when gitwebsyno is stopped), then secret detection (see below).
- `hooks/post-receive`: creating and updating PRs. It calls gitwebsyno with `curl` and its key (`data/hook-secret`). If gitwebsyno does not answer, the push still succeeds.

If a hook already existed, it is renamed to `*.local` and still runs.

To reinstall the hooks, on the NAS:
```sh
cd /volume1/Documents/docker/gitwebsyno
sudo sh install-hooks.sh                # all repositories
sudo sh install-hooks.sh novaos/app     # a single repository
```
`sudo` is needed to read `data/hook-secret` (the script looks for `data/` next to itself; elsewhere, use the web interface). If gitwebsyno does not listen on `http://127.0.0.1:8200` (VM), give the address: `sudo GWS_URL=http://VM_IP:8200 sh install-hooks.sh`. You can also use Paramètres → Hooks Git → Réinstaller (reinstall).

### Secret detection
Every push is scanned by the `pre-receive` hook, **before** git stores the commits in the repository. The lines added by each new commit are read, so a secret added and then deleted in the next commit is found too. Files and wiki pages saved from the browser, and applied suggestions, go through the same check.

| Result | Cases |
|---|---|
| **Refused** | Private keys (SSH, TLS, PGP); GitHub, GitLab, AWS, Slack, Stripe, Anthropic, OpenAI, npm, PyPI and gitwebsyno (`gws_…`) tokens; password in a URL (`postgres://theo:…@nas/db`); random-looking password or key in a configuration file (`.env`, `docker-compose.yml`, `.ini`, `.json`…) |
| **Warning** | Doubtful cases: `password = "sunshine"`, random value in code, sample (`.env.example`) or test files, URL to `localhost` |
| **Nothing** | Empty values, `changeme`, `xxxx`, `<password>`, `${DB_PASS}`, `os.environ["DB_PASS"]` |

```
remote:   Push refused: secret detected
remote:     config.py:12  GitHub token (ghp_…x9Qz)  [commit a1b2c3d]
```

- **Fixing it**: remove the secret from the commit (`git commit --amend`, or `git rebase -i` if it is older), then push again.
- **False alarm, once**: `git push -o secret.allow origin my-branch`, or the "False alarm" box in the editor. The exception is recorded in the log. Also useful to import an existing repository whose history already contains secrets.
- **False alarm, always**: a `.gitwebsyno-secrets` file at the root of the repository, one pattern per line: `tests/` (a whole folder), `*.pem` (a file name), `docs/*.md` (a path).
- **Secrets already present**: **Settings → Secret detection → Scan history** (administrators only). The list shows the file, commit and author; the secret is never written in full. A secret found there must be **revoked**: deleting it from the repository is not enough.
- **Limits**: a simple password without context, such as `connect("theo", "sunshine")`, goes unnoticed. Binary files, files over 20 MB, Git LFS, packages, incoming mirrors and the text of issues and PRs are not scanned. If gitwebsyno is stopped, if `curl` is missing on the NAS (DSM push) or if the scan takes more than 100 seconds, the push goes through with a warning.

### Vulnerable dependency alerts
gitwebsyno can compare a repository's dependencies with [OSV](https://osv.dev), Google's public vulnerability database. **It is off by default**: **Settings → Dependency alerts** (Maintainer) turns it on for one repository.

> **What leaves the server**: the name and version of each dependency, sent to `api.osv.dev`, even for a private repository. The names of your internal packages are sent too if they appear in the files read. The code, the repository name and the accounts are not sent. To turn the feature off for the whole server: `OSV_URL=` (empty) in `docker-compose.yml`.

- **Where**: the repository's **Dependencies** tab, from the Developer role up. One line per vulnerability: severity, CVE number, fixed version; at the top of each package, the version to install.
- **When**: as soon as it is turned on, within a minute of a change to the dependency files on the default branch, then once a day for vulnerabilities published since. **Scan now** runs it immediately.
- **Notice**: maintainers and owners get a notification (the bell) when new vulnerabilities appear. No email.
- **Ignoring** an alert requires a reason (code not used, risk accepted, false alarm); it stays under **Ignored alerts**, where it can be restored. This is recorded in the repository's history.
- **Files read**: `requirements*.txt`, `poetry.lock`, `uv.lock`, `pdm.lock`, `Pipfile.lock` (Python); `package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml` (JavaScript); `go.mod`; `Cargo.lock` (Rust); `composer.lock` (PHP); `Gemfile.lock` (Ruby); `gradle.lockfile` (Java); `packages.lock.json` (.NET). `node_modules` and `vendor` folders are skipped.
- **Limits**: only exact versions are checked. `flask>=2`, or a `package.json` without a lock file, is not, and the page says so. `pom.xml` is not read. Packages coming from a local folder or a git repository are left out.

---

## 11. API (scripts)
Token authentication (My account → Access tokens):
```sh
# Create a PR (token with write access)
curl -u theo:gws_xxxxx -H "X-Gitwebsyno: cli" -d repo=novaos/app -d source=feature/login -d target=main \
     --data-urlencode "title=Login screen" http://NAS_IP:8200/api/pr
# → {"number": 3, "created": true, "url": "http://…/novaos/app/-/pull/3"}

# List PRs (state = open | closed | all)
curl -u theo:gws_xxxxx "http://NAS_IP:8200/api/prs?repo=novaos/app&state=open"
```
The `X-Gitwebsyno` header is required for POST requests. Without authentication, the API answers 401.


### REST API v1
A complete JSON API, documented inside gitwebsyno at **/-/api** (**API documentation** link in My account → Tokens), with its OpenAPI 3 description at `/api/v1/openapi.json`. It covers repositories, branches, tags, commits, files, issues, pull requests (create, comment, merge), releases and forks.
```sh
curl -H "Authorization: Bearer gws_xxxxx" http://NAS_IP:8200/api/v1/repos
curl -H "Authorization: Bearer gws_xxxxx" "http://NAS_IP:8200/api/v1/repos/novaos/app/issues?state=all"
curl -H "Authorization: Bearer gws_xxxxx" -H "Content-Type: application/json" \
     -d '{"title": "Bug", "labels": ["bug"]}' http://NAS_IP:8200/api/v1/repos/novaos/app/issues
curl -H "Authorization: Bearer gws_xxxxx" -d method=squash http://NAS_IP:8200/api/v1/repos/novaos/app/pulls/12/merge
```
- Permissions are the account's, repository by repository. A read-only token only allows `GET`.
- Writes follow the same rules as the interface: protected branches, required review, CI, notifications, webhooks.
- Errors: HTTP status and `{"message": "…"}`.

---

## 12. Search
**Search…** box at the top of every page (all the repositories you can see), and **Search this repository** box in a repository's header. Five tabs:

- **Code**: content and names of the files on the **default branch** (case-insensitive). Each file shows up to three matching lines; clicking a line number opens the file at that line.
- **Issues**: title, description and comments. Private notes only show up for their author and administrators.
- **Pull requests**: title, description, branch name and comments.
- **Discussions**: title, text and comments.
- **Commits**: commit messages on all branches.

The searched text is highlighted. At most 100 results per tab; narrow the search if the list says “first ones only”.

---

## 13. Releases
A repository's **Releases** tab (and the “N releases” link above the code). A release adds a **title**, Markdown **release notes** and code **archives** to a tag.

- **New release** (Developer role): pick an existing tag, or type a new name (`v1.2.0`) and the branch to tag; gitwebsyno then creates the annotated tag, in your name.
- **Generated notes**: leave the notes empty and gitwebsyno writes them for you, from the pull requests merged and the commits since the previous tag. You can edit them afterwards (**✎ Edit**).
- **Pre-release**: checkbox for a beta or release candidate. The most recent release that is not a pre-release gets the **Latest** badge.
- **Assets**: each release offers the **source code** as `zip` and `tar.gz`, built on demand with `git archive` (folder `repo-1.2.0/`). Tags without a release are listed below, with the same archives and a **Create a release** button.
- **Compare with v1.1.0** opens the comparison with the previous tag.
- **Delete** removes the release but keeps the tag.
- Archive of any branch or commit: `…/-/archive?ref=main&format=zip`.

---

## 14. Webhooks
A repository's **Settings → Webhooks** (maintainers and owners): gitwebsyno sends a message to **Slack**, **Discord** or any address you choose when something happens in the repository.

1. Create the receiving address: in Slack, an app with “Incoming Webhooks” (`https://hooks.slack.com/services/…`); in Discord, channel settings → Integrations → Webhooks → **Copy Webhook URL**.
2. In gitwebsyno, paste the URL, pick the **format** (Slack, Discord or generic JSON), the **message language** and the **events**, then **Add webhook**.
3. Click **Test**: the result (`200`, `HTTP 404`, `error: …`) shows next to the webhook, like the result of the last delivery.

| Event | Messages |
|---|---|
| **Push** | “theo pushed 3 commits to main”, with the latest commits |
| **Issues** | opened, closed (including by a `Fixes #12` commit), reopened, commented, assigned. Never private notes. |
| **Pull requests** | opened, merged, closed, reopened, commented, approved, changes requested, ready for review |
| **Releases** | release published |

- **JSON format**: body `{"event", "action", "repository", "sender", "text", "url", …}` (plus `commits` for a push, `number`, `title`, `state` for an issue or PR, `tag` for a release) and an `X-Gitwebsyno-Event` header. With a **secret**, the `X-Gitwebsyno-Signature-256: sha256=…` header holds the HMAC-SHA256 signature of the body, as on GitHub.
- Deliveries run in the background (10-second timeout): a slow or unreachable service never slows down pushes or pages.
- **Disable** pauses a webhook without deleting it. Adding and deleting are recorded in the repository's access history.
- Links in messages use gitwebsyno's public address (`PUBLIC_URL`, otherwise the last address seen in the browser).

---

## 15. CI
On every push, gitwebsyno can run jobs (build, test…) and show **✓** or **✗** next to commits, branches and in pull requests. Light jobs run on the NAS, the others on your Mac or a Linux PC, through a **runner**.

A shorter version of this help is in the interface: **Aide de la CI** (CI help) link in the CI tab and in the settings (`/-/help/ci`).

1. An **administrator** enables CI for the repository: **Settings → CI**, with the time limit of a job (10 minutes by default, 720 at most) and how long artifacts are kept (30 days by default).
2. Add a `.gitwebsyno/ci.ini` file to the repository:

```ini
[check]
script = python3 -m compileall -q .

[build]
runner = linux
script = make all
files  = build/novaos.img

[test]
after   = build
runner  = linux
timeout = 20
script  =
    ./tests/qemu.sh
    ./tests/others.sh
```

3. Push: the terminal shows `CI started: http://…/-/ci/12`. The page shows each job, its live log, duration and files to download, with **Cancel** and **↻ Re-run** buttons. The pull request shows one result per job.

### The ci.ini file
One section per job. Accents and capitals in keys are optional. A mistake is reported on push and on the CI page, with its line number.

| Key | In French | Purpose |
|---|---|---|
| `script` | `script` | Commands, required. For several lines, indent them. Run with `sh -e`: the first failing command stops the job |
| `runner` | `machine` | Where to run the job: `nas` (default), `linux`, `macos`, `arm64`, `x86_64`, a runner's name, or a label of yours. With several (`linux, qemu`), the runner must have them all |
| `after` | `après` | Jobs that must succeed before this one. Their files are put back in the same place. If one fails, this job is skipped |
| `files` | `fichiers` | Files to keep: paths or patterns (`*`, `**`, `?`), separated by commas. A folder counts as a whole. They are also kept when the job fails |
| `timeout` | `délai` | Minutes before a forced stop, within the administrator's limit |
| `when` | `quand` | Fixed time instead of push: see “Scheduled jobs” |

- Without `ci.ini`, the former `.gitwebsyno/ci.sh` script keeps working as before, on the NAS. If both exist, only `ci.ini` counts.
- Each job starts from a **fresh copy of the commit's code** (no `.git` folder; a Git LFS file is a pointer there), with the variables `CI=true`, `GWS_REPO`, `GWS_BRANCH`, `GWS_SHA`, `GWS_PUSHER`, `GWS_JOB`, `GWS_RUN` and `GWS_EVENT` (`push` or `schedule`).
- Exit code 0: ✓; anything else: ✗. At the end, everything the script left running is stopped.
- The log keeps 500,000 characters per job: beyond that the middle is removed, the beginning and the end remain.
- **Artifacts**: 2 GB and 500 files at most per job (`CI_FILES_MAX_MB`). They live in `data/ci-files/`, are deleted on their expiry date and are not part of the automatic backup. Symbolic links are ignored. To keep a file, publish it in a release or a package.

### Scheduled jobs
With `when`, a job starts at a fixed time and no longer on push:

```ini
[night]
when   = every day at 03:00
runner = linux
script = ./tests/long.sh
```

- Other forms: `monday, thursday at 3:30`, `every day at 8:00, 20:00`, and the same in French. The time is that of the gitwebsyno container (`TZ`).
- Only the **default branch's** `ci.ini` counts. The job runs on that branch's latest commit.
- The repository's **CI** page gives the next time of each job, with a **Run now** button to try it (Developer role or above).
- `after` first runs the jobs it names, even push jobs. The reverse is refused: a push job cannot wait for a scheduled one.
- Runner off: the job waits for it to come back, and only one waits at a time. gitwebsyno off at the given time: the job starts when it is back, if it is less than 24 hours late.
- A new job, or one whose time changes, waits for its next time.
- The result does not change the commit's ✓ or ✗, PR merging, or the status published on GitHub.

### Secret variables
For a password or token a script needs: **Settings → CI secret variables** (Maintainer role or above). Give a name, `SERVER_TOKEN` for example, then use `$SERVER_TOKEN` in the script.

- They are given only to jobs of a **protected branch** (**Settings → Branches**), scheduled or not, and only if the commit is still part of it. Another branch, a PR or a fork never gets them: the variable is empty there, and the log says so.
- In logs the value is replaced with `***`, and so are each of its lines and its base64 and URL forms. A line shorter than 8 characters is not hidden. **A script can still transform a value in another way, send it elsewhere or write it to an artifact**: review what enters a protected branch.
- The value is encrypted in the database and never shown again. The key is in `data/ci-key`, which the automatic backup does not copy: a backup alone reveals nothing, but after restoring without this file the values must be entered again. A NAS administrator can read both.
- On a runner without `--docker`, another job of the same account could read these values while the job runs: prefer `--docker`.
- A runner installed before this version still works, but with `--docker` it shows the values in its machine's process list: update it.

### Jobs on the NAS
They run **inside the gitwebsyno container**, one at a time: `sh`, `python3`, `git` and `curl` are available, compilers are not. The script runs as `nobody` (no privileges), or as another unprivileged account when it receives secret variables, without gitwebsyno's environment variables; the `data/` folder (database, keys) is closed to it. A gitwebsyno restart interrupts the job running on the NAS; waiting jobs and runners' jobs go on.

### Adding a runner (Mac or Linux PC)
The runner is a small Python program. It fetches its work: no port needs to be opened on its machine.

1. **Administration → Runners → Add a runner**: give it a name and tick the repositories it serves. The token is shown only once, with the commands to copy. You can also add it from the repository: **Settings → CI runners**, where you tick the machines that serve it. This part is visible only to gitwebsyno administrators, not to repository owners.
2. On the machine (Python 3.8 or later, `tar`):

```sh
mkdir -p ~/.local/bin
curl -fsSL https://MY-NAS/-/tools/gitwebsyno-runner -o ~/.local/bin/gitwebsyno-runner
chmod +x ~/.local/bin/gitwebsyno-runner
~/.local/bin/gitwebsyno-runner setup https://MY-NAS     # asks for the token
~/.local/bin/gitwebsyno-runner run                      # Ctrl+C to stop
```

- **Automatic startup**: `gitwebsyno-runner service` writes the launchd (macOS) or systemd (Linux) file and prints the command that enables it.
- **In a container**: `setup https://MY-NAS --docker IMAGE` runs each job in a new Docker container of that image, which must contain your tools (compiler, QEMU…).
  The runner itself stays installed on the machine, which must have the `docker` command.
  Its labels are still those of the machine: `macos` and `arm64` on a Mac. To also serve `machine = linux`, give it the extra label `linux`.
- Tools are looked up in the `PATH` of the terminal where you ran `setup`: run `setup` again if it changes.
- A runner does **one job at a time**. Machine off: the job waits. Runner silent for 3 minutes: the job ends in error, re-run it.
- One token per machine. For two runners on the same machine, create two tokens and give the second another folder: `gitwebsyno-runner --dir ~/.gitwebsyno-runner2 setup …`, then `… run`.
- **Updating**: run the `curl` above again and restart the runner.

### The runner in Docker (NAS, Mac or PC)
The runner can also run in a container itself, including **on the NAS**, next to gitwebsyno: this is how to compile without installing anything on the machine. It has its own image, with the tools you choose.

1. Create the runner in **Administration → Runners** and copy its token.
2. Copy gitwebsyno's `runner/` folder to the machine (two files, nothing else). In it: `cp docker-compose.yml.modele docker-compose.yml`, then set the address (`GWS_URL`), the token and the Ubuntu packages you need, for example `PAQUETS: build-essential nasm qemu-system-x86`.
3. `sudo docker compose up -d --build`

- Jobs run **inside this container**, under an unprivileged account, one after another. The code is erased between jobs, but the container stays the same. `--docker` (a new container per job) does not work from this runner.
- For `runner`, it counts as `linux`, even on a Mac. A `macos` job needs the runner installed directly on the Mac.
- On a modest NAS, compiling may slow everything else down: the template shows how to limit memory and CPU.

### Security
- The scripts come from the repository: anyone who can push to it decides what runs. That is why only an administrator enables CI and picks a runner's repositories.
- **Without `--docker`, a job has all the rights of the account that started the runner** (your files, your SSH keys, the runner's token). Keep it for repositories you trust, or use `--docker`, a dedicated account or a virtual machine.
- A PR coming from a **fork** is not sent to your machines if its author cannot push to the repository: review the code, then click **↻ Re-run** to allow it.
- Use the HTTPS address: over HTTP, the token and the code travel unencrypted.
- **Branch protection**: in **Settings → Branches**, the checkbox “Require CI to pass on the latest commit” blocks merging a PR into a protected branch until every job is ✓ on the source branch's latest commit.

---

## 16. Automatic backup
**Administration → Backup**: every day, at the chosen time, gitwebsyno backs up **all repositories and the database** to a folder on **another volume** of the NAS.

1. Create the destination folder on another volume (or a USB disk), for example `/volume2/backups/gitwebsyno`.
2. In `docker-compose.yml`, add it to the volumes, and set the time zone:
   ```yaml
       environment:
         - TZ=Europe/Paris
       volumes:
         - /volume2/backups/gitwebsyno:/backup
   ```
   then `sudo docker compose up -d`. Without Docker: variable `BACKUP_DIR=/volume2/backups/gitwebsyno`.
3. In **Administration → Backup**, check the **Destination folder** (`/backup` by default), tick “Back up every day”, choose the time (3 am by default) and how many backups to keep (7 by default), then **Save**. **Back up now** makes one right away.

Each backup is a `gitwebsyno-YYYYMMDD-HHMMSS/` folder:

| Contents | Purpose |
|---|---|
| `data/gitwebsyno.db` | the database (accounts, PRs, issues, releases, webhooks…), copied without stopping gitwebsyno |
| `data/hook-secret`, `data/ssh/` | hook key and SSH host keys |
| `repos/NAME.bundle` | the repository, all branches and tags (`git bundle`) |
| `repos/NAME.lfs/` | its Git LFS files (an unchanged file is a link to the previous backup: no extra space) |
| `repos/NAME.packages/` | its packages (same principle) |
| `repos/NAME.config`, `repos/NAME.description` | its settings (protected branches, CI…) and description |
| `LISEZMOI.txt` | how to restore (in French) |

- **Changing the folder**: edit the **Destination folder** field then **Save**. It is the path as seen by gitwebsyno: with Docker, the path *inside the container* (right of the `:` in `volumes:`), for example add `- /volumeUSB1/usbshare/gitwebsyno:/backup-usb` then enter `/backup-usb`. Empty = `/backup` (or `BACKUP_DIR`). Backups already made stay in the old folder.
- Beyond the number kept, the oldest ones are deleted. The page lists the existing backups with their size, and the last result.
- On failure, administrators with an email address are notified (if email sending is configured).
- **Restoring a repository**: `git clone --mirror repos/NAME.bundle /volume1/git/NAME.git`, copy `NAME.config` to `config` and `NAME.description` to `description` in that folder, then Settings → Git hooks → Reinstall hooks. With Git LFS: `cp -R repos/NAME.lfs /volume1/git/NAME.git/lfs/objects`. With packages: `cp -R repos/NAME.packages /volume1/git/NAME.git/packages` (their list is in the database).
- **Restoring the database**: stop the container, put `data/gitwebsyno.db` (and `data/hook-secret`) back into gitwebsyno's `data/` folder, restart.
- A backup on the same volume does not protect against that volume failing: prefer another volume, a USB disk, or sync this folder elsewhere afterwards (Hyper Backup).

---

## 17. Browsing and editing code

- **Favoris** (Favorites): click a repository's star (at the top of its pages, or on its card) to find it at the top of the home page, even when it belongs to an organization. Only you see your favorites, and they follow a renamed or moved repository.
- **Commits** (repository tab): commits grouped by day, with author and age. At the top, the branch or tag menu, then the **author** and **period** filters (7 days, 30 days, 12 months or custom dates); they can be combined. To the right of each commit: its short hash, a button to **copy the full hash** and a **<>** button to browse the code at that commit.
- **Historique** (History, on a file): the commits that changed it.
- **Blame** (on a file): for each line, the last commit that changed it, with its author and date. Consecutive lines from the same commit are grouped; clicking the commit opens it. No blame for a binary or too large file.
- **Brut** (Raw): the file as is.
- **Contents** (README and `.md` files): from 3 headings up, a panel on the left lists level 1 to 3 headings and follows the section being read. A click goes there and changes the address (`#heading-name`), which you can copy to share a section. **«** collapses it (the choice is kept in the browser). On a phone or in a small window, the **Contents** button opens it over the document. Nothing to add to the documents. Anchors follow GitHub's rule (`## Road map` gives `#road-map`, then `-1`, `-2` for identical headings); the only exception is a heading whose anchor would start with `gws-`, reserved for the interface, which gets `titre-` in front. Headings inside a quote or a list and level 4 to 6 headings have an anchor but are not in the panel. Beyond 500 headings, only levels 1 and 2 are listed.
- **Comparer** (Compare, repository tab): choose two branches, tags or commits, in any combination, without opening a pull request. Enter a commit by its hash (short or full) at the bottom of each menu; **⇄** swaps the two sides. The page lists the extra commits and the changed files. When both sides have moved on, **Since the common ancestor** shows only what the compared side changed (as in a pull request) and **Between the two versions** shows every difference. Between two branches, **Open a pull request** is offered. The **Compare** buttons on the Branches and Tags pages and on a commit lead to the same place.

### Editing in the browser (Developer role or higher)
- **✎ Modifier** (Edit, on a file): text editor (Tab inserts 4 spaces). The path can be changed to **rename or move** the file. Commit message (a default is suggested), optional description, then **Commit changes**.
- **＋ Nouveau fichier** (New file, in a folder): path (missing folders are created, e.g. `docs/guide.md`) and content.
- **Supprimer** (Delete, on a file): a commit that removes the file, after confirmation.
- **Commit directly** to the branch, or **create a new branch** (suggested name `username-patch-…`): the new pull request page then opens. On a **protected branch**, only the second way is possible, except for those allowed by the "who may push directly" rule.
- The commit is in your name and handled like a push: PRs updated, `Fixes #12` closes the issue, webhooks and CI. If the branch moved in the meantime, saving is refused (reload the page). Binary or too large files can't be edited here.

### Shared code snippets
**Snippets**, at the top of every page: a piece of code, a command or a log to keep or show, without creating a repository (the equivalent of Gist). A snippet belongs to your account and holds one or more text files (20 files and 1 million characters at most), with syntax highlighting, **Copy** and **Raw** buttons, and a ZIP download.

| Visibility | Who can read it |
|---|---|
| 🔒 **Private** (default) | only you; administrators do not see it in the interface |
| 👥 **Chosen accounts** | you and the ticked accounts (their **Shared with me** tab) |
| 🏠 **All accounts** | anyone with an account (**Open to everyone** tab) |
| 🌍 **Public** | anyone with the link, **without signing in**; accounts also see it under **Open to everyone** |

- Switching to **Public** requires ticking a confirmation. If a key, token or password is spotted, saving is refused unless you confirm it is a false alarm. A public snippet shows your user name and asks search engines not to index it.
- Switching a snippet back to **Private** cuts off the link at once. Disabling an account cuts off its public links; deleting it erases its snippets.
- Only the author can edit a snippet. An administrator can delete one that is open to all accounts or public.
- Snippets live in the SQLite database (so in the backups), unencrypted: do not store passwords in them.
- Earlier versions are not kept, and a snippet cannot be cloned with git.

---

## 18. Mirrors
**Settings → Mirrors** (Maintainer role) copies a repository automatically to another Git server, or from another server.

- **Push**: after each push or merge, gitwebsyno pushes branches and tags to the URL (for example a backup copy on GitHub). The destination becomes identical: branches deleted here are deleted there too. The wiki is not copied.
- **Pull**: every N minutes (5 minimum, 60 by default), gitwebsyno fetches branches and tags from the URL and replaces its own. PRs, CI and webhooks react as to a push. Do not push directly to a pulled repository: your changes would be overwritten at the next sync. A repository has at most one pull mirror.
- **URL** over `https://` (or `http://`). Put the username and token in their fields, not in the URL. They stay in gitwebsyno's database and are never shown.
- **For GitHub**: create a *fine-grained* token limited to the destination repository, with **Contents: Read and write**. Put your GitHub username in **Username** and the token in **Token or password**.
- Each mirror shows its last sync and any error. It also offers **Sync now**, **Disable** and **Delete**. A failing mirror retries every 15 minutes.

### Showing the CI on GitHub PRs
When a repository is copied from GitHub (**pull** mirror) and its CI is enabled, gitwebsyno can publish the result of each CI run on the matching GitHub commit: pending, success or failure, with a link to the CI page. It appears at the bottom of pull requests, under the name `gitwebsyno`.

1. On GitHub: **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Under **Repository access**, choose **Only select repositories** and this one repository. In the repository permissions, add **Commit statuses: Read and write** and nothing else (GitHub adds **Metadata: Read-only** by itself).
2. In gitwebsyno: **Settings → Mirrors**, under the pull mirror, paste the token into **GitHub token**, then **Save**. The latest CI run is published right away: reload the page to see **published** or the error.

- This token is separate from the one used for copying. It stays in gitwebsyno's database (and its backups) and is never shown. **Remove token** stops publishing.
- The commit has to be copied first, so the status appears on GitHub after the mirror syncs.
- A failed publication does not affect the CI. It is retried every minute after an outage, every 15 minutes after a refusal from GitHub (expired token, missing permission), for 7 days. **Sync now** retries at once, for example after adding a permission to the token.
- On a public GitHub repository, everyone sees the status and the link's address. The CI page itself keeps gitwebsyno's access rights.
- A cancelled run shows as an error. To forbid merging without a successful CI, require the `gitwebsyno` check in GitHub's branch rules.

### Importing issues and PRs from GitHub
A mirror only copies the code. **Settings → GitHub import** (Owner role) copies the rest: issues and pull requests, with titles, texts, comments, labels, states, authors and dates, plus milestones, reviews and line comments.

1. Copy the code first with a pull mirror: open PRs need their branch.
2. On GitHub, create a *fine-grained* token limited to this repository, with **Issues**, **Pull requests** and **Contents** set to **Read-only**. It is required for a private repository. For a public one, it avoids the limit of 60 calls per hour.
3. In **GitHub import**, check the address, paste the token, enter the matching accounts (`octocat = theo`, one per line), then **Import**. The page shows progress and a **Stop** button.

- **Nobody is notified**: no email, notification or webhook for old content.
- **Running it again** adds what is new without duplicates and carries over what changed on GitHub. What you changed here stays, unless the same field also changed on GitHub. What you deleted here is not created again. Nothing is sent to GitHub.
- **Numbers**: GitHub's numbers are kept. If one is already taken here, another is given; the **GitHub #12** badge always leads to the original.
- **Authors**: a person without a matching account is shown as `name@github`. An account linked to GitHub (sign-in with GitHub) is recognised automatically. A match added later also applies to what is already imported, after running the import again. Assignment is only carried over to an account here (a single one).
- **PRs**: their commits are copied, so diffs show even if the branch is gone. An open PR from a fork can be read here but is merged on GitHub. GitHub reviews appear in the conversation and do not count as an approved review here.
- **Not imported**: reactions, PR labels and assignees, labels beyond ten, the “resolved” state of line comments, comments deleted on GitHub after an import, label or assignment changes in the history, discussions, projects, releases and wiki. Images stay hosted by GitHub.
- If GitHub limits calls, the import waits and resumes by itself. After gitwebsyno restarts, run it again.
- The token is encrypted in the database and never shown. **Remove token** erases it. After restoring a backup, enter it again.

---

## 19. Insights
- **Repository**: **📈 Insights** link on the Code page (Reporter role or above). For the default branch, it shows:
  - key figures: commits, contributors, PRs opened and merged, issues opened and closed over 30 days;
  - **commits per week** over 12 months;
  - **languages**, by file size;
  - **contributors**: commits, lines added and removed, date of the last commit.
- **Person**: an account's page (`/theo`) shows the **contribution graph** over a year, GitHub-style. It counts the commits, PRs and issues opened by that person. Commits are matched by the account's email or name; set your email in My account, the same as `git config user.email`. Each viewer only sees contributions in repositories they can access.
- Hover a bar or a cell for details. **View as table** gives the plain numbers.

---

## 20. Forks
A fork is your own copy of a repository, in your personal space or an organization: push to it freely, then offer your changes to the upstream repository with a pull request. The Reporter role on the upstream repository is enough (plus the right to create a repository where you put the fork).

- **Create**: **Fork** button at the top of the repository, pick the owner and the name. The number next to the button opens the list of forks. The fork shows "Forked from …" under its name; you own it.
- **Contribute**: push a branch to your fork, then **Pull requests → New** and pick the upstream repository in the target list. The PR opens in the upstream repository; the branch is copied there as `fork/<your-fork>/<branch>`. Each new push to your branch updates the PR; deleting the branch closes it. Review, CI, CODEOWNERS and merge work as for an internal PR.
- **Stay up to date**: when a fork branch is behind upstream, the Code page offers **Update from upstream** (fast-forward). When it has extra commits, the banner offers **Contribute upstream**.
- Renaming or transferring the upstream repository keeps the link. Deleting it makes its forks independent.

---

## 21. Wiki
Each repository has a **Wiki** tab: documentation pages in Markdown (guides, notes, decisions), with their history.

- **Read**: Reporter role or above. **Create, edit, rename, delete**: Developer role or above (not on an archived repository).
- **First page**: an empty wiki offers **Create the first page** (`Home`, the wiki's home page).
- **Links between pages**: `[[Installation guide]]` or `[[the guide|Installation guide]]`. A link to a page that does not exist yet is followed by a "?"; clicking it opens the new page form.
- **Rename**: change the title in the editor. **Delete**: **Delete page** button in the editor.
- **History**: under the title, the "N revisions" link lists the changes; **View** opens an old revision, the commit number shows the diff. **Wiki history** lists every change.
- **All pages**: list of pages, with a search in titles and text.
- Two people can edit two different pages at the same time. If someone changed the same page in the meantime, the save is refused: reload the page.

Pages are stored in the repository itself, on a separate reference (`refs/gws/wiki`) that does not show up in branches and is not fetched by `git clone`. They follow the repository (rename, transfer, backups). To work on the wiki with Git:
```bash
git fetch origin refs/gws/wiki:refs/heads/wiki
git checkout wiki            # one page = one file "Page-title.md"
git push origin wiki:refs/gws/wiki
```
The wiki can be turned off in **Settings → General → Features**: the tab disappears, the pages stay.

---

## 22. Static pages (website)
A repository can publish a static site, like GitHub Pages: documentation, a project page, an HTML report…

- **Enable**: **Settings → Static pages**, tick **Publish a static site**, choose the **branch** (`gh-pages` by default if it exists, otherwise the main branch) and the **folder** (`/` or `/docs`), then **Save**. A **🌐 Site** link appears on the code page.
- **Address**: `https://NAS/organization/repo/-/pages/`. The site is served as is (HTML, CSS, JavaScript, images, Git LFS files included): `index.html` for a folder, `about` finds `about.html`, and `404.html` is shown for a missing page. Files and folders starting with a dot are not served. There is no build step (Jekyll, Hugo…): push the built site, for example from CI.
- **Who sees it**: by default, anyone who can read the repository (Reporter role or above). The address opens with a token link valid for 12 hours and tied to your account: do not share it. An owner can tick **Public site**: the site then opens without an account at `…/-/site/public/`.
- **Security**: the site opens in a sandbox (`Content-Security-Policy: sandbox` header): its JavaScript runs but can neither read your session nor call gitwebsyno on your behalf. In exchange, `localStorage` and cookies are not available to the site.

---

## 23. Packages
Each repository can publish **generic packages**: versioned files (compiled binaries, archives, installers…), like GitLab's “Generic packages”. A package has a name, versions, and files in each version.

- **Publish** (Developer role, write token):
  ```sh
  curl --user theo:TOKEN --upload-file tool-linux.tar.gz \
    https://NAS/api/packages/organization/repo/generic/tool/1.0.0/tool-linux.tar.gz
  ```
  Names accept letters, digits, `.` `_` `+` `-`. A published version cannot change: sending a file that already exists is refused (409); publish a new version.
- **Download** (Reporter role): the same URL with GET, for example `curl --user theo:TOKEN -O URL`, or the link on the package page.
- **List**: `GET /api/packages/organization/repo/generic` (JSON: version, file, size, SHA-256, uploader, date), or `…/generic/tool/1.0.0` for one version.
- **Packages page**: the **📦 N packages** link on the code page (`/organization/repo/-/packages`); it reminds you of the commands.
- **Delete** (Maintainer role): the **Delete** button of a version on the Packages page, or `curl -X DELETE` on the URL of a file or a version.
- Files are kept in the repository folder (`packages/`): they follow renames and are copied into backups. Maximum size: `MAX_PUSH_MB`.

---

## 24. Troubleshooting
The installed version is shown at the bottom right of every page (`gitwebsyno 2026.12.20`). If it does not match the latest version, the image was not rebuilt: `sudo docker compose up -d --build`.


| Symptom | Likely cause / fix |
|---|---|
| Lost administrator password | `sudo docker exec gitwebsyno reset-admin` (without Docker: see 1.2 or 1.3) |
| "Aucun compte" (no account) and the setup page refuses access | It is only open from the local network. Otherwise, set `ADMIN_USER` in `docker-compose.yml` and restart |
| `ssh: connect to host … port 2222: Connection refused` | Port 2222 missing from `ports:` in `docker-compose.yml`, `SSH_PORT=0`, or DSM firewall. The logs should show "SSH intégré : port 2222" |
| `Permission denied (publickey)` on port 2222 | Key not added in My account, account disabled, or wrong key offered: `ssh -v -p 2222 git@…` |
| "REMOTE HOST IDENTIFICATION HAS CHANGED" warning on 2222 | Host keys live in `data/ssh/`: if that folder was lost, remove the old line from `~/.ssh/known_hosts` |
| `dépôt introuvable ou accès refusé` (repository not found or access denied) | The repository does not exist under that name (remember the organization: `novaos/app`), or you have no role on it |
| `accès en lecture seule … push refusé` (read-only access, push refused) | You need the write role, or a token / deploy key with write access |
| `Authentication failed` over HTTPS | Wrong password or revoked token. On a Mac, delete the entry in Keychain Access |
| `the receiving end does not support push options` | Hooks missing on this repository: Paramètres → Hooks Git → Installer |
| `clé des hooks absente ou invalide` (hook key missing or invalid) on push | Old (v1) hooks: they are updated automatically within a minute, or Paramètres → Hooks Git → Réinstaller |
| `Push refused: secret detected` | See Hooks → Secret detection. False alarm: `git push -o secret.allow …` |
| `recherche de secrets impossible` on push | gitwebsyno stopped or unreachable from the NAS, or `curl` missing (DSM push). The push went through unchecked |
| No `remote: gitwebsyno` line on push | Push without new commits, `curl` missing on the NAS (DSM push), or gitwebsyno stopped |
| "Échec : Permission denied" in settings or when merging | Synology ACLs: the container must run as `user: "0:0"` |
| DSM push refused after a gitwebsyno HTTPS/SSH push (`insufficient permission … objects`) | Some files belong to root: `sudo chown -R USER:users /volume1/git/repo.git` (gitwebsyno normally does this after each push) |
| No email received | Administration → E-mails → send a test email. Check the spam folder, the "email me" box and the address in My account, and that the person has access to the repository |
| Test email: "Serveur injoignable" (server unreachable) | Wrong server or port, or the NAS cannot reach that port (some ISPs block 25: use 587 or 465) |
| Test email: "Identifiant ou mot de passe refusé" (credentials refused) | Gmail, Outlook, iCloud: an app password is required |
| Push refused ("protected branch" or "archived repository") while gitwebsyno is stopped | `git config --unset gitwebsyno.protected` / `gitwebsyno.archived` in the repository |

Logs: `sudo docker logs --tail 100 gitwebsyno` (DSM without Docker: `gitwebsyno.log`; VM: `sudo journalctl -u gitwebsyno -n 100`)
Backup: the `data/` folder (`gitwebsyno.db` database with PRs, accounts, organizations and keys; SSH host keys in `data/ssh/`), with the container stopped or through Hyper Backup, or the built-in automatic backup (Administration → Backup).

---

## 25. Security
- Every page requires sign-in, except code snippets their author made public and public static sites. Passwords are hashed (PBKDF2-SHA256); sessions and tokens are stored hashed in the database. The session cookie is `HttpOnly` and `SameSite=Lax`, and forms are protected against requests coming from another site.
- Repeated sign-in failures (web, HTTPS) block the address for a few minutes.
- The built-in SSH server only accepts registered keys, with no password, no shell and no forwarding: each key is tied to a forced command that checks permissions before running git. The container's `git` account has root rights, like the rest of the container, because of Synology ACLs.
- To expose gitwebsyno to the Internet, go through DSM's HTTPS reverse proxy and set `SECURE_COOKIES=1`. Port 8200 over plain HTTP should not be opened to the outside. Port 2222 can be (encrypted SSH, keys only).
- The first-account page is only open from the local network, and only while no account exists.

---

## 26. Code layout
`server.py` starts the application, which lives in `gws/`:

| Module | Contents |
|---|---|
| `config.py` | Settings (environment variables), exceptions, small helpers |
| `db.py` | SQLite database: schema and connection |
| `gitrepo.py` | git commands, repository discovery, hooks |
| `accounts.py` | Accounts, sessions, tokens, organizations, teams, permissions, creating and moving repositories |
| `keys.py` | SSH keys and starting the built-in sshd |
| `transport.py` | git over SSH (forced command) and HTTP (`git http-backend`) |
| `prs.py` | Pull requests, merging, API called by the hooks |
| `mergequeue.py`, `pages_queue.py` | Merge queue: test runs, order, merging; its page |
| `branches.py` | Already merged branches: which ones can be deleted without losing anything |
| `keywords.py` | Commit keywords (`Fixes #12`) and issue push options |
| `pages_tasks.py` | Issue sub-tasks and time tracking |
| `stars.py` | Favorite repositories |
| `templates.py` | Issue and pull request templates (default, saved, repository files) |
| `ci.py`, `pages_ci.py` | CI: queue, jobs on the NAS, log, ✓ ✗ badges |
| `ci_config.py`, `ci_files.py`, `ci_schedule.py`, `ci_secrets.py` | Reading `.gitwebsyno/ci.ini`; CI artifacts, scheduled jobs and secret variables |
| `runners.py`, `tools/gitwebsyno-runner` | Runners: API and administration; program to install on the other machine |
| `pages_help.py`, `help/` | CI help page; its text, in French and English, is in `help/` |
| `secretscan.py`, `pages_secrets.py` | Secret detection: rules, commit scan, history page |
| `deps.py`, `depfiles.py`, `osv.py` | Dependency alerts: scan and page, file reading, client for the OSV database |
| `backup.py` | Automatic backup of repositories and database |
| `webhooks.py` | Webhooks to Slack, Discord or any URL |
| `mail.py` | Sending email through an external SMTP server, and notifications |
| `diff.py` | Diff parsing and rendering |
| `pages_compare.py` | Compare page (branches, tags, commits) |
| `web.py` | HTML layout, styles, icons, shared components |
| `toc.py` | Table of contents of Markdown documents: headings, anchors and panel |
| `static/` | gitwebsyno icon (browser tab, header, home screen) |
| `pages_code.py`, `pages_pulls.py`, `pages_issues.py`, `pages_discussions.py`, `pages_snippets.py`, `pages_settings.py`, `settings_menu.py`, `pages_orgs.py`, `pages_account.py`, `pages_search.py`, `pages_board.py`, `pages_releases.py`, `pages_edit.py`, `linecomments.py`, `codeowners.py`, `notifications.py`, `twofa.py`, `wiki.py`, `forks.py`, `magiclink.py`, `passkeys.py`, `devicelogin.py`, `stats.py`, `restapi.py`, `mirrors.py`, `github_status.py`, `github_import.py`, `extauth.py`, `lfs.py`, `sitepages.py`, `packages.py` | The pages |
| `app.py` | Routing, HTTP server, startup |

### Tests
```sh
python3 -m unittest discover -s tests        # add -v to see each test name
```

They need Python 3.12 or later, `git` and `curl`. The tests start a real gitwebsyno in a temporary folder: sign-in, pages in French and English, permissions, push, secret detection, merges, API, CI and runner. Pick a single test by name: `python3 -m unittest discover -s tests -k test_conflit`.

- The built-in SSH test needs `openssh-server` and a regular account; it is skipped elsewhere, in particular with a `--docker` runner.
- `.gitwebsyno/ci.ini` runs them on every push to gitwebsyno, on a `linux` runner. With `--docker`, the `python:3.12` image is enough.
