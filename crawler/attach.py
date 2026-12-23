"""첨부·연결 페이지에서 마감일 읽기 (2026-12-20, 890번).

본문에 마감일이 없고 공고문이 첨부파일(hwpx·hwp·pdf·그림)이나 본문에 걸린 외부 접수 페이지에만
있는 공고가 있다 — 중랑문화재단(hwpx), 고덕평생학습관(hwp), 구로문화원·아현분관(공고문 그림),
종로문화재단(인크루트 접수 페이지). 이런 공고는 마감일 없이 게시 20일 뒤 안전만료까지 '열린 공고'로
남았다(이미 마감된 고덕·구로·아현 포함).

순서(싼 것부터, 찾으면 바로 멈춤):
  ① 상세가 자바스크립트 화면이라 비어 있으면 브라우저 엔진으로 다시 열어 본문부터
  ② 글자 첨부(hwpx·hwp·pdf) — 지원서·동의서 같은 서식은 뺀다
  ③ 본문에 걸린 외부 접수 페이지(인크루트 등)에서 같은 제목 옆의 기간
  ④ 그림(공고문 그림 첨부·본문 그림) 글자 인식
부품이 없으면(olefile·pypdf·tesseract+한국어 데이터) 그 형식만 건너뛴다 —
NAS 설치 줄이 바뀌기 전이나 설치가 실패한 날에도 수집은 그대로 돈다.
"""
import html as _html
import io
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib
from datetime import date
from urllib.parse import quote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import fetch as fetchmod
from . import parsers

try:
    import olefile          # 옛 한글(hwp) — 순수 파이썬
except Exception:           # pragma: no cover
    olefile = None
try:
    import pypdf            # PDF — 순수 파이썬
except Exception:           # pragma: no cover
    pypdf = None

MAX_FILES = 3                       # 공고당 내려받는 글자 첨부 수
MAX_IMAGES = 6                      # 공고당 글자 인식할 그림 수
MAX_BYTES = 15 * 1024 * 1024        # 파일 하나 상한
MIN_IMAGE_BYTES = 30 * 1024         # 이보다 작은 그림은 아이콘·버튼
OCR_TIMEOUT = 90                    # 그림 한 장 상한(초)
RUN_BUDGET = 30                     # 한 번 수집에서 이 판독을 시도하는 공고 수 상한(시간 보호)
_budget = {"left": RUN_BUDGET}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

FORM_RE = re.compile(r"지원서|원서|양식|서식|동의서|이의\s*신청|반환|이력서|자기\s*소개|직무\s*수행|계획서"
                     r"|확인서|증명서|서약서|제출\s*서류|신고서|각서|체크\s*리스트")
EXT_RE = re.compile(r"\.(hwpx|hwp|pdf|jpe?g|png)(?![a-z0-9])", re.I)
IMG_SKIP_RE = re.compile(r"icon|logo|btn|button|common|layout|design|blank|spacer|bullet|banner|sns|qr|/images?/(?:sub|main|layout)", re.I)
RECRUIT_HOST_RE = re.compile(r"(^|\.)(incruit\.com|recruiter\.co\.kr|applyin\.co\.kr|career\.co\.kr|jinhakapply\.com)$", re.I)
RECRUIT_TEXT_RE = re.compile(r"접수\s*(페이지|사이트|홈페이지)|온라인\s*접수|채용\s*(홈페이지|사이트|시스템)|지원\s*하기|입사\s*지원")
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')]+")
# 새올 전자민원 고시공고(시청 다수): 첨부 링크가 goDownload('원래이름','저장이름','경로') 자바스크립트
SAEOL_BASE_RE = re.compile(r"function\s+goDownload\s*\([^)]*\)\s*\{.*?[\"'](https?://[^\"']+?FileDown\.jsp)\?user_file_nm=", re.S)
SAEOL_CALL_RE = re.compile(r"goDownload\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'")
JS_URL_RE = re.compile(r"(?:location\.href\s*=|window\.open\(|location\.assign\()\s*['\"]([^'\"]+)['\"]")


def reset_budget(n=RUN_BUDGET):
    _budget["left"] = n


# ── 글자 인식 프로그램 ─────────────────────────────────────────
def _find_tesseract():
    p = shutil.which("tesseract")
    if not p:
        win = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        p = win if os.path.exists(win) else None
    return p


