"""Home layout v2 (2026-12-10).

Keeps the live-score block at the top (header, #proLiveTickerBar) and adds, right below it:
recent results, news + official shorts, and a short analysis box. The existing home sections
are not removed; they are reordered below the new block, and long community posts are clipped
to a few lines on the home screen (clicking the title still opens the full post).

Only real data from existing APIs is shown. Sample rows (is_sample) are skipped, and there are
no odds, picks or per-match win predictions.
"""

HOME_V2_ID = "sqHomeV2"

_CSS = """
<style id="sqHomeV2Css">
#sqHomeV2{max-width:80rem;margin:14px auto 6px;padding:0 12px;display:grid;gap:14px;color:#e2e8f0;word-break:keep-all}
#sqHomeV2 .h2box{background:rgba(15,23,42,.72);border:1px solid #1e293b;border-radius:14px;padding:14px 16px}
#sqHomeV2 .h2head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin:0 0 10px}
#sqHomeV2 h2{font-size:16px;font-weight:800;margin:0;color:#f8fafc;letter-spacing:-.01em}
#sqHomeV2 .h2more{font-size:12.5px;color:#94a3b8;white-space:nowrap}
#sqHomeV2 .h2more:hover{color:#e2e8f0}
#sqHomeV2 .h2sub{font-size:12.5px;color:#94a3b8;font-weight:700;margin:12px 0 4px}
#sqHomeV2 .h2res{display:grid;grid-template-columns:1fr 1fr;gap:0 26px}
#sqHomeV2 .h2res a{display:grid;grid-template-columns:1fr 58px 1fr;gap:8px;align-items:center;padding:7px 0;border-top:1px solid #1e293b;font-size:13.5px}
#sqHomeV2 .h2res a span:first-child{text-align:right}
#sqHomeV2 .h2s{font-weight:800;text-align:center;background:#1e293b;border-radius:5px;padding:1px 0;font-variant-numeric:tabular-nums;color:#f8fafc}
#sqHomeV2 .w{color:#f8fafc;font-weight:800}
#sqHomeV2 .l{color:#94a3b8}
#sqHomeV2 .d{color:#cbd5e1;font-weight:700}
#sqHomeV2 .h2s i{font-style:normal}
#sqHomeV2 .h2s i.l{color:#64748b;font-weight:700}
#sqHomeV2 .h2duo{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px}
#sqHomeV2 .h2news a{display:block;padding:9px 0;border-top:1px solid #1e293b}
#sqHomeV2 .h2news a:first-of-type{border-top:0;padding-top:0}
#sqHomeV2 .h2k{display:block;font-size:12px;color:#94a3b8}
#sqHomeV2 .h2news b{display:block;font-size:14px;line-height:1.4;margin-top:2px;color:#f1f5f9}
#sqHomeV2 .h2shorts{display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory;scroll-behavior:smooth;scrollbar-width:none}
#sqHomeV2 .h2shorts::-webkit-scrollbar{display:none}
#sqHomeV2 .h2short{flex:0 0 calc((100% - 20px) / 3);min-width:0;scroll-snap-align:start}
#sqHomeV2 .h2nav{display:flex;align-items:center;gap:6px}
#sqHomeV2 .h2nav button{width:26px;height:26px;border-radius:999px;border:1px solid #334155;background:#0f172a;color:#cbd5e1;font-size:13px;line-height:1;cursor:pointer}
#sqHomeV2 .h2nav button:hover{border-color:#38bdf8;color:#f8fafc}
#sqHomeV2 .h2nav button:focus-visible{outline:2px solid #38bdf8;outline-offset:2px}
@media (prefers-reduced-motion:reduce){#sqHomeV2 .h2shorts{scroll-behavior:auto}}
#sqHomeV2 .h2th{aspect-ratio:4/5;border-radius:10px;background:#0b1220 center/cover no-repeat;border:1px solid #1e293b}
#sqHomeV2 .h2short b{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;font-size:13px;line-height:1.35;margin-top:6px;color:#f1f5f9}
#sqHomeV2 .h2short small{color:#94a3b8;font-size:12px}
#sqHomeV2 table{width:100%;border-collapse:collapse;font-size:13.5px}
#sqHomeV2 th{color:#94a3b8;font-weight:600;font-size:12px;text-align:right;padding:4px 0;white-space:nowrap}
#sqHomeV2 th:first-child,#sqHomeV2 td:first-child{text-align:left}
#sqHomeV2 td{padding:7px 0;border-top:1px solid #1e293b;text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
#sqHomeV2 .h2bar{display:inline-block;height:6px;border-radius:3px;background:#38bdf8;vertical-align:middle;margin-right:6px}
#sqHomeV2 .h2cap{font-size:12px;color:#94a3b8;margin:8px 0 0}
#sqHomeV2 .h2empty{font-size:13px;color:#94a3b8;margin:0}
#sqHomeV2 a:focus-visible{outline:2px solid #38bdf8;outline-offset:2px;border-radius:4px}
/* 휴대폰(640px 이하)에서는 위의 휴대폰 전광판이 오늘 끝난 경기를 이미 보여 주므로 겹치는 결과 칸을 숨긴다. */
@media (max-width:640px){#sqHomeV2 #sqHomeV2Results{display:none}}
@media (max-width:820px){
  #sqHomeV2 .h2res{grid-template-columns:1fr}
  #sqHomeV2 .h2duo{grid-template-columns:1fr}
}
/* 홈에서는 긴 글 본문을 몇 줄만 보여 준다(제목을 누르면 전체 글). */
/* PC 경기 카드 줄: 휴대폰 전광판처럼 가운데 큰 점수, 양쪽 팀 로고와 이름. */
#sqSb{display:flex;gap:12px;overflow-x:auto;padding:10px 2px 12px;width:100%;scrollbar-width:thin}
#sqSb .sb{flex:0 0 238px;background:#0a1422;border:1px solid #233854;border-radius:8px;padding:10px 12px;color:#f2f5f9;cursor:pointer;box-sizing:border-box}
#sqSb .sb:hover{border-color:#4c8dff}
#sqSb .sb.live{border:2px solid #ff5a5f;padding:9px 11px;box-shadow:0 0 16px rgba(255,90,95,.18)}
#sqSb .sb-top{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12px;color:#8fa3bf;font-weight:600}
#sqSb .sb-top span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#sqSb .lv{color:#ff5a5f;font-weight:800}
#sqSb .sb-fav{background:none;border:0;color:#5b6f8c;font-size:15px;line-height:1;cursor:pointer;padding:0 0 0 4px}
#sqSb .sb-fav.on{color:#fbbf24}
#sqSb .sb-face{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:6px;margin:10px 0 4px}
#sqSb .sb-side{display:flex;flex-direction:column;align-items:center;gap:5px;font-size:13px;font-weight:800;text-align:center;line-height:1.2;word-break:keep-all;letter-spacing:-.02em;min-width:0}
#sqSb .sb-side .nm{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
#sqSb .cr{display:grid;place-items:center;width:34px;height:34px;border-radius:50%;background:#f4f6fa;color:#0f1b2d;font:800 14px/1 sans-serif;overflow:hidden;flex:0 0 auto}
#sqSb .cr img{width:27px;height:27px;object-fit:contain}
#sqSb .sb-clock{font-family:"Barlow Condensed","Bahnschrift","DIN Condensed","Roboto Condensed","Arial Narrow",sans-serif;font-stretch:condensed;font-size:36px;line-height:1;font-weight:700;color:#f2f5f9;white-space:nowrap;text-align:center;font-variant-numeric:tabular-nums}
#sqSb .sb-clock.live{color:#f2f5f9}
/* 앞서는 쪽 점수만 밝게: 진행 중이면 노란색, 끝났으면 흰색. 뒤진 쪽은 흐리게, 동점은 둘 다 흰색. */
#sqSb .sb-clock .w{color:#ffc53d;text-shadow:0 0 12px rgba(255,197,61,.35)}
#sqSb .sb-clock.done .w{color:#f2f5f9;text-shadow:none}
#sqSb .sb-clock .l{color:#6c7d96}
#sqSb .sb-clock.pre{font-size:24px;color:#c3cfdf;font-weight:600}
#sqSb .sb-clock.done{color:#8fa3bf}
#sqSb .sb-clock small{display:block;margin-top:5px;font:700 11.5px/1 sans-serif;color:#8fa3bf}
#sqSb .sb-clock.live small{color:#ff5a5f}
#sqSb .sb.done .sb-side{opacity:.75}
#sqSb .sb-side.lost{color:#8fa3bf;font-weight:700}
#sqSb .sb-foot{font-size:11.5px;color:#7dd3fc;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
#sqSb .sb-empty{font-size:13px;color:#8fa3bf;padding:14px 4px}
#dcLiveTickerTrack[data-sq-sb="1"]{display:none!important}
/* 피드 영역(main)이 다른 규칙에 밀려 화면 끝까지 퍼지지 않게, 위 칸들과 같은 80rem 폭으로 맞춘다. */
html body > main.grid{max-width:80rem!important;margin-left:auto!important;margin-right:auto!important}
/* 운영용 문구(무인 자동순환·보안)는 방문자에게 보이지 않게 한다. */
#autonomousStatusBadge{display:none!important}
/* 피드: 내용 없는 자동 요약은 숨기고, 같은 종류 자동 글은 최신 1개만 펼친다. */
#feedList>[data-sq-fold-hidden="1"],#feedList>[data-sq-empty-auto="1"]{display:none!important}
#feedList>.sq-fold-row{display:flex;justify-content:center}
#feedList>.sq-fold-row button{width:100%;background:rgba(15,23,42,.6);border:1px dashed #334155;border-radius:12px;color:#94a3b8;font-size:13px;font-weight:700;padding:10px 12px;cursor:pointer}
#feedList>.sq-fold-row button:hover{border-color:#38bdf8;color:#e2e8f0}
/* 홈에서는 배틀·성지 칸을 숨긴다(기록은 /shorts에 그대로 있다). */
#shortsHighlightsWidget{display:none!important}
#feedList>article p.text-xs{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
</style>
"""

