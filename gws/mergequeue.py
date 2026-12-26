"""File de fusion : teste chaque PR telle qu'elle sera une fois fusionnée, puis la fusionne si la CI réussit.

- Activée dépôt par dépôt (Paramètres → Branches) ; demande une CI active.
- Une file par branche cible. Chaque PR est fusionnée d'avance sur la précédente (la première, sur la branche cible) :
  ce commit d'essai est testé par la CI, et c'est lui, tel quel, qui devient la branche cible.
- Seule la première PR est fusionnée ou retirée. Quand elle est retirée, ou quand la branche cible bouge, les essais des
  suivantes ne valent plus rien : ils sont annulés et refaits.
- Les commits d'essai sont gardés par refs/gws/queue/<id de la PR>. Aucune branche n'est touchée avant la fusion.
- Un fil à part fait avancer les files : rien n'est perdu à un redémarrage, tout est dans la base.
"""
import threading
import time
import traceback
from contextlib import contextmanager

from .i18n import T, user_lang
from .config import GitError, PRError, REQ
from .db import _db_write, db, now_iso
from .gitrepo import branch_sha, find_repos, fix_ownership, gconf, git, is_ancestor, is_archived, repo_lock
from .accounts import acc, get_user, merge_denied
from . import ci
from .prs import build_merge, do_merge, merge_check, pr_event, pr_get, TargetMoved

METHODS = ("merge", "squash", "rebase")
PARALLEL = 3             # PR testées en même temps dans une file
BOT = "gitwebsyno"
COLS = ("q.id, q.pr_id, q.target, q.head, q.method, q.delete_branch, q.who, q.added, q.base, q.sha, q.run_id, "
        "p.repo, p.number, p.title, p.source, p.state, p.draft, p.target AS pr_target, p.body")

_worker = {"t": None}
_lock = threading.Lock()
_wake = threading.Event()


def switched_on(repo):
    return gconf(repo, "gitwebsyno.mergequeue").lower() == "true"


def enabled(repo):
    return switched_on(repo) and ci.enabled(repo)


def entries(name, target=None):
    """PR en file, dans l'ordre."""
    with db() as con:
        return [dict(r) for r in con.execute(
            f"SELECT {COLS} FROM merge_queue q JOIN prs p ON p.id=q.pr_id WHERE p.repo=? AND (? IS NULL OR q.target=?) ORDER BY q.target, q.id",
            (name, target, target))]


def position(name, pr):
    """(rang à partir de 1, entrée) de la PR dans sa file, ou (0, None)."""
    with db() as con:
        r = con.execute("SELECT target FROM merge_queue WHERE pr_id=?", (pr["id"],)).fetchone()
    for i, en in enumerate(entries(name, r["target"]) if r else (), 1):
        if en["pr_id"] == pr["id"]:
            return i, en
    return 0, None


def add(name, repo, pr, method, delete_branch, who):
    """Met la PR en file ; PRError si c'est impossible. Les droits sont vérifiés par l'appelant."""
    if not enabled(repo):
        raise PRError(T("La file de fusion n'est pas activée sur ce dépôt."))
    if is_archived(repo):
        raise PRError(T("Ce dépôt est archivé."))
    if pr["state"] != "open":
        raise PRError(T("Cette pull request n'est pas ouverte."))
    if pr["draft"]:
        raise PRError(T("Cette pull request est un brouillon."))
    if method not in METHODS:
        raise PRError(T("Méthode de fusion inconnue."))
    tsha, ssha = branch_sha(repo, pr["target"]), branch_sha(repo, pr["source"])
    if not (tsha and ssha):
        raise PRError(T("Une des deux branches n'existe plus."))
    if merge_check(repo, tsha, ssha)[0] == "conflict":
        raise PRError(T("Conflits : fusionnez localement puis poussez."))
    with _db_write, db() as con:
        new = con.execute("INSERT OR IGNORE INTO merge_queue(pr_id,target,head,method,delete_branch,who,added) VALUES(?,?,?,?,?,?,?)",
                          (pr["id"], pr["target"], ssha, method, int(bool(delete_branch)), who, now_iso())).rowcount
    if new:
        pr_event(pr["id"], "queued", who)
        wake()


