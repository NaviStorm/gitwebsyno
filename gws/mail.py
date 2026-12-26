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

from .i18n import LANGS, lang_as, T, TDict, user_lang
from .config import SITE_TITLE, url
from .db import _db_write, db, kv_get, kv_set, now_iso, public_url

SECURITY = TDict({"starttls": "STARTTLS (port 587)", "ssl": "SSL/TLS (port 465)", "none": "Aucun chiffrement (port 25)"})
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
        return T("Port invalide.")
    if not 0 < port < 65536:
        return T("Port invalide.")
    s = dict(enabled=bool(f.get("enabled")), host=f.get("host", "").strip()[:200], port=port, security=sec,
             user=f.get("user", "").strip()[:200], sender=f.get("sender", "").strip()[:200],
             sender_name=" ".join(f.get("sender_name", "").split())[:100], verify=bool(f.get("verify")),
             password=old["password"])
    if f.get("clear_password"):
        s["password"] = ""
    elif f.get("password"):
        s["password"] = f["password"][:500]
    if s["enabled"] and not (s["host"] and "@" in s["sender"]):
        return T("Pour activer l'envoi, indiquez au moins le serveur et l'adresse d'expédition.")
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


def _note_status(ok, make):
    """make : texte, ou fonction qui le renvoie dans la langue courante ; on garde une version par langue
    pour l'afficher dans la langue de l'administrateur (voir status_text)."""
    texts = {}
    for code in LANGS:
        with lang_as(code):
            texts[code] = (make() if callable(make) else make)[:1000]
    kv_set("smtp_status", json.dumps({"ok": ok, "text": texts["fr"], "texts": texts, "at": now_iso()}))


def status_text(st):
    """Texte du dernier envoi dans la langue de la page."""
    from .i18n import lang
    return (st.get("texts") or {}).get(lang()) or st.get("text", "")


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
        raise ValueError(T("Serveur SMTP ou adresse d'expédition manquant."))
    with _connect(s) as c:
        for to in to_list:
            c.send_message(_build(s, to, subject, text, thread))


def explain(ex):
    """Message d'erreur lisible pour l'administrateur."""
    if isinstance(ex, smtplib.SMTPNotSupportedError) and "STARTTLS" in str(ex).upper():
        return T("Ce serveur ne propose pas STARTTLS sur ce port : choisissez SSL/TLS (port 465), "
                 "ou « Aucun chiffrement » pour un relais du réseau local.")
    if isinstance(ex, smtplib.SMTPAuthenticationError):
        return T("Identifiant ou mot de passe refusé par le serveur SMTP "
                 "(Gmail, Outlook… : utilisez un mot de passe d'application).")
    if isinstance(ex, ssl.SSLCertVerificationError):
        return T("Certificat du serveur refusé : {err}. Décochez « Vérifier le certificat » "
                 "seulement si vous faites confiance à ce serveur.", err=ex.verify_message or ex)
    if isinstance(ex, ssl.SSLError):
        return T("Erreur TLS : {err}. Vérifiez que le port correspond au chiffrement choisi (587 STARTTLS, 465 SSL/TLS).", err=ex)
    if isinstance(ex, (TimeoutError, OSError)) and not isinstance(ex, smtplib.SMTPException):
        return T("Serveur injoignable : {err}. Vérifiez l'adresse, le port, et que le NAS peut sortir sur ce port.", err=ex)
    if isinstance(ex, smtplib.SMTPRecipientsRefused):
        return T("Destinataire refusé : ") + "; ".join(f"{k} ({v[1].decode(errors='replace') if isinstance(v[1], bytes) else v[1]})"
                                                    for k, v in ex.recipients.items())
    if isinstance(ex, smtplib.SMTPSenderRefused):
        return T("Adresse d'expédition refusée par le serveur : elle doit souvent être celle du compte SMTP.")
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


