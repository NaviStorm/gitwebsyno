"""Gabarit HTML, styles, icônes et petits composants communs."""
import json
import re
import sqlite3
from itertools import groupby
from urllib.parse import quote, urlsplit

from .i18n import lang, lang_as, site_title, T, TDict
from .config import (
    CLONE_PREFIX, e, HTTP_CLONE_URL, MOIS, REQ, SSH_CLONE_URL, SSH_PORT, SSH_PUBLIC_PORT,
    url, VERSION)
from .db import db, public_url
from .gitrepo import find_repos, gconf, is_archived, refs
from .accounts import acc, audit_text, get_user, list_users, ns_kind, ROLE_LABEL, visible_teams
from .prs import pr_counts


def fdate(iso):
    if not iso:
        return ""
    try:
        y, m, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
        if lang() == "en":
            return f"{MONTHS_EN[m - 1]} {d}, {y}"
        return f"{d} {MOIS[m - 1]} {y}"
    except (ValueError, IndexError):
        return iso


MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def when(iso):
    return f'<time datetime="{e(iso)}" title="{e(iso)}">{e(fdate(iso))}</time>'


def avatar(name, email=""):
    initials = "".join(w[0] for w in re.split(r"[\s._-]+", name) if w)[:2].upper() or "?"
    hue = sum(ord(c) for c in (email or name)) * 37 % 360
    return f'<span class="avatar" style="--h:{hue}" title="{e(name)}">{e(initials)}</span>'


def human_size(n):
    n = int(n)
    units = ("B", "KB", "MB", "GB", "TB") if lang() == "en" else ("o", "Ko", "Mo", "Go", "To")
    for unit in units[:-1]:
        if n < 1024:
            return f"{n} {unit}" if unit == units[0] else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} {units[-1]}"


ICON_DIR = '<svg class="ico dir" viewBox="0 0 16 16"><path d="M1.75 1A1.75 1.75 0 0 0 0 2.75v10.5C0 14.22.78 15 1.75 15h12.5A1.75 1.75 0 0 0 16 13.25v-8.5A1.75 1.75 0 0 0 14.25 3H7.5a.25.25 0 0 1-.2-.1l-.9-1.2C6.07 1.26 5.55 1 5 1H1.75Z"/></svg>'
ICON_FILE = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 1.75C2 .78 2.78 0 3.75 0h6.59c.46 0 .91.18 1.24.51l2.91 2.91c.33.33.51.78.51 1.24v9.59A1.75 1.75 0 0 1 13.25 16h-9.5A1.75 1.75 0 0 1 2 14.25Zm1.75-.25a.25.25 0 0 0-.25.25v12.5c0 .14.11.25.25.25h9.5a.25.25 0 0 0 .25-.25V6h-2.75A1.75 1.75 0 0 1 9 4.25V1.5Zm6.75.06V4.25c0 .14.11.25.25.25h2.69Z"/></svg>'
ICON_REPO = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.71 1.71.75.75 0 0 1-1.06 1.06A2.49 2.49 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.71A2.49 2.49 0 0 1 4.5 9h8ZM5 12.25a.25.25 0 0 1 .25-.25h3.5a.25.25 0 0 1 .25.25v3.25a.25.25 0 0 1-.4.2l-1.45-1.09a.25.25 0 0 0-.3 0L5.4 15.7a.25.25 0 0 1-.4-.2Z"/></svg>'
ICON_BRANCH = '<svg class="ico" viewBox="0 0 16 16"><path d="M9.5 3.25a2.25 2.25 0 1 1 3 2.12V6A2.5 2.5 0 0 1 10 8.5H6a1 1 0 0 0-1 1v1.13a2.25 2.25 0 1 1-1.5 0V5.37a2.25 2.25 0 1 1 1.5 0v1.66A2.49 2.49 0 0 1 6 7h4a1 1 0 0 0 1-1v-.63A2.25 2.25 0 0 1 9.5 3.25Zm-6 0a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Zm8.25-.75a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5ZM4.25 12a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Z"/></svg>'
ICON_TAG = '<svg class="ico" viewBox="0 0 16 16"><path d="M1 7.78V2.75C1 1.78 1.78 1 2.75 1h5.03c.46 0 .91.18 1.24.51l6.25 6.25a1.75 1.75 0 0 1 0 2.48l-5.03 5.03a1.75 1.75 0 0 1-2.48 0L1.51 9.02A1.75 1.75 0 0 1 1 7.78Zm1.5 0c0 .07.03.13.07.18l6.25 6.25c.1.1.26.1.36 0l5.03-5.03a.25.25 0 0 0 0-.36L7.96 2.57a.25.25 0 0 0-.18-.07H2.75a.25.25 0 0 0-.25.25ZM6 5a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z"/></svg>'
ICON_PACKAGE = ('<svg class="ico" viewBox="0 0 16 16"><path fill="none" stroke="var(--muted)" stroke-width="1.5" stroke-linejoin="round" '
                'd="M8 1.3 14 4.5v7L8 14.7 2 11.5v-7ZM2.2 4.6 8 7.8l5.8-3.2M8 7.8v6.7"/></svg>')
ICON_RELEASE = ('<svg class="ico" viewBox="0 0 16 16"><path d="M8.75 1.75V5H12a.75.75 0 0 1 .53 1.28l-4 4a.75.75 0 0 1-1.06 0l-4-4A.75.75 0 0 1 4 5h3.25V1.75a.75.75 0 0 1 1.5 0ZM2.75 12.5h10.5a.75.75 0 0 1 0 1.5H2.75a.75.75 0 0 1 0-1.5Z"/></svg>')
ICON_DISCUSSION = ('<svg class="ico" viewBox="0 0 16 16"><path fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" '
                   'd="M1.75 1.75h8.5v6.5h-5l-2 2v-2h-1.5ZM12.5 5.75h1.75v6.5h-1.5v2l-2-2h-4v-1.5"/></svg>')
ICON_CI = ('<svg class="ico" viewBox="0 0 16 16"><path d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13 0Zm4.879-2.773 4.264 2.559a.25.25 0 0 1 0 .428l-4.264 2.559A.25.25 0 0 1 6 10.559V5.442a.25.25 0 0 1 .379-.215Z"/></svg>')
ICON_BOARD = ('<svg class="ico" viewBox="0 0 16 16"><path d="M1.75 1h12.5c.966 0 1.75.784 1.75 1.75v10.5A1.75 1.75 0 0 1 14.25 15H1.75A1.75 1.75 0 0 1 0 13.25V2.75C0 1.784.784 1 1.75 1ZM1.5 2.75v10.5c0 .138.112.25.25.25H4.5v-11H1.75a.25.25 0 0 0-.25.25ZM6 13.5h4v-11H6Zm5.5 0h2.75a.25.25 0 0 0 .25-.25V2.75a.25.25 0 0 0-.25-.25H11.5Z"/></svg>')
ICON_BOOK = ('<svg class="ico" viewBox="0 0 16 16"><path d="M0 1.75A.75.75 0 0 1 .75 1h4.253c1.227 0 2.317.59 3 1.501A3.743 '
             '3.743 0 0 1 11.006 1h4.245a.75.75 0 0 1 .75.75v10.5a.75.75 0 0 1-.75.75h-4.507a2.25 2.25 0 0 0-1.591.659l-.622.621'
             'a.75.75 0 0 1-1.06 0l-.622-.621A2.25 2.25 0 0 0 5.258 13H.75a.75.75 0 0 1-.75-.75Zm7.251 10.324.004-5.073-.002-2.253'
             'A2.25 2.25 0 0 0 5.003 2.5H1.5v9h3.757a3.75 3.75 0 0 1 1.994.574ZM8.755 4.75l-.004 7.322a3.752 3.752 0 0 1 1.992-.572'
             'H14.5v-9h-3.495a2.25 2.25 0 0 0-2.25 2.25Z"/></svg>')
ICON_COMMIT = '<svg class="ico" viewBox="0 0 16 16"><path d="M11.93 8.5a4 4 0 0 1-7.86 0H.75a.75.75 0 0 1 0-1.5h3.32a4 4 0 0 1 7.86 0h3.32a.75.75 0 0 1 0 1.5Zm-1.43-.75a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Z"/></svg>'

