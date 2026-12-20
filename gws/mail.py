"""E-mails : envoi par un serveur SMTP externe (le NAS ne sait pas envoyer d'e-mails) et notifications.

Réglages (Administration → E-mails) gardés dans la table kv, clé « smtp » (JSON).
Les envois partent dans un fil d'exécution à part : une page n'attend jamais le serveur de mail.
Destinataires : comptes actifs, avec un e-mail, notifications activées dans « Mon compte »
et accès au dépôt. Celui qui fait l'action n'est jamais prévenu.
"""
import json
import queue
import re
import smtplib
import ssl
import threading
import traceback
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from .config import SITE_TITLE, url
from .db import db, kv_get, kv_set, now_iso, public_url

SECURITY = {"starttls": "STARTTLS (port 587)", "ssl": "SSL/TLS (port 465)", "none": "Aucun chiffrement (port 25)"}
DEFAULT_PORT = {"starttls": 587, "ssl": 465, "none": 25}
MENTION_RE = re.compile(r"(?:^|[^A-Za-z0-9_@/.])@([A-Za-z0-9][A-Za-z0-9._-]{0,38}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,38})?)")


# --------------------------------------------------------------------------- réglages

def smtp_settings():
    try:
        s = json.loads(kv_get("smtp") or "{}")
    except ValueError:
        s = {}
    s.setdefault("enabled", False)
    s.setdefault("host", "")
    s.setdefault("security", "starttls")
    s.setdefault("port", DEFAULT_PORT.get(s["security"], 587))
    s.setdefault("user", "")
    s.setdefault("password", "")
    s.setdefault("sender", "")
    s.setdefault("sender_name", SITE_TITLE)
    s.setdefault("verify", True)
    return s


def save_smtp_settings(f):
    """Enregistre le formulaire d'administration. Mot de passe vide = inchangé. Renvoie un message d'erreur ou ""."""
    old = smtp_settings()
    sec = f.get("security") if f.get("security") in SECURITY else "starttls"
    try:
        port = int(f.get("port") or DEFAULT_PORT[sec])
    except ValueError:
        return "Port invalide."
    if not 0 < port < 65536:
        return "Port invalide."
    s = dict(enabled=bool(f.get("enabled")), host=f.get("host", "").strip()[:200], port=port, security=sec,
             user=f.get("user", "").strip()[:200], sender=f.get("sender", "").strip()[:200],
             sender_name=" ".join(f.get("sender_name", "").split())[:100], verify=bool(f.get("verify")),
             password=old["password"])
    if f.get("clear_password"):
        s["password"] = ""
    elif f.get("password"):
        s["password"] = f["password"][:500]
    if s["enabled"] and not (s["host"] and "@" in s["sender"]):
        return "Pour activer l'envoi, indiquez au moins le serveur et l'adresse d'expédition."
    kv_set("smtp", json.dumps(s))
    return ""


def mail_ready():
    s = smtp_settings()
    return bool(s["enabled"] and s["host"] and s["sender"])


def last_status():
    try:
        return json.loads(kv_get("smtp_status") or "{}")
    except ValueError:
        return {}


def _note_status(ok, text):
    kv_set("smtp_status", json.dumps({"ok": ok, "text": text[:1000], "at": now_iso()}))


# --------------------------------------------------------------------------- envoi

def _connect(s):
    ctx = ssl.create_default_context()
    if not s["verify"]:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    if s["security"] == "ssl":
        c = smtplib.SMTP_SSL(s["host"], s["port"], timeout=20, context=ctx)
    else:
        c = smtplib.SMTP(s["host"], s["port"], timeout=20)
        c.ehlo()
        if s["security"] == "starttls":
            c.starttls(context=ctx)
            c.ehlo()
    if s["user"]:
        c.login(s["user"], s["password"])
    return c


def _build(s, to, subject, text, thread=None):
    m = EmailMessage()
    m["From"] = formataddr((s["sender_name"] or SITE_TITLE, s["sender"]))
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = formatdate(localtime=True)
    m["Message-ID"] = make_msgid(domain=s["sender"].rpartition("@")[2] or None)
    m["Auto-Submitted"] = "auto-generated"
    if thread:
        # Même fil dans le logiciel de messagerie pour toute une demande ou pull request.
        m["In-Reply-To"] = m["References"] = thread
    m.set_content(text)
    return m


