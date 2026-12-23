# 수집 작업 설정·점검 안내 (Synology NAS)

수집은 집의 Synology NAS(DS720+, DSM 7)가 매일 05:00(한국 시간)에 한다. 한국 가정 IP 라 관공서·교육청
사이트가 막지 않는다. GitHub Actions·해외 클라우드는 상당수가 막는다(2026-09 실측) — 오라클 무료 서버는
한국 리전을 고를 수 없어 채택하지 않았다.

## 1) 작업 위치
- DSM → 제어판 → 작업 스케줄러 → 사용자 정의 스크립트 작업. 사용자 `root`, 매일 05:00.
- 작업 이름은 영문만 된다(한글이면 저장되지 않음).
- 수동 실행: 작업을 고르고 「실행」. 몇십 분 뒤 GitHub 에 `nas-bot` 커밋이 생기면 끝난 것이다.

## 2) 스크립트가 하는 일(순서)
1. 도커 컨테이너를 띄운다: `mcr.microsoft.com/playwright/python:v1.61.0-jammy`(헤드리스 크롬 포함), 메모리 상한 1.5GB, 끝나면 지움(`--rm`).
2. 컨테이너 안에서 git 이 없으면 설치하고, 이 저장소 최신본을 받는다(`git clone --depth 1`).
3. 공고문 그림 글자 인식 프로그램을 설치한다(실패해도 계속 — 그림 판독만 건너뜀):
   `(apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends tesseract-ocr tesseract-ocr-kor) || echo "OCR install failed - continuing without image reading"`
4. 파이썬 부품을 설치한다:
   `pip install -q -r requirements.txt || pip install -q httpx beautifulsoup4 lxml pyyaml python-dateutil playwright==1.61.0`
5. 수집: `python -m crawler.main --crawl` → `docs/data/jobs.json`(그날 로그 전문이 meta.log 에 들어감).
6. `nas-bot` 이름으로 `docs/data/jobs.json` 만 커밋하고 토큰으로 푸시한다.
7. 화면 출력은 NAS 의 `/volume1/docker/lis-jobs.log` 에 남는다(File Station 으로 열람).

3·4번은 2026-12-20 에 바꾼 두 줄이다(그 전에는 부품을 직접 나열한 pip 줄 하나).
`requirements.txt` 를 고치면 NAS 도 다음 수집부터 그대로 따른다. 컨테이너 이미지 판(1.61)을 바꾸려면
`requirements.txt` 의 `playwright==` 판도 같이 바꿔야 한다.

## 3) 토큰
- GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens.
  저장소는 `lis-jobs` 하나, 권한은 Contents: Read and write.
- 바꿀 때: 새 토큰을 만들고 → NAS 스크립트의 푸시 줄에서 토큰 부분만 바꾸고 → 수동 실행으로 푸시를 확인한 뒤 → 옛 토큰을 Revoke.
- 토큰은 이 저장소(공개)나 기록에 절대 적지 않는다.

## 4) 잘 돌고 있는지 보는 법
- GitHub 커밋 목록에 매일 `nas-bot` 의 `auto: jobs.json update` 가 있다.
- 사이트 아래쪽 수집 시각이 오늘 05시대다.
- 로컬 PC: `tools/pull_logs.py`(예약 작업, 매일 08:00)가 저장소 옆 `수집로그/` 에 날짜별 로그와 `_요약.txt` 를 쌓는다.
  요약표 맨 위에 최근 30일 동안 두 번 넘게 실패한 곳이 나온다.
- 로그 기호 뜻은 README 의 「수집 로그 읽기」.

## 5) GitHub Pages
Settings → Pages → Source: Deploy from a branch → Branch: `main` / 폴더 `/docs`.

## 6) 문제가 생기면
- **사이트가 안 바뀜·Actions 에 빨간 X(`pages build and deployment`)**: GitHub 쪽 일시 오류인 경우가 대부분이다.
  빈 커밋을 푸시하면 다시 배포된다(2026-11-12, 12-14 사례).
- **사이트에 「수집 실패」 표시**: 그 소스가 응답하지 않은 날이다. 다음 수집에서 저절로 풀리는 경우가 대부분이고,
  로그에 `[연속 실패]` 가 이어지면 그 사이트 주소·구조가 바뀐 것이니 sources.yaml 을 고친다.
- **크롬이 죽음(메모리)**: 스크립트의 `-m 1536m` 을 `-m 2048m` 으로.
- **docker 명령을 못 찾음**: `/usr/local/bin/docker` 전체 경로로.
- **GitHub Actions 의 「lis-jobs 채용 수집 (매일)」**: 누르지 않는다. 미국 IP 수집이 NAS 목록을 덮어쓴다.
