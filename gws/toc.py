"""Sommaire des documents Markdown : titres, ancres et volet de navigation.

Le Markdown est mis en forme dans le navigateur (marked, puis DOMPurify). Le serveur ne fabrique pas de HTML : il
suit seulement la structure du document (blocs de code, citations, listes, HTML…) pour en tirer la liste des titres,
en texte simple, et calcule leurs ancres avec la règle de GitHub. Le navigateur pose ensuite ces ancres sur les titres
affichés. Sans JavaScript, les mêmes ancres sont dans le texte brut du document.

Les id de l'interface présents sur ces pages commencent par « gws- » : aucune ancre de titre ne prend ce début.
"""
import json
import re
import unicodedata
from html import unescape
from html.parser import HTMLParser

from .i18n import T
from .config import e
from .web import md_block

MIN_ITEMS = 3      # en dessous : pas de volet
MAX_ITEMS = 500    # au-delà : niveaux 1 et 2 seulement, puis coupure
MAX_HEADING = 1000  # caractères lus dans un titre
MAX_NESTING = 50   # citations et listes imbriquées suivies
MAX_LABEL = 200    # caractères affichés dans le volet

# --------------------------------------------------------------------------- texte d'un titre

PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*|[\w.+-]+@[\w.-]+)>")
COMMENT = re.compile(r"<!--.*?-->", re.S)
TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9-]*)(?:\s+[A-Za-z_:/][^<>]*|\s*/?)>")
ALT = re.compile(r"""\balt\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
ENTITY = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
DEST = re.compile(r"""\(\s*(?:<[^<>\n]*>|[^\s()<][^\s()]*(?:\([^\s()]*\)[^\s()]*)*)?"""
                  r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)""")
REF = re.compile(r"\[([^\[\]]*)\]")
DEFINITION = re.compile(r" {0,3}\[([^\[\]]+)\]:\s*\S")


def _ref(label):
    return " ".join(label.split()).casefold()


def _emphasis(parts):
    """Retire les marques * _ ~ qui vont par paires ; les autres restent du texte. parts : textes ou [marque, nombre, ouvre, ferme]."""
    stacks = {"*": [], "_": [], "~": []}
    for i, p in enumerate(parts):
        if not isinstance(p, list):
            continue
        ch, total = p[0], p[1]
        stack = stacks[ch]
        while p[3] and p[1] and stack:
            o = parts[stack[-1]]
            if ch == "~" and o[1] != p[1]:
                break
            if ch != "~" and (o[3] or p[2]) and (o[4] + total) % 3 == 0 and (o[4] % 3 or total % 3):
                break
            n = o[1] if ch == "~" else 2 if o[1] >= 2 and p[1] >= 2 else 1
            o[1] -= n
            p[1] -= n
            for other in stacks.values():  # ce qui s'ouvrait à l'intérieur ne peut plus se fermer dehors
                while other and other[-1] > stack[-1] and other is not stack:
                    other.pop()
            if not o[1]:
                stack.pop()
        if p[2] and p[1]:
            stack.append(i)
    return "".join(p[0] * p[1] if isinstance(p, list) else p for p in parts)


def heading_text(src, refs=()):
    """(texte affiché d'un titre Markdown, textes de remplacement de ses images)."""
    src = src[:MAX_HEADING]
    parts, brackets, alts, unclosed = [], [], [], set()
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "\\" and i + 1 < n and src[i + 1] in PUNCT:
            parts.append(src[i + 1])
            i += 2
        elif c == "`":
            j = i
            while j < n and src[j] == "`":
                j += 1
            k = j - i
            m = None if k in unclosed else re.compile(r"(?<!`)`{%d}(?!`)" % k).search(src, j)
            if m:
                code = src[j:m.start()].replace("\n", " ")
                if code.strip() and code[0] == code[-1] == " ":
                    code = code[1:-1]
                parts.append(code)
                i = m.end()
            else:
                unclosed.add(k)
                parts.append(src[i:j])
                i = j
        elif c == "<" and (m := AUTOLINK.match(src, i)):
            parts.append(m.group(1))
            i = m.end()
        elif c == "<" and (m := COMMENT.match(src, i) or TAG.match(src, i)):
            i = m.end()
            tag = (m.group(1) if m.re is TAG else "").lower()
            if tag == "img" and (a := ALT.search(m.group())):
                alts.append(unescape(a.group(1) or a.group(2) or ""))
            elif tag in ("script", "style") and m.group()[1] != "/":  # retiré avec son contenu, comme à l'affichage
                end = src.lower().find("</" + tag, i)
                i = n if end < 0 else end
        elif c == "!" and src.startswith("[", i + 1):
            brackets.append((len(parts), True))
            parts.append("![")
            i += 2
        elif c == "[":
            brackets.append((len(parts), False))
            parts.append("[")
            i += 1
        elif c == "]":
            i += 1
            if not brackets:
                parts.append("]")
                continue
            at, image = brackets.pop()
            m = DEST.match(src, i)
            if not m and refs:
                r = REF.match(src, i)
                inner = "".join(p if isinstance(p, str) else p[0] * p[1] for p in parts[at + 1:])
                if r and _ref(r.group(1) or inner) in refs:
                    m = r
                elif _ref(inner) in refs:
                    m = re.compile("").match(src, i)
            if not m:
                parts.append("]")
                continue
            i = m.end()
            if image:
                alts.append(_emphasis(parts[at + 1:]))
                del parts[at:]
            else:
                parts[at] = ""
        elif c in "*_~":
            j = i
            while j < n and src[j] == c:
                j += 1
            before, after = src[i - 1] if i else " ", src[j] if j < n else " "

            def space(x):
                return x.isspace()

            def punct(x):
                return unicodedata.category(x)[0] in "PS"
            left = not space(after) and (not punct(after) or space(before) or punct(before))
            right = not space(before) and (not punct(before) or space(after) or punct(after))
            if c == "_":
                left, right = left and (not right or punct(before)), right and (not left or punct(after))
            if c == "~" and j - i > 2:
                left = right = False
            parts.append([c, j - i, left, right, j - i])
            i = j
        elif c == "&" and (m := ENTITY.match(src, i)):
            parts.append(unescape(m.group()))
            i = m.end()
        else:
            parts.append(" " if c == "\n" else c)
            i += 1
    return _emphasis(parts).strip(), " ".join(alts).strip()


# --------------------------------------------------------------------------- ancres

def slug(text):
    """Ancre d'un titre, comme GitHub : minuscules, ponctuation retirée, espaces remplacés par des tirets."""
    out = []
    for c in text.strip().lower():
        if c == " ":
            out.append("-")
        elif c == "-" or unicodedata.category(c) in ("Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc", "Me", "Nd", "Pc"):
            out.append(c)
    s = "".join(out) or "section"
    return "titre-" + s if s.startswith("gws-") else s


def _number(headings):
    """Ajoute l'ancre de chaque titre ; -1, -2… pour les titres identiques."""
    seen = {}
    for h in headings:
        base = s = slug(h["text"])
        while s in seen:
            seen[base] += 1
            s = f"{base}-{seen[base]}"
        seen[s] = 0
        h["id"] = s
    return headings


# --------------------------------------------------------------------------- structure du document

ATX = re.compile(r"(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$", re.S)
SETEXT = re.compile(r"(=+|-+)[ \t]*$")
FENCE = re.compile(r"(`{3,})[^`]*$|(~{3,})")
RULE = re.compile(r"([-*_])(?:[ \t]*\1){2,}[ \t]*$")
QUOTE = re.compile(r" {0,3}> ?")
ITEM = re.compile(r"([-+*]|(\d{1,9})[.)])(?=[ \t]|$)([ \t]*)")
HTML_RAW = re.compile(r"<(?:script|pre|style|textarea)(?=[\s>]|$)", re.I)
HTML_BLOCK = re.compile(
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|"
    r"fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|"
    r"menuitem|meta|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|"
    r"track|ul)(?=\s|/?>|$)", re.I)
HTML_ALONE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?=[\s/>])[^<>]*>\s*$")
HTML_ENDS = ((re.compile(r"<!--"), re.compile(r"-->")), (re.compile(r"<\?"), re.compile(r"\?>")),
             (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")), (re.compile(r"<![A-Za-z]"), re.compile(r">")),
             (HTML_RAW, re.compile(r"</(?:script|pre|style|textarea)>", re.I)))
HTML_HEADING = re.compile(r"<h[1-6][\s>]", re.I)


class _HtmlHeadings(HTMLParser):
    """Titres écrits en HTML (<h1 align="center">…</h1>)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found, self.cur, self.skip = [], None, False

    def handle_starttag(self, tag, attrs):
        if re.fullmatch("h[1-6]", tag):
            self.cur = {"line": self.getpos()[0] - 1, "level": int(tag[1]), "text": "", "alt": ""}
        elif tag == "img" and self.cur:
            self.cur["alt"] += dict(attrs).get("alt") or ""
        self.skip = tag in ("script", "style")

    def handle_endtag(self, tag):
        self.skip = False
        if self.cur and re.fullmatch("h[1-6]", tag):
            self.found.append(dict(self.cur, text=" ".join(self.cur["text"].split())))
            self.cur = None

    def handle_data(self, data):
        if self.cur and not self.skip:
            self.cur["text"] += data


def _html_headings(lines, first):
    text = "\n".join(lines)
    if not HTML_HEADING.search(text):
        return []
    p = _HtmlHeadings()
    try:
        p.feed(text)
        p.close()
    except (AssertionError, ValueError):  # HTML que Python refuse de lire
        pass
    return [dict(h, line=h["line"] + first) for h in p.found]


def _detab(s):
    """Tabulations du début de ligne en espaces."""
    body = s.lstrip(" \t")
    return s[:len(s) - len(body)].expandtabs(4) + body


def headings(text):
    """Titres du document, dans l'ordre : [{line, level, text, alt, id, nested}] (nested : dans une citation ou une liste).

    Suit les blocs de CommonMark, comme marked."""
    out, refs = [], set()
    boxes = []            # blocs ouverts autour de la ligne : 0 pour une citation, sinon le retrait d'un élément de liste
    leaf, end = "", None  # "", "para", "fence" ou "html", et ce qui termine le bloc
    buf, first = [], 0    # lignes du paragraphe ou du bloc HTML en cours

    def flush():
        nonlocal leaf, buf
        if leaf in ("para", "html"):
            out.extend(dict(h, nested=bool(boxes)) for h in _html_headings(buf, first))
        leaf, buf = "", []

    for n, line in enumerate(text.split("\n")):
        s, depth = _detab(line.rstrip("\r")), 0
        for width in boxes:
            if width:
                if s.strip() and not s.startswith(" " * width):
                    break
                s = _detab(s[width:])
            else:
                m = QUOTE.match(s)
                if not m:
                    break
                s = _detab(s[m.end():])
            depth += 1
        inside = depth == len(boxes)
        if inside and leaf == "fence":
            m = re.match(r" {0,3}(`+|~+)\s*$", s)
            if m and m.group(1)[0] == end[0] and len(m.group(1)) >= len(end):
                leaf = ""
            continue
        if inside and leaf == "html":
            if end is None and not s.strip():
                flush()
                continue
            buf.append(s)
            if end is not None and end.search(s):
                flush()
            continue
        if leaf in ("fence", "html"):  # le bloc qui le contenait est terminé
            flush()

        def close():
            nonlocal inside
            flush()
            del boxes[depth:]
            inside = True

        while True:
            t = s.lstrip(" ")
            indent = len(s) - len(t)
            if not t.strip():
                close()
            elif indent >= 4:
                if leaf == "para":
                    buf.append(t)
                else:
                    close()
            elif leaf == "para" and inside and (m := SETEXT.match(t)):
                out.append({"line": first, "level": 1 if t[0] == "=" else 2, "src": "\n".join(x.strip() for x in buf), "nested": bool(boxes)})
                leaf, buf = "", []
            elif t[0] == ">" and depth < MAX_NESTING:
                close()
                boxes.append(0)
                depth += 1
                s = _detab(s[QUOTE.match(s).end():])
                continue
            elif m := ATX.match(t):
                close()
                src = m.group(2) or ""
                out.append({"line": n, "level": len(m.group(1)), "src": "" if re.fullmatch(r"#+", src) else src, "nested": bool(boxes)})
            elif m := FENCE.match(t):
                close()
                leaf, end = "fence", m.group(1) or m.group(2)
            elif RULE.match(t):
                close()
            elif depth < MAX_NESTING and (m := ITEM.match(t)) and not (
                    leaf == "para" and inside and (not t[m.end():].strip() or m.group(2) not in (None, "1"))):
                close()
                rest = t[m.end():]
                gap = len(m.group(3).expandtabs(4))
                if not rest or gap > 4:
                    rest, gap = " " * max(gap - 1, 0) + rest, 1
                boxes.append(indent + len(m.group(1)) + gap)
                depth += 1
                s = rest
                continue
            elif t[0] == "<" and (stop := next((b for a, b in HTML_ENDS if a.match(t)), None)):
                close()
                leaf, end, buf, first = "html", stop, [t], n
                if stop.search(t, 2):
                    flush()
            elif t[0] == "<" and (HTML_BLOCK.match(t) or leaf != "para" and HTML_ALONE.match(t)):
                close()
                leaf, end, buf, first = "html", None, [t], n
            elif leaf == "para":  # suite du paragraphe, même sans répéter le > ou le retrait
                buf.append(t)
            else:
                close()
                if m := DEFINITION.match(t):
                    refs.add(_ref(m.group(1)))
                else:
                    leaf, buf, first = "para", [t], n
            break
    flush()
    for h in out:
        if "src" in h:
            h["text"], h["alt"] = heading_text(h.pop("src"), refs)
    return _number(out)


# --------------------------------------------------------------------------- page

STYLE = """<style>
.sommaire{--somm-fond:#eaf7ed;--somm-actif:#c9ecd2;background:var(--somm-fond)}
@media (prefers-color-scheme:dark){.sommaire{--somm-fond:#12261e;--somm-actif:#1f4a2c}}
.document{display:grid;grid-template-columns:17rem minmax(0,1fr);gap:2rem}
.contenu :is(h1,h2,h3,h4,h5,h6){scroll-margin-top:calc(var(--hauteur-barre,0px) + 1rem)}
.sommaire{position:sticky;top:var(--hauteur-barre,0px);align-self:start;max-height:calc(100vh - var(--hauteur-barre,0px));overflow-y:auto;overscroll-behavior:contain;padding-bottom:16px;border-radius:6px;font-size:13px}
.somm-tete{position:sticky;top:0;z-index:1;background:var(--somm-fond);display:flex;align-items:center;justify-content:space-between;min-height:42px;padding:0 4px 0 12px}
.somm-tete button{display:none;background:none;border:0;cursor:pointer;font:inherit;font-size:18px;line-height:1;min-width:32px;min-height:32px;align-items:center;justify-content:center}
.document.js .somm-tete button{display:inline-flex}
.sommaire ol{list-style:none;margin:0;padding:0}
.sommaire li a{display:block;padding:4px 8px 4px 12px;border-left:3px solid var(--border);color:var(--muted);overflow-wrap:anywhere}
.sommaire .niveau-2 a{padding-left:26px}.sommaire .niveau-3 a{padding-left:40px}
.sommaire li a:hover{background:var(--somm-actif);color:var(--fg);text-decoration:none}
.sommaire li a[aria-current]{border-left-color:var(--link);color:var(--fg);font-weight:600;background:var(--somm-actif)}
.sommaire :is(a,button):focus-visible,.somm-ouvrir:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.sommaire p{margin:8px 12px}
.somm-ouvrir,.somm-voile{display:none}
@media (min-width:1000px){.document.replie{grid-template-columns:2.5rem minmax(0,1fr);gap:.5rem}
.replie .sommaire{padding:0}.replie .somm-tete{padding:0;justify-content:center}.replie .somm-tete b,.replie .sommaire ol,.replie .sommaire p{display:none}}
@media (max-width:999.98px){.document{display:block}
.sommaire{position:static;max-height:40vh;border:1px solid var(--border);border-radius:6px;margin-bottom:16px}
.document.js .sommaire{display:none;position:fixed;z-index:40;top:0;bottom:0;left:0;width:min(20rem,85vw);max-height:none;margin:0;border-width:0 1px 0 0;border-radius:0;font-size:15px}
.document.js .sommaire li a{padding-top:8px;padding-bottom:8px}
.document.js.ouvert .sommaire{display:block}.document.ouvert .somm-voile{display:block;position:fixed;z-index:39;inset:0;background:rgba(0,0,0,.5)}
.document.js .somm-ouvrir{display:inline-flex;position:fixed;z-index:30;right:16px;bottom:16px;padding:10px 16px;box-shadow:0 4px 12px rgba(0,0,0,.3)}}
@media print{.document{display:block}.sommaire,.somm-ouvrir,.somm-voile{display:none!important}}
</style>"""

SCRIPT = r"""<script>
(function(){
  var doc=document.currentScript.parentNode,nav=doc.querySelector('.sommaire'),btn=doc.querySelector('.somm-ouvrir');
  var small=window.matchMedia('(max-width:999.98px)'),items=[],above=[],atEnd=false,forced=-1,cur=-1,io=null,moved=false;
  var LINE=48; // un titre passé au-dessus de cette ligne (en pixels) ouvre la section en cours

  // Pose sur les titres affichés les ancres calculées par le serveur.
  function anchors(){
    var body=document.getElementById(doc.getAttribute('data-doc'));
    if(!body||!body.classList.contains('markdown')) return; // texte brut : les ancres y sont déjà
    body.querySelectorAll('[id^="gws-"],[name^="gws-"]').forEach(function(x){x.removeAttribute('id');x.removeAttribute('name')});
    var list=JSON.parse(doc.querySelector('script[type="application/json"][data-titres]').textContent);
    var hs=[].slice.call(body.querySelectorAll('h1,h2,h3,h4,h5,h6'));
    var same=hs.length===list.length&&hs.every(function(h,i){return +h.tagName.charAt(1)===list[i][0]}),from=0;
    hs.forEach(function(h,i){
      var id=null;
      if(same) id=list[i][1];
      else{
        var key=h.textContent.replace(/\s+/g,'');
        for(var j=from;j<list.length;j++) if(list[j][0]===+h.tagName.charAt(1)&&list[j][2]===key){id=list[j][1];from=j+1;break}
      }
      if(id===null) return;
      if(h.id&&h.id!==id){var s=document.createElement('span');s.id=h.id;h.insertBefore(s,h.firstChild)} // ancre écrite par l'auteur
      h.id=id;
    });
  }
  function hashId(){try{return decodeURIComponent(location.hash.slice(1))}catch(x){return location.hash.slice(1)}}

  // ---- section en cours
  function mark(reveal){
    var i=-1;
    if(forced>=0) i=forced;
    else if(atEnd&&window.scrollY>0) i=items.length-1;
    else for(var k=items.length-1;k>=0;k--) if(above[k]){i=k;break}
    if(i!==cur){
      if(cur>=0) items[cur].a.removeAttribute('aria-current');
      if(i>=0) items[i].a.setAttribute('aria-current','true');
      cur=i; reveal=true;
    }
    if(!reveal||cur<0||!nav.clientHeight) return;
    var r=items[cur].a.getBoundingClientRect(),n=nav.getBoundingClientRect();
    if(r.height&&(r.top<n.top+44||r.bottom>n.bottom-8)) nav.scrollTop+=r.top-n.top-nav.clientHeight/2;
  }
  function watch(){
    if(io) io.disconnect();
    above=[]; if(!('IntersectionObserver' in window)) return;
    // La zone observée va du haut du document à LINE : chaque titre qui franchit la ligne est signalé.
    io=new IntersectionObserver(function(es){es.forEach(function(x){above[x.target.gwsIndex]=x.isIntersecting});mark()},
      {rootMargin:'10000000px 0px '+Math.min(0,LINE-window.innerHeight)+'px 0px'});
    items.forEach(function(t){io.observe(t.el)});
  }
  // Après un raccourci, la section choisie reste marquée même si elle est trop courte pour monter en haut de l'écran.
  function aim(){
    var id=hashId(); forced=-1;
    items.forEach(function(t,i){
      if(t.id!==id) return;
      var top=t.el.getBoundingClientRect().top;
      if(Math.abs(top-16)<8||(top>0&&top<window.innerHeight&&window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-4)) forced=i;
    });
    mark();
  }
  function go(){var el=location.hash.length>1&&document.getElementById(hashId()); if(el) el.scrollIntoView(); aim()}

  // ---- volet
  function shut(back){
    if(!doc.classList.contains('ouvert')) return;
    doc.classList.remove('ouvert'); btn.setAttribute('aria-expanded','false'); if(back) btn.focus({preventScroll:true});
  }
  function setup(){
    var tog=nav.querySelector('.somm-tete button');
    function label(){
      var open=!doc.classList.contains('replie'),k=small.matches?'fermer':open?'replier':'deplier';
      tog.textContent=small.matches?'×':open?'«':'»';
      tog.title=tog.getAttribute('data-'+k); tog.setAttribute('aria-label',tog.title);
      if(small.matches) tog.removeAttribute('aria-expanded'); else tog.setAttribute('aria-expanded',open?'true':'false');
    }
    try{if(localStorage.getItem('gws_sommaire')==='replie') doc.classList.add('replie')}catch(x){}
    doc.classList.add('js'); label();
    tog.addEventListener('click',function(){
      if(small.matches) return shut(true);
      var closed=doc.classList.toggle('replie'); label(); mark(true);
      try{if(closed) localStorage.setItem('gws_sommaire','replie'); else localStorage.removeItem('gws_sommaire')}catch(x){}
    });
    btn.addEventListener('click',function(){doc.classList.add('ouvert');btn.setAttribute('aria-expanded','true');tog.focus({preventScroll:true});mark(true)});
    doc.querySelector('.somm-voile').addEventListener('click',function(){shut(true)});
    document.addEventListener('keydown',function(ev){if(ev.key==='Escape') shut(true)});
    document.addEventListener('focusin',function(ev){if(!nav.contains(ev.target)&&ev.target!==btn) shut(false)});
    nav.addEventListener('click',function(ev){if(ev.target.closest('ol a')){shut(false);setTimeout(aim,0)}});
    small.addEventListener('change',function(){shut(false);label()});
  }
  if(nav) setup();

  document.addEventListener('DOMContentLoaded',function(){
    anchors();
    if(nav){
      nav.querySelectorAll('ol a').forEach(function(a){
        var id=a.getAttribute('href').slice(1),el=document.getElementById(id);
        if(!el){a.parentNode.remove();return}
        el.gwsIndex=items.length; items.push({a:a,el:el,id:id});
      });
      watch();
      var h=window.innerHeight; window.addEventListener('resize',function(){if(window.innerHeight!==h){h=window.innerHeight;watch()}});
      if('IntersectionObserver' in window){
        var end=document.createElement('div'); end.style.height='1px'; document.body.appendChild(end);
        new IntersectionObserver(function(es){atEnd=es[es.length-1].isIntersecting;mark()}).observe(end);
      }
      ['wheel','touchmove','keydown','pointerdown'].forEach(function(t){window.addEventListener(t,function(){moved=true;forced=-1},{passive:true})});
      window.addEventListener('hashchange',function(){setTimeout(aim,0)});
    }
    // Le document vient d'être mis en forme : retourner à la section demandée par l'adresse, puis encore une fois
    // quand les images sont là, sauf si la personne a déjà bougé ou revient en arrière.
    var nt=(performance.getEntriesByType&&performance.getEntriesByType('navigation')[0]||{}).type;
    if(location.hash.length>1&&nt!=='back_forward'&&nt!=='reload'){
      go(); window.addEventListener('load',function(){if(!moved) go()});
    }
  });
})();
</script>"""


def _items(found):
    """Titres du volet, et nombre de titres laissés de côté."""
    shown = [h for h in found if h["level"] <= 3 and not h["nested"]]
    total = len(shown)
    if total > MAX_ITEMS:
        top = [h for h in shown if h["level"] <= 2]
        shown = (top if len(top) >= MIN_ITEMS else shown)[:MAX_ITEMS]
    return shown, total - len(shown)


def _label(h):
    s = h["text"] or h["alt"] or h["id"]
    return s if len(s) <= MAX_LABEL else s[:MAX_LABEL].rstrip() + "…"


def _nav(found):
    items, left = _items(found)
    if len(items) < MIN_ITEMS:
        return ""
    rows = "".join(f'<li class="niveau-{h["level"]}"><a href="#{e(h["id"])}">{e(_label(h))}</a></li>' for h in items)
    note = (f'<p class="muted">{T("Document très long : {n} titres sur {total} sont affichés ici.", n=len(items), total=len(items) + left)}</p>'
            if left else "")
    return (f'<nav class="sommaire" id="gws-sommaire" aria-label="{T("Sommaire du document")}">'
            f'<div class="somm-tete"><b>{T("Sommaire")}</b><button type="button" class="iconbtn" data-replier="{T("Replier le sommaire")}" '
            f'data-deplier="{T("Déplier le sommaire")}" data-fermer="{T("Fermer le sommaire")}"></button></div>'
            f'<ol>{rows}</ol>{note}</nav>'
            f'<button type="button" class="btn somm-ouvrir" aria-expanded="false" aria-controls="gws-sommaire">☰ {T("Sommaire")}</button>'
            f'<div class="somm-voile"></div>')


def document(text, target_id, head):
    """Cadre d'un document Markdown (head : son en-tête), avec le sommaire à gauche s'il a assez de titres."""
    found = headings(text)
    lines = [e(x) for x in text.split("\n")]
    for h in reversed(found):
        lines[h["line"]] = f'<span id="{e(h["id"])}"></span>' + lines[h["line"]]
    nav = _nav(found)
    data = json.dumps([[h["level"], h["id"], re.sub(r"\s+", "", h["text"])] for h in found]).replace("<", "\\u003c")
    return (f'{STYLE}<div class="{"document" if nav else "document-seul"}" data-doc="{target_id}">{nav}'
            f'<div class="box contenu">{head}{md_block(text, target_id, chr(10).join(lines))}</div>'
            f'<script type="application/json" data-titres>{data}</script>{SCRIPT}</div>')
