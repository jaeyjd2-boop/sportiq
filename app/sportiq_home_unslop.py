"""Home screen "unslop" pass: one last style layer and a label cleaner.

The home page is built from many older layers that each added gradients, glows,
shimmer loops, amber frames and emoji labels. Rather than rewrite those layers, this
module appends one final layer after all of them (see serve_lounge_home):

- CSS: flat brand mark, no gradient text or colored glow, one accent (#539bf5),
  neutral surfaces with hairline borders, no decorative loops (LIVE dots stay),
  headings at 700, header reduced to one primary and one secondary action.
- JS: removes emoji from interface labels only (buttons, tabs, chips, section titles).
  Post bodies, news and video titles are left as written, and icon-only buttons keep
  their symbol.

Approach after unslop by Damir Sokolovsky (@heydamir), CC BY 4.0.
"""

STYLE_ID = "sqUnslopV1"
SCRIPT_ID = "sqUnslopV1Js"

UNSLOP_CSS = r"""/* unslop pass (after unslop by @heydamir, CC BY 4.0): quiet chrome, one accent, no glow/shimmer */
html body{--uq-bg:#1a1d23;--uq-s1:#20242b;--uq-s2:#272c34;--uq-line:rgba(246,248,251,.08);--uq-t1:#f6f8fb;--uq-t2:#b4bcc8;--uq-t3:#7d8694;--uq-acc:#539bf5;--uq-acc-ink:#0f1a2a}
/* brand: flat mark + plain wordmark, no glow, no shimmer, no gradient text */
html body #sqHeroBrandBlock{background:none!important;box-shadow:none!important;border-color:transparent!important}
html body .sq-brand-emblem{background:var(--uq-acc)!important;box-shadow:none!important;animation:none!important;border-color:transparent!important}
html body .sq-brand-emblem *{box-shadow:none!important;text-shadow:none!important;animation:none!important}
html body .sq-brand-wordmark,html body .sq-brand-tagline,html body .sq-brand-tagline *{text-shadow:none!important;filter:none!important}
html body .sq-brand-wordmark{font-weight:700!important}
html body .sq-brand-wordmark-iq{background:none!important;-webkit-background-clip:border-box!important;background-clip:border-box!important;-webkit-text-fill-color:currentColor!important;color:var(--uq-acc)!important;text-shadow:none!important;filter:none!important}
html body .sq-brand-lounge-pill{background:transparent!important;border:1px solid var(--uq-line)!important;box-shadow:none!important;animation:none!important;color:var(--uq-t3)!important;border-radius:6px!important;letter-spacing:0!important}
html body .sq-brand-lounge-pill *,html body .sq-brand-lounge-dot{animation:none!important;box-shadow:none!important}
html body .sq-brand-lounge-dot{background:var(--uq-t3)!important}
/* floating AI button: solid, quiet */
html body #sqDockAiIqBtn,html body .sq-dock-pill--ai{background:var(--uq-s2)!important;border:1px solid var(--uq-line)!important;box-shadow:0 4px 12px rgba(0,0,0,.35)!important;animation:none!important}
html body #sqDockAiIqBtn *{animation:none!important;text-shadow:none!important;box-shadow:none!important}
/* active tabs and chips: solid accent, no gradient, no colored shadow */
html body .sq-v4618-sp-btn.active,html body .sq-v31-cal-btn.active{background:var(--uq-acc)!important;color:var(--uq-acc-ink)!important;box-shadow:none!important;border-color:transparent!important}
html body .sq-v4618-sp-btn.active *,html body .sq-v31-cal-btn.active *{color:inherit!important}
html body .dc-lcard.active{background:var(--uq-s2)!important;box-shadow:inset 0 0 0 1px rgba(83,155,245,.55)!important}
/* surfaces: neutral, hairline borders instead of amber/emerald neon frames */
html body .glass-card,html body #sqBestTop3BoxV40,html body #sqMemberTierGaugeCard,html body #sqHeroBanner,html body #sqOfficialLegalFooter{background:var(--uq-s1)!important;box-shadow:none!important}
html body .glass-card[class*="border-amber"],html body .glass-card[class*="border-emerald"],html body #sqMemberTierGaugeCard,html body #sqBestTop3BoxV40{border-color:var(--uq-line)!important}
html body #sqHeroBanner,html body #sqOfficialLegalFooter{background:var(--uq-bg)!important}
html body .rounded-3xl{border-radius:16px!important}
/* progress fills: one accent */
html body .h-full.rounded-full[class*="bg-gradient"]{background:var(--uq-acc)!important}
html body .sq-up-btn,html body #sqFeedAiIqBtn,html body #sqTierOpenHubBtn{background-image:none!important;box-shadow:none!important}
/* no looping decoration; LIVE dots stay */
html body .animate-pulse:not([class*="rose"]):not([class*="red"]){animation:none!important}
html body *{text-shadow:none!important}
/* type: three weights */
html body .font-black,html body .font-extrabold{font-weight:700!important}
html body h1,html body h2,html body h3{font-weight:700!important;letter-spacing:-.01em}
html body .uppercase{text-transform:none!important;letter-spacing:0!important}
/* header: one primary, one secondary, the rest quiet text */
html body #sqInviteBtn{background:transparent!important;border-color:transparent!important;color:var(--uq-t2)!important;font-weight:500!important}
html body #sqInviteBtn:hover{color:var(--uq-t1)!important}
html body .role-btn{background:transparent!important;color:var(--uq-t2)!important;box-shadow:none!important;font-weight:500!important}
html body .role-btn.bg-emerald-500,html body .role-btn[class*="bg-emerald"]{background:transparent!important}
html body :focus-visible{outline:2px solid var(--uq-acc)!important;outline-offset:2px}
@media (prefers-reduced-motion:reduce){html body *{animation:none!important;transition:none!important}}
/* AI search buttons lost their gradient: give them a surface and readable text */
html body #sqDockAiIqBtn,html body #sqDockAiIqBtn *,html body #sqFeedAiIqBtn,html body #sqFeedAiIqBtn *{color:var(--uq-t1)!important}
html body #sqFeedAiIqBtn{background:var(--uq-s2)!important;border:1px solid var(--uq-line)!important}
/* one accent: amber, orange and yellow chrome become neutral or the accent */
html body #sqBestTop3BoxV40 *{background-image:none!important}
html body #sqBestTop3BoxV40 span[style*="gradient"],html body #sqBestTop3BoxV40 > div > span:first-child{background-color:var(--uq-s2)!important;color:var(--uq-t1)!important;box-shadow:none!important}
html body .global-sport-btn.bg-amber-500,html body .global-sport-btn[class*="bg-amber-4"]{background:var(--uq-acc)!important;color:var(--uq-acc-ink)!important;box-shadow:none!important}
html body .sq-v40-fold-btn,html body .dc-best-sort-btn{background:transparent!important;border-color:var(--uq-line)!important;color:var(--uq-t2)!important;box-shadow:none!important}
html body .dc-best-sort-btn.active,html body .dc-best-sort-btn[aria-pressed="true"]{color:var(--uq-acc)!important;border-color:rgba(83,155,245,.45)!important}
html body [class*="border-amber"],html body [class*="border-orange"],html body [class*="border-yellow"]{border-color:var(--uq-line)!important}
html body [class*="bg-amber-500/"],html body [class*="bg-amber-400/"],html body [class*="bg-orange-500/"],html body [class*="bg-yellow-500/"]{background-color:var(--uq-s2)!important}
html body [class*="text-amber-"],html body [class*="text-orange-"],html body [class*="text-yellow-"]{color:var(--uq-t2)!important}
html body .sq-brand-tagline-accent{color:var(--uq-t1)!important}
/* header: guide link is quiet text too */
html body #sqHeaderWatchBtn{background:transparent!important;border-color:transparent!important;box-shadow:none!important;color:var(--uq-t2)!important}
html body #sqHeaderWatchBtn *{color:inherit!important;background:transparent!important}
html body #sqHeaderWatchBtn:hover{color:var(--uq-t1)!important}
html body #sqTopQuickPickBtn{background:var(--uq-s2)!important;border-color:var(--uq-line)!important;box-shadow:none!important;color:var(--uq-t1)!important}
html body .role-btn{border-color:transparent!important}
/* last amber labels set by inline style: hall of fame card and leaderboard link */
html body #dcHofLaunchCard [style*="color"],html body #dcHofLaunchCard [style*="color"] *{color:var(--uq-t1)!important}
html body #sqProHubTopFunnel a[href="/leaderboard"]{color:var(--uq-t1)!important}"""