def _deliver(messages, summary=None):
    """messages : [(adresse, sujet, texte, fil)]. Une seule connexion pour le lot.
    summary : fonction qui décrit l'envoi (dans la langue courante) pour le dernier état affiché."""
    if not messages or not mail_ready():
        return
    s = smtp_settings()
    try:
        with _connect(s) as c:
            for to, subject, text, thread in messages:
                c.send_message(_build(s, to, subject, text, thread))
        _note_status(True, summary or (lambda: T("{n} e-mail(s) envoyé(s)", n=len(messages))))
    except Exception as ex:  # noqa: BLE001
        print(f"E-mail non envoyé : {explain(ex)}", flush=True)
        _note_status(False, lambda: (summary() + " : " if summary else "") + explain(ex))


# --------------------------------------------------------------------------- notifications

def mentions(text):
    return {m.rstrip(".").lower() for m in MENTION_RE.findall(text or "")}


def _recipients(repo, usernames, actor, min_level=1):
    """Comptes à prévenir parmi usernames (insensible à la casse) :
    ({username: (e-mail, nom, langue)}, [raisons des personnes écartées (_why)], pour le diagnostic)."""
    from .accounts import repo_access_list
    wanted = {u.lower() for u in usernames if u}
    skipped = []
    if actor and actor.lower() in wanted:
        wanted.discard(actor.lower())
        skipped.append(_why("{user} : auteur de l'action", user=actor))
    if not wanted:
        return {}, skipped
    allowed = {p["username"].lower() for p in repo_access_list(repo) if p["level"] >= min_level}
    out, seen = {}, set()
    with db() as con:
        for r in con.execute("SELECT * FROM users"):
            n = r["username"]
            if n.lower() not in wanted:
                continue
            seen.add(n.lower())
            if not r["active"]:
                skipped.append(_why("{user} : compte désactivé", user=n))
            elif n.lower() not in allowed:
                skipped.append(_why("{user} : pas d'accès au dépôt", user=n))
            elif not r["email"]:
                skipped.append(_why("{user} : pas d'e-mail dans son compte", user=n))
            elif not r["notify"]:
                skipped.append(_why("{user} : notifications coupées dans Mon compte", user=n))
            else:
                out[n] = (r["email"], r["full_name"] or n, user_lang(dict(r)))
    skipped += [_why("@{user} : compte inconnu", user=u) for u in sorted(wanted - seen)]
    return out, skipped


# Raisons d'un envoi : (texte français, paramètres), traduites pour chaque destinataire.
def _why(text, **kw):
    return (text, kw)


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
        label, why = team_label(t), reasons.get(pl, ("", {}))[0]
        if "était assign" in why:
            why = _why("cette demande était assignée à votre équipe {label}", label=label)
        elif "assign" in why:
            why = _why("cette demande est assignée à votre équipe {label}", label=label)
        elif "mentionn" in why:
            why = _why("votre équipe {label} est mentionnée", label=label)
        else:
            why = _why("vous faites partie de l'équipe {label}", label=label)
        for m in team_member_names(t["id"]):
            out.add(m)
            reasons.setdefault(m.lower(), why)
    return out


def _excerpt(text, n=1500):
    text = (text or "").strip()
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _inapp(repo, typ, number, title, verb, people, actor, exclude, min_level):
    """Notifications dans l'interface (la cloche) : pour chaque compte actif qui a accès, sauf l'auteur de l'action.
    verb : texte français (traduit à l'affichage). Indépendant de l'envoi d'e-mails."""
    from .accounts import repo_access_list
    allowed = {p["username"].lower() for p in repo_access_list(repo) if p["level"] >= min_level}
    wanted = {u.lower() for u in people if u} - {(actor or "").lower()} - set(exclude)
    wanted &= allowed
    if not wanted:
        return
    t = now_iso()
    with _db_write, db() as con:
        for r in con.execute("SELECT id, username FROM users WHERE active=1").fetchall():
            if r["username"].lower() in wanted:
                con.execute("INSERT INTO notifications(user_id,repo,type,number,title,verb,actor,created) VALUES(?,?,?,?,?,?,?,?)",
                            (r["id"], repo, typ, number, title[:300], verb, actor or "", t))
        # Ménage : notifications lues de plus de 90 jours.
        con.execute("DELETE FROM notifications WHERE read=1 AND created < datetime('now','-90 days')")


