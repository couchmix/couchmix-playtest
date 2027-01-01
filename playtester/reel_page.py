"""Moment cards shared by the offline report and the single-voter live reel."""

from __future__ import annotations

import json
from html import escape
from urllib.parse import quote

from . import moments, report

STYLE = """
.reel{max-width:760px;overflow-wrap:anywhere}
.reel-bar{position:sticky;top:0;z-index:2;background:var(--page);padding:12px 0}
.reel-bar b{font-variant-numeric:tabular-nums;white-space:nowrap}
.reel-bar .line{gap:4px 12px;font-size:14px}
.reel-bar progress{display:block;width:100%;height:8px;margin-top:7px;accent-color:var(--green)}
.moment{margin-bottom:18px;scroll-margin-top:90px;padding:clamp(12px,3vw,20px)}
.moment h3{margin:5px 0 14px;font-size:21px}
.moment video{width:100%;aspect-ratio:16/9;max-height:48vh;display:block;border-radius:8px;background:#071115}
.moment fieldset{border:0;padding:0;margin:14px 0 0;min-width:0}
.moment legend{font-weight:650;padding:0;margin-bottom:10px;max-width:100%}
.moment .votes{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
.reel input{width:100%;font:inherit;color:inherit;padding:10px 12px;border:1px solid #8fa29b;border-radius:8px}
.reel input:focus-visible{outline:2px solid var(--green);outline-offset:2px}
.reel button{min-height:50px;touch-action:manipulation;font-weight:650;border-radius:9px}
.moment button{background:#eef5f1;border:1px solid #b3cbc0;padding:8px 4px}
.moment button:hover{border-color:var(--green)}
.reel button[aria-pressed=true],#save{background:var(--green);border-color:var(--green);color:white}
.moment .note{margin-bottom:10px}
.moment .result{color:var(--green);font-weight:650}
.moment p:empty{margin:0}
.moment details{margin:8px 0 0;font-size:14px}
.reel .error{color:#9a3412;font-weight:650}
.save{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:12px 0}
.reel #by{max-width:240px}
#by:read-only{background:transparent}
#protected{scroll-margin-top:90px}
@media(max-width:520px){.moment .votes{grid-template-columns:repeat(2,minmax(0,1fr))}}
"""


def progress_bar(judged: int, total: int) -> str:
    return (
        '<div class="reel-bar"><div class="line">'
        f'<b id="count">{judged} / {total} judged</b>'
        '<span id="status" role="status"></span></div>'
        f'<progress aria-labelledby="count" value="{judged}" max="{total}"></progress></div>'
    )


def card(row: dict, *, review: str | None = None) -> str:
    """The offline report supplies a review. Live cards learn only from this voter's progress."""
    key, title = escape(row["id"]), escape(row["title"])
    if review is None:
        media_id = quote(row["id"], safe="")
        clip = f"clip/{media_id}"
        poster = f"poster/{media_id}" if row.get("preview") else ""
        review = (
            '<p class="result"></p><p class="error" role="alert"></p>'
            "<details hidden><summary>Why the agent picked it</summary><p></p></details>"
        )
    else:
        clip, poster = quote(row["clip"]), quote(row.get("preview") or "")
    poster_attr = f' poster="{poster}"' if poster else ""
    audio = row.get("has_audio")
    duration = f" · {row['seconds']:g}s" if "seconds" in row else ""
    choices = "".join(
        f'<button type="button" value="{v}" aria-pressed="false">{v.capitalize()}</button>'
        for v in moments.ANSWERS
    )
    return (
        f'<article class="moment" id="moment-{key}" data-id="{key}">'
        f'<span class="tag">{key}{duration} · {"Sound" if audio else "Silent"}</span>'
        f"<h3>{title}</h3>"
        f'<video controls loop{"" if audio else " muted"} playsinline preload="metadata"'
        f'{poster_attr} src="{clip}" aria-label="{title}"></video>'
        f"<fieldset><legend>{escape(row['question'])}</legend>"
        f'<input class="note" maxlength="{moments.MAX_COMMENT}" placeholder="Optional note"'
        f' aria-label="Optional note on {title}">'
        f'<div class="votes">{choices}</div></fieldset>{review}</article>'
    )


def facts(data: dict) -> str:
    payload = json.dumps(data).replace("<", r"\u003c")
    return f'<script type="application/json" id="facts">{payload}</script>'


def script(actions: str) -> str:
    return "<script>\n(()=>{\n" + _SHARED + actions + "\n})();\n</script>"


_SHARED = """
const facts=JSON.parse(document.getElementById('facts').textContent);
const cards=[...document.querySelectorAll('.moment')], voter=document.getElementById('by');
const statusLine=document.getElementById('status');
function progress(judged,total){
 document.getElementById('count').textContent=judged+' / '+total+' judged';
 const bar=document.querySelector('.reel-bar progress');
 bar.max=total; bar.value=judged;
}
function mark(card,verdict){
 for(const button of card.querySelectorAll('button')){
  button.setAttribute('aria-pressed',button.value===verdict);
 }
}
for(const card of cards){
 const video=card.querySelector('video');
 video.onplay=()=>{for(const other of cards)if(card!==other)other.querySelector('video').pause()};
 for(const button of card.querySelectorAll('button')){
  button.onclick=()=>vote(card,button.value);
 }
}
"""