def send_now(to_list, subject, text, thread=None):
    """Envoi immédiat (bouton de test). Lève une exception en cas d'échec."""
    s = smtp_settings()
    if not (s["host"] and s["sender"]):
        raise ValueError("Serveur SMTP ou adresse d'expédition manquant.")
    with _connect(s) as c:
        for to in to_list:
            c.send_message(_build(s, to, subject, text, thread))


def explain(ex):
    """Message d'erreur lisible pour l'administrateur."""
    if isinstance(ex, smtplib.SMTPNotSupportedError) and "STARTTLS" in str(ex).upper():
        return "Ce serveur ne propose pas STARTTLS sur ce port : choisissez SSL/TLS (port 465), " \
               "ou « Aucun chiffrement » pour un relais du réseau local."
    if isinstance(ex, smtplib.SMTPAuthenticationError):
        return "Identifiant ou mot de passe refusé par le serveur SMTP " \
               "(Gmail, Outlook… : utilisez un mot de passe d'application)."
    if isinstance(ex, ssl.SSLCertVerificationError):
        return f"Certificat du serveur refusé : {ex.verify_message or ex}. Décochez « Vérifier le certificat » " \
               "seulement si vous faites confiance à ce serveur."
    if isinstance(ex, ssl.SSLError):
        return f"Erreur TLS : {ex}. Vérifiez que le port correspond au chiffrement choisi (587 STARTTLS, 465 SSL/TLS)."
    if isinstance(ex, (TimeoutError, OSError)) and not isinstance(ex, smtplib.SMTPException):
        return f"Serveur injoignable : {ex}. Vérifiez l'adresse, le port, et que le NAS peut sortir sur ce port."
    if isinstance(ex, smtplib.SMTPRecipientsRefused):
        return "Destinataire refusé : " + "; ".join(f"{k} ({v[1].decode(errors='replace') if isinstance(v[1], bytes) else v[1]})"
                                                    for k, v in ex.recipients.items())
    if isinstance(ex, smtplib.SMTPSenderRefused):
        return "Adresse d'expédition refusée par le serveur : elle doit souvent être celle du compte SMTP."
    return f"{type(ex).__name__} : {ex}"


_queue = queue.Queue()
_worker = {"t": None}
_lock = threading.Lock()


def _run():
    while True:
        job = _queue.get()
        try:
            job()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def _submit(job):
    with _lock:
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_run, name="gitwebsyno-mail", daemon=True)
            _worker["t"].start()
    _queue.put(job)


def _deliver(messages, summary=""):
    """messages : [(adresse, sujet, texte, fil)]. Une seule connexion pour le lot."""
    if not messages or not mail_ready():
        return
    s = smtp_settings()
    try:
        with _connect(s) as c:
            for to, subject, text, thread in messages:
                c.send_message(_build(s, to, subject, text, thread))
        _note_status(True, summary or f"{len(messages)} e-mail(s) envoyé(s)")
    except Exception as ex:  # noqa: BLE001
        msg = explain(ex)
        print(f"E-mail non envoyé : {msg}", flush=True)
        _note_status(False, (summary + " : " if summary else "") + msg)


# --------------------------------------------------------------------------- notifications

def mentions(text):
    return {m.rstrip(".").lower() for m in MENTION_RE.findall(text or "")}


def _recipients(repo, usernames, actor):
    """Comptes à prévenir parmi usernames (insensible à la casse) :
    ({username: (e-mail, nom)}, [raisons des personnes écartées], pour le diagnostic)."""
    from .accounts import repo_access_list
    wanted = {u.lower() for u in usernames if u}
    skipped = []
    if actor and actor.lower() in wanted:
        wanted.discard(actor.lower())
        skipped.append(f"{actor} : auteur de l'action")
    if not wanted:
        return {}, skipped
    allowed = {p["username"].lower() for p in repo_access_list(repo) if p["level"] >= 1}
    out, seen = {}, set()
    with db() as con:
        for r in con.execute("SELECT username, full_name, email, active, notify FROM users"):
            n = r["username"]
            if n.lower() not in wanted:
                continue
            seen.add(n.lower())
            if not r["active"]:
                skipped.append(f"{n} : compte désactivé")
            elif n.lower() not in allowed:
                skipped.append(f"{n} : pas d'accès au dépôt")
            elif not r["email"]:
                skipped.append(f"{n} : pas d'e-mail dans son compte")
            elif not r["notify"]:
                skipped.append(f"{n} : notifications coupées dans Mon compte")
            else:
                out[n] = (r["email"], r["full_name"] or n)
    skipped += [f"@{u} : compte inconnu" for u in sorted(wanted - seen)]
    return out, skipped


