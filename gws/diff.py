"""Analyse et affichage des diffs (unifié et côte à côte)."""
import difflib
import re

from .i18n import T
from .config import e, REQ


# --------------------------------------------------------------------------- diff

HUNK_RE = re.compile(r"^@@+ -(\d+)(?:,\d+)? \+(\d+)")


def parse_diff(text):
    files, cur = [], None
    for line in text.split("\n"):
        if line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            cur = dict(header=line, old=None, new=None, lines=[], add=0, rem=0,
                       binary=False, status="modifié", rename=None)
            files.append(cur)
            continue
        if cur is None:
            continue
        if not cur["lines"]:
            if line.startswith("--- "):
                cur["old"] = line[4:]
                continue
            if line.startswith("+++ "):
                cur["new"] = line[4:]
                continue
            if line.startswith("Binary files"):
                cur["binary"] = True
                continue
            if line.startswith("new file"):
                cur["status"] = "ajouté"
                continue
            if line.startswith("deleted file"):
                cur["status"] = "supprimé"
                continue
            if line.startswith("rename from "):
                cur["status"], cur["rename"] = "renommé", line[12:]
                continue
            if line.startswith(("rename to", "similarity", "dissimilarity", "index ",
                                "old mode", "new mode", "copy ")):
                continue
        if line.startswith("@@"):
            m = HUNK_RE.match(line)
            cur["lines"].append(("hunk", line, None, None))
            cur["o"], cur["n"] = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        elif line.startswith("+"):
            cur["add"] += 1
            cur["lines"].append(("add", line, None, cur.get("n")))
            cur["n"] = cur.get("n", 0) + 1
        elif line.startswith("-"):
            cur["rem"] += 1
            cur["lines"].append(("rem", line, cur.get("o"), None))
            cur["o"] = cur.get("o", 0) + 1
        elif line.startswith("\\"):
            cur["lines"].append(("meta", line, None, None))
        elif cur["lines"]:
            cur["lines"].append(("ctx", line, cur.get("o"), cur.get("n")))
            cur["o"] = cur.get("o", 0) + 1
            cur["n"] = cur.get("n", 0) + 1
    for f in files:
        name = None
        if f["new"] and f["new"] != "/dev/null":
            name = f["new"][2:] if f["new"].startswith("b/") else f["new"]
        elif f["old"] and f["old"] != "/dev/null":
            name = f["old"][2:] if f["old"].startswith("a/") else f["old"]
        else:
            h = f["header"]
            name = h[h.rfind(" b/") + 3:] if " b/" in h else h
        f["name"] = name
        while f["lines"] and f["lines"][-1][0] == "ctx" and f["lines"][-1][1] == "":
            f["lines"].pop()
    return files


def intraline(a, b):
    """Met en évidence les caractères modifiés entre deux lignes appariées."""
    if len(a) > 1000 or len(b) > 1000:
        return e(a), e(b)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if sm.ratio() < 0.35:
        return e(a), e(b)
    ra, rb = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            ra.append(e(a[i1:i2]))
            rb.append(e(b[j1:j2]))
        else:
            if i2 > i1:
                ra.append(f'<span class="x">{e(a[i1:i2])}</span>')
            if j2 > j1:
                rb.append(f'<span class="x">{e(b[j1:j2])}</span>')
    return "".join(ra), "".join(rb)


def split_rows(lines):
    """Lignes du diff unifié → lignes côte à côte (ancien | nouveau)."""
    rows, rem, add = [], [], []

    def flush():
        for k in range(max(len(rem), len(add))):
            r = rem[k] if k < len(rem) else None
            a = add[k] if k < len(add) else None
            lt, rt = (r[1][1:] if r else None), (a[1][1:] if a else None)
            if r and a:
                lh, rh = intraline(lt, rt)
            else:
                lh, rh = (e(lt) if r else ""), (e(rt) if a else "")
            rows.append(((("rem", r[2], lh) if r else ("empty", "", "")),
                         (("add", a[3], rh) if a else ("empty", "", ""))))
        rem.clear()
        add.clear()

    for ln in lines:
        kind = ln[0]
        if kind == "rem":
            if add:
                flush()
            rem.append(ln)
        elif kind == "add":
            add.append(ln)
        else:
            flush()
            if kind == "hunk":
                rows.append(("hunk", ln[1]))
            elif kind == "meta":
                rows.append(("meta", ln[1]))
            else:
                t = e(ln[1][1:])
                rows.append((("ctx", ln[2], t), ("ctx", ln[3], t)))
    flush()
    return rows