CSS = """
:root{--bg:#fff;--bg2:#f6f8fa;--fg:#1f2328;--muted:#59636e;--border:#d1d9e0;--link:#0969da;
--accent:#1f883d;--team:#8250df;--opener:#ddf4ff;--opener-b:#b6e3ff;--hover:#f3f5f7;--add-bg:#dafbe1;--add-ln:#aceebb;--rem-bg:#ffebe9;--rem-ln:#ffcecb;
--hunk:#ddf4ff;--plus:#1a7f37;--minus:#d1242f;--badge:#eff2f5}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--bg2:#151b23;--fg:#f0f6fc;--muted:#9198a1;
--border:#3d444d;--link:#4493f8;--accent:#238636;--team:#a371f7;--opener:#121d2f;--opener-b:#1f6feb66;--hover:#151b23;--add-bg:#12261e;--add-ln:#1b4721;
--rem-bg:#25171c;--rem-ln:#542426;--hunk:#121d2f;--plus:#3fb950;--minus:#f85149;--badge:#212830}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.mono,code,pre,.code,.ln{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;font-size:12px}
header.top{background:var(--bg2);border-bottom:1px solid var(--border);padding:14px 24px;display:flex;gap:12px;align-items:center}
header.top a.site{color:var(--fg);font-weight:600;font-size:16px;display:flex;gap:8px;align-items:center}
.wrap{max-width:1280px;margin:0 auto;padding:24px}
.repohead{background:var(--bg2);border-bottom:1px solid var(--border);padding:16px 24px 0}
.release .boxhead h3{font-size:18px}.badge.latest{border-color:#1a7f37;color:#1a7f37}.badge.pre{border-color:#9a6700;color:#9a6700}
.reactions{display:flex;gap:6px;flex-wrap:wrap;align-items:center;padding:0 16px 12px}.reactions form{display:inline}
.react{display:inline-flex;gap:4px;align-items:center;background:var(--bg2);border:1px solid var(--border);border-radius:20px;padding:1px 8px;font:inherit;font-size:13px;cursor:pointer;color:var(--fg)}
.react.on{background:#ddf4ff;border-color:#54aeff}.react span{font-size:12px;color:var(--muted)}
@media (prefers-color-scheme:dark){.react.on{background:#121d2f;border-color:#1f6feb}}
.reactpick{position:relative;display:inline-block}.reactpick summary{list-style:none;cursor:pointer;color:var(--muted);border:1px solid var(--border);border-radius:20px;padding:1px 8px;font-size:13px}
.reactpick summary::-webkit-details-marker{display:none}
.reactpick>div{position:absolute;z-index:5;bottom:calc(100% + 4px);left:0;background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:6px;display:flex;gap:4px;box-shadow:0 4px 12px #0002}
.reactpick>div .react{border:0;background:none;font-size:16px;padding:2px 4px}
.ci{font-weight:700;text-decoration:none;display:inline-flex;gap:4px;align-items:center}.ci:hover{text-decoration:none}
.ci-off{color:var(--muted)}.cijobs{display:flex;gap:4px 16px;flex-wrap:wrap;margin-top:8px}.cijobs a{color:var(--fg)}
table.list tr.cur td{background:var(--hover)}.cirepos{display:flex;flex-direction:column;gap:2px;max-height:180px;overflow:auto;margin-bottom:10px}
.ci-ok{color:#1a7f37}.ci-ko{color:#d1242f}.ci-wait{color:#9a6700}.ci-run{color:#9a6700;animation:cipulse 1s infinite alternate}
@keyframes cipulse{from{opacity:1}to{opacity:.3}}.cilog{margin:0;padding:12px 16px;white-space:pre-wrap;max-height:70vh;overflow:auto}
.board{display:grid;grid-template-columns:repeat(3,minmax(220px,1fr));gap:12px;align-items:start;overflow-x:auto}
.kcol{background:var(--bg2);border:1px solid var(--border);border-radius:6px;padding:8px;min-height:120px}
.kcol.over{outline:2px dashed var(--link);outline-offset:-2px}
.khead{display:flex;gap:8px;align-items:center;padding:4px 6px 10px}.kcards{display:flex;flex-direction:column;gap:8px}
.kcard{background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:8px 10px;display:flex;flex-direction:column;gap:6px}
.board[data-manage] .kcard{cursor:grab}.kcard.dragging{opacity:.5}.kcard .t{font-weight:600;color:var(--fg)}
.kfoot{display:flex;gap:6px;align-items:center}.karrows form{display:inline}.karrows .btn{padding:0 6px}
.klabels:empty{display:none}.kempty{padding:8px 6px}
@media (max-width:700px){.board{grid-template-columns:1fr}}
.topsearch{flex:1;max-width:320px;margin-left:8px}.topsearch input{width:100%}
.repotitle{display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap}
.repotitle>.grow{flex:1;min-width:0}.forkof{margin:-8px 0 10px 28px}.forkbtn{display:inline-flex;margin-top:2px}.forkbtn .btn:first-child{border-radius:6px 0 0 6px}
.forkbtn .btn.count{border-radius:0 6px 6px 0;border-left:0;font-weight:600}.forksync form{margin-left:8px}
.reposearch input{width:240px}mark{background:#fff8c5;color:inherit;border-radius:3px;padding:0 1px}
@media (prefers-color-scheme:dark){mark{background:#bb800966}}
@media (max-width:700px){.topsearch{display:none}.reposearch input{width:100%}}
.repohead h1{margin:0 0 12px;font-size:20px;font-weight:400;display:flex;gap:8px;align-items:center}
.repohead h1 b{font-weight:600}
.tabs{display:flex;gap:2px;flex-wrap:wrap}
.tabs a{color:var(--fg);padding:8px 9px;border-bottom:2px solid transparent;display:flex;gap:6px;align-items:center;white-space:nowrap}
.tabs a:hover{text-decoration:none;background:var(--hover);border-radius:6px 6px 0 0}
.tabs a.on{border-bottom-color:#fd8c73;font-weight:600}
.count{background:var(--badge);border-radius:20px;padding:0 7px;font-size:12px;color:var(--fg)}
.ico{width:16px;height:16px;fill:var(--muted);vertical-align:text-bottom;flex:none}.ico.dir{fill:#54aeff}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
.bar .grow{flex:1}
select,input[type=text],input[type=search],input[type=password],input[type=email],input[type=url],input[type=number]{background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:5px 10px;font:inherit}
.btn{display:inline-flex;gap:6px;align-items:center;background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:5px 12px;font:inherit;font-weight:500;cursor:pointer}
.btn:hover{background:var(--hover);text-decoration:none}
.btn.green{background:var(--accent);border-color:rgba(0,0,0,.15);color:#fff}
.box{border:1px solid var(--border);border-radius:6px;overflow:hidden;margin-bottom:16px}
.boxhead{background:var(--bg2);padding:10px 16px;border-bottom:1px solid var(--border);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.boxhead .msg{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
table.list{width:100%;border-collapse:collapse}
table.list td{padding:8px 16px;border-top:1px solid var(--border);vertical-align:middle}
table.list tr:first-child td{border-top:0}
table.list tr:hover td{background:var(--hover)}
@media(max-width:700px){table.deps td{display:block;text-align:left;white-space:normal;overflow-wrap:anywhere}table.deps td+td{border-top:0;padding-top:0}}
table.list td.n{display:flex;gap:8px;align-items:center}
.muted{color:var(--muted)}.right{text-align:right;white-space:nowrap}
.empty{padding:24px;text-align:center;color:var(--muted)}
.avatar{display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:50%;font-size:9px;font-weight:700;color:#fff;background:hsl(var(--h) 55% 45%);flex:none}
.crumbs{font-size:16px;margin:0 0 12px}.crumbs b{font-weight:600}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px}
.card{border:1px solid var(--border);border-radius:6px;padding:16px;display:flex;flex-direction:column;gap:6px}
.card h3{margin:0;font-size:16px;display:flex;gap:8px;align-items:center}
.card .meta{display:flex;gap:16px;color:var(--muted);font-size:12px;margin-top:auto}
.sha{font-family:ui-monospace,monospace;font-size:12px;background:var(--badge);padding:2px 6px;border-radius:6px;color:var(--fg)}
.badge{border:1px solid var(--border);border-radius:20px;padding:0 8px;font-size:12px;color:var(--muted)}
.badge.label{color:var(--fg);background:var(--badge);margin-left:4px;text-decoration:none}
.badge.green{color:var(--accent);border-color:var(--accent)}.badge.red{color:var(--minus);border-color:var(--minus)}
.badge.private{color:#9a6700;border-color:#d4a72c;background:#fff8c5;margin-left:6px;display:inline-flex;align-items:center;gap:3px}.badge.private .ico{fill:currentColor;width:12px;height:12px}
.cday{position:relative;padding:0 0 1px 41px}.cday h3{margin:0 0 12px;font-size:14px;font-weight:400;color:var(--muted)}
.cday h3 .ico{position:absolute;left:8px;top:3px}.cday:before{content:"";position:absolute;left:15px;top:26px;bottom:4px;width:2px;background:var(--border)}
.crow{display:flex;gap:16px;align-items:center;padding:10px 16px;border-top:1px solid var(--border)}.crow:first-child{border-top:0}
.crow:hover{background:var(--hover)}.cmain{flex:1;min-width:0}.crow .t{font-weight:600;font-size:15px;color:var(--fg);overflow-wrap:anywhere}
.cby{display:flex;gap:6px;align-items:center;font-size:12px;margin-top:3px}.cby b{font-weight:500}
.cact{display:flex;gap:8px;align-items:center;flex:none}.csha{color:var(--fg);margin-right:4px}
.cact .iconbtn{background:none;border:0;cursor:pointer;padding:6px}.cact .iconbtn .ico{fill:currentColor}.cact .iconbtn.done{color:var(--plus)}
.ctitle{font-size:24px;font-weight:400;margin:0 0 16px;padding-bottom:8px;border-bottom:1px solid var(--border)}
.menu{position:relative}.menu>summary{list-style:none;max-width:280px}.menu>summary::-webkit-details-marker{display:none}
.mlabel{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.caret{border:4px solid transparent;border-top-color:currentColor;margin-top:4px;flex:none}
.mbox{position:absolute;z-index:20;top:calc(100% + 4px);left:0;width:280px;max-width:calc(100vw - 48px);background:var(--bg);border:1px solid var(--border);border-radius:8px;box-shadow:0 8px 24px rgba(0,0,0,.2);padding:8px}
.menu.mright .mbox{left:auto;right:0}.mbox>input{width:100%;margin-bottom:6px}.mlist{max-height:300px;overflow:auto}
.mlist a{display:block;padding:6px 8px 6px 26px;border-radius:6px;color:var(--fg);overflow-wrap:anywhere;position:relative}.mlist a:hover{background:var(--hover);text-decoration:none}
.mlist a.on{font-weight:600}.mlist a.on:before{content:"✓";position:absolute;left:8px}.mlist [hidden]{display:none}
.starform{display:inline-flex}.star{fill:none;stroke:currentColor;stroke-width:1.4}.star.on{fill:#e3b341;stroke:#bf8700}
.starform .iconbtn{background:none;border:0;cursor:pointer}.card h3 .starform{margin:-4px -4px -4px auto}.repotitle .starform{margin-top:2px}
.mcommit{display:flex;gap:6px;margin-top:8px;padding-top:8px;border-top:1px solid var(--border)}.mcommit input{flex:1;min-width:0}
.mhead{padding:6px 8px 2px;font-size:12px;font-weight:600;color:var(--muted)}
.mdates{border-top:1px solid var(--border);margin-top:6px;padding:8px 8px 0;display:grid;grid-template-columns:auto 1fr;gap:6px 10px;align-items:center}
.mdates input{color-scheme:light dark;width:100%;background:var(--bg2);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:4px 8px;font:inherit}
.mdates .btn{grid-column:1/-1;justify-content:center}
@media (max-width:600px){.cday{padding-left:28px}.cday h3 .ico{left:0}.cday:before{left:7px}.crow{padding:10px 12px;gap:8px}.cact{gap:0}
.bar.cfilters>.grow{display:none}.cfilters .menu.mright .mbox{right:auto;left:0}.cfilters{position:relative}.cfilters .menu{position:static}.cfilters .mbox{top:100%}}
.pager{display:flex;gap:8px;justify-content:center;margin:16px 0}
.blob{display:flex;overflow:auto}
.blob pre{margin:0;padding:8px 0;line-height:20px}
.blob .nums{text-align:right;padding:8px 10px 8px 16px;color:var(--muted);user-select:none;border-right:1px solid var(--border)}
.blob .nums a{color:inherit;display:block}
.blob code{display:block;padding:0 16px;background:none!important}
.blob img{max-width:100%;margin:16px auto;display:block}
textarea.editor{font-size:12px;line-height:18px;tab-size:4;white-space:pre;overflow:auto;margin-top:8px}
.bell{position:relative;display:inline-flex;align-items:center}.bell .ico{width:18px;height:18px}
.bellcount{position:absolute;top:-6px;right:-8px;background:#0969da;color:#fff;border-radius:10px;font-size:10px;line-height:15px;
min-width:15px;padding:0 4px;text-align:center;font-weight:600}
table.notifs tr.unread{background:#f0f6ff}table.notifs tr.unread .t{font-weight:600}
@media (prefers-color-scheme:dark){table.notifs tr.unread{background:#121d2f}}
.blame{overflow:auto}.blame table{border-collapse:collapse;width:100%}.blame td{vertical-align:top;padding:0}
.blame tr.bfirst td{border-top:1px solid var(--border)}
.blame .bmeta{width:1%;max-width:380px;min-width:260px;padding:0 10px;font-size:12px;line-height:20px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.blame .bmeta .sha{padding:0 4px}.blame .bcode{width:100%}
.blame .bnum{width:1%;text-align:right;padding:0 10px;color:var(--muted);border-right:1px solid var(--border);border-left:1px solid var(--border);user-select:none}
.blame .bnum a{color:inherit;line-height:20px}.blame .bcode pre{margin:0;padding:0 12px;line-height:20px}
.markdown{padding:24px 32px;line-height:1.6;font-size:15px}
.markdown img{max-width:100%}.markdown pre{background:var(--bg2);padding:12px;border-radius:6px;overflow:auto}
.markdown code{background:var(--badge);padding:2px 5px;border-radius:5px}.markdown pre code{background:none;padding:0}
.markdown table{border-collapse:collapse}.markdown td,.markdown th{border:1px solid var(--border);padding:6px 12px}
.markdown h1,.markdown h2{border-bottom:1px solid var(--border);padding-bottom:.3em}
pre.plain{padding:16px;margin:0;white-space:pre-wrap}
.diffstat{margin:8px 0 12px}.plus{color:var(--plus);font-weight:600}.minus{color:var(--minus);font-weight:600}
details.file{border:1px solid var(--border);border-radius:6px;margin-bottom:12px;overflow:hidden}
details.file>summary{background:var(--bg2);padding:8px 12px;cursor:pointer;list-style:none;display:flex;gap:8px;align-items:center;position:sticky;top:0}
details.file>summary::-webkit-details-marker{display:none}
details.file[open] .chev{transform:rotate(90deg)}.chev{display:inline-block;transition:transform .1s;color:var(--muted)}
.tag{font-size:11px;border-radius:10px;padding:0 7px;background:var(--badge);color:var(--muted)}
.tag-ajouté{color:var(--plus)}.tag-supprimé{color:var(--minus)}
table.diff{width:100%;border-collapse:collapse;font-family:ui-monospace,monospace;font-size:12px}
table.diff td{padding:0 8px;line-height:20px;vertical-align:top}
table.diff td.ln{width:1%;min-width:44px;text-align:right;color:var(--muted);user-select:none}
table.diff td.code{white-space:pre-wrap;word-break:break-all}
table.diff td.code{position:relative}.lcadd{position:absolute;left:-10px;top:1px;width:18px;height:18px;line-height:16px;padding:0;
border:0;border-radius:4px;background:#0969da;color:#fff;font-weight:700;cursor:pointer;opacity:0}
table.diff tr:hover .lcadd,.lcadd:focus{opacity:1}
tr.lcrow>td{padding:8px 12px!important;background:var(--bg2,#f6f8fa);white-space:normal!important;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}
tr.lcrow .suggest table.diff,tr.lcrow pre{font-family:ui-monospace,monospace;font-size:12px}
.lc.comment{margin:0 0 8px;background:var(--bg,#fff)}.lc .chead{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
details.lc.resolved{margin:0 0 8px;font-size:13px}details.lc.resolved>summary{cursor:pointer;color:var(--muted)}
.suggest{border:1px solid var(--border);border-radius:6px;margin:8px 12px;overflow:hidden}
.suggest .shead{font-size:12px;font-weight:600;padding:4px 10px;background:var(--bg2,#f6f8fa);border-bottom:1px solid var(--border)}
.lcform textarea{font-family:inherit}
tr.add td{background:var(--add-bg)}tr.add td.ln{background:var(--add-ln)}
tr.rem td{background:var(--rem-bg)}tr.rem td.ln{background:var(--rem-ln)}
tr.hunk td{background:var(--hunk);color:var(--muted);padding:4px 8px}
tr.meta td{color:var(--muted)}
.diffstat{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.diffstat>span:first-child{flex:1}
.seg{display:inline-flex}.seg .btn{border-radius:0;font-size:12px;padding:3px 10px}
.seg .btn:first-child{border-radius:6px 0 0 6px}.seg .btn:last-child{border-radius:0 6px 6px 0;border-left:0}
.seg .btn.on{background:var(--link);color:#fff;border-color:var(--link)}
body.wide .wrap{padding-left:16px;padding-right:16px}
table.diff.split{table-layout:fixed}table.diff.split col.cl{width:50px}
table.diff.split td.code{width:auto}table.diff.split td.ln{min-width:0}
table.diff.split td.code.rem+td.ln,table.diff.split td.code+td.ln{border-left:1px solid var(--border)}
td.code.add,td.ln.add{background:var(--add-bg)}td.ln.add{background:var(--add-ln)}
td.code.rem,td.ln.rem{background:var(--rem-bg)}td.ln.rem{background:var(--rem-ln)}
td.empty{background:var(--bg2);padding:0}
tr.add .x,td.add .x{background:var(--add-ln);border-radius:2px}tr.rem .x,td.rem .x{background:var(--rem-ln);border-radius:2px}
@media (prefers-color-scheme:dark){td.add .x{background:#2ea04366}td.rem .x{background:#f8514966}}
.clone{display:flex;gap:6px;align-items:center}
.clone input{width:340px;font-family:ui-monospace,monospace;font-size:12px}
.flash{background:var(--hunk);border:1px solid var(--border);border-radius:6px;padding:10px 16px;margin-bottom:16px}
.commit-head{border:1px solid var(--border);border-radius:6px;margin-bottom:16px}
.commit-head .title{padding:16px;font-size:18px;font-weight:600;white-space:pre-wrap}
.commit-head .body{padding:0 16px 16px;white-space:pre-wrap;font-family:ui-monospace,monospace;font-size:12px;color:var(--muted)}
.commit-head .foot{background:var(--bg2);border-top:1px solid var(--border);padding:10px 16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.ahead{font-size:12px;color:var(--muted);white-space:nowrap}
.small{font-size:12px}.pad{padding:16px}
.flash.err{background:var(--rem-bg);border-color:var(--minus)}.flash.warn{background:#fff8c5;color:#4d2d00}
@media (prefers-color-scheme:dark){.flash.warn{background:#272115;color:#e3b341}}
.btn.red{color:var(--minus)}.btn.red:hover{background:var(--minus);color:#fff}
.btn[disabled],select[disabled],input[disabled]{opacity:.5;cursor:not-allowed}
.suggest{display:flex;gap:10px;align-items:center;flex-wrap:wrap;background:#fff8c5;border:1px solid #d4a72c66;border-radius:6px;padding:10px 16px;margin-bottom:16px;color:#1f2328}
@media (prefers-color-scheme:dark){.suggest{background:#272115;color:var(--fg)}}
.state{display:inline-flex;gap:4px;align-items:center;border-radius:20px;padding:3px 10px;font-size:12px;font-weight:600;color:#fff;white-space:nowrap}
.state .ico{fill:#fff}.state-open{background:#1f883d}.state-merged{background:#8250df}.state-closed{background:#cf222e}.state-draft{background:#6e7781}
.pr-row{gap:12px!important}.pr-row .t{font-weight:600;color:var(--fg);font-size:15px}
.boxhead.subtabs{gap:16px}.subtabs a{color:var(--muted)}.subtabs a.on{color:var(--fg);font-weight:600}
.meter{display:inline-block;width:100%;max-width:160px;height:6px;border-radius:3px;background:var(--border);overflow:hidden;vertical-align:middle}.meter i{display:block;height:100%;background:var(--accent)}.meter.over i{background:var(--minus)}
.task-open .ico{fill:var(--accent)}.task-done .ico{fill:#8250df}.taskforms{display:flex;flex-wrap:wrap;gap:8px}.taskforms form{display:flex;gap:6px;margin:0}.taskforms form:first-child{flex:1;min-width:240px}.taskforms form:first-child input{flex:1;min-width:0}
.iside details{margin-top:6px}.iside summary{cursor:pointer;color:var(--link)}.times{padding-left:16px;margin:6px 0}.timeform{display:flex;flex-direction:column;gap:6px;margin-top:6px}.timeform input{width:100%}
.issue-grid{display:grid;grid-template-columns:minmax(0,1fr) 260px;gap:32px;margin-top:16px}
.ihead{display:flex;align-items:flex-start;gap:12px}.ihead h1{flex:1;font-size:30px;font-weight:400;margin:0 0 8px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.ihead .ibtns{display:flex;gap:8px;flex:none}.iconbtn{color:var(--muted);display:inline-flex;padding:4px;border-radius:6px}.iconbtn:hover{background:var(--hover);color:var(--fg)}
.isub{margin:0 0 8px;padding-bottom:16px;border-bottom:1px solid var(--border)}
.comment.opener>.chead{background:var(--opener);border-bottom-color:var(--opener-b)}.comment.opener{border-color:var(--opener-b)}
.chead .badge{margin:0 4px}
.imain .timeline{margin:0 0 8px 0;padding-left:20px;border-left:2px solid var(--border);margin-left:20px}
.imain .timeline>.comment{margin-left:-22px;position:relative}
.imain .ev{padding:8px 0;margin-left:-35px}.evi{display:inline-flex;width:28px;height:28px;border-radius:50%;background:var(--bg2);border:2px solid var(--bg);align-items:center;justify-content:center;color:var(--muted);flex:none}
.evi .ico{fill:currentColor}.ev .avatar{margin-left:4px}
.ev-closed .evi{background:#8250df;color:#fff}.ev-reopened .evi{background:#1f883d;color:#fff}.ev .evi .ico{fill:currentColor}
h3.addc{font-size:16px;margin:24px 0 8px}.newcomment .box{margin-bottom:8px}.newcomment .box textarea{margin-bottom:0}
.cbtns{margin:0 0 24px}
.iside .sb{padding:0 0 14px;margin-bottom:14px;border-bottom:1px solid var(--border);font-size:13px}
.iside .sbh{display:flex;align-items:center;justify-content:space-between;font-weight:600;font-size:12px;color:var(--muted);margin-bottom:6px}
.sbgear{background:none;border:0;color:var(--muted);cursor:pointer;padding:2px;border-radius:4px;display:inline-flex}.sbgear:hover{color:var(--link)}
.sbgear .ico{fill:currentColor}.sbedit{margin:6px 0 8px}.sbedit form.inline{margin:0;display:flex;flex-wrap:wrap;gap:6px}
.sbedit select,.sbedit input{width:100%}.iside .btn.wide{width:100%;justify-content:center}.iside .sbc p{margin:8px 0 0}
.iside .sbc form.inline{margin:0}.linkbtn{background:none;border:0;color:var(--link);cursor:pointer;padding:0;font:inherit}
.iside .actions{display:flex;flex-direction:column;gap:2px;border-bottom:0}
.iside .act,.iside form.inline .act{display:flex;gap:8px;align-items:center;color:var(--fg);background:none;border:0;padding:5px 0;font:inherit;cursor:pointer;text-decoration:none;width:100%}
.iside .act:hover{color:var(--link)}.iside .act.red{color:var(--minus)}.iside .act .ico{fill:currentColor}
.iside form.inline{display:flex;margin:0}
.mdtab{background:none;border:1px solid transparent;border-radius:6px 6px 0 0;padding:6px 14px;margin:-4px 0 -5px;font:inherit;color:var(--muted);cursor:pointer}
.mdtab.on{background:var(--bg);border-color:var(--border);border-bottom-color:var(--bg);color:var(--fg)}
.wikiside ul{list-style:none;margin:0;padding:6px 0}.wikiside li a{display:block;padding:4px 16px}
.wikiside li.on a{font-weight:600;background:var(--bg2)}.wikiside{margin-bottom:12px}
@media (max-width:900px){.issue-grid{grid-template-columns:minmax(0,1fr)}.imain .chead{flex-wrap:wrap}}
.snipvis{display:flex;padding:4px 0}.snipvis input{margin:0}.snippeople{display:flex;gap:6px 18px;flex-wrap:wrap;margin:10px 0 0 24px}.snippeople[hidden]{display:none}
#snippublic{margin:12px 0 0}.snipfile textarea{border-radius:0}.sniphead .grow{flex:1}.snipdel[hidden]{display:none}
.dgrid{display:grid;grid-template-columns:240px minmax(0,1fr);gap:16px;align-items:start}.dcat{font-size:18px}
@media (max-width:900px){.dgrid{grid-template-columns:minmax(0,1fr)}.dgrid .wikiside{margin-bottom:0}}
.answer>.comment{border-color:var(--accent)}.answerbar{display:flex;gap:10px;align-items:center;padding:0 16px 12px}
.mdbar{display:flex;gap:2px;align-items:center;flex-wrap:wrap;border:1px solid var(--border);border-bottom:0;border-radius:6px 6px 0 0;padding:4px 6px;background:var(--bg2)}
.mdbar .sep{width:1px;height:18px;background:var(--border);margin:0 4px}.mdbar .grow{flex:1}
.mdb{background:none;border:1px solid transparent;border-radius:4px;color:var(--fg);min-width:28px;height:26px;padding:0 6px;font:inherit;font-size:13px;cursor:pointer}
.mdb:hover:not(:disabled){background:var(--hover);border-color:var(--border)}.mdb:disabled{opacity:.35;cursor:default}
.mdbar+textarea,.mdbar+textarea+.mdprev{border-top-left-radius:0;border-top-right-radius:0}
.mdprev{border:1px solid var(--border);border-radius:0 0 6px 6px;padding:8px 12px;margin-bottom:10px;background:var(--bg)}
.mention-menu{position:absolute;z-index:50;min-width:160px;background:var(--bg);border:1px solid var(--border);border-radius:6px;box-shadow:0 6px 18px rgba(0,0,0,.15);padding:4px 0}
.mention-menu .mi{padding:4px 12px;cursor:pointer;font-size:13px;display:flex;gap:8px;justify-content:space-between}.mention-menu .kind{opacity:.7;font-size:11px}.mention-menu .msep{height:1px;background:var(--border);margin:4px 0}.mention-menu .mi.team{color:var(--team)}.mention-menu .mi.team.on,.mention-menu .mi.team:hover{background:var(--team);color:#fff}a.mention.team{color:var(--team)}.mention-menu .mi.on,.mention-menu .mi:hover{background:var(--accent);color:#fff}
a.mention{font-weight:600}
.replies{margin:0 0 0 32px;border-left:2px solid var(--border);padding-left:12px}
.replies .comment{margin-bottom:8px}.replyform{padding:8px 16px;border-top:1px solid var(--border)}
.replyfoot{padding:6px 16px;border-top:1px solid var(--border)}
.btn.small{padding:2px 10px;font-size:12px;font-weight:500}
.foot{max-width:1280px;margin:24px auto;padding:0 24px;color:var(--muted);font-size:12px;text-align:right}
.tbl-pick{position:absolute;z-index:50;background:var(--bg);border:1px solid var(--border);border-radius:6px;box-shadow:0 6px 18px rgba(0,0,0,.15);padding:8px}
.tbl-pick .g{display:grid;grid-template-columns:repeat(8,16px);gap:3px}
.tbl-pick .c{width:16px;height:16px;border:1px solid var(--border);border-radius:2px;cursor:pointer}.tbl-pick .c.on{background:var(--accent);border-color:var(--accent)}
.tbl-pick .lbl{font-size:12px;color:var(--muted);text-align:center;margin-top:6px}
textarea{width:100%;background:var(--bg);color:var(--fg);border:1px solid var(--border);border-radius:6px;padding:8px 10px;font:inherit;resize:vertical;margin-bottom:10px}
.prform input.title,.wide{width:100%;font-size:15px;margin-bottom:10px;background:var(--bg)}
input.who{width:160px}label{display:inline-flex;gap:6px;align-items:center}
.lbl{display:block;font-weight:600;margin:4px 0 6px}
.setting select{margin-bottom:12px}.setting.danger{border-color:var(--minus)}.setting.danger .boxhead{color:var(--minus)}
.ok{color:var(--plus);font-weight:600}.ko{color:#9a6700;font-weight:600}
.prhead h1{font-size:26px;font-weight:400;margin:0 0 8px}
a.br{background:var(--hunk);padding:2px 6px;border-radius:6px}
.prtabs{border-bottom:1px solid var(--border);margin-bottom:16px}
.comment{border:1px solid var(--border);border-radius:6px;margin-bottom:16px;overflow:hidden}
.comment .chead{background:var(--bg2);border-bottom:1px solid var(--border);padding:8px 16px;display:flex;gap:6px;align-items:center}
.comment .markdown,.comment pre.plain{padding:12px 16px}
.timeline{margin:0 0 16px 12px}
.ev{color:var(--muted);padding:6px 0;display:flex;gap:6px;align-items:center;flex-wrap:wrap}.ev b{color:var(--fg)}
.ev-merged .ico{fill:#8250df}.ev-closed .ico{fill:var(--minus)}.ev-reopened .ico{fill:var(--plus)}
.mergebox{display:flex;gap:12px;align-items:flex-start;border:1px solid var(--border);border-left:4px solid var(--border);border-radius:6px;padding:14px 16px;margin-bottom:16px}
.mergebox>div{flex:1}.mergebox ul{margin:6px 0}.mergebox pre{background:var(--bg2);border-radius:6px;font-size:12px}
.mergebox.mok{border-left-color:var(--plus)}.mergebox.merged{border-left-color:#8250df}.mergebox.closed,.mergebox.conflict{border-left-color:var(--minus)}
.mergebox.draft{border-left-color:#6e7781}
.usermenu{margin-left:auto;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
.usermenu a{color:var(--fg);display:inline-flex;gap:6px;align-items:center}
form.inline{display:inline-flex;gap:6px;align-items:center;margin:0 0 0 6px}
.hidden-js{display:none}
.authbox{max-width:420px;margin:40px auto}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:0 16px}
ul.plain{list-style:none;padding:0;margin:0}ul.plain li{padding:3px 0;display:flex;gap:6px;align-items:center}
.clone select{font-size:12px}
@media (max-width:700px){.grid2{grid-template-columns:1fr}}
.set{display:grid;grid-template-columns:256px minmax(0,920px);gap:32px}
.setnav h3{font-size:12px;font-weight:600;color:var(--muted);margin:8px 0 0;padding:12px 8px 4px;border-top:1px solid var(--border)}
.setnav ul{list-style:none;margin:0;padding:0}.setnav li{margin:1px 0}
.setnav li a{position:relative;display:flex;gap:8px;align-items:center;padding:6px 8px;border-radius:6px;color:var(--fg)}
.setnav li a:hover{background:var(--hover);text-decoration:none}.setnav li a.on{background:var(--badge);font-weight:600}
.setnav li a.on:before{content:"";position:absolute;left:-8px;top:4px;bottom:4px;width:4px;border-radius:4px;background:var(--link)}
#setmenu{position:absolute;opacity:0;pointer-events:none}.setnav>label{display:none}
.setmain .box.setting{border:0;border-radius:0;overflow:visible;margin-bottom:40px}
.setmain .boxhead{background:none;padding:0 0 8px;margin-bottom:16px}.setmain .boxhead>b{font-size:24px;font-weight:400}.setmain .boxhead .grow{flex:1}
.setmain .setting>.pad,.setmain form.pad{padding:0;border-top:0!important}.setmain details.pad{padding:16px 0 0}
.setmain td form.pad,.setmain details.pad form.pad{padding-top:12px}
.setmain table.list{border:1px solid var(--border);border-radius:6px;border-collapse:separate;border-spacing:0;margin-bottom:16px}
.setmain .setting>.empty{border:1px solid var(--border);border-radius:6px;margin-bottom:16px}
.setmain .bar>.grow:first-child{display:none}.setmain .bar select,.setmain .bar input{margin-bottom:0}.setmain .bar input[type=text]{width:280px;max-width:100%}
.setmain select{max-width:100%}.setmain td .mono{overflow-wrap:anywhere}.setmain .grid2>div{min-width:0}.setmain .bar form.inline{margin-left:0}.setmain form>.bar:last-child{margin-top:12px!important}
.setmain form+form{margin-top:24px}.setmain form.inline{margin-top:0}.setmain .rows form{padding:16px;margin:0}.setmain .rows form+form{border-top:1px solid var(--border)}
.setmain .rows{border-color:var(--minus)}.setmain .rows p{margin:4px 0 12px}.setmain .rows .bar{margin:0}
@media (max-width:900px){.set{display:block}.setnav{margin-bottom:24px}.setnav>label{display:flex}.setlist{display:none;padding:8px 8px 0}
#setmenu:checked~.setlist{display:block}#setmenu:focus-visible+label{outline:2px solid var(--link)}
.setmain table.list td.right{white-space:normal}.setmain form.inline{flex-wrap:wrap}}
@media (max-width:700px){.wrap{padding:12px}.clone input{width:200px}.cards{grid-template-columns:1fr}}
"""

