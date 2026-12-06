"""billnojay.com/about: what SportIQ is, what each section does, where the data comes from.

Search Console (2026-12-06) listed /about/, /About/ and /index.html as 404s: crawlers expected
an about page and an index.html home. /about is now a real page; the old spellings redirect.

Keep every sentence true to the running service: no sign-up (see sportiq_privacy), ESPN and
other public match data, picks/votes as community play, no odds or money. Sister sites follow
the 2026-11-27 roles: ZYNK = records, 경기판 = where/when to watch.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

router = APIRouter(tags=["about"])

PATH = "/about"


def body_html() -> str:
    return (
        "<p>SportIQ(billnojay.com)는 해외 축구·NBA·NHL·NFL과 K리그·KBL·WKBL 같은 국내 리그 경기를 "
        "한국 시간으로 실시간 확인하고, 경기마다 팬들이 승부예측 투표와 응원으로 함께 보는 스포츠 커뮤니티입니다. "
        "회원가입 없이 닉네임만으로 참여할 수 있습니다.</p>"

        "<h2>무엇을 할 수 있나요</h2><ul>"
        '<li><a href="/livescore">라이브스코어</a>: 오늘 열리는 경기의 점수와 진행 상황을 한국 시간 기준으로 보여 줍니다.</li>'
        '<li><a href="/standings">리그 순위표</a>: 리그별 순위, 승점, 득실을 정리하고 팀 페이지에서 최근 경기 결과를 볼 수 있습니다.</li>'
        '<li><a href="/matches">매치 허브</a>: 경기마다 점수, 팬 승부예측 투표 결과, 응원 댓글을 한곳에 모읍니다.</li>'
        '<li><a href="/picks">3줄 퀵 픽</a>: 경기 전에 누가 이길지, 왜 그렇게 보는지 세 줄로 남기고 결과가 나오면 맞았는지 확인합니다.</li>'
        '<li><a href="/leaderboard">리더보드</a>: 남긴 픽이 실제 결과와 얼마나 맞았는지 닉네임별로 모아 보여 줍니다.</li>'
        '<li><a href="/tools">도구</a>: 기대승률 계산기, 시뮬레이터, 포메이션 전술 보드처럼 경기를 보며 써 볼 수 있는 도구입니다.</li>'
        "</ul>"

        "<h2>데이터는 어디서 오나요</h2>"
        "<p>점수와 일정, 순위는 ESPN 등 공개된 경기 정보를 받아 한국어로 정리합니다. 국내 리그는 각 연맹의 공식 기록을 함께 확인합니다. "
        "데이터 제공처의 갱신이 늦거나 경기가 연기되면 화면에 반영되기까지 시간이 걸릴 수 있으니, 공식 기록이 필요할 때는 각 리그 공식 사이트를 확인해 주세요.</p>"

        "<h2>승부예측 투표와 픽에 대해</h2>"
        "<p>투표와 3줄 퀵 픽은 팬들이 경기를 더 재미있게 보기 위한 참여 기능입니다. 금전이 오가지 않으며, 배당이나 베팅 정보를 제공하지 않습니다. "
        "누가 얼마나 맞혔는지는 결과가 나온 뒤 그대로 공개합니다.</p>"

        "<h2>함께 운영하는 사이트</h2><ul>"
        '<li><a href="https://zynktv.com/" rel="noopener">징크티비(zynktv.com)</a>: 경기 일정·결과, 상대전적과 최근 전적 같은 경기 기록을 정리합니다.</li>'
        '<li><a href="https://gyeonggipan.com/" rel="noopener">경기판(gyeonggipan.com)</a>: 어떤 경기를 언제, 어느 공식 중계처에서 볼 수 있는지 안내합니다.</li>'
        "</ul>"

        "<h2>이용 안내와 문의</h2>"
        "<p>글과 댓글은 작성할 때 정한 4자리 PIN으로 직접 지울 수 있습니다. 욕설, 도배, 불법 중계 링크, 광고성 글은 운영 정책에 따라 삭제될 수 있습니다. "
        "제휴나 오류 제보는 홈 하단의 ‘파트너·제휴 문의’ 창구로 보내 주세요. "
        '개인정보를 어떻게 다루는지는 <a href="/privacy">개인정보처리방침</a>에 적어 두었습니다.</p>'
    )


@router.api_route(PATH, methods=["GET", "HEAD"], response_class=HTMLResponse)
def about_page():
    from app.sportiq_seo import _page, _response
    ld = {"@context": "https://schema.org", "@type": "AboutPage", "name": "SportIQ 소개",
          "url": "https://billnojay.com" + PATH, "inLanguage": "ko-KR",
          "about": {"@type": "WebSite", "name": "SportIQ", "url": "https://billnojay.com/"}}
    return _response(_page(PATH, "SportIQ 소개 | 라이브스코어·순위표·승부예측 커뮤니티", "SportIQ(billnojay.com)가 어떤 서비스인지, 라이브스코어·순위표·매치 허브·3줄 퀵 픽을 어떻게 쓰는지, 데이터 출처와 문의 방법을 안내합니다.",
                           "SportIQ 소개", body_html(), ld))


# Old spellings Google found (Search Console 2026-12-06): send them to the real pages.
@router.api_route("/about/", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/About", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/About/", methods=["GET", "HEAD"], include_in_schema=False)
def about_aliases():
    return RedirectResponse(PATH, status_code=301)


@router.api_route("/index.html", methods=["GET", "HEAD"], include_in_schema=False)
def index_html_alias():
    return RedirectResponse("/", status_code=301)