UNSLOP_JS = r"""(function(){
  if(window.__SQ_UNSLOP_V1__)return;window.__SQ_UNSLOP_V1__=true;
  // Interface labels only (buttons, tabs, chips, section titles). Posts, news and video titles keep their text.
  var EMO=/(?:\p{Extended_Pictographic}|\p{Regional_Indicator})(?:\uFE0F|\u200D(?:\p{Extended_Pictographic}))*\uFE0F?/gu;
  // small labels that sit inside posts or tickers: category chips, time chips, ticker links (not post text)
  var CHIP='#feedList span.rounded-md,#feedList .sq-ko-badge-v4657,#proTickerList span,#matchesList span.text-xs,#sqVerifiedHitTicker a,#autoAnalystHead,body>div[class*="lg:hidden"][class*="border-b"] span,#sqMemberTierGaugeCard span,#sqSeoSiteLinks a';
  var SEL='#sqHeaderWatchBtn,#sqTopQuickPickBtn,#sqBestTop3BoxV40 span,button,[role="tab"],.tab-btn,option,summary,label,h2,h3,[class*="pill"],[class*="chip"],[class*="badge"],'+CHIP;
  var SKIP='article,#feedList,[data-sq-user-content],.sq-shorts-card,textarea,input,[contenteditable]';
  function clean(root){
    var els=(root.querySelectorAll?root.querySelectorAll(SEL):[]);
    var list=[];if(root.matches&&root.matches(SEL))list.push(root);
    for(var i=0;i<els.length;i++)list.push(els[i]);
    for(var j=0;j<list.length;j++){
      var el=list[j];var all=(el.textContent||'');EMO.lastIndex=0;if(!all.replace(EMO,'').trim()){EMO.lastIndex=0;continue}EMO.lastIndex=0;
      if(el.closest&&el.closest(SKIP)&&!(el.tagName==='BUTTON')&&!(el.matches&&el.matches(CHIP)))continue;
      if(el.closest&&el.closest('article h1,article h2,article h3,article p'))continue;
      var w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT,null),n;
      while((n=w.nextNode())){
        var t=n.nodeValue;if(!t||!EMO.test(t)){EMO.lastIndex=0;continue}EMO.lastIndex=0;
        var v=t.replace(EMO,'').replace(/\s{2,}/g,' ');
        if(/^\s*$/.test(v)&&t.trim().length)v='';
        if(v!==t)n.nodeValue=(/^\s/.test(t)&&v.trim()?' ':'')+v.trim()+(/\s$/.test(t)&&v.trim()?' ':'');
      }
    }
  }
  var pend=false;function run(){pend=false;try{clean(document.body)}catch(e){}}
  function sched(){if(!pend){pend=true;(window.requestAnimationFrame||setTimeout)(run)}}
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',run);else run();
  if(typeof MutationObserver!=='undefined'){new MutationObserver(sched).observe(document.documentElement,{childList:true,subtree:true,characterData:true})}
})();"""


def inject(html: str) -> str:
    """Append the unslop layer right before </body>, once."""
    if not html or STYLE_ID in html or "</body>" not in html:
        return html
    block = f'<style id="{STYLE_ID}">{UNSLOP_CSS}</style>\n<script id="{SCRIPT_ID}">{UNSLOP_JS}</script>\n'
    i = html.rfind("</body>")
    return html[:i] + block + html[i:]