_TES = _find_tesseract()
_TES_OK = None


def ocr_ready():
    """글자 인식 프로그램과 한국어 데이터(kor)가 있는가 — 한 번만 확인."""
    global _TES_OK
    if _TES_OK is None:
        _TES_OK = False
        if _TES:
            try:
                r = subprocess.run([_TES, "--list-langs"], capture_output=True, timeout=20)
                _TES_OK = "kor" in (r.stdout + r.stderr).decode("utf-8", "replace").split()
            except Exception:
                _TES_OK = False
    return _TES_OK


def ocr_bytes(b):
    if not ocr_ready():
        return None
    suffix = ".png" if b[:4] == b"\x89PNG" else ".jpg"
    fd, p = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(b)
        r = subprocess.run([_TES, p, "stdout", "-l", "kor"], capture_output=True, timeout=OCR_TIMEOUT)
        return r.stdout.decode("utf-8", "replace")
    except Exception:
        return None
    finally:
        try:
            os.remove(p)
        except OSError:
            pass


# ── 파일 → 글자 ───────────────────────────────────────────────
def hwpx_text(b):
    """새 한글(hwpx) = 압축 파일 안 Contents/section*.xml 의 글자(hp:t)."""
    from lxml import etree
    z = zipfile.ZipFile(io.BytesIO(b))
    parts = []
    for n in sorted(z.namelist()):
        if not re.match(r"Contents/section\d+\.xml$", n):
            continue
        root = etree.fromstring(z.read(n))
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            ln = etree.QName(el).localname
            if ln == "p":
                parts.append("\n")
            elif ln == "t" and el.text:
                parts.append(el.text)
            elif ln == "tab":
                parts.append(" ")
            if ln == "t" and el.tail and el.tail.strip():
                parts.append(el.tail)
    return "".join(parts)


_HWP_EXT_CTRL = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23}