def diff_view():
    return "split" if getattr(REQ, "diff", "") == "split" else "unified"


def render_diff(files, truncated, notes=None, commentable=False):
    """notes : {(fichier, "old"|"new", ligne): html} affiché sous la ligne (commentaires de revue).
    commentable : bouton « + » sur chaque ligne pour commenter (vue unifiée)."""
    notes = notes or {}
    if not files:
        return f'<div class="box empty">{T("Aucune différence.")}</div>'
    split = diff_view() == "split"
    adds = sum(f["add"] for f in files)
    rems = sum(f["rem"] for f in files)
    toggle = ('<span class="seg">'
              f'<button type="button" class="btn{"" if split else " on"}" data-diffview="unified">{T("Unifié")}</button>'
              f'<button type="button" class="btn{" on" if split else ""}" data-diffview="split">{T("Côte à côte")}</button></span>')
    out = [f'<div class="diffstat"><span>{T("{n} fichiers modifiés" if len(files) > 1 else "{n} fichier modifié", n=f"<b>{len(files)}</b>")}'
           f' · <span class="plus">+{adds}</span> '
           f'<span class="minus">−{rems}</span></span>{toggle}</div>']
    if truncated:
        out.append(f'<div class="flash">{T("Le diff est trop volumineux : il a été tronqué.")}</div>')
    budget = 4000
    for i, f in enumerate(files):
        is_open = budget > 0
        budget -= len(f["lines"])
        label = e(f["name"])
        if f["rename"]:
            label = f'{e(f["rename"])} → {label}'
        out.append(f'<details class="file" id="f{i}"{" open" if is_open else ""}><summary>'
                   f'<span class="chev">▸</span><span class="plus">+{f["add"]}</span> '
                   f'<span class="minus">−{f["rem"]}</span> '
                   f'<span class="tag tag-{f["status"]}">{T(f["status"])}</span> '
                   f'<span class="mono">{label}</span></summary>')
        if f["binary"]:
            out.append(f'<div class="empty">{T("Fichier binaire.")}</div>')
        elif not f["lines"]:
            out.append(f'<div class="empty">{T("Pas de changement de contenu.")}</div>')
        else:
            if split:
                longest = max((len(t) - 1 for k, t, _o, _n in f["lines"] if k in ("add", "rem", "ctx")), default=0)
                out.append(f'<table class="diff split" data-longest="{min(longest, 400)}"><colgroup><col class="cl"><col><col class="cl"><col></colgroup><tbody>')
                for row in split_rows(f["lines"]):
                    if row[0] in ("hunk", "meta"):
                        out.append(f'<tr class="{row[0]}"><td colspan="4">{e(row[1])}</td></tr>')
                        continue
                    (lk, lo, lh), (rk, rn, rh) = row
                    out.append(f'<tr><td class="ln {lk}">{"" if lo is None else lo}</td><td class="code {lk}">{lh}</td>'
                               f'<td class="ln {rk}">{"" if rn is None else rn}</td><td class="code {rk}">{rh}</td></tr>')
                    for key in ((f["name"], "old", lo) if lk == "rem" else None, (f["name"], "new", rn) if rk in ("add", "ctx") else None):
                        if key and key in notes:
                            out.append(f'<tr class="lcrow"><td colspan="4">{notes[key]}</td></tr>')
                out.append("</tbody></table>")
                out.append("</details>")
                continue
            out.append('<table class="diff"><tbody>')
            for kind, text, o, n in f["lines"]:
                if kind == "hunk":
                    out.append(f'<tr class="hunk"><td colspan="3">{e(text)}</td></tr>')
                else:
                    side, ln = ("old", o) if kind == "rem" else ("new", n)
                    data = ""
                    if commentable and kind in ("add", "rem", "ctx") and ln is not None:
                        data = (f' data-lc="1" data-path="{e(f["name"])}" data-side="{side}" data-line="{ln}"'
                                f' data-code="{e(text[1:])}"')
                    btn = '<button type="button" class="lcadd" title="' + T("Commenter cette ligne") + '">+</button>' if data else ""
                    out.append(f'<tr class="{kind}"{data}><td class="ln">{"" if o is None else o}</td>'
                               f'<td class="ln">{"" if n is None else n}</td>'
                               f'<td class="code">{btn}{e(text)}</td></tr>')
                    if (f["name"], side, ln) in notes:
                        out.append(f'<tr class="lcrow"><td colspan="3">{notes[(f["name"], side, ln)]}</td></tr>')
            out.append("</tbody></table>")
        out.append("</details>")
    return "".join(out)