def _notify(repo, default_why, number, title, link, thread, lines, people, actor, reasons=None, exclude=(), verb=""):
    """lines : fonction qui renvoie les lignes du message, appelée dans la langue de chaque destinataire.
    verb : texte français de l'action, pour la notification dans l'interface."""
    kind_label = next((k for k in ("demande", "discussion") if k in default_why), "pull request")
    min_level = 1 if kind_label == "pull request" else 0.5  # demandes et discussions : dès le rôle Invité ; PR : Rapporteur
    reasons = {k.lower(): v for k, v in (reasons or {}).items()}
    people = _expand_teams(repo, people, reasons)
    try:
        _inapp(repo, {"demande": "issue", "discussion": "discussion"}.get(kind_label, "pr"), number, title, verb, people, actor,
               {x.lower() for x in exclude}, min_level)
    except Exception:  # noqa: BLE001 : la cloche ne doit pas empêcher les e-mails
        traceback.print_exc()
    if not mail_ready():
        if smtp_settings()["host"]:
            _note_status(None, lambda: T("notification non envoyée : la case « Envoyer les notifications par e-mail » n'est pas cochée"))
        return
    rcpt, skipped = _recipients(repo, people, actor, min_level)
    for u in [u for u in rcpt if u.lower() in exclude]:
        del rcpt[u]
        skipped.append(_why("{user} : désabonné(e) de cette {kind}", user=u, kind=kind_label))
    what = f"{repo} #{number}"

    def why_not():
        return T(" ; ").join(T(t, **{k: T(v) if k == "kind" else v for k, v in kw.items()}) for t, kw in skipped)

    if not rcpt:
        def msg():
            return (T("{what} : aucun destinataire", what=what) + " ("
                    + (why_not() if skipped else T("personne d'autre ne suit cette {kind}", kind=T(kind_label))) + ")")
        print("Notification : " + msg(), flush=True)
        _note_status(None, msg)
        return
    msgs = []
    for user, (addr, name, code) in rcpt.items():
        why, kw = reasons.get(user.lower(), (default_why, {}))
        with lang_as(code):
            text = ("\n".join(lines()) + f"\n\n{link}\n\n-- \n"
                    + T("Vous recevez cet e-mail car {why}.", why=T(why, **kw)) + "\n"
                    + T("Pour ne plus en recevoir : {url}", url=public_url() + "/-/profile"))
        msgs.append((formataddr((name, addr)), f"[{repo}] {title} (#{number})", text, thread))
    _deliver(msgs, lambda: f"{what} → {', '.join(sorted(rcpt))}" + (" (" + T("écartés : {list}", list=why_not()) + ")"
                                                                       if skipped else ""))


def _later(fn, *args):
    if mail_ready():
        _submit(lambda: fn(*args))
    elif smtp_settings()["host"]:
        _note_status(None, lambda: T("notification non envoyée : la case « Envoyer les notifications par e-mail » n'est pas cochée"))


# Demandes (issues)

ISSUE_VERB = TDict({"comment": "a commenté", "closed": "a fermé la demande", "reopened": "a rouvert la demande",
                    "assigned": "vous a assigné la demande", "unassigned": "vous a retiré l'assignation de la demande",
                    "opened": "a ouvert la demande"})