def hwp_text(b):
    """옛 한글(hwp 5.0) = OLE 파일의 BodyText/Section* 레코드 중 문단 글자(태그 67)."""
    if olefile is None:
        return None
    ole = olefile.OleFileIO(io.BytesIO(b))
    try:
        if not ole.exists("FileHeader"):
            return None
        hdr = ole.openstream("FileHeader").read()
        if len(hdr) > 36 and hdr[36] & 2:       # 암호 문서
            return None
        comp = len(hdr) > 36 and hdr[36] & 1
        secs = sorted((e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText" and e[1][7:].isdigit()),
                      key=lambda e: int(e[1][7:]))
        out = []
        for e in secs:
            raw = ole.openstream(e).read()
            data = zlib.decompress(raw, -15) if comp else raw
            i = 0
            while i + 4 <= len(data):
                h = struct.unpack_from("<I", data, i)[0]
                i += 4
                tag, size = h & 0x3FF, (h >> 20) & 0xFFF
                if size == 0xFFF:
                    size = struct.unpack_from("<I", data, i)[0]
                    i += 4
                if tag == 67:
                    w, k, s = data[i:i + size], 0, []
                    while k + 2 <= len(w):
                        c = struct.unpack_from("<H", w, k)[0]
                        if c in _HWP_EXT_CTRL:      # 표·그림 등 확장 컨트롤 = 8글자 폭
                            k += 16
                            continue
                        if c in (10, 13):
                            s.append("\n")
                        elif c >= 32:
                            s.append(chr(c))
                        k += 2
                    out.append("".join(s))
                    out.append("\n")
                i += size
        return "".join(out)
    finally:
        ole.close()


def pdf_text(b):
    if pypdf is None:
        return None
    reader = pypdf.PdfReader(io.BytesIO(b))
    return "\n".join((pg.extract_text() or "") for pg in reader.pages[:6])


def text_from_bytes(b):
    """내용(앞 몇 바이트)으로 형식을 가려 글자를 꺼낸다 → (형식, 글자 또는 None)."""
    if not b:
        return "none", None
    try:
        if b[:4] == b"PK\x03\x04":
            z = zipfile.ZipFile(io.BytesIO(b))
            if any(n.startswith("Contents/section") for n in z.namelist()):
                return "hwpx", hwpx_text(b)
            return "zip", None
        if b[:4] == b"\xd0\xcf\x11\xe0":
            return "hwp", hwp_text(b)
        if b[:4] == b"%PDF":
            return "pdf", pdf_text(b)
        if b[:3] == b"\xff\xd8\xff" or b[:4] == b"\x89PNG":
            return "img", None
    except Exception:
        return "broken", None
    return "other", None


def deadline_from_text(text, posted=None):
    """꺼낸 글자에서 접수 마감·시작 → (마감, 시작). 게시일보다 앞선 마감·엉뚱한 연도는 버린다."""
    if not text or not text.strip():
        return None, None
    t = re.sub(r"[ \t]+", " ", text)
    doc = "<div>" + _html.escape(t).replace("\n", "<br>") + "</div>"
    dl = parsers.extract_deadline(doc)
    st = parsers.extract_apply_start(doc)
    if dl:
        if posted and dl < posted:
            return None, None
        if abs(int(dl[:4]) - date.today().year) > 1:
            return None, None
    return dl, st


# ── 상세 화면에서 첨부·그림·접수 페이지 찾기 ──────────────────
def _content_soup(html):
    soup = BeautifulSoup(html, "lxml")
    for el in soup.find_all(["nav", "header", "footer", "script", "style", "noscript"]):
        el.decompose()
    for el in soup.select(parsers._CHROME_SEL):
        el.decompose()
    return soup


def find_files(html, base_url):
    """첨부 링크 → [(이름, URL, 'text'|'img')] — '공고'가 든 이름 먼저, 서식(지원서·동의서 등)은 뺀다."""
    soup = BeautifulSoup(html, "lxml")
    m = SAEOL_BASE_RE.search(html)
    saeol = m.group(1) if m else None
    out, seen = [], set()
    for a in soup.find_all("a"):
        txt = a.get_text(" ", strip=True)
        href = str(a.get("href") or "").strip()
        oc = str(a.get("onclick") or "")
        if href.lower().startswith("javascript:"):
            oc, href = oc + " " + href, ""
        if href == "#":
            href = ""
        mt = EXT_RE.search(txt)
        name = txt[:mt.end()].strip() if mt else None
        url = None
        if href:
            if not name:
                mh = EXT_RE.search(href)
                if mh:
                    name = href[:mh.end()].rsplit("/", 1)[-1]
            if name:
                url = urljoin(base_url, href)
        if not url and oc:
            sc = SAEOL_CALL_RE.search(oc)
            if sc and saeol:
                url = (saeol + "?user_file_nm=" + quote(sc.group(1)) + "&sys_file_nm=" + quote(sc.group(2))
                       + "&file_path=" + quote(sc.group(3)))
                name = name or sc.group(1)
            elif name:
                mj = JS_URL_RE.search(oc)
                if mj:
                    url = urljoin(base_url, mj.group(1))
        if not (url and name) or url in seen:
            continue
        if FORM_RE.search(name) and "공고" not in name:
            continue
        seen.add(url)
        kind = "img" if re.search(r"\.(jpe?g|png)$", name, re.I) else "text"
        out.append((name, url, kind))
    out.sort(key=lambda x: 0 if "공고" in x[0] else 1)
    return out


def find_images(html, base_url):
    """본문 속 그림(공고문을 그림으로 붙인 경우) — 아이콘·로고·메뉴 그림은 뺀다."""
    out = []
    for img in _content_soup(html).find_all("img"):
        src = str(img.get("src") or "").strip()
        if not src or src.startswith("data:") or IMG_SKIP_RE.search(src):
            continue
        w = str(img.get("width") or "").rstrip("px").strip()
        if w.isdigit() and int(w) < 200:
            continue
        u = urljoin(base_url, src)
        if u not in out:
            out.append(u)
    return out


def find_recruit_links(html, base_url):
    """본문에 걸린 외부 접수 페이지(인크루트 등)."""
    soup = _content_soup(html)
    host0 = (urlsplit(base_url).hostname or "").lower()
    urls = []
    for a in soup.find_all("a", href=True):
        u = urljoin(base_url, str(a["href"]))
        h = (urlsplit(u).hostname or "").lower()
        if not h or h == host0 or not u.startswith("http"):
            continue
        if RECRUIT_HOST_RE.search(h) or RECRUIT_TEXT_RE.search(a.get_text(" ", strip=True)):
            urls.append(u)
    for u in URL_IN_TEXT_RE.findall(soup.get_text(" ", strip=True)):
        h = (urlsplit(u).hostname or "").lower()
        if h and RECRUIT_HOST_RE.search(h):
            urls.append(u)
    uniq = []
    for u in urls:
        if u not in uniq:
            uniq.append(u)
    return uniq[:2]


def _norm(s):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", re.sub(r"\[[^\]]*\]", "", s or ""))