JS = r"""
(function(){
  var rtf = window.Intl && Intl.RelativeTimeFormat ? new Intl.RelativeTimeFormat('fr',{numeric:'auto'}) : null;
  var steps=[[60,'second'],[60,'minute'],[24,'hour'],[30,'day'],[12,'month'],[Infinity,'year']];
  document.querySelectorAll('time[datetime]').forEach(function(t){
    var d=new Date(t.getAttribute('datetime')); if(isNaN(d)||!rtf) return;
    var v=(d-new Date())/1000;
    for(var i=0;i<steps.length;i++){ if(Math.abs(v)<steps[i][0]){ t.textContent=rtf.format(Math.round(v),steps[i][1]); break;} v/=steps[i][0]; }
    t.title=d.toLocaleString('fr-FR');
  });
  document.querySelectorAll('[data-copy]').forEach(function(b){
    b.addEventListener('click',function(){
      var i=document.getElementById(b.getAttribute('data-copy')); i.select();
      var done=function(){var o=b.textContent;b.textContent='Copié ✓';setTimeout(function(){b.textContent=o},1500)};
      if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(i.value).then(done)}
      else{try{document.execCommand('copy');done()}catch(x){}}
    });
  });
  // Côte à côte : largeur adaptée à la ligne la plus longue, sans dépasser la fenêtre.
  var splits=document.querySelectorAll('table.diff.split[data-longest]');
  if(splits.length){
    var longest=0; splits.forEach(function(t){longest=Math.max(longest,+t.getAttribute('data-longest')||0)});
    var probe=document.createElement('span'); probe.className='mono'; probe.style.cssText='position:absolute;visibility:hidden;white-space:pre';
    probe.textContent='0'.repeat(100); document.body.appendChild(probe);
    var cw=probe.getBoundingClientRect().width/100||7.3; probe.remove();
    var need=Math.ceil(2*(50+16+longest*cw)+2+32);
    if(need>1280){document.body.classList.add('wide'); document.querySelector('main.wrap').style.maxWidth=need+'px';}
  }
  document.querySelectorAll('[data-diffview]').forEach(function(b){
    b.addEventListener('click',function(){
      document.cookie='gws_diff='+b.getAttribute('data-diffview')+'; Path=/; Max-Age=31536000; SameSite=Lax';
      location.reload();
    });
  });
  document.querySelectorAll('select[data-clone]').forEach(function(s){
    s.addEventListener('change',function(){document.getElementById(s.getAttribute('data-clone')).value=s.value;
      try{localStorage.setItem('gws_clone',s.selectedIndex)}catch(x){}});
    try{var i=+localStorage.getItem('gws_clone');if(i>0&&i<s.options.length){s.selectedIndex=i;document.getElementById(s.getAttribute('data-clone')).value=s.value}}catch(x){}
  });
  var f=document.getElementById('gws-filter');
  if(f){f.addEventListener('input',function(){var q=f.value.toLowerCase();
    document.querySelectorAll('[data-name]').forEach(function(c){c.style.display=c.getAttribute('data-name').indexOf(q)>=0?'':'none'})})}
  // Éditeur Markdown : barre d'icônes, aperçu, raccourcis, suggestions @pseudo.
  var USERS=[];try{USERS=JSON.parse((document.getElementById('gws-users')||{}).textContent||'[]')}catch(x){}
  var USERSET={};USERS.forEach(function(u){USERSET[u.toLowerCase()]=u});
  var TEAMSET={};try{var tm=JSON.parse((document.getElementById('gws-teams')||{}).textContent||'{}');
    Object.keys(tm).forEach(function(k){TEAMSET[k.toLowerCase()]={n:k,u:tm[k]}})}catch(x){}
  function mentions(root){
    if(!USERS.length&&!Object.keys(TEAMSET).length) return;
    var w=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,null),nodes=[],n;
    while((n=w.nextNode())){ if(!n.parentNode.closest('code,pre,a')&&n.nodeValue.indexOf('@')>=0) nodes.push(n) }
    nodes.forEach(function(t){
      var re=/(^|[^A-Za-z0-9_@\/.])@([A-Za-z0-9][A-Za-z0-9._-]{0,38}(?:\/[A-Za-z0-9][A-Za-z0-9._-]{0,38})?)/g,s=t.nodeValue,last=0,m,frag=document.createDocumentFragment(),hit=false;
      while((m=re.exec(s))){
        var name=m[2].replace(/[.]+$/,''),low=name.toLowerCase(),href=null,cls='mention';
        if(name.indexOf('/')<0&&USERSET[low]) href='/'+encodeURIComponent(USERSET[low]);
        else if(TEAMSET[low]){href=TEAMSET[low].u; cls='mention team'}
        else if(name.indexOf('/')>0&&USERSET[low.split('/')[0]]){name=name.split('/')[0];href='/'+encodeURIComponent(USERSET[name.toLowerCase()])}
        if(!href) continue;
        var at=m.index+m[1].length; frag.appendChild(document.createTextNode(s.slice(last,at)));
        var a=document.createElement('a'); a.className=cls; a.href=href; a.textContent='@'+name;
        frag.appendChild(a); last=at+1+name.length; hit=true;
      }
      if(hit){frag.appendChild(document.createTextNode(s.slice(last))); t.parentNode.replaceChild(frag,t)}
    });
  }
  window.gwsMentions=mentions;
  // Sans DOMPurify, le HTML du document ne serait pas nettoyé : il reste alors en texte brut.
  function mdReady(){return !!(window.marked&&marked.parse&&window.DOMPurify&&DOMPurify.sanitize)}
  function renderMd(text,target){
    if(!mdReady()){target.textContent=text;return}
    var h=DOMPurify.sanitize(marked.parse(text));
    target.innerHTML=h; target.classList.add('markdown'); mentions(target);
    if(window.hljs) target.querySelectorAll('pre code').forEach(function(c){hljs.highlightElement(c)});
  }
  window.gwsRenderMd=renderMd;
  function fire(ta){ta.dispatchEvent(new Event('input',{bubbles:true}));ta.focus()}
  function wrap(ta,b,a,ph){
    var s=ta.selectionStart,e=ta.selectionEnd,v=ta.value,sel=v.slice(s,e)||ph;
    ta.value=v.slice(0,s)+b+sel+a+v.slice(e); ta.selectionStart=s+b.length; ta.selectionEnd=s+b.length+sel.length; fire(ta);
  }
  function lines(ta,pre){
    var v=ta.value,s=v.lastIndexOf('\n',ta.selectionStart-1)+1,e=v.indexOf('\n',ta.selectionEnd); if(e<0) e=v.length;
    var i=0,out=v.slice(s,e).split('\n').map(function(l){i++;return (pre==='1. '?i+'. ':pre)+l}).join('\n');
    ta.value=v.slice(0,s)+out+v.slice(e); ta.selectionStart=s; ta.selectionEnd=s+out.length; fire(ta);
  }
  var TOOLS=[['H','Titre',function(t){lines(t,'### ')}],['<b>B</b>','Gras (Ctrl+B)',function(t){wrap(t,'**','**','texte en gras')}],
    ['<i>I</i>','Italique (Ctrl+I)',function(t){wrap(t,'_','_','texte en italique')}],['<s>S</s>','Barré',function(t){wrap(t,'~~','~~','texte barré')}],
    ['|'],['❝','Citation',function(t){lines(t,'> ')}],['&lt;/&gt;','Code',function(t){wrap(t,'`','`','code')}],
    ['{ }','Bloc de code',function(t){wrap(t,'\n```\n','\n```\n','code')}],['🔗','Lien (Ctrl+K)',function(t){wrap(t,'[','](https://)','texte du lien')}],
    ['|'],['•','Liste à puces',function(t){lines(t,'- ')}],['1.','Liste numérotée',function(t){lines(t,'1. ')}],
    ['☑','Liste de tâches',function(t){lines(t,'- [ ] ')}],['—','Ligne de séparation',function(t){wrap(t,'\n\n---\n\n','','')}],['▦','Tableau',function(t,b){tablePicker(t,b)}],
    ['|'],['@','Mentionner quelqu\'un',function(t){wrap(t,(t.selectionStart&&!/\s/.test(t.value[t.selectionStart-1])?' ':'')+'@','','');showMenu(t)}]];
  var menu=null,menuTa=null,menuIdx=0,menuItems=[];
  function closeMenu(){menuIdx=0;if(menu){menu.remove();menu=null;menuTa=null}}
  function caretXY(ta){
    var d=document.createElement('div'),cs=getComputedStyle(ta);
    ['fontFamily','fontSize','fontWeight','lineHeight','letterSpacing','paddingTop','paddingLeft','paddingRight','borderTopWidth','borderLeftWidth','boxSizing','whiteSpace','wordWrap'].forEach(function(p){d.style[p]=cs[p]});
    d.style.cssText+=';position:absolute;visibility:hidden;white-space:pre-wrap;word-wrap:break-word;width:'+ta.clientWidth+'px';
    d.textContent=ta.value.slice(0,ta.selectionStart); var sp=document.createElement('span'); sp.textContent='\u200b'; d.appendChild(sp);
    document.body.appendChild(d); var r={x:sp.offsetLeft,y:sp.offsetTop+sp.offsetHeight}; d.remove(); return r;
  }
  function token(ta){var m=/(^|[\s(\[])@([A-Za-z0-9._\/-]{0,79})$/.exec(ta.value.slice(0,ta.selectionStart));return m?m[2]:null}
  function showMenu(ta){
    var list=[];try{list=JSON.parse(ta.getAttribute('data-mentions')||'[]')}catch(x){}
    list=list.map(function(x){return typeof x==='string'?{v:x}:x});
    var q=token(ta); if(q===null||!list.length){closeMenu();return}
    var ql=q.toLowerCase(),a=list.filter(function(u){return u.v.toLowerCase().indexOf(ql)===0}),
        b=list.filter(function(u){return u.v.toLowerCase().indexOf(ql)>0});
    var all=a.concat(b),tms=all.filter(function(u){return u.t}),ppl=all.filter(function(u){return !u.t});
    menuItems=tms.slice(0,5).concat(ppl.slice(0,8)); if(!menuItems.length){closeMenu();return}
    if(!menu){menu=document.createElement('div');menu.className='mention-menu';document.body.appendChild(menu)}
    menuTa=ta; menuIdx=Math.min(menuIdx,menuItems.length-1);
    menu.innerHTML=''; menuItems.forEach(function(u,i){
      if(i>0&&!u.t&&menuItems[i-1].t){var sp=document.createElement('div');sp.className='msep';menu.appendChild(sp)}
      var it=document.createElement('div');it.className='mi'+(u.t?' team':'')+(i===menuIdx?' on':'');
      it.textContent='@'+u.v; if(u.t){var k=document.createElement('span');k.className='kind';k.textContent='équipe';it.appendChild(k)}
      it.addEventListener('mousedown',function(ev){ev.preventDefault();pick(u.v)}); menu.appendChild(it)});
    var r=ta.getBoundingClientRect(),c=caretXY(ta);
    menu.style.left=(window.scrollX+r.left+Math.min(c.x,ta.clientWidth-160))+'px';
    menu.style.top=(window.scrollY+r.top+c.y-ta.scrollTop+4)+'px';
  }
  function pick(u){
    var ta=menuTa,v=ta.value,p=ta.selectionStart,q=token(ta)||'',s=p-q.length;
    ta.value=v.slice(0,s)+u+' '+v.slice(p); ta.selectionStart=ta.selectionEnd=s+u.length+1; closeMenu(); ta.focus();
  }
  document.addEventListener('click',function(ev){if(menu&&!menu.contains(ev.target)) closeMenu()});

  var tblPick=null;
  function closePick(){if(tblPick){tblPick.remove();tblPick=null}}
  function tablePicker(ta,btn){
    if(tblPick){closePick();return}
    tblPick=document.createElement('div'); tblPick.className='tbl-pick';
    var g=document.createElement('div'), lbl=document.createElement('div'); g.className='g'; lbl.className='lbl'; lbl.textContent='Choisir la taille';
    var cells=[];
    for(var r=1;r<=8;r++) for(var c=1;c<=8;c++) (function(r,c){
      var d=document.createElement('div'); d.className='c'; d.title=c+' colonnes × '+r+' lignes';
      d.addEventListener('mouseenter',function(){cells.forEach(function(x){x.el.classList.toggle('on',x.r<=r&&x.c<=c)});
        lbl.textContent=c+' colonne'+(c>1?'s':'')+' × '+r+' ligne'+(r>1?'s':'')});
      d.addEventListener('click',function(ev){ev.stopPropagation();closePick();insertTable(ta,c,r)});
      cells.push({el:d,r:r,c:c}); g.appendChild(d);
    })(r,c);
    tblPick.appendChild(g); tblPick.appendChild(lbl); document.body.appendChild(tblPick);
    var rc=btn.getBoundingClientRect(); tblPick.style.left=(window.scrollX+rc.left)+'px'; tblPick.style.top=(window.scrollY+rc.bottom+4)+'px';
  }
  function insertTable(ta,cols,rows){
    var h=[],sep=[],row=[];
    for(var i=1;i<=cols;i++){h.push('Colonne '+i);sep.push('---');row.push('   ')}
    var t='| '+h.join(' | ')+' |\n| '+sep.join(' | ')+' |\n'+Array(rows+1).join('| '+row.join(' | ')+' |\n');
    var s=ta.selectionStart,v=ta.value,before=v.slice(0,s),pre=before===''||/\n\n$/.test(before)?'':(/\n$/.test(before)?'\n':'\n\n');
    ta.value=before+pre+t+v.slice(ta.selectionEnd);
    var a=s+pre.length+2; ta.selectionStart=a; ta.selectionEnd=a+h[0].length; fire(ta);
  }
  document.addEventListener('click',function(ev){if(tblPick&&!tblPick.contains(ev.target)) closePick()});
  document.addEventListener('keydown',function(ev){if(ev.key==='Escape') closePick()});
  // Répondre : ouvre le formulaire du fil, prépare @auteur pour une réponse à une réponse.
  document.querySelectorAll('[data-toggle]').forEach(function(b){
    b.addEventListener('click',function(){var t=document.getElementById(b.getAttribute('data-toggle'));
      if(t){t.hidden=!t.hidden; var f=t.querySelector('select,input:not([type=hidden])'); if(!t.hidden&&f) f.focus()}});
  });
  document.querySelectorAll('[data-copylink]').forEach(function(b){
    b.addEventListener('click',function(ev){ev.preventDefault();
      var u=location.origin+b.getAttribute('data-copylink'),o=b.innerHTML;
      var done=function(){b.lastChild.textContent=' Lien copié ✓';setTimeout(function(){b.innerHTML=o},1500)};
      if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(u).then(done)}
      else{var t=document.createElement('textarea');t.value=u;document.body.appendChild(t);t.select();
        try{document.execCommand('copy');done()}catch(x){} t.remove()}});
  });
  document.querySelectorAll('[data-copytext]').forEach(function(b){
    b.addEventListener('click',function(){
      var v=b.getAttribute('data-copytext'),o=b.title;
      var done=function(){b.classList.add('done');b.title='Copié ✓';setTimeout(function(){b.classList.remove('done');b.title=o},1500)};
      if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(v).then(done)}
      else{var t=document.createElement('textarea');t.value=v;t.style.cssText='position:fixed;opacity:0';document.body.appendChild(t);t.select();
        try{if(document.execCommand('copy')) done()}catch(x){} t.remove();b.focus()}});
  });
  // Menus déroulants : un seul ouvert, fermeture par clic à côté ou Échap, filtre à la saisie.
  var menus=document.querySelectorAll('details.menu');
  menus.forEach(function(m){
    var f=m.querySelector('.mbox>input');
    m.addEventListener('toggle',function(){ if(!m.open) return;
      menus.forEach(function(x){if(x!==m) x.open=false}); if(f) f.focus()});
    if(f) f.addEventListener('input',function(){var q=f.value.trim().toLowerCase();
      m.querySelectorAll('.mlist a').forEach(function(a){a.hidden=a.textContent.toLowerCase().indexOf(q)<0})});
  });
  if(menus.length){
    document.addEventListener('click',function(ev){menus.forEach(function(m){if(!m.contains(ev.target)) m.open=false})});
    document.addEventListener('keydown',function(ev){if(ev.key==='Escape') menus.forEach(function(m){
      if(m.open){m.open=false;m.querySelector('summary').focus()}})});
  }
  document.querySelectorAll('[data-reply]').forEach(function(b){
    b.addEventListener('click',function(){
      var f=document.getElementById(b.getAttribute('data-reply')); if(!f) return;
      f.hidden=false; var foot=f.nextElementSibling; if(foot&&foot.classList.contains('replyfoot')) foot.hidden=true;
      var ta=f.querySelector('textarea'), m=b.getAttribute('data-mention');
      if(ta){ if(m&&ta.value.indexOf('@'+m)<0) ta.value=(ta.value?ta.value.replace(/\s*$/,' '):'')+'@'+m+' ';
        ta.focus(); ta.selectionStart=ta.selectionEnd=ta.value.length; f.scrollIntoView({block:'nearest'}) }
    });
  });
  document.querySelectorAll('[data-edit]').forEach(function(b){
    b.addEventListener('click',function(){
      var f=document.getElementById(b.getAttribute('data-edit')),body=document.getElementById('b'+b.getAttribute('data-edit').slice(1));
      if(!f) return; f.hidden=false; if(body) body.hidden=true; b.hidden=true;
      var ta=f.querySelector('textarea'); if(ta){ta.focus();ta.selectionStart=ta.selectionEnd=ta.value.length}
    });
  });
  document.querySelectorAll('.editcancel').forEach(function(b){
    b.addEventListener('click',function(){var f=b.closest('.editform'),id=f.id.slice(1);f.hidden=true;
      var body=document.getElementById('b'+id); if(body) body.hidden=false;
      var eb=document.querySelector('[data-edit="e'+id+'"]'); if(eb) eb.hidden=false});
  });
  document.querySelectorAll('.replycancel').forEach(function(b){
    b.addEventListener('click',function(){var f=b.closest('.replyform'); f.hidden=true;
      var foot=f.nextElementSibling; if(foot&&foot.classList.contains('replyfoot')) foot.hidden=false});
  });
  document.querySelectorAll('textarea.md').forEach(function(ta){
    var bar=document.createElement('div'); bar.className='mdbar';
    // Onglets Écrire / Aperçu à gauche, outils à droite.
    var tw=document.createElement('button'), tp=document.createElement('button');
    tw.type=tp.type='button'; tw.className='mdtab on'; tp.className='mdtab'; tw.textContent='Écrire'; tp.textContent='Aperçu';
    bar.appendChild(tw); bar.appendChild(tp);
    var g=document.createElement('span'); g.className='grow'; bar.appendChild(g);
    TOOLS.forEach(function(tl){
      if(tl[0]==='|'){var s=document.createElement('span');s.className='sep';bar.appendChild(s);return}
      var b=document.createElement('button'); b.type='button'; b.className='mdb'; b.innerHTML=tl[0]; b.title=tl[1];
      b.addEventListener('click',function(ev){ev.stopPropagation();tl[2](ta,b)}); bar.appendChild(b);
    });
    var prev=document.createElement('div'); prev.className='mdprev'; prev.style.display='none';
    function mode(preview){
      if(preview){renderMd(ta.value||'*Rien à prévisualiser.*',prev); prev.style.minHeight=ta.offsetHeight+'px'}
      prev.style.display=preview?'':'none'; ta.style.display=preview?'none':'';
      tw.classList.toggle('on',!preview); tp.classList.toggle('on',preview);
      bar.querySelectorAll('.mdb').forEach(function(x){x.disabled=preview});
      if(!preview) ta.focus();
    }
    tw.addEventListener('click',function(){mode(false)}); tp.addEventListener('click',function(){mode(true)});
    if(ta.form) ta.form.addEventListener('submit',function(){ if(ta.style.display==='none') mode(false) });
    ta.parentNode.insertBefore(bar,ta); ta.parentNode.insertBefore(prev,ta.nextSibling);
    ta.addEventListener('input',function(){showMenu(ta)});
    ta.addEventListener('keydown',function(ev){
      if(menu&&menuTa===ta){
        if(ev.key==='ArrowDown'||ev.key==='ArrowUp'){ev.preventDefault();menuIdx=(menuIdx+(ev.key==='ArrowDown'?1:menuItems.length-1))%menuItems.length;showMenu(ta);return}
        if(ev.key==='Enter'||ev.key==='Tab'){ev.preventDefault();pick(menuItems[menuIdx].v);return}
        if(ev.key==='Escape'){ev.preventDefault();closeMenu();return}
      }
      if(ev.ctrlKey||ev.metaKey){var k=ev.key.toLowerCase();
        if(k==='b'){ev.preventDefault();wrap(ta,'**','**','texte en gras')}
        else if(k==='i'){ev.preventDefault();wrap(ta,'_','_','texte en italique')}
        else if(k==='k'){ev.preventDefault();wrap(ta,'[','](https://)','texte du lien')}
        else if(k==='enter'&&ta.form&&!ta.form.querySelector('button.red')){var sb=ta.form.querySelector('button.green');if(sb){ev.preventDefault();sb.click()}}}
    });
    ta.addEventListener('blur',function(){setTimeout(function(){if(menuTa===ta) closeMenu()},150)});
  });
  document.querySelectorAll('script[type="application/json"][data-md]').forEach(function(s){
    var target=document.getElementById(s.getAttribute('data-md'));
    if(!mdReady()||!target) return;
    target.className=''; renderMd(JSON.parse(s.textContent),target);
  });
  if(window.hljs){document.querySelectorAll('code[data-lang]').forEach(function(c){
    var l=c.getAttribute('data-lang');
    try{ if(l&&hljs.getLanguage(l)){c.innerHTML=hljs.highlight(c.textContent,{language:l}).value}
         else if(c.textContent.length<100000){c.innerHTML=hljs.highlightAuto(c.textContent).value} }catch(x){}
  })}
})();
"""