def remove(name, repo, pr, who):
    """Retrait demandé par une personne. False si la PR n'est pas (ou plus) en file."""
    _, en = position(name, pr)
    if not en or not _forget(repo, en):
        return False
    pr_event(pr["id"], "dequeued", who)
    wake()
    return True


# --------------------------------------------------------------------------- pourquoi une PR quitte la file

def reason(body):
    """Texte de la raison notée dans l'événement « dequeued » (« code|détail »), sans HTML."""
    code, _, detail = body.partition("|")
    if code == "ci":
        run_id, _, state = detail.partition("|")
        return T("CI #{n} {state} sur le résultat de la fusion", n=run_id, state=ci.STATES.get(state, state))
    text = {"conflict": T("conflits avec la branche cible"),
            "push": T("la branche source a changé"),
            "draft": T("la PR est repassée en brouillon"),
            "target": T("la branche cible a changé ou n’existe plus"),
            "off": T("la file de fusion ou la CI a été désactivée"),
            "noci": T("aucune tâche de CI à lancer sur le résultat de la fusion")}.get(code, "")
    return detail if code == "error" else text


# --------------------------------------------------------------------------- avancement

def wake():
    with _lock:
        if _worker["t"] is None:
            _worker["t"] = threading.Thread(target=_loop, name="gitwebsyno-merge-queue", daemon=True)
            _worker["t"].start()
    _wake.set()


def recover():
    """Au démarrage, avant ci.recover : un essai interrompu sur le NAS est refait, il n'a pas échoué."""
    with _db_write, db() as con:
        con.execute("UPDATE merge_queue SET landing=0")
        con.execute("UPDATE merge_queue SET base='', sha='', run_id=NULL WHERE run_id IN "
                    "(SELECT run_id FROM ci_jobs WHERE state='running' AND machine=?)", (ci.NAS,))
    ci.ON_FINISH.append(_wake.set)
    wake()


def _loop():
    while True:
        _wake.wait(30)
        _wake.clear()
        try:
            with db() as con:
                queues = [(r["repo"], r["target"]) for r in con.execute(
                    "SELECT DISTINCT p.repo, q.target FROM merge_queue q JOIN prs p ON p.id=q.pr_id")]
        except Exception:  # noqa: BLE001 : base occupée… on réessaie
            traceback.print_exc()
            time.sleep(5)
            continue
        for name, target in queues:
            repo = find_repos().get(name)
            try:
                while repo and _advance(name, repo, target):
                    pass
            except Exception:  # noqa: BLE001 : une file en panne ne bloque pas les autres
                traceback.print_exc()


def _advance(name, repo, target):
    """Un pas. Vrai si une PR a quitté la file : il faut recommencer avec les suivantes."""
    queue = entries(name, target)
    tip = branch_sha(repo, target)
    left = False
    for en in queue:
        why = _outdated(repo, en, tip)
        if why is not None:
            _drop(repo, en, why)
            left = True
    if left or not queue:
        return left
    first = queue[0]
    if is_ancestor(repo, first["head"], tip):  # déjà dans la cible : rien à tester
        return _land(name, repo, first, (tip, first["head"], tip))
    base = tip
    for i, en in enumerate(queue):
        if i >= PARALLEL or not base:
            _reset(repo, en)
            continue
        if en["base"] != base:
            _reset(repo, en)
            _try(name, repo, en, base)
        if not en["sha"]:  # conflit : avec la cible elle sort, avec une PR devant elle on attend de savoir
            if i == 0:
                _drop(repo, en, "conflict")
                return True
            base = None
            continue
        run = ci.run_get(name, en["run_id"]) if en["run_id"] else None
        state = run["state"] if run else ""
        if i == 0:
            if state == "success":
                return _land(name, repo, en, (base, en["head"], en["sha"]))
            if state not in ci.ACTIVE:
                _drop(repo, en, f"ci|{run['id']}|{state}" if run else "noci")
                return True
        base = en["sha"] if state in ci.ACTIVE + ("success", "") else None
    return False