def _expand_teams(repo, people, reasons):
    """Remplace les équipes (@équipe, @org/équipe, ou « team:<id> » pour une demande assignée) par leurs membres.
    Seules les équipes qui ont accès au dépôt comptent ; un compte du même nom passe avant une équipe."""
    from .accounts import team_label, team_member_names, teams_with_access
    teams = teams_with_access(repo)
    if not teams:
        return set(people)
    by_label = {team_label(t).lower(): t for t in teams}
    by_id = {f"team:{t['id']}": t for t in teams}
    with db() as con:
        users = {r[0].lower() for r in con.execute("SELECT username FROM users")}
    out = set()
    for p in people:
        pl = (p or "").lower()
        t = by_id.get(pl) or (by_label.get(pl) if pl not in users else None)
        if not t:
            out.add(p)
            continue
        label, why = team_label(t), reasons.get(pl, "")
        if "était assign" in why:
            why = f"cette demande était assignée à votre équipe {label}"
        elif "assign" in why:
            why = f"cette demande est assignée à votre équipe {label}"
        elif "mentionn" in why:
            why = f"votre équipe {label} est mentionnée"
        else:
            why = f"vous faites partie de l'équipe {label}"
        for m in team_member_names(t["id"]):
            out.add(m)
            reasons.setdefault(m.lower(), why)
    return out


def _excerpt(text, n=1500):
    text = (text or "").strip()
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _notify(repo, kind_label, number, title, link, thread, lines, people, actor, reasons=None, exclude=()):
    reasons = {k.lower(): v for k, v in (reasons or {}).items()}
    people = _expand_teams(repo, people, reasons)
    rcpt, skipped = _recipients(repo, people, actor)
    for u in [u for u in rcpt if u.lower() in exclude]:
        del rcpt[u]
        skipped.append(f"{u} : désabonné(e) de cette {kind_label}")
    what = f"{repo} #{number}"
    if not rcpt:
        msg = f"{what} : aucun destinataire" + (" (" + " ; ".join(skipped) + ")" if skipped else
                                                 " (personne d'autre ne suit cette " + kind_label + ")")
        print("Notification : " + msg, flush=True)
        _note_status(None, msg)
        return
    msgs = []
    for user, (addr, name) in rcpt.items():
        why = reasons.get(user.lower(), f"vous participez à cette {kind_label}")
        text = ("\n".join(lines) + f"\n\n{link}\n\n-- \n"
                f"Vous recevez cet e-mail car {why}.\n"
                f"Pour ne plus en recevoir : {public_url()}/-/profile")
        msgs.append((formataddr((name, addr)), f"[{repo}] {title} (#{number})", text, thread))
    _deliver(msgs, f"{what} → {', '.join(sorted(rcpt))}" + (" (écartés : " + " ; ".join(skipped) + ")" if skipped else ""))


def _later(fn, *args):
    if mail_ready():
        _submit(lambda: fn(*args))
    elif smtp_settings()["host"]:
        _note_status(None, "notification non envoyée : la case « Envoyer les notifications par e-mail » n'est pas cochée")


# Demandes (issues)

ISSUE_VERB = {"comment": "a commenté", "closed": "a fermé la demande", "reopened": "a rouvert la demande",
              "assigned": "vous a assigné la demande", "unassigned": "vous a retiré l'assignation de la demande",
              "opened": "a ouvert la demande"}


def notify_issue(issue_id, kind, actor, body=""):
    if kind in ISSUE_VERB:
        _later(_notify_issue, issue_id, kind, actor, body)


