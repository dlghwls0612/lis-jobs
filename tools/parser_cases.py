"""parser_cases.py — 마감일·제목·분류 판독기의 유형별 자체 점검(2026-12-20 도입).

실제로 겪은 오류 유형마다 짧은 예시를 넣어 두었다. 판독 규칙을 고친 뒤
    python tools/parser_cases.py
를 돌려 전부 PASS 인지 확인한다(실패가 있으면 종료 코드 1). 인터넷 연결은 필요 없다.
"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from crawler import parsers as P, classify as C, dedup as D  # noqa: E402

Y = date.today().year            # 판독기는 '작년 이후' 날짜만 접수일로 본다 → 올해 기준으로 예시를 만든다
y2 = str(Y)[2:]
fails = []


def check(name, got, want):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  → {got!r} (기대 {want!r})"))
    if not ok:
        fails.append(name)


def html(body):
    return f"<html><body><div>{body}</div></body></html>"


# ── 접수기간·마감일 ─────────────────────────────────────────────
check("라벨 뒤 날짜 없음 → 뒤 일정(발표일)을 마감으로 안 씀",
      P.apply_period(html(f"접수기간 내 제출서류 미제출 시 불합격 처리 서류전형 합격자 발표: {Y}. 12. 23.(수)")),
      (None, None))
check("범위 끝이 연도 없는 날짜 → 뒤의 발표일보다 우선",
      P.apply_period(html(f"접수기간: {Y}. 12. 15.(월) ~ 12. 20.(일) 18:00 합격자 발표: {Y}. 12. 22.")),
      (f"{Y}-12-15", f"{Y}-12-20"))
check("두 자리 연도(‘26.)",
      P.apply_period(html(f"접수기간 : ‘{y2}. 12. 18.( 금 )~ ’{y2}. 12. 24( 목 ) 13:00")),
      (f"{Y}-12-18", f"{Y}-12-24"))
check("끝날짜가 일만('~11.(금)') + 라벨 '지원서 접수 가. 기간'",
      P.apply_period(html(f"지원서 접수 가. 기간: {Y}. 12. 7.(월)~11.(금) 나. 방법: 방문")),
      (f"{Y}-12-07", f"{Y}-12-11"))
check("전각 괄호 '（월）'",
      P.apply_period(html(f"접수기간: {Y}. 11. 2.（월） ~ 11. 4.（수） 17:00")),
      (f"{Y}-11-02", f"{Y}-11-04"))
check("'22일(목) ~' 처럼 날짜 뒤 '일'",
      P.apply_period(html(f"1) 접수기간 : {Y}년 10월 22일(목) ~ {Y}년 11월 1일(일) 18:00 도착분")),
      (f"{Y}-10-22", f"{Y}-11-01"))
check("명시 마감 라벨",
      P.apply_period(html(f"접수마감일: {Y}. 12. 24.(목)")), (None, f"{Y}-12-24"))
check("해를 넘기는 범위",
      P.apply_period(html(f"원서접수: {Y}. 12. 28.(월) ~ 1. 5.(화)")), (f"{Y}-12-28", f"{Y + 1}-01-05"))

check("옛 공고의 접수기간도 그대로 읽음(→ 만료 처리되게)",
      P.apply_period(html("나. 접수기간 : 2020. 3. 19. ~ 3. 23. 다. 1차 서류전형 합격자 발표 : 2020. 3. 25.")),
      ("2020-03-19", "2020-03-23"))
check("게시일 '작성일 24-01-10 15:10'(두 자리 연도)",
      P.extract_posted(html("작성자 도서관팀 작성일 24-01-10 15:10 조회 4,725회")), "2024-01-10")
check("제목 연도", P.title_year("2020년 작은도서관 순회사서 채용 공고"), 2020)
nav = '<nav><ul>' + ''.join(f'<li><a href="/l{i}">청운{i}도서관</a></li>' for i in range(6)) + '</ul></nav>'
check("본문 확인: 메뉴의 'OO도서관' 목록만 있으면 도서관 공고 아님",
      P.body_has_library_job(html(nav + "제9차 직원 공개모집 공고 붙임 입사지원서.pdf"), html(nav + "목록")), False)
check("본문 확인: 본문에 사서 자리가 있으면 도서관 공고",
      P.body_has_library_job(html(nav + "모집분야: 개관시간연장 사서 9명, 근무지: 구립도서관 자료실"), html(nav + "목록")), True)

# ── 제목 속 마감 ───────────────────────────────────────────────
check("제목 '11.24(화) 10시 마감'",
      P.deadline_from_title("[KBS] 디지털아카이브부 메타데이터 (2명) - 11.24(화) 10시 마감", f"{Y}-11-17", Y),
      f"{Y}-11-24")
check("제목 '(-12. 14.까지)'",
      P.deadline_from_title("학술정보관 계약직 직원 채용 공고(-12. 14.까지)", f"{Y}-12-01", Y), f"{Y}-12-14")

# ── 결과·비채용 글 ─────────────────────────────────────────────
import yaml  # noqa: E402
cfg = yaml.safe_load(open(Path(__file__).resolve().parent.parent / "sources.yaml", encoding="utf-8"))["settings"]
check("결과글 '면접대상자 및 면접시험 공고'(띄어쓰기 달라도)",
      C.is_result_post("2027년 중앙도서관 주말 기간제근로자 면접대상자 및 면접시험 공고", cfg), True)
check("결과글 '응시현황 공개'", C.is_result_post("사서교사 임용시험 응시현황 공개", cfg), True)
check("채용 공고는 결과글 아님", C.is_result_post("2027년 구립도서관 사서 채용 공고", cfg), False)
check("결과글 '응시원서 접수현황'(시험 행정, 2026-12-23)",
      C.is_result_post("[5일차] 2027학년도 공립 중등학교교사, 사서교사 임용후보자 선정경쟁시험 응시원서 접수현황", cfg), True)
check("결과글 '접수 현황 안내'(띄어쓰기)", C.is_result_post("사서교사 임용시험 접수 현황 안내(최종)", cfg), True)
check("결과글 '임용예정자 공고'(서초문화재단, 2026-12-23)", C.is_result_post("2026-09차 서초문화재단 직원 채용 임용예정자 공고", cfg), True)
check("결과글 '차순위자 임용'", C.is_result_post("2026년 제4회 (재)화성시문화관광재단 직원 채용 차순위자 임용", cfg), True)
check("결과글 '임용일 변경 공고'", C.is_result_post("2026년 제6회 (재)화성시문화관광재단 직원 채용 임용일 변경 공고", cfg), True)
check("결과글 '예비합격 공고'", C.is_result_post("(재)금천문화재단 2026년 제4차 채용 예비합격 공고", cfg), True)
check("'임용예정일'만 있는 채용 공고는 결과글 아님", C.is_result_post("2027년 구립도서관 사서 채용 공고(임용예정일 2027. 1. 1.)", cfg), False)

# ── 사람인 마감 표기 ───────────────────────────────────────────
t = date(Y, 12, 20)
check("사람인 '내일마감'", P.saramin_deadline("내일마감", t), f"{Y}-12-21")
check("사람인 '18시마감'", P.saramin_deadline("18시마감", t), f"{Y}-12-20")
check("사람인 'D-3'", P.saramin_deadline("D-3", t), f"{Y}-12-23")
check("사람인 '상시채용'", P.saramin_deadline("상시채용", t), None)

# ── 포털 오탐 배제 ─────────────────────────────────────────────
check("학원 사서 배제", P.portal_lib_excluded("반정동 영어 학원 사서, 조교 업무"), True)
check("학습관리 선생님 배제", P.portal_lib_excluded("수학·영어 학습관리 선생님"), True)
check("도서관 사서는 통과", P.portal_lib_excluded("구립도서관 기간제 사서 채용"), False)

# ── 제목 정리 ─────────────────────────────────────────────────
check("공고번호·경력구분 제거 + 괄호 닫기",
      P.clean_display_title(P._clean_title(
          "2026-57-1 신입,경력,기타(경력무관) 2026년 (재)성동문화재단 직원 채용 공고 (도서관 운영보조(기간제근로자 초단시간)")),
      "2026년 (재)성동문화재단 직원 채용 공고 (도서관 운영보조(기간제근로자 초단시간))")
check("'[홈페이지지원]' 말머리 제거",
      P.clean_display_title("[홈페이지지원] 2026-10차 서초문화재단 직원 채용(개관시간연장사서, 9명)"),
      "2026-10차 서초문화재단 직원 채용(개관시간연장사서, 9명)")

# ── 목록 표: 머리글로 칸 고르기 ───────────────────────────────
tbl = html(f"""<table><thead><tr><th>번호</th><th>제목</th><th>담당부서</th><th>접수마감일</th><th>작성일</th></tr></thead>
<tbody><tr><td>1032</td><td><a href="/bbs/view.do?id=77">{Y}년 일산서구도서관과 기간제근로자 채용 공고</a></td>
<td>도서관과</td><td>{Y}. 12. 20.(일) 18:00</td><td>{Y}.12.15</td></tr></tbody></table>""")
row = P.extract_listings(tbl, "https://example.go.kr/bbs/list.do")
check("표 머리글: 게시일=작성일 칸, 마감=접수마감일 칸",
      [(r["posted"], r.get("deadline")) for r in row], [(f"{Y}-12-15", f"{Y}-12-20")])

# ── JS 폼 이동(action 이 변수) ────────────────────────────────
js = html(f"""<script>var boardContentsViewUrl = "/front/board/boardContentsView.do";
function contentsViewAll(contentsid,boardid){{ var f = document.listFrm; $("#contents_id").val(contentsid);
$("#board_id").val(boardid); f.action = boardContentsViewUrl; f.submit(); }}</script>
<table><tbody><tr><td><a href="javascript:contentsViewAll('abc123','7')">[채용] 도서관 기간제근로자 채용 공고</a></td>
<td>{Y}-12-01</td></tr></tbody></table>""")
got = P.extract_listings(js, "https://www.example.or.kr/front/board/boardContentsListPage.do?board_id=7")
check("JS 폼 이동 링크 복원", [r["url"] for r in got],
      ["https://www.example.or.kr/front/board/boardContentsView.do?contents_id=abc123&board_id=7"])

# ── JSON 목록: 응답 모양이 바뀌어도 ───────────────────────────
raw = json.dumps({"data": {"noticeList": [{"recKey": 1, "title": "시립도서관 기간제 사서 채용 공고", "inputDate": f"{Y}-12-01"}]}})
got = P.extract_json_listings(raw, {"rows": "data.boardData.data", "title": "title", "id": "recKey",
                                    "date": "inputDate", "detail": "https://lib.example.kr/d/{id}"})
check("JSON 목록 경로 자동 탐색", [r["url"] for r in got], ["https://lib.example.kr/d/1"])

# ── 중복: 붙여쓰기 차이 ───────────────────────────────────────
a = {"url": "https://a/1", "sid": "x", "source": "성동문화재단", "district": "성동구", "region": "서울",
     "title": "2026년 (재)성동문화재단 직원 채용 공고(성동구립무지개도서관 성동책마루 초단시간)", "deadline": f"{Y}-12-20"}
b = {"url": "https://b/2", "sid": "y", "source": "통합포털(클린아이 잡플러스)", "district": "성동구", "region": "서울",
     "title": "2026년 (재)성동문화재단 직원 채용 공고(성동구립무지개도서관 성동책마루기간제 근로자(초단시간))",
     "deadline": f"{Y}-12-20"}
check("붙여쓰기만 다른 같은 공고 병합", D.are_duplicate_jobs(a, b), True)

# ── 첨부·접수 페이지·그림(crawler/attach.py, 2026-12-20) ──────────
import io
import zipfile
from urllib.parse import quote
from crawler import attach as A  # noqa: E402

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("mimetype", "application/hwp+zip")
    z.writestr("Contents/section0.xml",
               '<?xml version="1.0" encoding="UTF-8"?>'
               '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
               'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
               '<hp:p><hp:run><hp:t>가. 접수기간: ' + str(Y) + '. 12. 21.(월) ~ 12. 28.(월) 18:00</hp:t></hp:run></hp:p>'
               '<hp:p><hp:run><hp:t>나. 서류전형 합격자 발표: ' + str(Y) + '. 12. 31.</hp:t></hp:run></hp:p></hs:sec>')
k, t = A.text_from_bytes(buf.getvalue())
check("첨부 hwpx 형식 판별", k, "hwpx")
check("첨부 hwpx 글자에서 접수기간(뒤 발표일 아님)", A.deadline_from_text(t), (f"{Y}-12-28", f"{Y}-12-21"))
check("첨부 날짜가 게시일보다 앞서면 버림(옛 공고문·오인식)",
      A.deadline_from_text(f"접수기간: {Y - 1}. 3. 2.(월) ~ 3. 9.(월)", posted=f"{Y}-01-05"), (None, None))

page = ('<html><body><script>function goDownload(a, b, c) { var url = '
        '"https://eminwon.example.go.kr/emwp/jsp/ofr/FileDown.jsp?user_file_nm=" + encodeURIComponent(a); }</script>'
        '<a href="/dn?f=1">응시원서 및 개인정보 동의서.hwp</a>'
        '<a href="/dn?f=2">2027년 도서관 기간제 채용 공고.hwp</a>'
        '<a href="#" onclick="goDownload(\'채용 공고문.hwpx\', \'sys_1.hwpx\', \'/up/2026\'); return false;">채용 공고문.hwpx</a>'
        '<a href="/dn?f=3">공고문 1.jpg</a></body></html>')
got = A.find_files(page, "https://www.example.go.kr/board/view.do?id=9")
check("첨부 고르기: 서식(원서·동의서) 빼고 공고문만", [(n, kd) for n, u, kd in got],
      [("2027년 도서관 기간제 채용 공고.hwp", "text"), ("채용 공고문.hwpx", "text"), ("공고문 1.jpg", "img")])
check("새올 고시공고 자바스크립트 첨부 주소 복원", got[1][1] if len(got) > 1 else None,
      "https://eminwon.example.go.kr/emwp/jsp/ofr/FileDown.jsp?user_file_nm=" + quote("채용 공고문.hwpx")
      + "&sys_file_nm=sys_1.hwpx&file_path=/up/2026")

body = ('<div class="content"><p>*채용 온라인 접수 페이지 링크 : http://recruit.incruit.com/jongrofac/</p>'
        '<a href="https://www.youtube.com/watch?v=x">홍보 영상</a></div>')
check("본문에 걸린 외부 접수 페이지 찾기",
      A.find_recruit_links(html(body), "https://www.jfac.or.kr/site/main/archive/post/1"),
      ["http://recruit.incruit.com/jongrofac/"])
txt = "\n".join([f"{Y}-12-01 09:00 ~ {Y}-12-10 18:00", "2026년 제8차 종로문화재단 직원 공개모집 공고", "자세히 보기",
                 f"{Y}-12-15 09:00 ~ {Y}-12-24 18:00", "2026년 제9차 종로문화재단 직원 공개모집 공고", "자세히 보기"])
check("접수 페이지: 여러 공고 중 같은 제목 옆 기간만",
      A.deadline_near_title(txt, "2026년 제9차 종로문화재단 직원 공개모집 공고")[0], f"{Y}-12-24")

saved = (A.olefile, A.pypdf, A._TES_OK)
A.olefile, A.pypdf, A._TES_OK = None, None, False
check("부품 없음: hwp 건너뜀(오류 없이)", A.text_from_bytes(b"\xd0\xcf\x11\xe0" + b"\0" * 600), ("hwp", None))
check("부품 없음: pdf 건너뜀", A.text_from_bytes(b"%PDF-1.4 x"), ("pdf", None))
check("부품 없음: 글자 인식 건너뜀", A.ocr_bytes(b"\xff\xd8\xff" + b"\0" * 100), None)
A.olefile, A.pypdf, A._TES_OK = saved

# ── 본문이 공고문 첨부·그림뿐인 기관 공채의 사서 자리 확인(서초문화재단 2026-12-20) ──────────
check("첨부 글자 사서·도서관 단서 수", A._lib_hits_text("모집분야: 개관시간연장사서 9명 / 근무지: 서초구립반포도서관"), 2)
check("첨부 글자 '신체검사서'는 단서 아님(돌봄교사 공고)", A._lib_hits_text("신체검사서 또는 건강검진통보서 1부, 채용 신체 검사서"), 0)
check("첨부 글자 '공사서·사서 자격'은 단서 아님", A._lib_hits_text("공사서 제출, 사서 자격증 소지자 우대"), 0)
def _hwpx(lines):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/section0.xml",
                   '<?xml version="1.0" encoding="UTF-8"?>'
                   '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
                   'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
                   + "".join('<hp:p><hp:run><hp:t>' + x + '</hp:t></hp:run></hp:p>' for x in lines) + '</hs:sec>')
    return b.getvalue()
_saved2 = (A.find_files, A._download, dict(A._budget))
_doc = {"u": b""}
A.find_files = lambda h, u: [("(공고) 직원 채용 공고.hwpx", "http://127.0.0.1:9/f", "text")]
A._download = lambda cl, u, ref: _doc["u"]
A.reset_budget()
_doc["u"] = _hwpx(["모집분야: 개관시간연장사서 9명", "근무지: 서초구립반포도서관",
                   "접수기간: " + str(Y) + ". 12. 15.(화) ~ 12. 24.(목) 18:00"])
check("첨부에 사서 자리 → 인정·마감 함께 읽음",
      A.library_job_in_files("<div>첨부 참조</div>", "http://127.0.0.1:9/v", {}), (True, f"{Y}-12-24", f"{Y}-12-15"))
_doc["u"] = _hwpx(["모집분야: 공연기획 1명", "근무지: 서초문화예술회관",
                   "접수기간: " + str(Y) + ". 12. 15.(화) ~ 12. 24.(목) 18:00"])
_tes = A._TES_OK
A._TES_OK = False
check("첨부에 사서 자리 없음 → 불인정", A.library_job_in_files("<div>첨부 참조</div>", "http://127.0.0.1:9/v", {})[0], False)
A._TES_OK = _tes
A.find_files, A._download = _saved2[0], _saved2[1]
A._budget.clear(); A._budget.update(_saved2[2])

# ── 목록 화면 자신을 가리키는 링크(부천시청 NAS 2026-12-20) ──────────
LU = "https://www.bucheon.go.kr/site/program/board/basicboard/list?boardtypeid=26756&menuid=148002004001"
check("목록 자신 링크('#none')는 공고 아님", P.is_self_link(LU + "#none", {LU}), True)
check("SPA 상세 경로('#/bbs/…')는 공고", P.is_self_link("https://lib.example.kr/main.do#/bbs/view/12", {"https://lib.example.kr/main.do"}), False)
check("다른 주소는 공고", P.is_self_link("https://www.bucheon.go.kr/site/program/board/basicboard/view?boardtypeid=26756&idx=9", {LU}), False)

# ── 직무기술서 단서 제외(crawler/attach.py other_job_description, 2026-12-23) ──
check("사서 무관 직무기술서는 단서 제외", A.other_job_description("직무기술서(수영지도).pdf"), True)
check("직무설명자료도 같음", A.other_job_description("붙임3. 직무설명자료[시설관리].hwp"), True)
check("사서 직무기술서는 셈", A.other_job_description("직무기술서(사서).pdf"), False)
check("도서관 운영 직무기술서는 셈", A.other_job_description("직무기술서(도서관 운영 보조).hwp"), False)
check("직무 이름 없는 직무기술서는 셈", A.other_job_description("직무기술서.pdf"), False)
check("공고문은 셈", A.other_job_description("채용 공고문(9).pdf"), False)

# ── 연속 실패 횟수(crawler/main.py fail_streaks, 2026-12-23) ──────────
from crawler import main as M  # noqa: E402
check("연속 실패: 어제까지 2회 + 오늘 실패 → 3회", M.fail_streaks({"a": "A"}, {"a": 2}, set()), {"a": 3})
check("연속 실패: 기록 생기기 전 첫날, 어제 실패 이름에 있음 → 2회", M.fail_streaks({"a": "A"}, {}, {"A"}), {"a": 2})
check("연속 실패: 어제는 성공 → 1회", M.fail_streaks({"b": "B"}, {"a": 2}, {"A"}), {"b": 1})

print(f"\n{'실패 ' + str(len(fails)) + '건' if fails else '전부 통과'}")
sys.exit(1 if fails else 0)
