"""Tableau Kanban des demandes : À faire, En cours, Fait.

Une demande ouverte est « À faire » (status "") ou « En cours » (status "doing") ; une demande fermée est « Fait ».
Glisser une carte (ou ses flèches) change la colonne : vers « Fait » la demande est fermée, depuis « Fait » elle est rouverte.
"""
from .i18n import T, TDict
from .config import e, url
from .accounts import GUEST, need_repo
from .pages_issues import (
    assignee_html, can_create, can_manage, issue_list, issue_url, label_chips, labels_of, private_badge)
from .pages_tasks import chips, progress
from .web import avatar, flash_from, ICON_ISSUE, mini_form, page, repo_header, when

COLUMNS = TDict({"todo": "À faire", "doing": "En cours", "done": "Fait"})
DONE_LIMIT = 50

BOARD_JS = r"""
(function(){
  var board=document.querySelector('.board[data-manage]'); if(!board) return;
  var dragged=null;
  board.addEventListener('dragstart',function(ev){var c=ev.target.closest('.kcard'); if(!c) return; dragged=c;
    c.classList.add('dragging'); ev.dataTransfer.effectAllowed='move'; ev.dataTransfer.setData('text/plain',c.dataset.n);});
  board.addEventListener('dragend',function(){ if(dragged) dragged.classList.remove('dragging');
    board.querySelectorAll('.kcol').forEach(function(c){c.classList.remove('over');}); });
  board.querySelectorAll('.kcol').forEach(function(col){
    col.addEventListener('dragover',function(ev){ev.preventDefault(); col.classList.add('over');});
    col.addEventListener('dragleave',function(ev){ if(!col.contains(ev.relatedTarget)) col.classList.remove('over');});
    col.addEventListener('drop',function(ev){ev.preventDefault(); col.classList.remove('over');
      if(!dragged || dragged.closest('.kcol')===col) return;
      var card=dragged, from=card.closest('.kcol');
      col.querySelector('.kcards').prepend(card);
      var body=new URLSearchParams({col:col.dataset.col, ajax:'1'});
      fetch(card.dataset.url,{method:'POST',body:body,credentials:'same-origin',
          headers:{'Content-Type':'application/x-www-form-urlencoded'}})
        .then(function(r){ if(!r.ok) throw r; recount(); location.reload(); })
        .catch(function(){ from.querySelector('.kcards').prepend(card); recount(); alert(board.dataset.err); });
    });
  });
  function recount(){ board.querySelectorAll('.kcol').forEach(function(c){
    c.querySelector('.kcount').textContent=c.querySelectorAll('.kcard').length;
    var em=c.querySelector('.kempty'); if(em) em.hidden=c.querySelectorAll('.kcard').length>0; }); }
})();
"""


def column_of(i):
    if i["state"] != "open":
        return "done"
    return "doing" if i.get("status") == "doing" else "todo"


def card_html(name, repo, i, manage, prog):
    col = column_of(i)
    info = (T("#{n} ouverte {when}", n=i["number"], when=when(i["created"])) if i["state"] == "open"
            else T("#{n} fermée {when}", n=i["number"], when=when(i["closed_at"] or i["updated"])))
    who = ""
    if i["assignee"]:
        who = (f'<span class="kwho" title="{e(i["assignee"])}">{avatar(i["assignee"])}</span>'
               if not i["assignee"].startswith("team:") else f'<span class="kwho small">{assignee_html(i["assignee"])}</span>')
    act = url(name, f"issue/{i['number']}/status")
    order = list(COLUMNS)
    k = order.index(col)
    arrows = ""
    if manage:
        if k > 0:
            arrows += mini_form(act, {"col": order[k - 1]}, "", "←", "btn small", None)
        if k < len(order) - 1:
            arrows += mini_form(act, {"col": order[k + 1]}, "", "→", "btn small", None)
    drag = ' draggable="true"' if manage else ""
    return (f'<div class="kcard"{drag} data-n="{i["number"]}" data-url="{act}">'
            f'<div><a class="t" href="{issue_url(name, i["number"])}">{e(i["title"])}</a> {private_badge(i)}</div>'
            f'<div class="klabels">{label_chips(name, labels_of(i))} {chips(i, prog)}</div>'
            f'<div class="kfoot"><span class="muted small">{info}</span><span class="grow"></span>{who}'
            f'<span class="karrows">{arrows}</span></div></div>')


def page_board(name, repo, q):
    need_repo(name, GUEST)
    label, milestone = q.get("label", ""), q.get("milestone", "")
    manage = can_manage(name, repo)
    issues = issue_list(name, "all", label, milestone)
    cols = {k: [] for k in COLUMNS}
    for i in issues:
        cols[column_of(i)].append(i)
    cols["done"].sort(key=lambda i: i["closed_at"] or i["updated"], reverse=True)
    cols["done"] = cols["done"][:DONE_LIMIT]
    prog = progress([i["id"] for i in issues])
    html_cols = []
    for k, title in COLUMNS.items():
        cards = "".join(card_html(name, repo, i, manage or can_manage(name, repo, i), prog) for i in cols[k])
        html_cols.append(f'<div class="kcol" data-col="{k}"><div class="khead"><b>{e(title)}</b> '
                         f'<span class="count kcount">{len(cols[k])}</span></div><div class="kcards">{cards}</div>'
                         f'<div class="kempty muted small"{" hidden" if cols[k] else ""}>{T("Aucune demande")}</div></div>')
    lq = {k: v for k, v in (("label", label), ("milestone", milestone)) if v}
    filt = ""
    if label or milestone:
        what = (f'{T("Étiquette :")} <span class="badge label">{e(label)}</span> ' if label else "") + (
            f'{T("Jalon :")} <b>{e(milestone)}</b> ' if milestone else "")
        filt = f'<span class="muted">{what}<a href="{url(name, "board")}">{T("retirer le filtre")}</a></span>'
    new_btn = f'<a class="btn green" href="{url(name, "issues/new")}">{T("Nouvelle demande")}</a>' if can_create(name, repo) else ""
    hint = (f'<p class="muted small">{T("Glissez une carte d’une colonne à l’autre (ou utilisez ses flèches). Vers « Fait », la demande est fermée ; depuis « Fait », elle est rouverte.")}'
            + (" " + T("Seules les {n} dernières demandes fermées sont affichées.", n=DONE_LIMIT) if len(cols["done"]) >= DONE_LIMIT else "")
            + "</p>") if manage else ""
    body = (flash_from(q)
            + f'<div class="bar"><a class="btn" href="{url(name, "issues", **lq)}">{ICON_ISSUE} {T("Liste")}</a>{filt}'
              f'<span class="grow"></span>{new_btn}</div>' + hint
            + f'<div class="board"{" data-manage=1" if manage else ""} data-err="{e(T("Déplacement refusé."))}">{"".join(html_cols)}</div>'
            + f"<script>{BOARD_JS}</script>")
    return page(f"{T('Tableau Kanban')} · {name}", body, repo_header(name, "board"))
