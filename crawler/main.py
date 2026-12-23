"""
lis-jobs (서울·경기 사서·기록관리 채용 수집기) — 진입점

--validate : sources.yaml 검증 + 요약 (+ jobs.json 뼈대)
--crawl    : 실제 수집 → data/jobs.json
  옵션: --limit N (앞 N개 소스만) · --only <문자열> (id/region/district/이름 부분일치)
        --no-details (상세페이지 진입 생략=마감일 미추출, 빠름)
        --only 기록관리 = 기록관리 탭(crawler/records, 옛 archivescrawler)만 수집
        ※ --limit/--only 부분수집은 jobs.partial.json 에만 쓴다(사이트용 jobs.json 보호).
          정말 덮어쓰려면 --write 를 함께.
  --explain <파일> : 직접 수집 소스의 후보마다 수집·제외 이유를 JSON 으로 남긴다(점검용).
          이때도 결과는 jobs.partial.json 에만 쓴다(사이트용 jobs.json 은 NAS 소관).
"""
import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    import yaml
except ImportError:
    sys.exit("pyyaml 필요: pip install -r requirements.txt")

from . import fetch as fetchmod
from . import parsers
from . import classify
from . import dedup
from . import records
from . import attach

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "sources.yaml"
OUT = ROOT / "docs" / "data" / "jobs.json"   # GitHub Pages(/docs)에서 바로 서빙
# --limit/--only 로 일부만 돌린 결과가 가는 곳. 사이트가 읽는 jobs.json 을 반쪽짜리로
# 덮어써서 나머지 도서관 공고가 통째로 사라지는 사고를 막는다(docs/ 밖 = 배포 안 됨).
PARTIAL_OUT = ROOT / "jobs.partial.json"

REQUIRED = ("id", "region", "district", "name", "parser", "engine", "url")
VALID_REGIONS = {"서울", "경기", "사서교사"}
KST = timezone(timedelta(hours=9))
MAX_CANDS = 30          # 소스당 후보 상한
DETAIL_CAP = 15         # 소스당 상세페이지(마감일) 진입 상한 — 속도 보호.
                        # 8이던 시절 12개 소스가 상한에 걸려 마감일 미확인 공고가
                        # 34건 중 10건이었다(안전만료로 조용히 사라지는 주범).
MAX_PAGES = 3           # 소스당 목록 페이지 상한(1쪽만 보면 2쪽으로 밀린 모집중 공고가 사라짐)
PAGE_LOOKBACK_DAYS = 60 # 이 쪽의 가장 오래된 글이 이보다 오래됐으면 다음 쪽은 볼 필요 없음
# 전체 수집 시간 상한(분). 사이트 다수가 동시에 먹통이면 소스당 최대 1분(httpx 2회+playwright)까지
# 늘어질 수 있어 안전장치를 둔다. 초과하면 남은 소스는 '수집 실패'로 처리 →
# 이전 목록을 그대로 재사용하고 사이트에 배너가 뜨므로 공고가 사라지지는 않는다.
MAX_RUNTIME_MIN = 45
BODY_CAP = 5          # 소스당 '제목에 직무 없는 공채' 본문 확인 상한
ATTACH_CAP = 4        # 소스당 첨부·접수 페이지·그림에서 마감일 찾기 상한(전체 상한은 attach.RUN_BUDGET)
# 도서관 외 업무도 뽑는 '모기관' 게시판(→ 도서관/사서 키워드 필수)
PARENT_HINTS = ("문화재단", "시설", "공단", "문화원", "진흥원", "시청", "구청", "군청")


def load():
    with open(SOURCES, encoding="utf-8") as f:
        return yaml.safe_load(f)


def validate(cfg):
    errors, seen = [], set()
    parsers_def = set((cfg.get("parsers") or {}).keys())
    for i, s in enumerate(cfg.get("sources") or []):
        where = s.get("id", f"[index {i}]")
        for key in REQUIRED:
            if not s.get(key):
                errors.append(f"{where}: 필수 필드 누락 '{key}'")
        if s.get("id") in seen:
            errors.append(f"{where}: 중복 id")
        seen.add(s.get("id"))
        if s.get("region") not in VALID_REGIONS:
            errors.append(f"{where}: region '{s.get('region')}' 잘못됨")
        if s.get("parser") and s["parser"] not in parsers_def:
            errors.append(f"{where}: parser '{s['parser']}' 미정의")
        if s.get("engine") not in ("httpx", "playwright"):
            errors.append(f"{where}: engine 은 httpx|playwright")
    return errors


def summarize(cfg):
    src = cfg.get("sources") or []
    print(f"\n총 소스: {len(src)}개")
    for label, key in (("지역", "region"), ("파서", "parser"), ("엔진", "engine")):
        c = Counter(s.get(key) for s in src)
        print(f"  {label:4} " + " · ".join(f"{k}:{v}" for k, v in c.most_common()))


def _now():
    return datetime.now(KST)


# ── 수집 로그 보존(2026-11-26). 화면에 찍히는 내용을 그대로 모아 jobs.json 의 meta.log 에 넣는다.
# jobs.json 은 NAS 가 매일 GitHub 에 올리므로 날짜별 로그가 저장소 이력에 자동으로 쌓이고,
# 이 PC 에서는 그 이력을 꺼내 날짜별 파일로 풀면 된다(NAS 작업 설정은 그대로 둠).
LOG_MAX_CHARS = 60000   # 사이트가 읽는 파일이라 상한(평소 하루 로그는 이보다 훨씬 작음)


class _Tee:
    """print 출력을 원래 화면에도 내보내면서 사본을 모은다."""
    def __init__(self, orig):
        self.orig, self.buf = orig, []

    def write(self, s):
        self.buf.append(s)
        return self.orig.write(s)

    def flush(self):
        self.orig.flush()

    def text(self):
        t = "".join(self.buf)
        return t if len(t) <= LOG_MAX_CHARS else "…(앞부분 생략)\n" + t[-LOG_MAX_CHARS:]


def _needs_library_kw(s):
    """도서관/사서 키워드 필수 여부. (URL 도메인 기준 = 이름 오탐 방지)
    - 도서관 자체 도메인(host에 lib/library) 또는 교육청 sen, scope:library → 전수 수집(False)
    - 그 외(시청/군청/구청 게시판, 문화재단, 공단, 사람인, 사서교사 포털) → 키워드 필수(True)
    """
    scope = s.get("scope")
    if scope == "library":
        return False
    if scope == "mixed":
        return True
    if s["parser"] == "sen":
        return False
    host = (urlparse(s["url"]).hostname or "").lower()
    if "library" in host or "lib" in host:
        return False
    return True