CDN = """
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github.min.css" media="(prefers-color-scheme: light)">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github-dark.min.css" media="(prefers-color-scheme: dark)">
<script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js" defer></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js" defer></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/dompurify/3.1.6/purify.min.js" defer></script>
"""


def users_json():
    """Liste des comptes pour transformer les @pseudo en liens dans le Markdown affiché."""
    if not getattr(REQ, "user", None):
        return ""
    names = json.dumps([u["username"] for u in list_users(True)]).replace("<", "\\u003c")
    teams = json.dumps(visible_teams()).replace("<", "\\u003c")
    return (f'<script type="application/json" id="gws-users">{names}</script>'
            f'<script type="application/json" id="gws-teams">{teams}</script>')


def md_textarea(field="body", rows=5, placeholder="", value="", users=(), required=False):
    """Zone de saisie Markdown : barre d'icônes, aperçu et suggestions @pseudo (users = pseudos proposés)."""
    return (f'<textarea name="{field}" rows="{rows}" class="md" placeholder="{e(placeholder)}"'
            f' data-mentions="{e(json.dumps(list(users)))}"{" required" if required else ""}>{e(value)}</textarea>')


# Textes affichés par le JavaScript : remplacés à l'envoi par leur traduction (voir js_for).
JS_STRINGS = ["Copié ✓", " Lien copié ✓", "Écrire", "Aperçu", "*Rien à prévisualiser.*", "texte en gras",
              "texte en italique", "texte du lien", "Titre", "Gras (Ctrl+B)", "Italique (Ctrl+I)", "Barré", "texte barré",
              "Citation", "Bloc de code", "Lien (Ctrl+K)", "Liste à puces", "Liste numérotée", "Liste de tâches",
              "Ligne de séparation", "Tableau", "Mentionner quelqu\\'un", "équipe", "Choisir la taille", " colonnes × ",
              " lignes", " colonne", " ligne", "Colonne "]