def notify_issue(issue_id, kind, actor, body=""):
    try:
        from .webhooks import fire_issue
        fire_issue(issue_id, kind, actor, body)
    except Exception:  # noqa: BLE001 : un webhook ne doit jamais bloquer l'action
        traceback.print_exc()
    if kind in ISSUE_VERB:
        _submit(lambda: _notify_issue(issue_id, kind, actor, body))  # cloche toujours, e-mail si configuré


def _notify_issue(issue_id, kind, actor, body):
    with db() as con:
        i = con.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
        if not i or i["private"]:
            return  # note privée : personne d'autre n'est prévenu
        i = dict(i)
        commenters = {r["author"] for r in con.execute(
            "SELECT DISTINCT author FROM issue_events WHERE issue_id=? AND kind='comment'", (issue_id,))}
    ment = mentions(body)
    reasons = {m: _why("vous êtes mentionné(e)") for m in ment}
    if kind == "assigned":
        if not body:
            return
        people, reasons = {body}, {body: _why("cette demande vous est assignée")}
    elif kind == "unassigned":
        people, reasons = {body}, {body: _why("cette demande vous était assignée")}
    elif kind == "opened":
        people = ment | {i["assignee"]}
        reasons.setdefault(i["assignee"].lower(), _why("cette demande vous est assignée"))
    else:
        people = ment | {i["author"], i["assignee"]} | commenters
        reasons.setdefault(i["author"].lower(), _why("vous avez ouvert cette demande"))
        reasons.setdefault(i["assignee"].lower(), _why("cette demande vous est assignée"))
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
                reasons.setdefault(u.lower(), _why("vous êtes abonné(e) à cette demande"))
        exclude = {u.lower() for u, on in subs.items() if not on} - ment
    link = public_url() + url(i["repo"], f"issue/{i['number']}")

    def lines():
        out = [T("{actor} {verb} « {title} » (#{n}) dans {repo}.", actor=actor or T("Quelqu’un"), verb=ISSUE_VERB[kind],
                 title=i["title"], n=i["number"], repo=i["repo"])]
        if body and kind in ("comment", "opened"):
            out += ["", _excerpt(body)]
        return out

    _notify(i["repo"], "vous participez à cette demande", i["number"], i["title"], link, f"<issue-{i['id']}@gitwebsyno>",
            lines, people, actor, reasons, exclude, dict.__getitem__(ISSUE_VERB, kind))


# Discussions

DISCUSSION_VERB = TDict({"comment": "a commenté", "closed": "a fermé la discussion", "reopened": "a rouvert la discussion",
                         "opened": "a ouvert la discussion", "answered": "a choisi la réponse à la discussion"})


def notify_discussion(did, kind, actor, body="", to=""):
    """to : auteur de la réponse choisie (kind « answered »)."""
    _submit(lambda: _notify_discussion(did, kind, actor, body, to))


def _notify_discussion(did, kind, actor, body, to):
    with db() as con:
        d = con.execute("SELECT * FROM discussions WHERE id=?", (did,)).fetchone()
        if not d:
            return
        commenters = {r[0] for r in con.execute("SELECT DISTINCT author FROM discussion_comments WHERE discussion_id=? AND deleted IS NULL", (did,))}
        subs = {r["username"]: r["sub"] for r in con.execute(
            "SELECT u.username, s.sub FROM discussion_subs s JOIN users u ON u.id=s.user_id WHERE s.discussion_id=?", (did,))}
    ment = mentions(body) if kind in ("opened", "comment") else set()
    reasons = {m: _why("vous êtes mentionné(e)") for m in ment}
    people = set(ment)
    if to:
        people.add(to)
        reasons[to.lower()] = _why("votre réponse a été choisie")
    if kind != "opened":
        people |= {d["author"]} | (set() if kind == "answered" else commenters)
        reasons.setdefault(d["author"].lower(), _why("vous avez ouvert cette discussion"))
    for u, on in subs.items():
        if on:
            people.add(u)
            reasons.setdefault(u.lower(), _why("vous êtes abonné(e) à cette discussion"))
    exclude = {u.lower() for u, on in subs.items() if not on} - ment
    link = public_url() + url(d["repo"], f"discussion/{d['number']}")

    def lines():
        out = [T("{actor} {verb} « {title} » (#{n}) dans {repo}.", actor=actor or T("Quelqu’un"), verb=DISCUSSION_VERB[kind],
                 title=d["title"], n=d["number"], repo=d["repo"])]
        return out + (["", _excerpt(body)] if body else [])

    _notify(d["repo"], "vous participez à cette discussion", d["number"], d["title"], link, f"<discussion-{did}@gitwebsyno>",
            lines, people, actor, reasons, exclude, dict.__getitem__(DISCUSSION_VERB, kind))