def _warn_portal_only(uniq, sources, health):
    """포털(사람인·잡코리아·클린아이…)에만 있고 그 기관의 직접 수집 소스는 0건인 공고 → 경고.
    직접 소스가 주소 변경·형식 변경으로 조용히 0건이 돼도(화성·부천·안산 24일 연속 0건, 2026-12-20)
    포털 덕에 화면엔 공고가 보여서 아무도 모르고 지나갔다 — 그 사각지대를 로그에 드러낸다."""
    zero = {sid for sid, st, _msg in health if st == "ZERO"}
    stems = []
    for s in sources:
        if s["id"] not in zero:
            continue
        stem = re.sub(r"\(.*?\)|\s", "", s["name"])
        stem = re.sub(r"(?:직원채용|채용공고|통합포털|통합|직영|청)$", "", stem)
        if len(stem) >= 4:
            stems.append((stem, s))
    for j in uniq:
        if j.get("region") == records.REGION or not str(j.get("source", "")).startswith("통합포털"):
            continue
        if any(not str(a.get("source", "")).startswith("통합포털") for a in (j.get("aliases") or [])):
            continue
        t = re.sub(r"\s", "", j.get("title", ""))
        corp = re.match(r"\[([^\]]+)\]", t)          # 잡코리아 '[회사명] 제목' — 올린 곳이 따로 있음
        for stem, s in stems:
            if stem not in t or (corp and stem not in corp.group(1)):
                continue
            if s["district"] != j.get("district") and "전역·통합" not in (s["district"], j.get("district")):
                continue
            print(f"  ⚠ 직접 수집 누락 의심: {s['name']} — 포털에만 있는 공고 「{j['title'][:40]}」")
            health.append((s["id"], "MISSED", f"포털에만 있음: {j['title'][:50]}"))
            break