_HTML = """
<section id="sqHomeV2" aria-label="최근 결과·뉴스·숏폼·분석" hidden>
  <div class="h2box" id="sqHomeV2Results">
    <div class="h2head"><h2>최근 끝난 경기</h2><a class="h2more" href="/livescore">라이브스코어 전체</a></div>
    <p class="h2empty">결과를 불러오는 중이에요.</p>
  </div>
  <div class="h2duo">
    <div class="h2box h2news" id="sqHomeV2News">
      <div class="h2head"><h2>뉴스</h2><span class="h2more" id="sqHomeV2NewsSrc">국내 언론</span></div>
      <p class="h2empty">뉴스를 불러오는 중이에요.</p>
    </div>
    <div class="h2box" id="sqHomeV2Shorts">
      <div class="h2head"><h2>숏폼</h2><span class="h2nav"><span class="h2more">리그·방송사 공식 유튜브</span><button type="button" data-sq-shorts="-1" aria-label="이전 영상">‹</button><button type="button" data-sq-shorts="1" aria-label="다음 영상">›</button></span></div>
      <p class="h2empty">숏폼을 불러오는 중이에요.</p>
    </div>
  </div>
  <div class="h2box" id="sqHomeV2Sim">
    <div class="h2head"><h2>분석</h2><a class="h2more" href="#dcMainHubSection">데이터센터 전체</a></div>
    <p class="h2empty">시즌 시뮬레이션을 불러오는 중이에요.</p>
  </div>
</section>
"""