_JS_CACHE = {}


def js_for(code):
    """Le JavaScript de la page dans la langue code (chaînes 'texte' remplacées, locale des dates)."""
    if code not in _JS_CACHE:
        js = JS
        if code != "fr":
            with lang_as(code):
                for s in JS_STRINGS:
                    js = js.replace(f"'{s}'", "'" + T(s.replace("\\'", "'")).replace("'", "\\'") + "'")
            js = js.replace("RelativeTimeFormat('fr'", f"RelativeTimeFormat('{code}'").replace("'fr-FR'", f"'{code}'")
        _JS_CACHE[code] = js
    return _JS_CACHE[code]


def page(title, body, repo_header=""):
    return f"""<!DOCTYPE html>
<html lang="{lang()}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title>
<link rel="icon" href="/favicon.ico?v={VERSION}" sizes="32x32">
<link rel="icon" href="/-/static/icon.svg?v={VERSION}" type="image/svg+xml">
<link rel="apple-touch-icon" href="/-/static/icon-180.png?v={VERSION}">
<style>{CSS}</style>{CDN}
{users_json()}<script>document.addEventListener('DOMContentLoaded',function(){{ {js_for(lang())} }});</script>
</head><body>
<header class="top"><a class="site" href="/"><img src="/-/static/icon.svg?v={VERSION}" width="24" height="24" alt=""> {e(site_title())}</a>{search_box()}{user_menu()}</header>
{repo_header}
<main class="wrap">{body}</main>
<footer class="foot">gitwebsyno {VERSION}</footer>
</body></html>"""