def _worth_next_page(html):
    """이 목록 쪽의 가장 오래된 글이 아직 '모집 중일 수 있는' 기간 안이면 다음 쪽도 본다.
    이미 몇 달 전 글까지 내려간 쪽이면 다음 쪽엔 유효 공고가 없으므로 그만 본다(요청 절약).
    날짜를 하나도 못 읽으면 판단 불가 → 한 쪽 더 본다(공고 유실 방지 쪽으로)."""
    dates = sorted(parsers.listing_dates(html))
    if not dates:
        return True
    # 맨 위 고정공지(성북 '채용관련 일반 자격기준' 2021년 등)가 섞여 있어 최솟값을 쓰면
    # 매일 갱신되는 게시판도 '몇 년치'로 오인된다 → 표시된 고정공지는 listing_dates가 이미 빼고,
    # 표시 없는 고정공지 대비로 오래된 쪽 1/4을 한 번 더 버림
    oldest = dates[len(dates) // 4]
    cutoff = (_now().date() - timedelta(days=PAGE_LOOKBACK_DAYS)).isoformat()
    return oldest >= cutoff


def _mk_id(source_id, url):
    return source_id + "::" + hashlib.md5(url.encode("utf-8")).hexdigest()[:10]


def _expand_url(url):
    """소스 URL의 날짜 자리표시자 치환.
    교육청(sen) 검색 게시판은 URL에 검색기간이 들어가는데, 이게 고정 날짜로 박혀 있으면
    그 날짜 이후 올라온 공고가 검색 결과에서 통째로 빠진다(매일 조금씩 눈이 머는 버그).
      {today}    = 오늘(KST)      {year_ago} = 1년 전"""
    if "{" not in url:
        return url
    today = _now().date()
    return (url.replace("{today}", today.isoformat())
               .replace("{year_ago}", (today - timedelta(days=365)).isoformat()))


def fail_streaks(fail_by_id, prev_streak, prev_fail_names):
    """오늘 실패한 소스(id → 이름)마다 연속 실패 횟수. 어제 기록(meta.fail_streak)에 1을 더한다.
    그 기록이 생기기 전 목록(첫날)은 어제 실패 이름(meta.failures)에 있으면 어제 1회로 본다.
    오늘 성공한 소스는 기록에서 빠진다(= 0회로 돌아감)."""
    return {fid: (prev_streak.get(fid) or (1 if name in prev_fail_names else 0)) + 1
            for fid, name in fail_by_id.items()}


def crawl(cfg, limit=None, only=None, details=True, out=OUT, explain=None):
    settings = cfg["settings"]
    sources = cfg["sources"]
    # 기록관리 탭은 전체 수집 때, 또는 --only 기록관리 로 그것만 돌릴 때 수집한다
    do_records = not limit and (not only or only == records.REGION)
    if only == records.REGION:
        sources = []
    elif only:
        sources = [s for s in sources if only in s["id"] or only in s["region"]
                   or only in s["district"] or only in s["name"]]
    if limit:
        sources = sources[:limit]

    # 예의 크롤링 — sources.yaml 의 delay_seconds 를 그대로 지킨다.
    # (집 IP로 도는 크롤러라 과다요청으로 차단되면 크롤러뿐 아니라 가정 접속까지 막힘)
    delay = settings.get("request", {}).get("delay_seconds", 2)
    started = time.monotonic()
    jobs, health, results = [], [], 0

    # 직전 수집분 로드(수집 실패 시 재사용 · isNew 비교용)
    prev_jobs, prev_seen = [], {}
    prev_streak, prev_fail_names = {}, set()   # 직전까지 연속 실패 횟수(소스 id → 회) · 직전 실패 이름
    if OUT.exists():
        try:
            _prev = json.load(open(OUT, encoding="utf-8-sig"))
            prev_jobs = _prev.get("jobs", [])
            # 최근 45일 동안 본 공고 기록(탭묶음:URL해시 → 처음 본 날) — 하루 빠졌다 다시 나와도 NEW·첫날 유지
            prev_seen = (_prev.get("meta") or {}).get("seen") or {}
            prev_streak = (_prev.get("meta") or {}).get("fail_streak") or {}
            prev_fail_names = set((_prev.get("meta") or {}).get("failures") or [])
        except Exception:
            pass
    explain_rows = [] if explain else None   # --explain: 후보마다 수집·제외 이유
    # 비교는 모두 '정규 URL'(목록·검색 문맥 파라미터 제거) 기준 —
    # 게시판이 링크에 붙이는 문맥값이 바뀌어도 같은 공고로 인식된다(광명 bvLib 사례).
    prev_by_sid = {}
    # isNew 비교는 탭 묶음별로 — 도서관 탭에 있던 사람인 공고가 기록관리 탭에 처음 들어오면 NEW 여야 한다
    # 대표 링크뿐 아니라 병합된 다른 출처 링크(aliases)까지 본다 — 같은 공고의 대표 출처가
    # 날마다 바뀌면(사람인↔잡코리아) 어제 본 공고가 NEW로 다시 뜨던 결함(2026-12-20)
    def _urls(j):
        return [j.get("url") or ""] + [a.get("url") or "" for a in (j.get("aliases") or [])]

    def _hkey(group, canon):
        return group + ":" + hashlib.md5(canon.encode("utf-8")).hexdigest()[:10]

    prev_urls = {parsers.canon_url(u) for j in prev_jobs
                 if j.get("region") != records.REGION for u in _urls(j)}
    prev_rec_urls = {parsers.canon_url(u) for j in prev_jobs
                     if j.get("region") == records.REGION for u in _urls(j)}
    for j in prev_jobs:
        prev_by_sid.setdefault(j.get("sid"), []).append(j)
    # 게시일을 못 얻은 공고의 안전만료 기준일 = '처음 수집한 날'.
    # (firstSeen 없던 시절 데이터는 scrapedAt으로 보정)
    def _tkey(group, j):
        t = re.sub(r"\[[^\]]{1,20}\]", "", j.get("title") or "")
        t = "".join(ch for ch in t if ch.isalnum())
        return group + "T:" + hashlib.md5((t + "|" + (j.get("deadline") or "")).encode("utf-8")).hexdigest()[:10]

    def _tkey0(group, j):
        """제목만의 열쇠 — 한 포털은 마감일이 있고 다른 포털은 없어도 같은 공고로 보도록(CJ 메타데이터 공고:
        사람인판 마감 없음·잡코리아판 2027-02-06 → 제목+마감일 열쇠가 달라 날마다 NEW, 2026-12-20).
        짧고 흔한 제목('기간제 근로자 채용 공고')은 다른 공고와 겹치므로 15자 이상일 때만."""
        t = re.sub(r"\[[^\]]{1,20}\]", "", j.get("title") or "")
        t = "".join(ch for ch in t if ch.isalnum())
        if len(t) < 15:
            return None
        return group + "T0:" + hashlib.md5(t.encode("utf-8")).hexdigest()[:10]

    # 같은 공고가 날마다 다른 포털 링크로 대표되면(사람인↔잡코리아) 링크로는 못 알아본다 → 제목+마감일로도 본다
    prev_tkeys = {_tkey("R" if j.get("region") == records.REGION else "L", j) for j in prev_jobs}
    prev_tkeys0 = {_tkey0("R" if j.get("region") == records.REGION else "L", j) for j in prev_jobs} - {None}
    prev_first = {}
    for j in prev_jobs:
        f = j.get("firstSeen") or (j.get("scrapedAt") or "")[:10]
        for u in _urls(j):
            c = parsers.canon_url(u)
            if f and (c not in prev_first or f < prev_first[c]):
                prev_first[c] = f
    today_str = _now().date().isoformat()

    def _first_seen(canon):
        got = [d for d in (prev_first.get(canon), prev_seen.get(_hkey("L", canon)),
                           prev_seen.get(_hkey("R", canon))) if d]
        return min(got) if got else today_str

    def _live(j):   # 만료 안 된(아직 유효한) 공고인지
        dl = j.get("deadline")
        if classify.is_expired(dl):
            return False
        if dl is None and classify.is_safety_expired(j.get("posted") or j.get("firstSeen"), settings):
            return False
        return True

    failures = []   # [{"id","name","reason"}] — fetch=접속실패 · empty=구조변경 의심
    # 사각지대 진단: 후보 0건인데 목록엔 진짜 공고 행이 보이는 소스.
    # (기존 '구조변경 의심'은 직전에 유효 공고가 있던 소스만 잡아서, 한 번도 못 잡아본
    #  소스는 영원히 조용히 0건이었다 — 군포·송파·노원·금천·성동이 그 사각지대였다.)
    unreadable = []
    capped = []     # 상세 진입 상한(DETAIL_CAP)에 걸린 소스 — 마감일 미확인 공고 발생 가능
    dropped = []    # 어제는 유효 공고가 있었는데 오늘 0건이 된 소스 — 조용한 유실 조기경보

    # 접속 실패한 소스는 한 바퀴 끝에 한 번 더 시도한다 — 하루 0-2곳씩 돌아가며 나던 일시 실패
    # (수원시청 시간초과 12-20, 성남·포천 12-19, 사람인 12-18 …)가 다음 날까지 '수집 실패'로 남지 않게.
    work = list(sources)
    retried = set()
    # 한 바퀴 끝의 재시도는 기다리는 시간을 두 배로 — 11-27~12-20 실패 11건 중 9건이 '응답 시간 초과'였고
    # 모두 다음 날엔 정상이었다(느린 시간대의 일시 지연).
    retry_timeout = settings.get("request", {}).get("timeout_seconds", 20) * 2
    attach.reset_budget()
    cand_urls_today = set()   # 오늘 어느 소스에서든 후보로 본 공고(걸러진 것 포함) — 포털 유지 판단용
    for i, s in enumerate(work):
        # 시간 상한 초과: 남은 소스는 손대지 않고 '수집 실패'로 넘겨 이전 목록을 재사용시킨다
        # (중간에 그냥 끊으면 남은 도서관들의 공고가 그날 통째로 사라짐)
        if time.monotonic() - started > MAX_RUNTIME_MIN * 60:
            for rest in work[i:]:
                failures.append({"id": rest["id"], "name": rest["name"], "reason": "timeout"})
                health.append((rest["id"], "SKIPPED", f"시간상한 {MAX_RUNTIME_MIN}분 초과 — 이전 목록 재사용"))
            print(f"\n⏱ 시간상한 {MAX_RUNTIME_MIN}분 초과 — 남은 {len(work) - i}곳은 이전 목록으로 대체")
            break

        tag = f"[{s['region']}/{s['district']}] {s['name']}"
        src_url = _expand_url(s["url"])   # 검색기간 등 날짜 자리표시자를 오늘 기준으로
        try:
            html = fetchmod.fetch(src_url, s["engine"], settings,
                                  timeout=retry_timeout if s["id"] in retried else None)
        except Exception as e:
            if s["id"] not in retried:
                retried.add(s["id"])
                work.append(s)          # 한 바퀴 끝에 한 번 더(실패 기록은 재시도도 실패할 때만)
                print(f"  ↻ {tag}: fetch 실패 — 끝에 한 번 더 시도 ({str(e)[:40]})")
                continue
            health.append((s["id"], "FETCH_FAIL", str(e)[:70]))
            failures.append({"id": s["id"], "name": s["name"], "reason": "fetch"})
            print(f"  ✗ {tag}: fetch 실패 ({str(e)[:50]})")
            continue

        is_saramin = s["parser"] == "saramin"

        api = s.get("api")   # JSON 목록 API 소스(화면에 링크가 없는 Vue 게시판)

        def _parse(page_html, page_url):
            if is_saramin:   # 사람인 전용: 지역·마감일(D-day)을 목록에서 정확히 추출, 서울·경기만
                return parsers.extract_saramin(page_html, page_url, _now().date())
            if api:
                return parsers.extract_json_listings(page_html, api)
            return parsers.extract_listings(page_html, page_url)

        cands = _parse(html, src_url)
        # httpx가 JS 목록보드(bbsPostList 등)의 행을 못 읽어 0건이면 playwright로 재렌더 후 재시도
        if not cands and not is_saramin and s["engine"] == "httpx" \
                and parsers._detect_bbspost_detail(html):
            try:
                html = fetchmod.fetch(src_url, "playwright", settings)
                cands = _parse(html, src_url)
            except Exception:
                pass

        # 2쪽 이후: 한 쪽 건수가 적은 게시판은 아직 모집 중인 공고가 다음 쪽으로 밀린다.
        # 이 쪽이 이미 오래된 글까지 내려갔거나 새 후보가 안 나오면 즉시 중단(요청 절약).
        seen_cand = {c["url"] for c in cands}
        pages_used, page_urls = 1, {src_url}
        list_html0 = html   # 첫 쪽 — 본문 확인은 이것과 비교(쪽 넘김 뒤 html 은 마지막 쪽)
        last_sig = tuple(sorted(parsers.listing_dates(html)))
        max_pages = s.get("pages", MAX_PAGES)
        while (len(cands) < MAX_CANDS and pages_used < max_pages
               and _worth_next_page(html)):
            nxt = (parsers.api_next_page(src_url, api, pages_used + 1) if api
                   else parsers.next_page_url(html, src_url, pages_used + 1))
            if not nxt or nxt in page_urls:
                break
            page_urls.add(nxt)
            time.sleep(delay)
            try:
                html = fetchmod.fetch(nxt, s["engine"], settings)
            except Exception:
                break
            pages_used += 1
            fresh = [c for c in _parse(html, nxt) if c["url"] not in seen_cand]
            # 같은 쪽이 다시 온 경우만 멈춘다. 일반 공지 게시판은 채용 글이 하나도 없는 쪽이 끼어 있어
            # '새 후보 없음'에서 멈추면 그 뒤 쪽의 공고를 놓친다(광주시립도서관 2026-12-20 시험 수집).
            sig = tuple(sorted(parsers.listing_dates(html)))
            if not fresh and sig == last_sig:
                break
            last_sig = sig
            seen_cand.update(c["url"] for c in fresh)
            cands += fresh
        # 목록 화면 자신을 가리키는 링크(분류 탭 등)는 공고가 아니다
        cands = [c for c in cands if not parsers.is_self_link(c["url"], page_urls)][:MAX_CANDS]
        cand_urls_today.update(parsers.canon_url(c["url"]) for c in cands)
        kept = 0
        details_used = 0
        body_used = 0       # 제목에 직무가 없는 기관 공채의 본문 확인(상세 상한과 따로)
        attach_used = 0     # 첨부·외부 접수 페이지·그림 판독(상세 상한과 따로)
        expired_urls = set()  # 오늘 마감일을 확인해 뺀 공고 — 어제 있던 공고가 빠진 이유가 설명됨
        # 후보가 빠진 이유별 수. 예전 로그는 '0건 (후보 19)'만 찍어서 '공고가 없음'인지 '놓침'인지를
        # 로그만으로는 알 수 없었다(2026-12-23) → 이유를 세어 그 줄에 붙인다.
        drops = Counter()

        def _why(c, reason, dl=None, opened=False):
            if reason != "수집":
                drops[reason] += 1
            if explain_rows is not None:
                explain_rows.append({"sid": s["id"], "source": s["name"], "engine": s["engine"],
                                     "why": reason, "title": c.get("title"), "url": c.get("url"),
                                     "posted": c.get("posted"), "deadline": dl, "opened": opened})

        for c in cands:
            # 목록이 말줄임(…)으로 자른 제목은 상세에서 전체 제목을 먼저 회수한다 —
            # 결과공고 판정어('합격자')가 잘려 나가면 필터를 빠져나간다(광명 '서류전형 합…').
            # 잘린 제목만으로 이미 결과공고면 열지 않는다(상세 진입 상한을 아낌)
            dhtml = None
            pre_dl = pre_start = None   # 본문 확인 때 첨부에서 이미 읽은 마감·시작
            if parsers.is_truncated(c["title"]) and details and not is_saramin and not api \
                    and details_used < DETAIL_CAP \
                    and not classify.is_result_post(c["title"], settings):
                try:
                    dhtml = fetchmod.fetch(c["url"], s["engine"], settings)
                    c["title"] = parsers.full_title_from_detail(dhtml, c["title"]) or c["title"]
                except Exception:
                    pass
                details_used += 1
                time.sleep(delay)
            title = c["title"]
            if classify.is_result_post(title, settings):
                results += 1
                _why(c, "결과글")
                continue
            # 제목 연도가 재작년 이전이면 옛 글(게시판 상단 고정·검색 결과에 남은 2020년 공고 등)
            ty = parsers.title_year(title)
            if ty and ty < _now().year - 1:
                _why(c, "옛 연도")
                continue
            # 사람인 '도서관사서' 분류에 섞여 오는 학원·영업 공고 — 잡코리아와 같은 배제어(2026-12-20)
            if is_saramin and parsers.portal_lib_excluded(title):
                _why(c, "포털 배제어")
                continue
            if _needs_library_kw(s) and not (
                classify.is_library_relevant(title, settings) or "사서" in title or "도서관" in title):
                # 사람인 '도서관사서' 분류 공고는 제목에 없어도 한 번 더 본다(2026-11-26):
                # 제목의 '문헌정보·도서정보' 또는 본문의 사서 자리(영등포문화재단 22명 공고)
                if not is_saramin:
                    # 문화재단·공단의 '직원 채용 공고'는 제목에 직무가 없다(서초문화재단 개관시간연장사서 9명을
                    # 24일 내내 놓침, 2026-12-20) → 이런 제목만 상세를 열어 본문의 사서·도서관 자리를 확인.
                    # 어제 목록에 있던 글(이미 사서 자리를 확인한 공고)은 상한과 관계없이 다시 본다 — 새 글이 쌓여
                    # 상한에 밀리면 마감 전인데도 사이트에서 조용히 빠지기 때문(2026-12-23).
                    listed = parsers.canon_url(c["url"]) in prev_urls
                    if not (details and not api and (body_used < BODY_CAP or listed)
                            and parsers.GENERIC_JOB_TITLE_RE.search(title)):
                        _why(c, "본문 확인 상한" if (details and not api and parsers.GENERIC_JOB_TITLE_RE.search(title))
                             else "도서관 무관")
                        continue
                    if not listed:
                        body_used += 1
                    try:
                        time.sleep(delay)
                        dhtml = fetchmod.fetch(c["url"], s["engine"], settings)
                    except Exception:
                        _why(c, "본문 열기 실패")
                        continue
                    if not parsers.body_has_library_job(dhtml, list_html0):
                        # 본문이 공고문 첨부·그림뿐이면 그것까지 읽어 사서·도서관 자리를 확인한다
                        # (서초문화재단 '직원 채용 공고' — 공고문이 그림 7장이라 24일 내내 못 잡고 '직접 수집 누락' 경고만, 2026-12-20).
                        # 안전만료가 지난 옛 글은 어차피 빠지므로 읽지 않는다.
                        lib_hit = False
                        old = classify.is_safety_expired(c["posted"] or _first_seen(parsers.canon_url(c["url"])), settings)
                        if not old:
                            try:
                                lib_hit, pre_dl, pre_start = attach.library_job_in_files(
                                    dhtml, c["url"], settings, c["posted"])
                            except Exception:
                                lib_hit = False
                        if not lib_hit:
                            dhtml = None
                            # 옛 글은 본문만 보고 첨부·그림은 안 읽었다는 것을 이유에 남긴다(점검 때 오해 방지, 2026-12-23)
                            _why(c, "본문에 사서 자리 없음(옛 글)" if old else "본문에 사서 자리 없음", opened=True)
                            continue
                        print(f"    ▸ 첨부·그림에서 사서·도서관 자리 확인: {title[:40]}")
                elif not any(k in title for k in parsers.SARAMIN_LIB_TITLE_WORDS):
                    body_url = parsers.saramin_detail_url(c["url"])
                    if not (details and body_url and details_used < DETAIL_CAP):
                        _why(c, "본문 확인 상한" if (details and body_url) else "도서관 무관")
                        continue
                    details_used += 1
                    try:
                        time.sleep(delay)
                        if not parsers.saramin_body_has_librarian(
                                fetchmod.fetch(body_url, "httpx", settings)):
                            _why(c, "본문에 사서 자리 없음")
                            continue
                    except Exception:
                        _why(c, "본문 열기 실패")
                        continue

            deadline = c.get("deadline")   # 사람인은 D-day에서 이미 확보
            # ── 상세 진입 '전에' 제목만으로 확정되는 만료를 먼저 걸러낸다.
            # 예전엔 상세를 먼저 열어보고 나서 만료 판정을 해서, 이미 끝난 공고가
            # 상세 진입 상한(DETAIL_CAP)을 다 써버리고 정작 살아있는 공고는
            # 마감일을 못 읽은 채 안전만료로 조용히 사라졌다.
            appoint = parsers.appointment_date_from_title(title)
            if appoint and classify.is_expired(appoint):
                _why(c, "임용일 지남", dl=appoint)
                continue   # 임용일이 지남 = 접수는 확실히 종료
            title_dl = parsers.deadline_from_title(title, c["posted"], _now().year)
            if deadline is None and classify.is_expired(title_dl):
                _why(c, "마감 지남(제목)", dl=title_dl, opened=dhtml is not None)
                continue   # 제목에 박힌 마감일이 이미 지남

            open_start = None
            # API 소스의 상세 화면은 Vue 껍데기라 httpx로 열어도 본문이 없다 → 상세 진입 생략
            if deadline is None and details and not is_saramin and not api \
                    and (dhtml is not None or details_used < DETAIL_CAP):
                fresh = dhtml is None   # 제목 회수 때 이미 열었으면 재사용
                try:
                    if fresh:
                        dhtml = fetchmod.fetch(c["url"], s["engine"], settings)
                    deadline = parsers.extract_deadline(dhtml)
                    open_start = parsers.extract_apply_start(dhtml)
                    if c["posted"] is None:   # 목록에서 게시일 못 얻었으면 상세에서 보조
                        c["posted"] = parsers.extract_posted(dhtml)
                except Exception:
                    pass
                if fresh:
                    details_used += 1
                    time.sleep(delay)

            # 본문에도 제목에도 마감일이 없으면 첨부(hwpx·hwp·pdf·그림)와 본문에 걸린 외부 접수 페이지에서 찾는다.
            # 공고문을 첨부로만 올리는 곳(중랑 hwpx·고덕 hwp·구로·아현 그림·종로문화재단 인크루트)은
            # 마감일 없이 안전만료까지 남아, 이미 마감된 공고가 열린 공고로 보였다(2026-12-20).
            if deadline is None and pre_dl:
                deadline, open_start = pre_dl, open_start or pre_start
                print(f"    ▸ 마감일 {pre_dl} ← 사서 자리 확인 때 읽은 첨부·그림: {title[:40]}")
            # 목록을 데이터(API)로 받는 소스는 상세를 열지 않으므로(중랑문화재단) 여기서 브라우저로 연다.
            # 게시 뒤 안전만료 기간이 이미 지난 옛 글은 어차피 빠지므로 판독하지 않는다(시간 보호).
            if deadline is None and title_dl is None and details and not is_saramin \
                    and (dhtml is not None or api) and attach_used < ATTACH_CAP \
                    and not classify.is_safety_expired(
                        c["posted"] or _first_seen(parsers.canon_url(c["url"])), settings):
                attach_used += 1
                try:
                    a_dl, a_start, a_how = attach.find_deadline(dhtml or "", c["url"], title, s["engine"],
                                                                settings, c["posted"])
                except Exception:
                    a_dl = a_start = a_how = None
                if a_dl:
                    deadline, open_start = a_dl, open_start or a_start
                    print(f"    ▸ 마감일 {a_dl} ← {a_how}: {title[:40]}")

            # 상세에서 마감일을 못 읽었으면 제목에 박힌 마감일('~8/28까지', '(~8.17)')로 보조 판정
            if deadline is None:
                deadline = title_dl

            if classify.is_expired(deadline):
                expired_urls.add(parsers.canon_url(c["url"]))
                _why(c, "마감 지남", dl=deadline, opened=dhtml is not None)
                continue
            # 게시일이 없으면 '처음 수집한 날'을 안전만료 기준으로 —
            # 날짜가 하나도 없는 항목이 목록에 영구히 남는 것 방지(오수집·재게시 잔류 차단)
            canon = parsers.canon_url(c["url"])
            first_seen = _first_seen(canon)
            if deadline is None and classify.is_safety_expired(c["posted"] or first_seen, settings):
                _why(c, "안전만료(마감일 모름)", opened=dhtml is not None)
                continue

            # 접수 시작일이 미래면 '접수예정'
            job_status = "upcoming" if (open_start and open_start > _now().date().isoformat()) else "open"

            # 표시용 제목 정제: 접수방식(이메일접수) 및 마감일자/기간 제거 (마감일 메타데이터 추출 후 적용)
            disp_title = parsers.clean_display_title(title)

            job_region = c.get("region", s["region"])
            job_district = c.get("district", s["district"])
            if job_region in ("서울", "경기") and job_district == job_region:
                job_district = "전역·통합"

            jobs.append({
                "id": _mk_id(s["id"], canon),
                "sid": s["id"],
                "region": job_region, "district": job_district,
                "source": s["name"], "title": disp_title,
                "jobType": classify.tag_jobtype(title, settings),
                "posted": c["posted"], "deadline": deadline, "url": c["url"],
                "firstSeen": first_seen, "status": job_status,
                "scrapedAt": _now().isoformat(timespec="seconds"),
            })
            kept += 1
            _why(c, "수집", dl=deadline, opened=dhtml is not None)

        status = "OK" if kept else "ZERO"
        # 상세 진입 상한에 걸린 소스 = 마감일을 못 읽은 공고가 생겼을 수 있다.
        # (마감일 None 은 게시 N일 뒤 안전만료로 조용히 사라지므로 유실의 주범)
        if details_used >= DETAIL_CAP:
            capped.append({"id": s["id"], "name": s["name"], "cands": len(cands)})
            health.append((s["id"], "DETAIL_CAP",
                           f"상세 진입 {DETAIL_CAP}건 상한 도달 — 나머지는 마감일 미확인"))
        why_txt = "·".join(f"{k} {v}" for k, v in drops.most_common())
        health.append((s["id"], status, f"cands={len(cands)} kept={kept} pages={pages_used}"
                       + (f" — {why_txt}" if why_txt and not kept else "")))
        print(f"  {'✓' if kept else '·'} {tag}: {kept}건"
              + (f" (후보 {len(cands)}" + (f" — {why_txt}" if why_txt else "") + ")" if not kept and cands else ""))
        # '공고 없음'인가 '못 읽음'인가 — 목록에 보이는 공고 행 수와 후보 수를 비교한다.
        # 0건만 보면 '절반 넘게 못 읽는' 부분 실패(의정부·안성 등)를 놓치므로 비율로 본다.
        # 도서관 키워드가 필수인 소스(시청 통합 게시판 등)는 도서관 공고 행만 세어 비교한다
        lib_kw = (tuple(settings.get("keywords_include", [])) + ("사서", "도서관")
                  if _needs_library_kw(s) else None)
        # 결과공고 행(합격자 발표 등)은 우리가 일부러 안 가져가는 행이라 '못 읽음' 근거가 아니다
        # (성남시청 12-08·12-18: 4행 중 3행이 '최종 합격자 공고'인데 파서 점검 경보가 떴다)
        rows = [r for r in parsers.suspect_rows(html, lib_kw)
                if not classify.is_result_post(r, settings)]
        if rows and len(cands) * 2 < len(rows):
            unreadable.append({"id": s["id"], "name": s["name"],
                               "cands": len(cands), "rows": len(rows), "samples": rows[:3]})
            health.append((s["id"], "UNREADABLE",
                           f"목록엔 공고 행 {len(rows)}개인데 후보 {len(cands)}개 — 파서 점검 필요"))
            print(f"    ⚠ 목록엔 공고 {len(rows)}행인데 후보 {len(cands)}건 — 파서 점검 필요")
        # 접속은 됐으나 후보 0건인데 직전엔 유효 공고가 있었으면 = 홈페이지 구조 변경 의심
        # 어제 목록 중 오늘 규칙으로 공고가 아닌 것(목록 자신 링크·결과글)은 세지 않는다(부천시청 2026-12-20)
        prev_live = sum(1 for j in prev_by_sid.get(s["id"], []) if _live(j)
                        and not parsers.is_self_link(j.get("url", ""), {src_url})
                        and not classify.is_result_post(j.get("title", ""), settings))
        if len(cands) == 0 and prev_live:
            failures.append({"id": s["id"], "name": s["name"], "reason": "empty"})
        # 후보는 나오는데 최종 수집이 0이 된 경우 — 위 '구조변경 의심'이 못 잡는 사각지대다.
        # (제목 형식이 바뀌어 필터에 걸리거나, 마감일 오독으로 전부 만료 처리된 경우)
        # 단, 어제 있던 공고가 전부 '오늘 마감일을 확인해 뺀 공고'면 이유가 분명하니 경고하지 않는다
        # (첨부·그림에서 마감일을 처음 읽어 이미 마감된 공고가 빠지는 경우 — 구로·고덕·아현 2026-12-20).
        elif kept == 0 and prev_live and any(
                _live(j) and parsers.canon_url(j.get("url", "")) not in expired_urls
                and not classify.is_result_post(j.get("title", ""), settings)   # 어제 목록의 결과글(옛 규칙)은 빼고
                for j in prev_by_sid.get(s["id"], [])):
            dropped.append({"id": s["id"], "name": s["name"],
                            "prev": prev_live, "cands": len(cands)})
        time.sleep(delay)

    # ── 공용 원자료(클린아이 잡플러스 서울·경기 목록) 1회 조회 ──
    rec_settings = records.load_settings()
    do_lib_portals = not limit and only != records.REGION
    shared_portals = records.fetch_shared() if (do_records or do_lib_portals) else {}

    # ── 도서관 탭 공유 통합 포털(클린아이 잡플러스·잡코리아·잡알리오·나라일터) ──
    if do_lib_portals:
        portal_results = records.collect_library_portals(settings, rec_settings, shared=shared_portals, only=only)
        if portal_results:
            print("\n=== 도서관 공유 통합 포털 수집 ===")
        for sid, name, got in portal_results:
            if got is None:
                health.append((sid, "FETCH_FAIL", "수집 중 예외"))
                failures.append({"id": sid, "name": name, "reason": "fetch"})
                continue
            kept = 0
            for c in got:
                canon = parsers.canon_url(c["url"])
                first_seen = _first_seen(canon)
                dl = c.get("deadline")
                if dl is None:
                    dl = parsers.deadline_from_title(c["title"], c.get("posted"), _now().year)
                if classify.is_expired(dl):
                    continue
                if dl is None and classify.is_safety_expired(c.get("posted") or first_seen, settings):
                    continue
                disp_title = parsers.clean_display_title(c["title"])
                jobs.append({
                    "id": _mk_id(sid, canon),
                    "sid": sid,
                    "region": c["region"],
                    "district": c.get("district") or "전역·통합",
                    "source": c.get("source") or name,
                    "title": disp_title,
                    "jobType": classify.tag_jobtype(c["title"], settings),
                    "posted": c.get("posted"),
                    "deadline": dl,
                    "url": c["url"],
                    "firstSeen": first_seen,
                    "status": "open",
                    "scrapedAt": _now().isoformat(timespec="seconds"),
                })
                kept += 1
            health.append((sid, "OK" if kept else "ZERO", f"kept={kept}"))
            print(f"  {'✓' if kept else '·'} [도서관·통합] {name}: {kept}건")
            if kept == 0 and any(_live(p) for p in prev_by_sid.get(sid, [])):
                failures.append({"id": sid, "name": name, "reason": "empty"})

    # ── 기록관리 탭(옛 archivescrawler + 잡플러스·잡코리아). 모두 httpx 라 빠르다 —
    # 도서관 쪽이 시간상한에 걸렸더라도 돌린다(기록관리 공고가 그날 통째로 비지 않게)
    rec_count = None
    if do_records:
        print("\n=== 기록관리 수집 ===")
        for sid, name, got in records.collect(rec_settings, shared=shared_portals):
            if got is None:
                health.append((sid, "FETCH_FAIL", "수집 중 예외"))
                failures.append({"id": sid, "name": name, "reason": "fetch"})
                continue
            kept = 0
            for j in got:
                canon = parsers.canon_url(j["url"])
                first_seen = _first_seen(canon)
                # 마감일을 못 읽었으면 제목에 적힌 마감('[~11/24]' 등)으로 보조 판정 — 도서관 쪽과 같은 규칙
                # (2026-11-26: 제목에 11/24 마감이 적힌 KBS 공고가 지난 뒤에도 남아 있던 결함)
                if j["deadline"] is None:
                    title_dl = parsers.deadline_from_title(j["title"], j["posted"], _now().year)
                    if classify.is_expired(title_dl):
                        continue
                    j["deadline"] = title_dl
                if j["deadline"] is None and classify.is_safety_expired(j["posted"] or first_seen, settings):
                    continue
                j.update(id=_mk_id(sid, canon), firstSeen=first_seen,
                         scrapedAt=_now().isoformat(timespec="seconds"))
                jobs.append(j)
                kept += 1
            health.append((sid, "OK" if kept else "ZERO", f"kept={kept}"))
            print(f"  {'✓' if kept else '·'} [기록관리] {name}: {kept}건")
            # 어제는 있었는데 오늘 0건 = 접속 실패(수집기가 오류를 삼키고 빈 목록을 돌려줌)로 본다.
            # 옛 archivescrawler 는 이때 공고가 그대로 증발했다(사람인 실패일 = 대부분 소실).
            if kept == 0 and any(_live(p) for p in prev_by_sid.get(sid, [])):
                failures.append({"id": sid, "name": name, "reason": "empty"})

    # 수집 실패/구조변경 의심 소스: 직전 수집분(아직 유효한 것)을 임시로 그대로 재사용
    failed_ids = {f["id"] for f in failures}
    reused = 0
    src_url_by_id = {s["id"]: _expand_url(s["url"]) for s in sources}
    for fid in failed_ids:
        for j in prev_by_sid.get(fid, []):
            if not _live(j):
                continue
            # 재사용 전에도 오늘 규칙 — 목록 자신 링크(분류 탭)·재작년 이전 제목은 공고가 아니다
            # (부천시청 '부천시채용공고(채용시험)'가 재사용으로 되살아남, 2026-12-20)
            if parsers.is_self_link(j.get("url", ""), {src_url_by_id.get(fid, "")}):
                continue
            pty2 = parsers.title_year(j.get("title", ""))
            if pty2 and pty2 < _now().year - 1:
                continue
            # 결과공고는 재사용 대상에서도 뺀다. 필터를 빠져나가 한 번 들어온 결과공고가
            # 수집 실패가 이어지는 동안 안전만료(기본 20일)까지 계속 되살아났다
            # (부천 '채용(서류전형) 결과 알림'이 12일간 열린 공고로 노출된 사례).
            if classify.is_result_post(j.get("title", ""), settings):
                continue
            j = dict(j); j["stale"] = True   # '이전 수집분 임시표시' 플래그
            j["title"] = parsers.clean_display_title(j.get("title", ""))
            jobs.append(j); reused += 1

    # 포털 검색(사람인·잡코리아 등)은 같은 검색어라도 그날그날 결과가 조금씩 달라, 마감 전 공고가
    # 하루 빠졌다 다시 나타났다(KBS 12-19, 예술기록원 12-19, 시험 수집의 KBS아카이브 2026-12-20).
    # 어제 있었고 마감일이 남은 포털 공고가 오늘 안 보이면 최대 2일까지 그대로 둔다.
    portal_sids = {s["id"] for s in sources if s["parser"] == "saramin"}
    today_urls = {parsers.canon_url(u) for j in jobs for u in _urls(j)}
    today_tk = {_tkey("R" if j.get("region") == records.REGION else "L", j) for j in jobs}
    today_tk0 = {_tkey0("R" if j.get("region") == records.REGION else "L", j) for j in jobs} - {None}
    carried = 0
    for p in prev_jobs:
        sid = p.get("sid", "")
        if sid in failed_ids or not (sid.startswith(("portal-", "records-")) or sid in portal_sids):
            continue
        if not p.get("deadline") or classify.is_expired(p["deadline"]) or p.get("carried", 0) >= 2:
            continue
        # 오늘 규칙으로 다시 거른다 — 어제 목록(옛 규칙)에 있던 학원 공고가 '안 보였다'는 이유로 되살아났다
        # (사람인 '수학·영어 학습관리 선생님', NAS 2026-12-20 14:26). 오늘 후보로 보고 거른 공고도 유지하지 않는다.
        ptitle = p.get("title", "")
        if classify.is_result_post(ptitle, settings):
            continue
        grp = "R" if p.get("region") == records.REGION else "L"
        if grp == "L" and parsers.portal_lib_excluded(ptitle):
            continue
        pty = parsers.title_year(ptitle)
        if pty and pty < _now().year - 1:
            continue
        # 도서관 탭에서 거른 후보만 해당 — 같은 사람인 공고가 도서관 검색엔 걸러지고 기록관리 탭엔 유효할 수 있다(KBS아카이브)
        if grp == "L" and any(parsers.canon_url(u) in cand_urls_today for u in _urls(p)):
            continue
        if any(parsers.canon_url(u) in today_urls for u in _urls(p)) or _tkey(grp, p) in today_tk \
                or (_tkey0(grp, p) and _tkey0(grp, p) in today_tk0):
            continue
        j = dict(p)
        j["carried"] = p.get("carried", 0) + 1
        jobs.append(j)
        carried += 1
    if carried:
        print(f"  ↺ 포털 검색에서 오늘 안 보인 마감 전 공고 {carried}건 유지(최대 2일)")

    # 지능형 3단계 중복 필터링 및 마스터-미러(aliases) 병합 수행.
    # 기록관리 공고는 따로 — 섞으면 같은 사람인 공고가 도서관 탭 쪽에 흡수돼 기록관리 탭에서 빠진다
    rec_jobs = [j for j in jobs if j.get("region") == records.REGION]
    uniq = (dedup.deduplicate_jobs([j for j in jobs if j.get("region") != records.REGION])
            + records.deduplicate(rec_jobs))
    if do_records:
        rec_count = sum(1 for j in uniq if j.get("region") == records.REGION)
    _warn_portal_only(uniq, sources, health)

    fetchmod.close()

    # 직전 수집분과 비교해 '당일 신규'(isNew) 표시 — 어제 없던 URL만(재사용분은 자동 False)
    seen = {k: d for k, d in prev_seen.items()
            if d >= (_now().date() - timedelta(days=45)).isoformat()}
    for j in uniq:
        grp = "R" if j.get("region") == records.REGION else "L"
        base = prev_rec_urls if grp == "R" else prev_urls
        cans = [parsers.canon_url(u) for u in _urls(j) if u]
        # 병합으로 대표가 바뀐 공고도 가장 이른 '처음 본 날'을 갖게(안전만료 기준이 매일 밀리지 않게)
        j["firstSeen"] = min([j.get("firstSeen") or today_str] + [_first_seen(c) for c in cans])
        tk = _tkey(grp, j)
        tk0 = _tkey0(grp, j)
        seen_before = (any(c in base for c in cans) or any(_hkey(grp, c) in prev_seen for c in cans)
                       or tk in prev_tkeys or tk in prev_seen
                       or (tk0 is not None and (tk0 in prev_tkeys0 or tk0 in prev_seen)))
        j["isNew"] = bool(base) and not seen_before
        for k in [_hkey(grp, c) for c in cans] + [tk] + ([tk0] if tk0 else []):
            if k not in seen or j["firstSeen"] < seen[k]:
                seen[k] = j["firstSeen"]

    fail_names = sorted({f["name"] for f in failures})
    if fail_names:
        print(f"\n⚠ 수집 실패/구조변경 의심 {len(fail_names)}곳(이전 목록 {reused}건 재사용): " + ", ".join(fail_names))
    # 같은 곳이 연달아 실패하면 일시 장애가 아니라 주소·구조가 바뀐 진짜 고장일 수 있다(양주 9월 4회 연속 =
    # 도메인 폐쇄, 경기 교육도서관 10월 3회 연속 = 게시판 이전). 이전 목록 재사용 덕에 화면엔 티가 안 나므로
    # 연속 횟수를 meta 에 이어 적고 2회째부터 따로 알린다(2026-12-23).
    fail_by_id = {f["id"]: f["name"] for f in failures}
    fail_streak = fail_streaks(fail_by_id, prev_streak, prev_fail_names)
    long_fail = sorted(((fail_by_id[fid], n) for fid, n in fail_streak.items() if n >= 2), key=lambda x: -x[1])
    if long_fail:
        print(f"\n[연속 실패] {len(long_fail)}곳 — 하루짜리 장애가 아니라 주소·구조 변경일 수 있음:")
        for name, n in long_fail:
            print(f"  · {name} — {n}회 연속")
    if unreadable:
        # 이모지(4바이트)는 NAS 콘솔에서 깨져서 로그를 못 읽는다 → 대괄호 표기로
        print(f"\n[파서 점검 필요] {len(unreadable)}곳 — 목록에 보이는 공고를 제대로 못 읽음:")
        for u in unreadable:
            print(f"  · {u['name']} ({u['id']}) — 공고 행 {u['rows']}개 중 후보 {u['cands']}건")
            for smp in u["samples"]:
                print(f"      {smp}")
    if dropped:
        print(f"\n[수집 급감] {len(dropped)}곳 — 어제는 유효 공고가 있었는데 오늘 0건:")
        for d in dropped:
            print(f"  · {d['name']} ({d['id']}) — 어제 {d['prev']}건 · 오늘 후보 {d['cands']}건 수집 0")
    nodl = [j for j in uniq if not j.get("deadline")]
    if nodl or capped:
        print(f"\n[마감일 미확인] {len(nodl)}건 / 전체 {len(uniq)}건"
              + (f" · 상세 진입 상한({DETAIL_CAP}) 도달 소스 {len(capped)}곳" if capped else ""))
        for c in capped:
            print(f"  · {c['name']} (후보 {c['cands']}건)")
    # 건강검진을 먼저 찍어야 그 내용까지 로그(meta.log)에 들어간다
    _report(health, len(uniq), results)
    tee = sys.stdout if isinstance(sys.stdout, _Tee) else None
    write(cfg, uniq, fail_names, out=out, unreadable=unreadable, rec_count=rec_count,
          log=tee.text() if tee else None, seen=seen, fail_streak=fail_streak)
    if explain_rows is not None and explain:
        Path(explain).write_text(json.dumps(explain_rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"후보별 수집·제외 이유 {len(explain_rows)}건 → {explain}")


def write(cfg, jobs, failures=None, out=OUT, unreadable=None, rec_count=None, log=None, seen=None,
          fail_streak=None):
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": {
            "project": cfg.get("meta", {}).get("project", ""),
            "collected_at": _now().strftime("%Y-%m-%d %H:%M"),
            "job_count": len(jobs),
            "failures": failures or [],
            # 사이트 배너에는 안 쓴다(‘수집 실패’와 성격이 다름). 점검용 기록.
            "unreadable": [u["name"] for u in (unreadable or [])],
        },
        "jobs": jobs,
    }
    # 이 표시가 있어야 사이트가 기록관리 탭을 이 파일에서 읽는다(없으면 옛 archivescrawler 주소로)
    if rec_count is not None:
        payload["meta"]["records"] = {"job_count": rec_count}
    if log:
        payload["meta"]["log"] = log     # 그날 수집 로그 전문(사이트 화면에는 안 씀)
    if seen:
        payload["meta"]["seen"] = seen   # 최근 45일 본 공고(NEW·처음 본 날 판정용, 화면에는 안 씀)
    if fail_streak:
        payload["meta"]["fail_streak"] = fail_streak   # 오늘 실패한 소스의 연속 실패 횟수(다음 수집이 이어 셈)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n{out.name} 작성: {out} (공고 {len(jobs)}건)")