def _outdated(repo, en, tip):
    """Raison de retirer la PR avant tout essai ; "" : sans le dire (fusionnée ou fermée) ; None : elle reste."""
    if en["state"] != "open":
        return ""
    if not enabled(repo) or is_archived(repo):
        return "off"
    if en["draft"]:
        return "draft"
    if en["pr_target"] != en["target"] or not tip:
        return "target"
    if branch_sha(repo, en["source"]) != en["head"]:
        return "push"
    return None


def _try(name, repo, en, base):
    """Fabrique le commit d'essai de la PR sur « base » et lance la CI. En cas de conflit, en["sha"] reste vide."""
    who = get_user(en["who"])
    sha, run_id = "", None
    with _speaking(who):
        with repo_lock(repo):
            try:
                sha = base if is_ancestor(repo, en["head"], base) else build_merge(repo, en, base, en["head"], en["method"], en["who"])
                git(repo, "update-ref", _ref(en), sha)
            except PRError:
                pass
            finally:
                fix_ownership(repo)
        if sha and sha != base:
            run = ci.launch(name, repo, f"merge-queue/{en['target']}/pr-{en['number']}", sha, en["who"])
            run_id = run[0] if run else None
    with _db_write, db() as con:
        kept = con.execute("UPDATE merge_queue SET base=?, sha=?, run_id=? WHERE id=?", (base, sha, run_id, en["id"])).rowcount
    en.update(base=base, sha=sha, run_id=run_id)
    if not kept:  # retirée pendant ce temps
        _clean(repo, en)


def _land(name, repo, en, tested):
    """Fusionne la première PR de la file, au nom de la personne qui l'y a mise."""
    who = get_user(en["who"])
    pr = pr_get(name, en["number"])
    with _speaking(who):
        denied = (merge_denied(name, repo, en["target"], pr, ci=False) if who and who["active"] and acc().repo(name) >= 2
                  else T("Vos droits sur ce dépôt ne permettent pas cette action."))
        if denied:
            _drop(repo, en, "error|" + denied)
            return True
        with _db_write, db() as con:  # à partir d'ici, plus personne ne peut la retirer
            if not con.execute("UPDATE merge_queue SET landing=1 WHERE id=?", (en["id"],)).rowcount:
                return True
        try:
            do_merge(name, repo, pr, en["method"], en["who"], bool(en["delete_branch"]), tested)
        except TargetMoved:
            _release(en)
            return True
        except (PRError, GitError) as ex:
            _release(en)
            if branch_sha(repo, en["target"]) == tested[0]:
                _drop(repo, en, f"error|{ex}")
            return True
        except BaseException:
            _release(en)
            raise
    _release(en)
    _forget(repo, en)
    return True


# --------------------------------------------------------------------------- outils

@contextmanager
def _speaking(user):
    """Agit au nom d'une personne : ses droits, sa langue."""
    old = getattr(REQ, "user", None), getattr(REQ, "access", None), getattr(REQ, "lang", None)
    REQ.user, REQ.access, REQ.lang = user, None, user_lang(user)
    try:
        yield
    finally:
        REQ.user, REQ.access, REQ.lang = old


def _ref(en):
    return f"refs/gws/queue/{en['pr_id']}"


def _release(en):
    with _db_write, db() as con:
        con.execute("UPDATE merge_queue SET landing=0 WHERE id=?", (en["id"],))


def _reset(repo, en):
    """Oublie l'essai en cours d'une PR qui reste en file."""
    if not (en["base"] or en["sha"]):
        return
    with _db_write, db() as con:
        con.execute("UPDATE merge_queue SET base='', sha='', run_id=NULL WHERE id=?", (en["id"],))
    _clean(repo, en)
    en.update(base="", sha="", run_id=None)


def _clean(repo, en):
    if en["run_id"]:
        ci.cancel(en["run_id"], BOT)
    git(repo, "update-ref", "-d", _ref(en), check=False)


def _forget(repo, en):
    with _db_write, db() as con:
        if not con.execute("DELETE FROM merge_queue WHERE id=? AND landing=0", (en["id"],)).rowcount:
            return False
    _clean(repo, en)
    return True


def _drop(repo, en, why):
    if _forget(repo, en) and why:
        pr_event(en["pr_id"], "dequeued", BOT, why, notify_to=(en["who"],))