def search_box():
    if not getattr(REQ, "user", None):
        return ""
    return (f'<form method="get" action="/-/search" class="topsearch"><input type="search" name="q" '
            f'placeholder="{T("Rechercher…")}" aria-label="{T("Rechercher")}"></form>')


def user_menu():
    u = getattr(REQ, "user", None)
    if not u:
        return ""
    items = []
    if acc().create_targets():
        items.append(f'<a href="/-/new" title="{T("Nouveau dépôt")}">＋ {T("Nouveau dépôt")}</a>')
    items.append(f'<a href="/-/snippets">{ICON_CODE} {T("Extraits")}</a>')
    items.append(f'<a href="/-/teams">{ICON_TEAM} {T("Équipes")}</a>')
    if u["is_admin"]:
        items.append(f'<a href="/-/admin">{ICON_GEAR} {T("Administration")}</a>')
    from .notifications import bell_html
    items.append(bell_html())
    items.append(f'<a href="/-/profile" title="{T("Mon compte")}">{avatar(u["username"])} {e(u["username"])}</a>')
    items.append(f'<form method="post" action="/-/logout" class="inline"><button class="btn">{T("Déconnexion")}</button></form>')
    return '<nav class="usermenu">' + "".join(items) + "</nav>"


def repo_header(name, tab, ref=None):
    tabs = [("code", "Code", url(name, "tree", ref=ref), ICON_FILE),
            ("commits", "Commits", url(name, "commits", ref=ref), ICON_COMMIT),
            ("branches", "Branches", url(name, "branches"), ICON_BRANCH),
            ("tags", "Tags", url(name, "tags"), ICON_TAG),
            ("releases", "Releases", url(name, "releases"), ICON_RELEASE),
            ("compare", T("Comparer"), url(name, "compare", head=ref), ICON_BRANCH),
            ("issues", T("Demandes"), url(name, "issues"), ICON_ISSUE),
            ("board", T("Tableau Kanban"), url(name, "board"), ICON_BOARD),
            ("pulls", "Pull requests", url(name, "pulls"), ICON_PR),
            ("discussions", T("Discussions"), url(name, "discussions"), ICON_DISCUSSION),
            ("wiki", "Wiki", url(name, "wiki"), ICON_BOOK),
            ("ci", "CI", url(name, "ci"), ICON_CI),
            ("deps", T("Dépendances"), url(name, "deps"), ICON_PACKAGE),
            ("settings", T("Paramètres"), url(name, "settings"), ICON_GEAR)]
    lvl = acc().repo(name)
    if lvl < 2.5:  # Paramètres : Mainteneur ou Propriétaire
        tabs.pop()
    if lvl < 1:  # Invité / Planificateur : demandes, tableau et discussions seulement
        tabs = [t for t in tabs if t[0] in ("issues", "board", "discussions")]
    repo_path = find_repos().get(name)
    if not (repo_path and gconf(repo_path, "gitwebsyno.ci").lower() == "true") and tab != "ci":
        tabs = [t for t in tabs if t[0] != "ci"]
    if repo_path and gconf(repo_path, "gitwebsyno.wiki").lower() == "false" and tab != "wiki":
        tabs = [t for t in tabs if t[0] != "wiki"]
    if repo_path and gconf(repo_path, "gitwebsyno.discussions").lower() == "false":
        tabs = [t for t in tabs if t[0] != "discussions"]
    from .deps import tab_count
    alerts = tab_count(name) if lvl >= 2 else None  # Développeur
    if alerts is None and tab != "deps":
        tabs = [t for t in tabs if t[0] != "deps"]
    counts = {"deps": alerts}
    try:
        counts["pulls"] = pr_counts(name)[0]
        with db() as con:
            u = REQ.user["username"] if getattr(REQ, "user", None) else ""
            counts["issues"] = con.execute(  # les notes privées ne comptent que pour leur auteur et les administrateurs
                "SELECT COUNT(*) FROM issues WHERE repo=? AND state='open' AND (private=0 OR author=? OR ?)",
                (name, u, 1 if acc().admin else 0)).fetchone()[0]
    except sqlite3.Error:
        pass
    t = "".join(f'<a class="{"on" if k == tab else ""}" href="{h}">{i}{lbl}'
                + (f' <span class="count">{counts[k]}</span>' if counts.get(k) else "") + "</a>"
                for k, lbl, h, i in tabs)
    repo = find_repos().get(name)
    archived = f' <span class="badge">{T("Archivé")}</span>' if repo and is_archived(repo) else ""
    parts = name.split("/")
    title = " / ".join(f'<a href="/{quote(p)}">{e(p)}</a>' if i == 0 and ns_kind(p) else e(p) for i, p in enumerate(parts[:-1]))
    title = (title + " / " if title else "") + f'<b><a href="{url(name)}">{e(parts[-1])}</a></b>'
    search = (f'<form method="get" action="{url(name, "search")}" class="reposearch"><input type="search" name="q" '
              f'placeholder="{T("Rechercher dans ce dépôt")}" value="{e(REQ.search_q) if getattr(REQ, "search_q", "") else ""}"></form>')
    from .forks import header_html
    from .stars import star_button, stars
    forkbtn, forkof = header_html(name)
    forkbtn = star_button(name, name in stars(), "repo", label=True) + forkbtn
    return (f'<div class="repohead"><div class="repotitle"><div class="grow"><h1>{ICON_REPO} {title}{archived}</h1>{forkof}</div>'
            f'{forkbtn}{search}</div><nav class="tabs">{t}</nav></div>')


