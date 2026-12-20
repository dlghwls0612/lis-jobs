"""classify.py — 기록관리 직무 적합성, 서울·경기 지역 판별, 자격요건, D-Day 상태 판정."""
import re
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def get_today(today=None):
    """한국 표준시(KST) 기준 오늘 날짜."""
    return today or datetime.now(KST).date()


def is_result_post(title, settings):
    """합격자/전형결과 공고 여부(수집 목록에서 배제).
    띄어쓰기는 무시하고 비교한다 — '면접 대상'만 있으면 '면접대상자'를 놓친다(군포 2026-12-20)."""
    kws = settings.get("closure", {}).get("result_keywords", [])
    t = "".join((title or "").split())
    return any("".join(k.split()) in t for k in kws if k.strip())


# 회사·매장 이름으로도 흔히 쓰이는 직무어. 회사명에 들어 있으면 그 공고에서는 이 단어를 근거로 치지 않는다
# (2026-11-26: 베이커리·카페 회사 '아키비스트(Archivist)'의 송파점 매장 서비스직이 기록관리 탭에 들어온 결함).
NAME_WORDS = ["아키비스트", "아카비스트", "아카이브"]


def is_records_relevant(title, body="", settings=None, organization="", tags=None):
    """기록관리(기록연구사, 전문요원, 아키비스트 등) 관련 공고인지 판별.
    organization 을 주면, 회사명에 든 NAME_WORDS 는 제목·본문에서 지우고 나머지 단어로만 판정한다.
    tags = 사람인 직무 태그 목록(있을 때만). 약한 단어 규칙은 records.yaml 의 keywords_weak 설명 참조."""
    if _strong_relevant(title, body, settings, organization):
        return True
    return _weak_relevant(title, settings or {}, organization, tags or [])


def _weak_relevant(title, settings, organization, tags):
    """약한 단어(아카이브·메타데이터 등) 규칙: 직무 태그 또는 '약한 단어 + 업무 단어'일 때만, 차단 태그 없을 때."""
    if any(ex in title for ex in settings.get("keywords_exclude", [])):
        return False
    for w in NAME_WORDS:                      # 회사명 속 직무어는 근거 아님
        if organization and w in organization.replace(" ", ""):
            title = title.replace(w, " ")
    weak = settings.get("keywords_weak", [])
    if organization:                          # 약한 단어가 회사명에 들어 있으면 그 단어도 근거 아님
        org = organization.replace(" ", "")
        weak = [w for w in weak if w not in org]
    work = settings.get("weak_work_words", [])
    tag_ok = bool(set(settings.get("strong_tags", [])) & set(tags))
    title_ok = any(w in title for w in weak) and any(x in title for x in work)
    if not (tag_ok or title_ok):
        return False
    block = settings.get("block_tag_parts", [])
    return not any(p in t for t in tags for p in block)


def _strong_relevant(title, body="", settings=None, organization=""):
    """기존 규칙(강한 단어). 회사명 속 직무어는 지우고 판정."""
    settings = settings or {}
    excludes = settings.get("keywords_exclude", [])
    includes = settings.get("keywords_include", [])

    full_text = f"{title} {body}"

    # 0. 회사명이 직무어를 품고 있으면(예: 아키비스트(Archivist)) 그 단어는 판정 근거에서 뺀다
    brand = [w for w in NAME_WORDS if organization and w in organization]
    for w in brand:
        title = title.replace(w, " ")
        full_text = full_text.replace(w, " ")

    # 1. 제외 키워드가 제목이나 본문에 있으면 탈락
    if any(ex in title for ex in excludes):
        return False

    # 2. 포함 키워드가 제목에 있으면 즉시 합격
    if any(inc in title for inc in includes):
        return True

    # 3. 본문에 포함되어 있더라도 핵심 직무 단어가 들어있는지 확인
    core_kws = ["기록연구사", "기록물관리전문요원", "기록관리", "아키비스트", "아카비스트"]
    if any(ck in full_text for ck in core_kws):
        return True

    return False


_AREA_SPLIT_RE = re.compile(r"[,，/]")
_ADMIN_SUFFIX_RE = re.compile(r"(?:특별자치시|특별자치도|특별시|광역시|도|시|군|구)$")