# Pull requests

PR_VERB = TDict({"comment": "a commenté", "merged": "a fusionné la pull request", "closed": "a fermé la pull request",
                 "reopened": "a rouvert la pull request", "ready": "a marqué la pull request prête pour la revue",
                 "review_approved": "a approuvé la pull request", "review_changes": "a demandé des modifications",
                 "review_requested": "vous demande de relire la pull request", "opened": "a ouvert la pull request",
                 "line_comment": "a commenté le code de la pull request",
                 "dequeued": "a retiré de la file de fusion la pull request"})


def notify_pr(pr_id, kind, actor, body="", to=()):
    try:
        from .webhooks import fire_pr
        fire_pr(pr_id, kind, actor, body)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    if kind in PR_VERB:
        _submit(lambda: _notify_pr(pr_id, kind, actor, body, tuple(to)))  # cloche toujours, e-mail si configuré


def _notify_pr(pr_id, kind, actor, body, to):
    with db() as con:
        p = con.execute("SELECT * FROM prs WHERE id=?", (pr_id,)).fetchone()
        if not p:
            return
        p = dict(p)
        participants = {r["author"] for r in con.execute(
            "SELECT DISTINCT author FROM events WHERE pr_id=? AND kind IN ('comment','line_comment','review_approved','review_changes')",
            (pr_id,))}
        reviewers = {r["username"] for r in con.execute(
            "SELECT u.username FROM pr_reviews r JOIN users u ON u.id=r.user_id WHERE r.pr_id=?", (pr_id,))}
    ment = mentions(body)
    reasons = {m: _why("vous êtes mentionné(e)") for m in ment}
    if kind == "review_requested":
        people, reasons = set(to), {u.lower(): _why("une revue vous est demandée") for u in to}
    elif kind == "opened":
        people = ment
    elif kind in ("review_approved", "review_changes"):
        people = ment | {p["author"]}
        reasons.setdefault(p["author"].lower(), _why("vous avez ouvert cette pull request"))
    else:
        people = ment | {p["author"]} | participants | reviewers | set(to)
        reasons.setdefault(p["author"].lower(), _why("vous avez ouvert cette pull request"))
        for r in reviewers:
            reasons.setdefault(r.lower(), _why("une revue vous est demandée"))
    if kind == "merged" and not actor:
        actor = p["merged_by"] or ""
    link = public_url() + url(p["repo"], f"pull/{p['number']}")

    def lines():
        out = [T("{actor} {verb} « {title} » (#{n}, {source} → {target}) dans {repo}.", actor=actor or T("Quelqu’un"),
                 verb=PR_VERB[kind], title=p["title"], n=p["number"], source=p["source"], target=p["target"], repo=p["repo"])]
        if body and kind in ("comment", "line_comment", "opened", "review_approved", "review_changes"):
            out += ["", _excerpt(body)]
        if body and kind == "dequeued":
            from .mergequeue import reason
            out += ["", T("Raison : {why}.", why=reason(body))]
        return out

    _notify(p["repo"], "vous participez à cette pull request", p["number"], p["title"], link, f"<pr-{p['id']}@gitwebsyno>",
            lines, people, actor, reasons, verb=dict.__getitem__(PR_VERB, kind))