LIVE = script(r"""
function refresh(state){
 progress(state.judged,state.total);
 const list=document.querySelector('#protected ul');
 list.replaceChildren();
 for(const item of state.protected){
  const li=document.createElement('li'), link=document.createElement('a');
  link.href='#moment-'+item.id;
  link.textContent=item.title;
  li.append(link); list.append(li);
 }
 document.querySelector('#protected p').hidden=state.protected.length>0;
 for(const answer of state.answers){
  const card=document.getElementById('moment-'+answer.id);
  if(!card)continue;
  mark(card,answer.verdict);
  const note=card.querySelector('.note'), details=card.querySelector('details');
  if(!note.dataset.draft)note.value=answer.comment;
  const label=answer.verdict[0].toUpperCase()+answer.verdict.slice(1);
  card.querySelector('.result').textContent='You voted '+label+' · Agent guessed '+answer.guess;
  details.hidden=!answer.why;
  details.querySelector('p').textContent=answer.why || '';
 }
}
function advance(card){
 const i=cards.indexOf(card);
 const next=[...cards.slice(i+1),...cards.slice(0,i)].find(
   c=>!c.querySelector('[aria-pressed=true]'));
 const target=next || document.getElementById('protected');
 (next ? next.querySelector('video') : target).focus({preventScroll:true});
 target.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
}
const fixed=voter.readOnly;
let queue=Promise.resolve(), latest, pending=0, confirmed=facts.progress.judged>0;
for(const card of cards){
 const note=card.querySelector('.note');
 note.oninput=()=>{
  latest=null;
  note.dataset.draft='true';
  statusLine.textContent='Tap a verdict to save the note.';
 };
}
refresh(facts.progress);

// Serialize taps so a slow response cannot overwrite a newer vote or change the voter.
function vote(card,verdict){
 const by=voter.value.trim().replace(/\s+/g,' ');
 if(!by){statusLine.textContent='Enter your name first.'; voter.focus(); return}
 voter.value=by;
 voter.readOnly=true;
 pending++;
 const comment=card.querySelector('.note').value.trim();
 const tap={campaign:facts.campaign,moment_id:card.dataset.id,verdict,by,comment};
 latest=tap;
 statusLine.textContent='Saving '+tap.moment_id+'…';
 queue=queue.then(()=>save(card,tap));
}
async function save(card,tap){
 const note=card.querySelector('.note'), error=card.querySelector('.error');
 let saved;
 try{
  const response=await fetch('api/answer',{
   method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(tap)
  });
  saved=await response.json();
  if(!response.ok || !saved.ok)throw new Error();
  confirmed=true;
 }catch{
  error.textContent=saved?.error || 'Check the connection and tap your verdict again.';
  if(tap===latest)statusLine.textContent=tap.moment_id+' save unconfirmed.';
  return;
 }finally{
  pending--;
  if(!fixed && !confirmed && !pending)voter.readOnly=false;
 }
 error.textContent='';
 if(note.value.trim()===tap.comment)delete note.dataset.draft;
 refresh(saved);
 card.querySelector('video').pause();
 if(tap===latest && !note.dataset.draft){
  statusLine.textContent=tap.moment_id+' saved · '+card.querySelector('.result').textContent;
  advance(card);
 }
}
""")


def live_html(campaign: dict, rows: list[dict], by: str) -> str:
    title = escape(campaign["game"]["title"])
    progress = moments.progress(rows, by)
    locked = " readonly" if by else ""
    body = (
        '<main class="reel"><span class="tag">Couchmix · Verdict reel</span>'
        f"<h1>{title}</h1>"
        "<p>Watch each clip, then tap a verdict to save it. Tap again to change your answer.</p>"
        '<label class="save" for="by">Your name'
        f'<input id="by" maxlength="{moments.MAX_NAME}" value="{escape(by)}"{locked}></label>'
        "<noscript>Enable JavaScript to save your verdicts.</noscript>"
        + progress_bar(progress["judged"], progress["total"])
        + "".join(card(row) for row in rows)
        + '<section id="protected" tabindex="-1"><h2>What to Protect</h2>'
        '<p class="muted">Clips you rate Fun will appear here.</p><ul></ul></section></main>'
        + facts({"campaign": campaign["created"], "progress": progress})
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="referrer" content="strict-origin">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "img-src 'self'; media-src 'self'; connect-src 'self'; base-uri 'none'; "
        "style-src 'unsafe-inline'; script-src 'unsafe-inline'\">"
        f"<title>{title} · Verdict reel</title><style>{report.STYLE}{STYLE}</style>"
        f"{body}{LIVE}</html>"
    )