def primary_area(area, organization="", title=""):
    """근무지역 칸에 여러 곳이 적힌 경우 한 곳을 고른다 — 기관명·제목에 이름이 든 곳을 먼저, 없으면 첫 곳.
    (2026-11-27: 나라일터 화성시인재육성재단 공고 근무지역이 '서울 도봉구, 서울 동작구, 경기 화성시'라
     첫 곳만 보던 판정이 서울 도봉구로 분류했다 → 기관명의 '화성'으로 경기 화성시를 고른다.)"""
    flat = " ".join((area or "").split())
    parts = [" ".join(p.split()) for p in _AREA_SPLIT_RE.split(area or "")]
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return flat
    hay = f"{organization or ''} {title or ''}"
    for p in parts:
        for tok in reversed(p.split()):   # 작은 단위(구·시·군)부터
            name = _ADMIN_SUFFIX_RE.sub("", tok)
            if len(name) >= 2 and name in hay:
                return p
    return parts[0]


def detect_region(title, body="", organization="", settings=None):
    """서울 또는 경기 지역인지 판별 (그 외는 None 반환)."""
    settings = settings or {}
    regions_map = settings.get("regions_include", {})
    full_text = f"{title} {organization} {body}"

    # 명시적 서울 검사
    seoul_kws = regions_map.get("서울", ["서울"])
    for kw in seoul_kws:
        if kw in full_text:
            return "서울"

    # 명시적 경기 검사 ('광주'는 광주광역시·광주전남·광주교육대 오탐을 막고 경기도 광주시만 허용)
    gyeonggi_kws = regions_map.get("경기", ["경기"])
    gwangju_metro = any(x in full_text for x in ("광주광역시", "전남광주", "광주전남", "광주교육대", "광주광산"))
    for kw in gyeonggi_kws:
        if kw == "광주":
            if gwangju_metro:
                continue
            if "광주시" not in full_text and "경기" not in full_text:
                continue
        if kw in full_text:
            return "경기"

    return None


def tag_jobtype(title, body="", settings=None):
    """고용형태 태깅: 임기제, 정규, 계약, 인턴 등."""
    settings = settings or {}
    rules = settings.get("jobtype_rules", {})
    text = f"{title} {body}"

    # 임기제공무원이 가장 우선적/특수함
    for kw in rules.get("임기제", []):
        if kw in text:
            return "임기제"

    for kw in rules.get("인턴", []):
        if kw in text:
            return "인턴"

    for kw in rules.get("계약", []):
        if kw in text:
            return "계약"

    for kw in rules.get("정규", []):
        if kw in text:
            return "정규"

    return "계약"


def has_specialist_credential(title, body="", settings=None):
    """기록물관리전문요원 자격 필수/우대 여부 판별."""
    settings = settings or {}
    kws = settings.get("credential_rules", {}).get("specialist_required", [])
    text = f"{title} {body}"
    return any(k in text for k in kws)


def calc_status(start_date=None, deadline=None, today=None):
    """접수 상태 및 D-Day 판정
    반환 튜플: (status_text, dday_label, badge_color)
    - status_text: '접수중', '접수예정', '오늘마감', '마감', '상시채용'
    - dday_label: 'D-3', 'D-Day', '접수 D-5', '마감'
    """
    t = get_today(today)

    if not deadline:
        return "진행중", "접수중", "badge-info"

    try:
        d_end = datetime.strptime(deadline[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return "진행중", "접수중", "badge-info"

    diff_end = (d_end - t).days

    # 시작일이 있는 경우 접수 예정 판별
    if start_date:
        try:
            d_start = datetime.strptime(start_date[:10], "%Y-%m-%d").date()
            if t < d_start:
                diff_start = (d_start - t).days
                return "접수예정", f"접수 D-{diff_start}", "badge-warning"
        except (ValueError, TypeError):
            pass

    if diff_end < 0:
        return "마감", "마감", "badge-expired"
    elif diff_end == 0:
        return "오늘마감", "D-Day", "badge-danger"
    elif diff_end <= 3:
        return "접수중", f"D-{diff_end}", "badge-danger"
    elif diff_end <= 7:
        return "접수중", f"D-{diff_end}", "badge-primary"
    else:
        return "접수중", f"D-{diff_end}", "badge-success"


def is_expired(deadline, today=None):
    """마감일 기준 만료 여부."""
    if not deadline:
        return False
    t = get_today(today)
    try:
        d = datetime.strptime(deadline[:10], "%Y-%m-%d").date()
        return d < t
    except (ValueError, TypeError):
        return False