def ref_selector(repo, name, action, ref, extra=None):
    heads, tags = refs(repo), refs(repo, "tags")
    opts = []
    names = {b["name"] for b in heads} | {t["name"] for t in tags}
    if ref not in names:
        opts.append(f'<option selected value="{e(ref)}">{e(ref[:12])}</option>')
    opts.append('<optgroup label="Branches">' + "".join(
        f'<option value="{e(b["name"])}"{" selected" if b["name"] == ref else ""}>{e(b["name"])}</option>'
        for b in heads) + "</optgroup>")
    if tags:
        opts.append('<optgroup label="Tags">' + "".join(
            f'<option value="{e(t["name"])}"{" selected" if t["name"] == ref else ""}>{e(t["name"])}</option>'
            for t in tags) + "</optgroup>")
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">'
                     for k, v in (extra or {}).items() if v)
    return (f'<form method="get" action="{url(name, action)}" class="clone">{ICON_BRANCH}'
            f'<select name="ref" onchange="this.form.submit()">{"".join(opts)}</select>{hidden}</form>')


def crumbs(name, ref, path, last_is_file=False):
    out = [f'<a href="{url(name, "tree", ref=ref)}"><b>{e(name.split("/")[-1])}</b></a>']
    parts = path.split("/") if path else []
    for i, p in enumerate(parts):
        sub = "/".join(parts[:i + 1])
        if i == len(parts) - 1:
            out.append(f"<b>{e(p)}</b>")
        else:
            out.append(f'<a href="{url(name, "tree", ref=ref, path=sub)}">{e(p)}</a>')
    return '<div class="crumbs">' + " / ".join(out) + "</div>"


def clone_box(name):
    urls = clone_urls(name)
    if not urls:
        return ""
    sel = ""
    if len(urls) > 1:
        sel = ('<select data-clone="gws-clone-url">' + "".join(f'<option value="{e(u)}">{e(k)}</option>' for k, u in urls)
               + "</select>")
    return (f'<div class="clone">{sel}<input id="gws-clone-url" type="text" readonly value="{e(urls[0][1])}">'
            f'<button class="btn green" data-copy="gws-clone-url">{T("Copier")}</button></div>')


def md_block(text, target_id, plain=None):
    """Markdown mis en forme par le navigateur ; plain : HTML du texte brut affiché sans JavaScript (voir toc.py)."""
    payload = json.dumps(text).replace("<", "\\u003c")
    return (f'<div id="{target_id}"><pre class="plain">{e(text) if plain is None else plain}</pre></div>'
            f'<script type="application/json" data-md="{target_id}">{payload}</script>')


LANG_BY_NAME = {"makefile": "makefile", "dockerfile": "dockerfile", "cmakelists.txt": "cmake",
                "cargo.lock": "toml", "justfile": "makefile"}


def lang_of(filename):
    low = filename.lower()
    if low in LANG_BY_NAME:
        return LANG_BY_NAME[low]
    return low.rsplit(".", 1)[1] if "." in low else ""


# --------------------------------------------------------------------------- pages

def empty_repo(name):
    return page(name, f'<div class="box empty">{T("Ce dépôt est vide : aucun commit n'a encore été poussé.")}</div>'
                + f'<div style="text-align:center">{clone_box(name)}</div>', repo_header(name, "code"))


def commit_rows(name, commits):
    """Commits groupés par jour, le long d'une ligne verticale."""
    from .ci import badge, latest_many
    ci = latest_many(name, [c["sha"] for c in commits])
    out = []
    for day, group in groupby(commits, key=lambda c: c["cdate"][:10]):
        rows = "".join(
            f'<div class="crow"><div class="cmain"><a class="t" href="{url(name, "commit/" + c["sha"])}">{e(c["subject"])}</a>'
            f'<div class="cby muted">{avatar(c["author"], c["email"])}<span>'
            + T("{who} a validé {when}", who=f'<b>{e(c["author"])}</b>', when=when(c["cdate"]))
            + f'</span>{badge(ci.get(c["sha"]), name)}</div></div>'
            f'<div class="cact"><a class="mono csha" href="{url(name, "commit/" + c["sha"])}">{e(c["short"])}</a>'
            f'<button type="button" class="iconbtn" data-copytext="{e(c["sha"])}" title="{T("Copier le hash complet")}" '
            f'aria-label="{T("Copier le hash complet")}">{ICON_COPY}</button>'
            f'<a class="iconbtn" title="{T("Parcourir le code à ce commit")}" aria-label="{T("Parcourir le code à ce commit")}" '
            f'href="{url(name, "tree", ref=c["sha"])}">{ICON_CODE}</a></div></div>'
            for c in group)
        out.append(f'<section class="cday"><h3>{ICON_COMMIT}{T("Commits du {date}", date=e(fdate(day)))}</h3>'
                   f'<div class="box">{rows}</div></section>')
    return "".join(out)


def menu(icon, label, title, items, extra="", search=False, right=False):
    """Bouton à menu déroulant. items : [(texte, adresse, choisi)] ou (texte, None, False) pour un intertitre."""
    rows = "".join(
        f'<a href="{e(h)}"{" class=on aria-current=true" if on else ""}>{e(txt)}</a>' if h else f'<div class="mhead">{e(txt)}</div>'
        for txt, h, on in items)
    box = f'<input type="search" placeholder="{T("Filtrer…")}" aria-label="{T("Filtrer…")}">' if search else ""
    return (f'<details class="menu{" mright" if right else ""}"><summary class="btn" title="{e(title)}">{icon}'
            f'<span class="mlabel">{e(label)}</span><span class="caret"></span></summary>'
            f'<div class="mbox">{box}<div class="mlist">{rows}</div>{extra}</div></details>')


ICON_COPY = ('<svg class="ico" viewBox="0 0 16 16"><path d="M0 6.75C0 5.784.784 5 1.75 5h1.5a.75.75 0 0 1 0 1.5h-1.5a.25.25 0 0 0-.25.25v7.5c0 .138.112.25.25.25h7.5a.25.25 0 0 0 .25-.25v-1.5a.75.75 0 0 1 1.5 0v1.5A1.75 1.75 0 0 1 9.25 16h-7.5A1.75 1.75 0 0 1 0 14.25Z"/>'
             '<path d="M5 1.75C5 .784 5.784 0 6.75 0h7.5C15.216 0 16 .784 16 1.75v7.5A1.75 1.75 0 0 1 14.25 11h-7.5A1.75 1.75 0 0 1 5 9.25Zm1.75-.25a.25.25 0 0 0-.25.25v7.5c0 .138.112.25.25.25h7.5a.25.25 0 0 0 .25-.25v-7.5a.25.25 0 0 0-.25-.25Z"/></svg>')
ICON_CODE = '<svg class="ico" viewBox="0 0 16 16"><path d="m11.28 3.22 4.25 4.25a.75.75 0 0 1 0 1.06l-4.25 4.25a.749.749 0 1 1-1.06-1.06L13.94 8l-3.72-3.72a.749.749 0 1 1 1.06-1.06Zm-6.56 0a.75.75 0 0 1 1.06 1.06L2.06 8l3.72 3.72a.749.749 0 1 1-1.06 1.06L.47 8.53a.75.75 0 0 1 0-1.06Z"/></svg>'
ICON_CAL = '<svg class="ico" viewBox="0 0 16 16"><path d="M4.75 0a.75.75 0 0 1 .75.75V2h5V.75a.75.75 0 0 1 1.5 0V2h1.25c.966 0 1.75.784 1.75 1.75v10.5A1.75 1.75 0 0 1 13.25 16H2.75A1.75 1.75 0 0 1 1 14.25V3.75C1 2.784 1.784 2 2.75 2H4V.75A.75.75 0 0 1 4.75 0ZM2.5 7.5v6.75c0 .138.112.25.25.25h10.5a.25.25 0 0 0 .25-.25V7.5Zm10.75-4H2.75a.25.25 0 0 0-.25.25V6h11V3.75a.25.25 0 0 0-.25-.25Z"/></svg>'


