# lis-jobs — 서울·경기 사서·기록관리 채용 수집기

LIS = Library and Information Science(문헌정보학). 도서관에만 묶이지 않도록 붙인 이름.

서울·경기 공공·구립·교육청 도서관과 사서교사, 기록관리(기록연구사·기록물관리전문요원·아키비스트)
채용공고를 매일 새벽 자동으로 모아 `docs/data/jobs.json` 하나로 합치고, GitHub Pages 정적 사이트
(https://dlghwls0612.github.io/lis-jobs/)가 탭별(서울·경기·사서교사·기록관리)로 보여 준다.

## 운영 구조
- **수집 = 집의 Synology NAS**(한국 가정 IP). 매일 05:00(한국 시간) DSM 작업 스케줄러가 도커 컨테이너에서
  이 저장소를 새로 받아 `python -m crawler.main --crawl` 을 돌리고, 결과 `docs/data/jobs.json` 만
  `nas-bot` 이름으로 커밋·푸시한다. 작업 설정·점검법은 [SETUP.md](SETUP.md).
- **배포 = GitHub Pages**(`main` 브랜치의 `/docs`). 푸시되면 몇 분 안에 사이트가 바뀐다.
- **코드 수정 = 이 저장소에 푸시.** NAS 가 매번 새로 받으므로 다음 수집부터 반영된다.
  로컬에서는 코드만 올리고 `docs/data/jobs.json` 은 건드리지 않는다(NAS 소관).
- GitHub Actions(`.github/workflows/crawl.yml`)는 쓰지 않는다. 미국 IP 라 한국 관공서·교육청 상당수가 막아서,
  돌리면 NAS 가 만든 정상 목록을 빈약한 목록으로 덮어쓴다. 자동 실행은 꺼 두었고 수동 버튼만 남아 있다.

## 구조
```
lis-jobs/
├─ sources.yaml        # 도서관 수집 소스(약 105곳)·도서관 판별 단어·결과글 단어·안전만료 일수
├─ records.yaml        # 기록관리 탭 수집 설정
├─ requirements.txt
├─ SETUP.md            # NAS 수집 작업 설정·점검 안내
├─ crawler/
│  ├─ main.py          # 진입점: 소스별 목록 → 후보 → 거르기·마감일 → 공유 포털·기록관리 → 중복 병합 → jobs.json
│  ├─ fetch.py         # httpx / Playwright(헤드리스 크롬) 가져오기, 옛 보안 연결 허용
│  ├─ parsers.py       # 목록·상세 판독(링크 복원, 접수기간·마감일, 제목 정리, 쪽 넘김)
│  ├─ attach.py        # 본문에 마감일이 없을 때: 첨부(hwpx·hwp·pdf), 외부 접수 페이지, 공고문 그림 글자 인식
│  ├─ classify.py      # 결과글 판별·고용형태·만료 판정
│  ├─ dedup.py         # 같은 공고 병합(대표·별칭)
│  └─ records/         # 기록관리 탭과 공유 통합 포털(협회·잡알리오·나라일터·사람인·클린아이·잡코리아)
├─ tools/
│  ├─ parser_cases.py  # 판독기 유형별 자체 점검(인터넷 불필요)
│  ├─ regress.py       # 실제 공고 화면으로 하는 회귀 시험(저장한 화면으로 전체 수집을 다시 돌려 비교)
│  └─ pull_logs.py     # NAS 수집 로그(jobs.json 의 meta.log)를 날짜별 파일과 요약표로 풀기
├─ docs/
│  ├─ index.html       # 사이트(탭·지역·고용형태·NEW·마감 임박·접수 예정·수집 실패 표시)
│  └─ data/jobs.json   # 수집 결과(NAS 가 매일 갱신). meta.log 에 그날 수집 로그 전문
├─ 신규_도서관_채용사이트_후보대장.md   # 아직 넣지 않은 채용 사이트 후보
└─ .github/workflows/crawl.yml          # 쓰지 않음(비상용 수동 수집)
```

## 판정 원칙
- **소스는 설정으로** — 사이트가 바뀌면 대개 sources.yaml 한 항목만 고친다.
- **목록 → 상세 2단계** — 각 글에 들어가 마감일을 읽고, 원문으로 바로 가는 링크를 만든다.
- **마감 판정** — ① 본문·제목·첨부·그림의 접수 마감일 ② 합격자·결과·중단·시험 행정 글은 공고에서 뺌
  ③ 마감일을 끝내 못 읽으면 게시(또는 처음 본 날) 20일 뒤 안전만료.
- **실패 대비** — 접속 실패한 소스는 한 바퀴 끝에 두 배로 기다리며 다시 시도하고, 그래도 실패하면 어제 목록을
  임시로 보여 준다(사이트에 실패 표시). 같은 곳이 연달아 실패하면 로그에 따로 알린다.
- **예의** — 요청 간격 2초, 원문 링크로 트래픽을 돌려준다.

## 수집 로그 읽기
- `✓ 소스: N건` 수집됨 · `· 소스: 0건 (후보 19 — 결과글 5·마감 지남 8·…)` 후보는 있었으나 이유별로 빠짐
  (이유: 결과글, 옛 연도, 포털 배제어, 도서관 무관, 본문 확인 상한, 본문 열기 실패, 본문에 사서 자리 없음,
  본문에 사서 자리 없음(옛 글) = 안전만료 기간이 지난 글이라 첨부·그림은 안 읽음, 임용일 지남, 마감 지남(제목), 마감 지남,
  안전만료(마감일 모름)). 이유별 건수가 갑자기 바뀌면(예: 결과글이 0) 그 소스 화면 구조가 바뀐 것일 수 있다.
- `↻` 접속 실패 → 끝에 다시 시도 · `✗` 다시 시도도 실패 · `[연속 실패]` 같은 곳이 연달아 실패(주소·구조 변경 의심)
- `▸` 첨부·그림·접수 페이지에서 마감일이나 사서 자리를 읽음 · `↺` 포털 검색에서 하루 빠진 마감 전 공고 유지
- `⚠ 직접 수집 누락 의심` 포털에만 있는 공고 · `[파서 점검 필요]` 목록 행을 제대로 못 읽음 ·
  `[수집 급감]` 어제 있던 공고가 오늘 0건

## 로컬에서 고치고 확인하기
```bash
pip install -r requirements.txt
python -m playwright install chromium
python tools/parser_cases.py                  # 판독기 자체 점검 — 전부 PASS 여야 함
python tools/regress.py                       # 저장한 실제 화면으로 회귀 시험 — 차이가 없거나, 모두 의도한 변화여야 함
python tools/regress.py accept                # (차이를 원문과 대조해 새 값이 맞을 때만) 새 승인값으로
python tools/regress.py fill                  # 고친 코드가 새로 여는 화면(저장 자료에 없는 것)만 지금 받아 보탬
python tools/regress.py capture --replace     # 회귀 시험 자료를 오늘 화면으로 새로 저장(전체 수집, 30-40분)
python -m crawler.main --crawl --only 성북    # 일부 소스만 수집 → jobs.partial.json(사이트용 파일은 안 건드림)
python -m crawler.main --crawl --explain 이유.json   # 전체 수집 + 후보마다 수집·제외 이유(점검용, jobs.partial.json)
```