def _notify_issue(issue_id, kind, actor, body):
    with db() as con:
        i = con.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
        if not i or i["private"]:
            return  # note privée : personne d'autre n'est prévenu
        i = dict(i)
        commenters = {r["author"] for r in con.execute(
            "SELECT DISTINCT author FROM issue_events WHERE issue_id=? AND kind='comment'", (issue_id,))}
    ment = mentions(body)
    reasons = {m: "vous êtes mentionné(e)" for m in ment}
    if kind == "assigned":
        if not body:
            return
        people, reasons = {body}, {body: "cette demande vous est assignée"}
    elif kind == "unassigned":
        people, reasons = {body}, {body: "cette demande vous était assignée"}
    elif kind == "opened":
        people = ment | {i["assignee"]}
        reasons.setdefault(i["assignee"].lower(), "cette demande vous est assignée")
    else:
        people = ment | {i["author"], i["assignee"]} | commenters
        reasons.setdefault(i["author"].lower(), "vous avez ouvert cette demande")
        reasons.setdefault(i["assignee"].lower(), "cette demande vous est assignée")
    # Abonnements : « S'abonner » ajoute, « Se désabonner » retire (sauf mention directe ou assignation).
    with db() as con:
        subs = {r["username"]: r["sub"] for r in con.execute(
            "SELECT u.username, s.sub FROM issue_subs s JOIN users u ON u.id=s.user_id WHERE s.issue_id=?", (issue_id,))}
    exclude = set()
    if kind not in ("assigned", "unassigned"):
        people = set(people)
        for u, on in subs.items():
            if on:
                people.add(u)
                reasons.setdefault(u.lower(), "vous êtes abonné(e) à cette demande")
        exclude = {u.lower() for u, on in subs.items() if not on} - ment
    link = public_url() + url(i["repo"], f"issue/{i['number']}")
    lines = [f"{actor or 'Quelqu’un'} {ISSUE_VERB[kind]} « {i['title']} » (#{i['number']}) dans {i['repo']}."]
    if body and kind in ("comment", "opened"):
        lines += ["", _excerpt(body)]
    _notify(i["repo"], "demande", i["number"], i["title"], link, f"<issue-{i['id']}@gitwebsyno>",
            lines, people, actor, reasons, exclude)


# Pull requests

PR_VERB = {"comment": "a commenté", "merged": "a fusionné la pull request", "closed": "a fermé la pull request",
           "reopened": "a rouvert la pull request", "ready": "a marqué la pull request prête pour la revue",
           "review_approved": "a approuvé la pull request", "review_changes": "a demandé des modifications",
           "review_requested": "vous demande de relire la pull request", "opened": "a ouvert la pull request"}


def notify_pr(pr_id, kind, actor, body="", to=()):
    if kind in PR_VERB:
        _later(_notify_pr, pr_id, kind, actor, body, tuple(to))


def _notify_pr(pr_id, kind, actor, body, to):
    with db() as con:
        p = con.execute("SELECT * FROM prs WHERE id=?", (pr_id,)).fetchone()
        if not p:
            return
        p = dict(p)
        participants = {r["author"] for r in con.execute(
            "SELECT DISTINCT author FROM events WHERE pr_id=? AND kind IN ('comment','review_approved','review_changes')",
            (pr_id,))}
        reviewers = {r["username"] for r in con.execute(
            "SELECT u.username FROM pr_reviews r JOIN users u ON u.id=r.user_id WHERE r.pr_id=?", (pr_id,))}
    ment = mentions(body)
    reasons = {m: "vous êtes mentionné(e)" for m in ment}
    if kind == "review_requested":
        people, reasons = set(to), {u.lower(): "une revue vous est demandée" for u in to}
    elif kind == "opened":
        people = ment
    elif kind in ("review_approved", "review_changes"):
        people = ment | {p["author"]}
        reasons.setdefault(p["author"].lower(), "vous avez ouvert cette pull request")
    else:
        people = ment | {p["author"]} | participants | reviewers
        reasons.setdefault(p["author"].lower(), "vous avez ouvert cette pull request")
        for r in reviewers:
            reasons.setdefault(r.lower(), "une revue vous est demandée")
    if kind == "merged" and not actor:
        actor = p["merged_by"] or ""
    link = public_url() + url(p["repo"], f"pull/{p['number']}")
    lines = [f"{actor or 'Quelqu’un'} {PR_VERB[kind]} « {p['title']} » (#{p['number']}, "
             f"{p['source']} → {p['target']}) dans {p['repo']}."]
    if body and kind in ("comment", "opened", "review_approved", "review_changes"):
        lines += ["", _excerpt(body)]
    _notify(p["repo"], "pull request", p["number"], p["title"], link, f"<pr-{p['id']}@gitwebsyno>",
            lines, people, actor, reasons)