_JS = r"""
<script id="sqHomeV2Js">
(function(){
  if (window.__sqHomeV2) return; window.__sqHomeV2 = 1;
  var LEAGUES = ['KBO','K리그1','K리그2','KBL','WKBL','V-리그 남자부','V-리그 여자부','UCL','EPL','라리가','분데스리가','세리에 A','프랑스 리그 1','NBA','MLB','NHL','NFL'];
  var EPL_KO = {'Arsenal':'아스널','Man City':'맨체스터 시티','Manchester City':'맨체스터 시티','Liverpool':'리버풀','Brighton':'브라이턴','Leeds':'리즈','Chelsea':'첼시','Tottenham':'토트넘','Man United':'맨체스터 유나이티드','Manchester United':'맨체스터 유나이티드','Newcastle':'뉴캐슬','Aston Villa':'애스턴 빌라','Brentford':'브렌트퍼드','Fulham':'풀럼','Crystal Palace':'크리스털 팰리스','Everton':'에버턴','Bournemouth':'본머스','Nottm Forest':'노팅엄 포리스트','Nottingham Forest':'노팅엄 포리스트','West Ham':'웨스트햄','Wolves':'울버햄프턴','Burnley':'번리','Sunderland':'선덜랜드'};
  function rank(lg){ var i = LEAGUES.indexOf(lg); return i < 0 ? 99 : i; }
  // ESPN clock "1:17 - 4th" -> "4Q 1:17" (hockey "3P"), "Halftime" -> "하프타임", "End of 3rd" -> "3Q 종료".
  function koClock(raw, sport) {
    var s = String(raw || "").replace(/^LIVE\s*/, "").trim();
    if (!s) return "진행 중";
    var P = { "1st": "1", "2nd": "2", "3rd": "3", "4th": "4", "OT": "OT", "2OT": "2OT" };
    var unit = sport === "hockey" ? "P" : "Q";
    var per = function (p) { var v = P[p]; return v ? (v.indexOf("OT") >= 0 ? (v === "OT" ? "연장" : v.replace("OT", "차 연장")) : v + unit) : ""; };
    var m = s.match(/^(.+?)\s+-\s+(\S+)$/);
    if (m && per(m[2])) return per(m[2]) + " " + m[1];
    if (/^halftime$/i.test(s)) return "하프타임";
    m = s.match(/^end of (?:the )?(\S+)/i);
    if (m && per(m[1])) return per(m[1]) + " 종료";
    return s;
  }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function getJson(u){ return fetch(u, {credentials:'same-origin'}).then(function(r){ if(!r.ok) throw new Error(r.status); return r.json(); }); }
  function box(id, inner){ var b = document.getElementById(id); if (!b) return; var head = b.querySelector('.h2head'); b.innerHTML = ''; if (head) b.appendChild(head); b.insertAdjacentHTML('beforeend', inner); }
  function empty(id, msg){ box(id, '<p class="h2empty">' + esc(msg) + '</p>'); }

  // 새 칸을 라이브스코어 바로 아래에 두고, 기존 칸은 지우지 않고 아래로 순서만 바꾼다.
  function place(){
    var sec = document.getElementById('sqHomeV2'), bar = document.getElementById('proLiveTickerBar');
    if (!sec || !bar || !bar.parentNode) return false;
    if (bar.nextElementSibling !== sec) bar.insertAdjacentElement('afterend', sec);
    sec.hidden = false;
    var hub = document.getElementById('dcMainHubSection');
    if (hub && sec.nextElementSibling !== hub) sec.insertAdjacentElement('afterend', hub);
    var hero = document.getElementById('sqHeroBanner'), links = document.getElementById('sqSeoSiteLinks');
    if (hero && links && hero.nextElementSibling !== links) links.insertAdjacentElement('beforebegin', hero);
    tidyTabs();
    return true;
  }

  // 피드 탭 줄: 위 칸들과 폭을 맞추고, 겹치는 숏츠·데이터센터 탭을 숨긴다.
  function tidyTabs(){
    var first = document.querySelector('button.tab-btn[data-tab="feed"]');
    var nav = first && first.closest('nav');
    if (!nav) return;
    var row = first.parentElement;
    // 탭 줄 자체는 다른 스크립트가 폭 100%로 고정하므로, 바깥 nav에 여백을 줘서 위 칸들(80rem)과 맞춘다.
    var pad = 'max(0px, calc((100% - 80rem) / 2))';
    nav.style.setProperty('padding-left', pad, 'important');
    nav.style.setProperty('padding-right', pad, 'important');
    if (row && row !== nav) { row.style.setProperty('padding-left', '12px', 'important'); row.style.setProperty('padding-right', '12px', 'important'); }
    var sb = nav.querySelector('button[data-tab="shorts"]');
    if (sb && sb.textContent !== '숏폼') sb.textContent = '숏폼';
    Array.prototype.forEach.call(nav.querySelectorAll('a,button'), function(b){
      if (b.id === 'sqTopTacticalShortsBtn' || /데이터센터/.test(b.textContent || '')) { b.setAttribute('data-sq-home-hidden', '1'); b.style.setProperty('display', 'none', 'important'); }
    });
  }

  // 이긴 쪽 이름·점수는 밝게, 진 쪽은 흐리게. 무승부는 둘 다 같은 색(진 팀처럼 흐리게 보이지 않게).
  function resultRow(m){
    var h = Number(m.home_score), a = Number(m.away_score);
    var c = function (x, y) { return x > y ? 'w' : (x < y ? 'l' : 'd'); };
    return '<a href="/livescore"><span class="' + c(h, a) + '">' + esc(m.home) + '</span><span class="h2s"><i class="' + c(h, a) + '">' + esc(h) + '</i>:<i class="' + c(a, h) + '">' + esc(a) + '</i></span><span class="' + c(a, h) + '">' + esc(m.away) + '</span></a>';
  }
  function resultLeagueName(m){ return (m.league_full && m.league_full !== '글로벌 축구') ? m.league_full : m.league; }
  function loadResults(){
    Promise.all([
      getJson('/api/datacenter/live-scores?sport=all&league=all&date_offset=0'),
      getJson('/api/datacenter/live-scores?sport=all&league=all&date_offset=-1')
    ]).then(function(ds){
      var seen = {}, list = [];
      ds.forEach(function(d){ (d.matches || []).forEach(function(m){
        if (m.is_sample || m.state !== 'post' || !m.home || !m.away || rank(m.league) === 99 || seen[m.id]) return;
        seen[m.id] = 1; list.push(m);
      }); });
      if (!list.length) return empty('sqHomeV2Results', '최근 끝난 주요 경기가 없어요.');
      // 리그마다 제목을 달고, 국내 리그부터 순서대로(KBO·K리그·KBL·WKBL·V-리그 → 해외). 예전엔 경기 수가 가장 많은
      // 리그 하나만 제목이 있고 나머지(KBL·V-리그까지)는 "다른 리그" 한 덩어리로 묶여 어느 리그인지 안 보였다.
      var by = {};
      list.forEach(function(m){ (by[m.league] = by[m.league] || []).push(m); });
      var h = '', left = 24;
      Object.keys(by).sort(function(x, y){ return rank(x) - rank(y); }).forEach(function(lg){
        if (left <= 0) return;
        var rows = by[lg].slice(0, Math.min(8, left));
        left -= rows.length;
        h += '<div class="h2sub">' + esc(resultLeagueName(rows[0])) + '</div><div class="h2res">' + rows.map(resultRow).join('') + '</div>';
      });
      box('sqHomeV2Results', h);
    }).catch(function(){ empty('sqHomeV2Results', '결과를 지금 불러오지 못했어요.'); });
  }
  // 뉴스: 국내 언론 한국어 기사(구글 뉴스 검색 RSS)를 먼저 보여 주고, 못 받으면 BBC·ESPN 원문으로 대신한다.
  function newsRows(items){
    return items.map(function(n){
      return '<a href="' + esc(n.url || n.link) + '" target="_blank" rel="noopener noreferrer"><span class="h2k">' + esc(n.sport_badge) + ' · ' + esc(n.source) + ' · ' + esc(String(n.published_kst || '').replace(' KST', '')) + '</span><b>' + esc(n.title) + '</b></a>';
    }).join('');
  }
  function setNewsSrc(t){ var el = document.getElementById('sqHomeV2NewsSrc'); if (el) el.textContent = t; }
  function loadOverseasNews(){
    return getJson('/api/lounge/overseas-news').then(function(d){
      var items = (d.items || []).slice(0, 4);
      if (!items.length) return empty('sqHomeV2News', '지금 볼 수 있는 뉴스가 없어요.');
      setNewsSrc('BBC·ESPN 원문');
      box('sqHomeV2News', newsRows(items));
    });
  }
  function loadNews(){
    getJson('/api/lounge/ko-news').then(function(d){
      var items = (d.items || []).slice(0, 4);
      if (!items.length) return loadOverseasNews();
      setNewsSrc('국내 언론');
      box('sqHomeV2News', newsRows(items));
    }).catch(function(){ return loadOverseasNews(); }).catch(function(){ empty('sqHomeV2News', '뉴스를 지금 불러오지 못했어요.'); });
  }
  function loadShorts(){
    getJson('/api/member/auto-shorts-v4655').then(function(d){
      var items = (d.items || []).filter(function(x){ return x.source_type === 'youtube_rss' && x.video_id; }).slice(0, 12);
      if (!items.length) return empty('sqHomeV2Shorts', '지금 볼 수 있는 숏폼이 없어요.');
      box('sqHomeV2Shorts', '<div class="h2shorts">' + items.map(function(x){
        var t = String(x.title || '').replace(/^\[[^\]]*\]\s*/, '').split(' | ')[0];
        return '<a class="h2short" href="' + esc(x.youtube_url) + '" target="_blank" rel="noopener noreferrer"><div class="h2th" style="background-image:url(https://i.ytimg.com/vi/' + encodeURIComponent(x.video_id) + '/hqdefault.jpg)"></div><b>' + esc(t) + '</b><small>' + esc(x.channel_name) + '</small></a>';
      }).join('') + '</div>');
      startShortsRotate();
    }).catch(function(){ empty('sqHomeV2Shorts', '숏폼을 지금 불러오지 못했어요.'); });
  }
  // 숏폼: 화살표로 넘기고, 가만히 두면 6초마다 한 칸씩 넘어간다(마우스를 올리면 멈춤).
  // 목록은 30분마다 새로 받아 온다(서버도 30분마다 공식 채널을 확인한다).
  var shortsTimer = null, shortsHold = false;
  function shortsStep(dir){
    var row = document.querySelector('#sqHomeV2Shorts .h2shorts');
    if (!row || !row.firstElementChild) return;
    var w = row.firstElementChild.getBoundingClientRect().width + 10;
    var max = row.scrollWidth - row.clientWidth - 2;
    if (dir > 0 && row.scrollLeft >= max) row.scrollLeft = 0;
    else if (dir < 0 && row.scrollLeft <= 2) row.scrollLeft = row.scrollWidth;
    else row.scrollBy({left: dir * w});
  }
  function startShortsRotate(){
    var b = document.getElementById('sqHomeV2Shorts');
    if (!b) return;
    if (!b.__sqShortsWired) {
      b.__sqShortsWired = true;
      b.addEventListener('click', function(e){ var t = e.target.closest && e.target.closest('[data-sq-shorts]'); if (t) { e.preventDefault(); shortsStep(Number(t.getAttribute('data-sq-shorts'))); } });
      b.addEventListener('mouseenter', function(){ shortsHold = true; });
      b.addEventListener('mouseleave', function(){ shortsHold = false; });
      b.addEventListener('focusin', function(){ shortsHold = true; });
      b.addEventListener('focusout', function(){ shortsHold = false; });
      setInterval(loadShorts, 30 * 60 * 1000);
    }
    if (shortsTimer) return;
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    shortsTimer = setInterval(function(){ if (!shortsHold && !document.hidden) shortsStep(1); }, 6000);
  }
  function loadSim(){
    getJson('/api/datacenter/season-sim?league=EPL').then(function(d){
      var rows = (d.table || []).slice(0, 5);
      if (!rows.length || d.is_sample) return empty('sqHomeV2Sim', '시즌 시뮬레이션을 지금 불러오지 못했어요.');
      var mx = Math.max.apply(null, rows.map(function(r){ return Number(r.title_prob) || 0; }).concat([1]));
      box('sqHomeV2Sim', '<table><thead><tr><th>EPL 시즌 시뮬레이션</th><th>승점</th><th>우승 확률</th></tr></thead><tbody>' + rows.map(function(r){
        var w = Math.max(1, Math.round((Number(r.title_prob) || 0) / mx * 40));
        return '<tr><td>' + esc(EPL_KO[r.team] || r.team) + '</td><td>' + esc(r.cur_pts) + '</td><td><span class="h2bar" style="width:' + w + 'px"></span>' + esc(r.title_prob) + '%</td></tr>';
      }).join('') + '</tbody></table><p class="h2cap">남은 경기를 Elo로 ' + esc(d.simulations || '') + '번 돌린 결과예요. 경기별 승부 예측은 하지 않아요.</p>');
    }).catch(function(){ empty('sqHomeV2Sim', '시즌 시뮬레이션을 지금 불러오지 못했어요.'); });
  }

  // PC 경기 카드 줄을 휴대폰 전광판처럼 그린다.
  // 어떤 경기를 보여 줄지(종목·날짜·상태·관심 필터, 20초 갱신)는 기존 라이브스코어 코드가 정하고,
  // window.__sqScoreCardsV2 로 넘겨준 목록을 그리기만 한다. 기존 카드 줄은 지우지 않고 숨긴다.
  function sbCrest(u, n){
    var i = esc(String(n || '?').trim().charAt(0));
    if (!u) return '<span class="cr">' + i + '</span>';
    return '<span class="cr"><img src="' + esc(u) + '" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.parentNode.textContent=\'' + i + '\'"></span>';
  }
  function sbScore(hs, as){
    var c = function (a, b) { return a > b ? ' class="w"' : (a < b ? ' class="l"' : ''); };
    return '<span' + c(hs, as) + '>' + hs + '</span>:<span' + c(as, hs) + '>' + as + '</span>';
  }
  function sbHhmm(m){ var r = String(m.match_dt_kst || '').match(/(\d{1,2}:\d{2})\s*$/); return r ? r[1] : ''; }
  function sbCard(e, i){
    var m = e.it, st = m.state, hs = Number(m.home_score) || 0, as = Number(m.away_score) || 0;
    var lg = (m.league_full && m.league_full !== '글로벌 축구') ? m.league_full : m.league;
    var clock;
    if (st === 'in') clock = '<div class="sb-clock live">' + sbScore(hs, as) + '<small>● ' + esc(koClock(m.status_badge, m.sport)) + '</small></div>';
    else if (st === 'post') clock = '<div class="sb-clock done">' + sbScore(hs, as) + '<small>종료</small></div>';
    else clock = '<div class="sb-clock pre">' + esc(m.time_tbd ? '미정' : (sbHhmm(m) || '예정')) + '<small>' + (m.time_tbd ? '시작 시간' : '경기 전') + '</small></div>';
    var ps = String(m.period_scores || '').trim();
    return '<div class="sb' + (st === 'in' ? ' live' : (st === 'post' ? ' done' : '')) + '" data-sb-idx="' + i + '">'
      + '<div class="sb-top"><span>' + (st === 'in' ? '<b class="lv">● LIVE</b> · ' : '') + esc(lg) + '</span>'
      + '<button type="button" class="sb-fav' + (e.fav ? ' on' : '') + '" data-sb-fav="' + i + '" aria-label="관심 경기">' + (e.fav ? '★' : '☆') + '</button></div>'
      + '<div class="sb-face"><div class="sb-side' + (st === 'post' && hs < as ? ' lost' : '') + '">' + sbCrest(m.home_logo, m.home) + '<span class="nm">' + esc(m.home) + '</span></div>'
      + clock
      + '<div class="sb-side' + (st === 'post' && as < hs ? ' lost' : '') + '">' + sbCrest(m.away_logo, m.away) + '<span class="nm">' + esc(m.away) + '</span></div></div>'
      + (ps ? '<div class="sb-foot">' + esc(ps) + '</div>' : '')
      + '</div>';
  }
  var sbList = [], sbSig = '';
  function sbClick(ev){
    var f = ev.target.closest && ev.target.closest('[data-sb-fav]');
    if (f) {
      var fe = sbList[Number(f.getAttribute('data-sb-fav'))];
      ev.preventDefault(); ev.stopPropagation();
      if (fe && typeof window.toggleMatchFavV30 === 'function') window.toggleMatchFavV30(ev, fe.fk);
      return;
    }
    var c = ev.target.closest && ev.target.closest('[data-sb-idx]');
    var ce = c && sbList[Number(c.getAttribute('data-sb-idx'))];
    if (ce && typeof window.__sqOpenMatchV2 === 'function') { ev.preventDefault(); ev.stopPropagation(); window.__sqOpenMatchV2(ce.it); }
  }
  function renderScoreCards(){
    var st = window.__sqScoreCardsV2, track = document.getElementById('dcLiveTickerTrack');
    if (!st || !track || !track.parentNode) return;
    var box = document.getElementById('sqSb');
    if (!box) {
      box = document.createElement('div'); box.id = 'sqSb';
      box.addEventListener('click', sbClick, true);
    }
    // 종목·날짜·필터 줄은 기존 카드 줄 바로 앞에 붙으므로, 새 카드는 기존 카드 줄 바로 뒤에 둔다.
    if (track.nextElementSibling !== box) track.insertAdjacentElement('afterend', box);
    box.style.order = getComputedStyle(track).order;
    if (st.mode !== 'cards') { box.style.display = 'none'; track.removeAttribute('data-sq-sb'); return; }
    track.setAttribute('data-sq-sb', '1');
    box.style.display = '';
    var rank = {in: 0, pre: 1, post: 2};
    var list = (st.items || []).filter(function(e){ return e && e.it && !e.it.is_sample; })
      .map(function(e, i){ return {e: e, i: i}; })
      .sort(function(a, b){ var ra = rank.hasOwnProperty(a.e.it.state) ? rank[a.e.it.state] : 1, rb = rank.hasOwnProperty(b.e.it.state) ? rank[b.e.it.state] : 1; return ra - rb || a.i - b.i; })
      .map(function(x){ return x.e; });
    var sig = list.map(function(e){ var m = e.it; return e.fk + m.state + m.home_score + '-' + m.away_score + m.status_badge + (e.fav ? 1 : 0); }).join('|');
    if (sig === sbSig && box.childElementCount) return;
    sbSig = sig; sbList = list;
    box.innerHTML = list.length ? list.map(sbCard).join('') : '<div class="sb-empty">선택한 조건에 맞는 경기가 없어요. 날짜나 종목을 바꿔 보세요.</div>';
  }
  window.__sqRenderScoreCardsV2 = renderScoreCards;

  // 피드 자동 글 묶기: 회원 글은 그대로 두고, 자동 글은 종류별로 가장 위 1개만 보이게 한다.
  // 나머지는 "이전 ○○ N개 보기"로 접는다. 글은 지우지 않고 숨기기만 한다.
  var foldOpen = {}, foldBusy = false;
  function autoKind(a){
    var head = a.firstElementChild ? (a.firstElementChild.textContent || '') : '';
    var h = a.querySelector('h3'), title = h ? (h.textContent || '').trim() : '';
    var tag = (title.match(/^\[([^\]]{1,20})\]/) || [])[1] || '';
    if (/관심 순위 요약|오늘 경기 요약/.test(head)) return {key: 'interest', label: '오늘 경기 요약', empty: /경기 0개/.test(title)};
    // [오늘 경기] is the same daily series as [출전 기록] (posted on days with no finished game),
    // so it folds under it instead of heading the feed as its own kind for weeks.
    if (/징크 기록봇/.test(head) && tag) { if (tag === '오늘 경기') tag = '출전 기록'; return {key: 'zynk:' + tag, label: tag, empty: false}; }
    return null;
  }
  function foldFeed(){
    var fl = document.getElementById('feedList');
    if (!fl || foldBusy) return;
    foldBusy = true;
    try {
      Array.prototype.slice.call(fl.querySelectorAll(':scope>.sq-fold-row')).forEach(function(r){ r.parentNode.removeChild(r); });
      var groups = {}, order = [];
      Array.prototype.forEach.call(fl.children, function(a){
        if (a.tagName !== 'ARTICLE') return;
        a.removeAttribute('data-sq-fold-hidden'); a.removeAttribute('data-sq-empty-auto');
        var k = autoKind(a);
        if (!k) return;
        if (k.empty) { a.setAttribute('data-sq-empty-auto', '1'); return; }
        if (!groups[k.key]) { groups[k.key] = {label: k.label, first: a, rest: []}; order.push(k.key); }
        else groups[k.key].rest.push(a);
      });
      order.forEach(function(key){
        var g = groups[key];
        if (!g.rest.length) return;
        var open = !!foldOpen[key];
        g.rest.forEach(function(a){ if (!open) a.setAttribute('data-sq-fold-hidden', '1'); });
        var row = document.createElement('div');
        row.className = 'sq-fold-row';
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = open ? (g.label + ' 접기 ▴') : ('이전 ' + g.label + ' ' + g.rest.length + '개 보기 ▾');
        btn.addEventListener('click', function(){ foldOpen[key] = !foldOpen[key]; foldFeed(); });
        row.appendChild(btn);
        var last = open ? g.rest[g.rest.length - 1] : g.first;
        last.insertAdjacentElement('afterend', row);
      });
    } finally {
      setTimeout(function(){ foldBusy = false; }, 0);
    }
  }
  var foldTimer = null;
  function watchFeed(){
    var fl = document.getElementById('feedList');
    if (!fl || fl.__sqFoldWatch) return;
    fl.__sqFoldWatch = true;
    new MutationObserver(function(){
      if (foldBusy) return;
      clearTimeout(foldTimer); foldTimer = setTimeout(foldFeed, 120);
    }).observe(fl, {childList: true});
    foldFeed();
  }

  var tries = 0;
  (function wait(){
    if (place() || ++tries > 60) {
      // 다른 스크립트가 칸을 다시 옮겨도 처음 몇 초 동안 순서를 맞춘다.
      [800, 2000, 4000, 8000].forEach(function(ms){ setTimeout(place, ms); });
      renderScoreCards();
      watchFeed(); [1500, 4000].forEach(function(ms){ setTimeout(watchFeed, ms); });
      setTimeout(function(){ loadResults(); loadNews(); loadShorts(); loadSim(); }, 300);
      return;
    }
    setTimeout(wait, 150);
  })();
})();
</script>
"""


def home_v2_html() -> str:
    return _CSS + _HTML + _JS


def inject_home_v2(html_text: str) -> str:
    """Add the v2 home block once, just before </body>. The script moves it under the live scores."""
    if not html_text or f'id="{HOME_V2_ID}"' in html_text or "</body>" not in html_text:
        return html_text
    i = html_text.rfind("</body>")
    return html_text[:i] + home_v2_html() + "\n" + html_text[i:]