def _report(health, jobcount, results):
    ok = sum(1 for _, s, _ in health if s == "OK")
    zero = sum(1 for _, s, _ in health if s == "ZERO")
    fail = sum(1 for _, s, _ in health if s == "FETCH_FAIL")
    skipped = sum(1 for _, s, _ in health if s == "SKIPPED")
    # 한 소스가 여러 줄(예: DETAIL_CAP + ZERO)을 남기므로 줄 수가 아니라 소스 id 수로 센다
    print(f"\n=== 건강검진 ===  소스 {len({sid for sid, _, _ in health})}"
          f" · 성공 {ok} · 0건 {zero} · fetch실패 {fail}"
          + (f" · 시간초과 건너뜀 {skipped}" if skipped else "")
          + f" · 결과공고제외 {results}")
    for sid, st, msg in health:
        if st != "OK":
            print(f"  [{st}] {sid} — {msg}")


def write_skeleton(cfg):
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {"meta": {"project": cfg.get("meta", {}).get("project", ""),
                        "collected_at": _now().strftime("%Y-%m-%d %H:%M"),
                        "job_count": 0, "status": "skeleton"}, "jobs": []}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\njobs.json 뼈대 생성: {OUT}")


def main():
    ap = argparse.ArgumentParser(description="lis-jobs 사서·기록관리 채용 수집기")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--crawl", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--only", type=str)
    ap.add_argument("--no-details", action="store_true")
    ap.add_argument("--write", action="store_true",
                    help="--limit/--only 부분수집 결과로 docs/data/jobs.json 을 덮어쓴다(위험)")
    ap.add_argument("--explain", type=str,
                    help="직접 수집 후보마다 수집·제외 이유를 이 파일(JSON)에 남긴다(점검용, 결과는 jobs.partial.json)")
    args = ap.parse_args()

    cfg = load()
    errors = validate(cfg)
    if errors:
        print("검증 실패:")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    print("검증 통과 [OK]")

    if args.crawl:
        sys.stdout = _Tee(sys.stdout)   # 이 시점부터 찍히는 내용을 meta.log 로 보존
        summarize(cfg)
        # 일부 소스만 돌린 결과를 jobs.json 에 쓰면 나머지 도서관 공고가 전부 날아간다.
        # (재사용 안전장치는 '수집 실패' 소스만 살리므로, 아예 안 돈 소스는 못 살린다)
        out = OUT
        if (args.limit or args.only or args.explain) and not args.write:
            out = PARTIAL_OUT
            print(f"\n※ 부분 수집(--limit/--only) 또는 점검(--explain) — 사이트용 {OUT.name} 은 건드리지 않고"
                  f" {PARTIAL_OUT.name} 에만 씁니다. 정말 덮어쓰려면 --write 를 추가하세요.")
        print("\n=== 수집 시작 ===")
        crawl(cfg, limit=args.limit, only=args.only, details=not args.no_details, out=out,
              explain=args.explain)
    else:
        summarize(cfg)
        if not OUT.exists():
            write_skeleton(cfg)   # 실데이터가 있으면 덮어쓰지 않음
        else:
            print("\n(기존 jobs.json 유지 — 수집은 --crawl)")


if __name__ == "__main__":
    main()