def page_error(status, message):
    body = (f'<div class="box empty"><h2 style="margin-top:0">{status}</h2><p>{e(message)}</p>'
            f'<a class="btn" href="/">{T("Retour aux dépôts")}</a></div>')
    return page(T("Erreur {status}", status=status), body)


ICON_PR = '<svg class="ico" viewBox="0 0 16 16"><path d="M1.5 3.25a2.25 2.25 0 1 1 3 2.12v5.26a2.25 2.25 0 1 1-1.5 0V5.37a2.25 2.25 0 0 1-1.5-2.12Zm5.68-.53L9.62.28a.25.25 0 0 1 .43.18V2h1.2A2.75 2.75 0 0 1 14 4.75v5.88a2.25 2.25 0 1 1-1.5 0V4.75c0-.69-.56-1.25-1.25-1.25h-1.2v1.54a.25.25 0 0 1-.43.18L7.18 2.78a.25.25 0 0 1 0-.36ZM3.75 2.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm0 9.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm8.25.75a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Z"/></svg>'
ICON_GEAR = '<svg class="ico" viewBox="0 0 16 16"><rect x="1" y="2.5" width="14" height="1.5" rx=".75"/><rect x="1" y="7.25" width="14" height="1.5" rx=".75"/><rect x="1" y="12" width="14" height="1.5" rx=".75"/><circle cx="10.5" cy="3.25" r="2"/><circle cx="5" cy="8" r="2"/><circle cx="11" cy="12.75" r="2"/></svg>'

STATE_LABEL = TDict({"open": "Ouverte", "merged": "Fusionnée", "closed": "Fermée"})


def state_badge(pr):
    st = "draft" if pr["state"] == "open" and pr["draft"] else pr["state"]
    label = T("Brouillon") if st == "draft" else STATE_LABEL.get(st, st)
    return f'<span class="state state-{st}">{ICON_PR} {label}</span>'


def flash_from(q):
    out = ""
    if q.get("msg"):
        out += f'<div class="flash">{e(q["msg"])}</div>'
    if q.get("err"):
        out += f'<div class="flash err">{e(q["err"])}</div>'
    return out


def name_input():
    return ""


def branch_select(field, heads, cur, placeholder=None, submit=True):
    opts = "".join(f'<option value="{e(b["name"])}"{" selected" if b["name"] == cur else ""}>{e(b["name"])}</option>'
                   for b in heads)
    if placeholder is not None:
        opts = f'<option value=""{" selected" if not cur else ""}>{e(placeholder)}</option>' + opts
    auto = ' onchange="this.form.submit()"' if submit else ""
    return f'<select name="{field}"{auto}>{opts}</select>'


# --------------------------------------------------------------------------- pages : comptes et organisations

ICON_ORG = '<svg class="ico" viewBox="0 0 16 16"><path d="M1.75 16A1.75 1.75 0 0 1 0 14.25V1.75C0 .78.78 0 1.75 0h8.5C11.22 0 12 .78 12 1.75v12.5c0 .09 0 .17-.02.25h2.27a.25.25 0 0 0 .25-.25V7.5h-1.25a.75.75 0 0 1 0-1.5H15a1 1 0 0 1 1 1v7.25A1.75 1.75 0 0 1 14.25 16ZM1.5 1.75v12.5c0 .14.11.25.25.25h2.75V12a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v2.5h1.25a.25.25 0 0 0 .25-.25V1.75a.25.25 0 0 0-.25-.25h-8.5a.25.25 0 0 0-.25.25ZM3 3.75A.75.75 0 0 1 3.75 3h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0 0 1 3 3.75Zm4 0A.75.75 0 0 1 7.75 3h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0 0 1 7 3.75ZM3.75 6h.5a.75.75 0 0 1 0 1.5h-.5a.75.75 0 0 1 0-1.5ZM7 6.75A.75.75 0 0 1 7.75 6h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0 0 1 7 6.75ZM3.75 9h.5a.75.75 0 0 1 0 1.5h-.5a.75.75 0 0 1 0-1.5ZM7 9.75A.75.75 0 0 1 7.75 9h.5a.75.75 0 0 1 0 1.5h-.5A.75.75 0 0 1 7 9.75Z"/></svg>'
ICON_USER = '<svg class="ico" viewBox="0 0 16 16"><path d="M10.56 8.45a5.5 5.5 0 0 1 3.94 5.3.75.75 0 0 1-1.5 0 4 4 0 0 0-8 0 .75.75 0 0 1-1.5 0 5.5 5.5 0 0 1 3.94-5.3 3.5 3.5 0 1 1 3.12 0ZM11 5.5a2 2 0 1 0-4 0 2 2 0 0 0 4 0Z"/></svg>'
ICON_TEAM = '<svg class="ico" viewBox="0 0 16 16"><path d="M2 5.5a3.5 3.5 0 1 1 5.9 2.55 5 5 0 0 1 2.97 4.5.75.75 0 0 1-1.5 0 3.5 3.5 0 0 0-7 0 .75.75 0 0 1-1.5 0 5 5 0 0 1 2.97-4.5A3.49 3.49 0 0 1 2 5.5ZM5.5 3.5a2 2 0 1 0 0 4 2 2 0 0 0 0-4Zm6.27.5a2.5 2.5 0 0 1 1.94 4.08A4 4 0 0 1 16 11.75a.75.75 0 0 1-1.5 0 2.5 2.5 0 0 0-1.87-2.42.75.75 0 0 1-.18-1.38A1 1 0 0 0 11.77 5.5a.75.75 0 0 1 0-1.5Z"/></svg>'
ICON_ISSUE = ('<svg class="ico" viewBox="0 0 16 16"><path d="M8 9.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z"/>'
              '<path d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13 0Z"/></svg>')
ICON_KEY = '<svg class="ico" viewBox="0 0 16 16"><path d="M10.5 0a5.5 5.5 0 1 1-1.18 10.87l-.8.8a.75.75 0 0 1-.53.22H7v1.25a.75.75 0 0 1-.75.75H5v1.25a.75.75 0 0 1-.75.75H1.75A1.75 1.75 0 0 1 0 14.25v-2.19c0-.46.18-.91.51-1.24l4.62-4.62A5.5 5.5 0 0 1 10.5 0Zm-4 5.5c0 .42.06.82.16 1.2a.75.75 0 0 1-.19.72L1.56 12.3a.25.25 0 0 0-.06.17v2.03c0 .14.11.25.25.25H3.5v-1.25a.75.75 0 0 1 .75-.75H5.5v-1.25a.75.75 0 0 1 .75-.75h1.69l.95-.95a.75.75 0 0 1 .72-.19A4 4 0 1 0 6.5 5.5ZM11 4a1 1 0 1 1 0 2 1 1 0 0 1 0-2Z"/></svg>'


def safe_next(n):
    return n if n and n.startswith("/") and not n.startswith("//") and not n.startswith("/-/log") else "/"


def role_select(field="role", cur="reporter", none_label=None, submit=False, allowed=None):
    """Menu des rôles (Invité … Propriétaire) ; allowed limite les choix (ex. un mainteneur ne donne pas Propriétaire)."""
    opts = (f'<option value=""{" selected" if not cur else ""}>{e(none_label)}</option>' if none_label is not None else "")
    opts += "".join(f'<option value="{k}"{" selected" if k == cur else ""}>{v}</option>' for k, v in ROLE_LABEL.items()
                    if allowed is None or k in allowed or k == cur)
    auto = ' onchange="this.form.submit()"' if submit else ""
    return f'<select name="{field}"{auto}>{opts}</select>'


def user_select(field="user", exclude=()):
    ex = {x.lower() for x in exclude}
    opts = "".join(f'<option value="{e(u["username"])}">{e(u["username"])}'
                   + (f' ({e(u["full_name"])})' if u["full_name"] else "") + "</option>"
                   for u in list_users(True) if u["username"].lower() not in ex)
    if not opts:
        return ""
    return f'<select name="{field}" required><option value="">{T("— utilisateur —")}</option>{opts}</select>'


def mini_form(action, hidden, inner, btn, cls="btn", confirm=None):
    h = "".join(f'<input type="hidden" name="{e(k)}" value="{e(str(v))}">' for k, v in hidden.items())
    onsub = f' onsubmit="return confirm({e(json.dumps(confirm))})"' if confirm else ""
    return f'<form method="post" action="{action}" class="inline"{onsub}>{h}{inner}<button class="{cls}">{btn}</button></form>'


def who_html(username):
    u = get_user(username) if username else None
    if not u:
        return f'{avatar(username or "?")} <b>{e(username or "?")}</b>'
    full = f' <span class="muted">{e(u["full_name"])}</span>' if u["full_name"] else ""
    return f'{avatar(u["username"])} <a href="/{quote(u["username"])}"><b>{e(u["username"])}</b></a>{full}'


def auth_page(title, inner, q=None, err=""):
    body = (f'<div class="authbox">{flash_from(q or {})}'
            + (f'<div class="flash err">{e(err)}</div>' if err else "") + inner + "</div>")
    return page(title, body)


def clone_urls(name):
    """[(libellé, url)] des adresses de clonage proposées."""
    out = []
    host = urlsplit(public_url()).hostname or "IP_DU_NAS"
    http_base = HTTP_CLONE_URL or public_url()
    out.append(("HTTPS", f"{http_base}/{name}.git"))
    if SSH_PORT > 0:
        base = SSH_CLONE_URL or f"ssh://git@{host}:{SSH_PUBLIC_PORT}"
        out.append(("SSH", f"{base}/{name}.git"))
    if CLONE_PREFIX and acc().admin:
        out.append(("SSH DSM", CLONE_PREFIX.rstrip("/") + "/" + name + ".git"))
    return out


def audit_box(rows, title=None):
    """Journal des changements de droits : qui a fait quoi, et quand."""
    items = "".join(f'<tr><td class="muted small" style="white-space:nowrap">{when(r["created"])}</td>'
                    f'<td><b>{e(r["actor"] or T("système"))}</b> {e(audit_text(r["text"]))}</td></tr>' for r in rows)
    return (f'<div class="box setting"><div class="boxhead"><b>{e(title or T("Historique"))}</b></div>'
            + (f'<table class="list"><tbody>{items}</tbody></table>' if items else f'<div class="empty">{T("Aucun changement enregistré.")}</div>')
            + "</div>")


def admin_tabs(tab):
    tabs = [("users", T("Utilisateurs"), "/-/admin"), ("orgs", T("Organisations"), "/-/admin/orgs"),
            ("teams", T("Équipes"), "/-/teams"), ("mail", T("E-mails"), "/-/admin/mail"),
            ("auth", T("Connexion"), "/-/admin/auth"), ("backup", T("Sauvegarde"), "/-/admin/backup"),
            ("runners", T("Exécuteurs"), "/-/admin/runners"),
            ("audit", T("Journal"), "/-/admin/audit")]
    links = "".join(f'<a class="{"on" if k == tab else ""}" href="{h}">{lbl}</a>' for k, lbl, h in tabs)
    return f'<div class="repohead"><h1>{ICON_GEAR} <b>{T("Administration")}</b></h1><nav class="tabs">{links}</nav></div>'