def _dice(a, b):
    if len(a) < 2 or len(b) < 2:
        return 0.0
    A = [a[i:i + 2] for i in range(len(a) - 1)]
    B = [b[i:i + 2] for i in range(len(b) - 1)]
    pool, hit = list(B), 0
    for g in A:
        if g in pool:
            pool.remove(g)
            hit += 1
    return 2 * hit / (len(A) + len(B))


def deadline_near_title(text, title, posted=None):
    """여러 공고가 나열된 접수 페이지 글자에서 '같은 제목' 바로 옆의 기간만 읽는다."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    key = _norm(title)
    best, bi = 0.0, -1
    for i, ln in enumerate(lines):
        sc = _dice(key, _norm(ln))
        if sc > best:
            best, bi = sc, i
    if best < 0.6:
        return None, None

    # 제목 바로 옆 줄부터 한 줄씩 넓혀 가며 읽는다 — 멀리 있는 다른 공고의 기간을 집지 않도록
    def _grow(pick):
        for n in range(1, 5):
            r = deadline_from_text(" ".join(pick(n)), posted)
            if r[0]:
                return n, r
        return 99, (None, None)
    nb, r1 = _grow(lambda n: lines[max(0, bi - n):bi])
    na, r2 = _grow(lambda n: lines[bi + 1:bi + 1 + n])
    if r1[0] and r2[0]:
        return r1 if nb <= na else r2
    return r1 if r1[0] else r2


def _ascii(u):
    return quote(u, safe=":/?&=%#+,;@~!$'()*[]")


def _download(cl, url, referer):
    try:
        with cl.stream("GET", _ascii(url), headers={"Referer": _ascii(referer)}) as r:
            if r.status_code != 200:
                return None
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES:
                    return None
            return bytes(buf)
    except Exception:
        return None


def find_deadline(dhtml, url, title, engine, settings, posted=None):
    """본문 밖(첨부·외부 접수 페이지·그림)에서 마감일 → (마감, 시작, 어디서) / 못 찾으면 (None, None, None)."""
    if _budget["left"] <= 0:
        return None, None, None
    _budget["left"] -= 1
    html = dhtml or ""
    # ① 자바스크립트 화면이라 본문이 비었으면 브라우저 엔진으로 다시 연다(중랑문화재단)
    if engine != "playwright" and len(BeautifulSoup(html, "lxml").get_text(" ", strip=True)) < 200:
        try:
            html = fetchmod.fetch(url, "playwright", settings)
            dl, st = parsers.extract_deadline(html), parsers.extract_apply_start(html)
            if dl:
                return dl, st, "브라우저로 연 본문"
        except Exception:
            pass
    files = find_files(html, url)
    cl = httpx.Client(headers={"User-Agent": UA}, timeout=30, follow_redirects=True,
                      verify=getattr(fetchmod, "_SSL", False))
    try:
        warmed = False
        img_bytes = []
        # ② 글자 첨부
        n = 0
        for name, fu, kind in files:
            if kind != "text" or n >= MAX_FILES:
                continue
            if not warmed:      # 글 화면을 먼저 열어야 내려받히는 곳(종로문화재단 첨부)
                try:
                    cl.get(_ascii(url))
                except Exception:
                    pass
                warmed = True
            n += 1
            b = _download(cl, fu, url)
            k, text = text_from_bytes(b)
            if k == "img":
                img_bytes.append(b)
                continue
            dl, st = deadline_from_text(text, posted)
            if dl:
                return dl, st, "첨부 " + k
        # ③ 외부 접수 페이지
        for ru in find_recruit_links(html, url):
            try:
                ph = fetchmod.fetch(ru, "playwright", settings)
            except Exception:
                continue
            ptext = BeautifulSoup(ph, "lxml").get_text("\n", strip=True)
            dl, st = deadline_near_title(ptext, title, posted)
            if dl:
                return dl, st, "접수 페이지"
        # ④ 그림 글자 인식 — 공고문 그림 첨부 먼저, 다음 본문 그림. 그림이 이어지는 공고문이라 글자를 이어 붙여 본다
        if ocr_ready():
            queue = [fu for _, fu, kind in files if kind == "img"] + find_images(html, url)
            texts, used = [], 0
            for b in img_bytes:
                texts.append(ocr_bytes(b) or "")
                used += 1
            for iu in queue:
                if used >= MAX_IMAGES:
                    break
                if not warmed:
                    try:
                        cl.get(_ascii(url))
                    except Exception:
                        pass
                    warmed = True
                b = _download(cl, iu, url)
                if not b or len(b) < MIN_IMAGE_BYTES or text_from_bytes(b)[0] != "img":
                    continue
                used += 1
                texts.append(ocr_bytes(b) or "")
                dl, st = deadline_from_text("\n".join(texts), posted)
                if dl:
                    return dl, st, "그림 글자 인식"
            if texts:
                dl, st = deadline_from_text("\n".join(texts), posted)
                if dl:
                    return dl, st, "그림 글자 인식"
    finally:
        cl.close()
    return None, None, None


def _lib_hits_text(text):
    """글자에서 사서·도서관 자리 단서 수(본문 확인과 같은 기준 — '사서 자격' 같은 말은 뺀다)."""
    t = parsers._LIB_BODY_FALSE_RE.sub(" ", text or "")
    return len(parsers._LIB_BODY_RE.findall(t))


# 공단·재단의 NCS 직무기술서에는 직무와 상관없이 '기관 주요사업(체육문화·도서관·주차 …)' 칸이 붙는다 →
# 사서와 무관한 직무 이름이 붙은 직무기술서는 사서·도서관 단서로 세지 않는다
# (동대문구시설관리공단 '기간제근로자(수영지도, 사무)'가 도서관 공고로 잡힘, 2026-12-23).
_JOBDESC_RE = re.compile(r"직무\s*(?:기술서|설명서|설명\s*자료)\s*[(\[〔【]\s*([^)\]〕】]+)")
_LIB_POSITION_RE = re.compile(r"사서|도서|자료|열람|문헌|독서|북")


def other_job_description(name):
    """'직무기술서(수영지도).pdf'처럼 사서와 무관한 직무 이름이 붙은 직무기술서인가(이름 없는 직무기술서는 아님)."""
    m = _JOBDESC_RE.search(name or "")
    return bool(m) and not _LIB_POSITION_RE.search(m.group(1))


def library_job_in_files(html, url, settings, posted=None, need=2):
    """본문이 공고문 첨부·그림뿐인 기관 공채(서초문화재단 '직원 채용 공고' — 공고문이 그림 7장, 2026-12-20)에서
    첨부 글자·그림 글자 인식으로 사서·도서관 자리를 센다 → (자리 있음?, 마감, 시작).
    같은 글자에서 마감일도 읽어 두어 나중에 다시 내려받지 않게 한다. 단서가 need 개 모이면 바로 멈춘다."""
    if _budget["left"] <= 0:
        return False, None, None
    _budget["left"] -= 1
    files = find_files(html or "", url)
    texts, hits = [], 0
    cl = httpx.Client(headers={"User-Agent": UA}, timeout=30, follow_redirects=True,
                      verify=getattr(fetchmod, "_SSL", False))
    try:
        try:
            cl.get(_ascii(url))
        except Exception:
            pass
        for name, fu, kind in [f for f in files if f[2] == "text" and not other_job_description(f[0])][:MAX_FILES]:
            k, t = text_from_bytes(_download(cl, fu, url))
            if t:
                texts.append(t)
                hits += _lib_hits_text(t)
            if hits >= need:
                break
        if hits < need and ocr_ready():
            imgs = [fu for _, fu, kind in sorted(files, key=lambda f: f[0]) if kind == "img"]
            if not imgs:
                imgs = find_images(html or "", url)
            for iu in imgs[:4]:
                b = _download(cl, iu, url)
                if not b or len(b) < MIN_IMAGE_BYTES or text_from_bytes(b)[0] != "img":
                    continue
                t = ocr_bytes(b) or ""
                texts.append(t)
                hits += _lib_hits_text(t)
                if hits >= need:
                    break
    finally:
        cl.close()
    if hits < need:
        return False, None, None
    dl, st = deadline_from_text("\n".join(texts), posted)
    return True, dl, st
