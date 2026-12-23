"""regress.py — 실제 공고 화면으로 하는 고정 회귀 시험(2026-12-23 도입).

tools/parser_cases.py 가 오류 유형마다 짧은 예시로 판독기를 점검한다면, 이 도구는 하루치 수집 화면을
저장해 두고 그 화면으로 전체 수집(직접 수집 소스)을 인터넷 없이 다시 돌려, 후보마다의 판정
(수집 / 결과글 / 마감 지남 / 도서관 무관 …)·마감일과 최종 목록을 '승인값'과 비교한다.
판독 규칙을 고친 뒤 돌려서 의도하지 않은 변화(다른 소스의 공고가 빠지거나 마감일이 바뀌는 등)를 잡는다.

  py tools/regress.py capture [--replace]
        전체 수집을 한 번 돌리며(인터넷 필요, 30-40분, 우선순위 낮춤) 화면·첨부를 저장하고 승인값을 새로 만든다.
        결과는 jobs.partial.json 에만 쓴다(사이트용 docs/data/jobs.json 은 건드리지 않음).
  py tools/regress.py              (= check) 저장 자료로 다시 돌려 승인값과 비교. 차이가 있으면 종료 코드 1.
  py tools/regress.py accept       지금 코드의 결과를 새 승인값으로 — 차이를 원문과 대조해 새 값이 맞다고 확인한 뒤에만.
  py tools/regress.py fill         고친 코드가 새로 여는 화면·첨부(저장 자료에 없는 것)만 지금 받아 보탠다.

저장 자료(화면·첨부·직전 목록·승인값)는 저장소 밖 '../_근거/회귀시험/'(공개 저장소에 올리지 않음).
다시 돌릴 때는 '오늘'을 저장한 시각으로 고정하고, 포털·기록관리 단계는 건너뛴다(직접 수집 소스만 비교).
이 파일에는 개인 경로를 적지 않는다(공개 저장소). 경로는 전부 이 파일 위치 기준.
"""
import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True          # 저장소에 __pycache__ 를 만들지 않음
REPO = Path(__file__).resolve().parent.parent
DEFAULT_DIR = REPO.parent / "_근거" / "회귀시험"
KST = timezone(timedelta(hours=9))
MAX_FILE = 8 * 1024 * 1024              # 이보다 큰 첨부는 저장하지 않음(다시 돌릴 때는 '못 받음'으로 처리)
sys.path.insert(0, str(REPO))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _key(*parts):
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()


def _tessdata(root):
    """글자 인식 한국어 데이터 — 환경변수가 없으면 자료 폴더의 tessdata 를 쓴다(NAS 와 같은 kor 데이터)."""
    td = Path(root) / "tessdata"
    if not os.environ.get("TESSDATA_PREFIX") and (td / "kor.traineddata").exists():
        os.environ["TESSDATA_PREFIX"] = str(td)


def _low_priority():
    """무거운 전체 수집은 우선순위만 낮춘다(속도는 그대로). 브라우저 등 자식 프로세스도 이어받는다."""
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)   # BELOW_NORMAL_PRIORITY_CLASS
        except Exception:
            pass


def _git_desc():
    try:
        h = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "crawler",
                                "sources.yaml", "records.yaml"], capture_output=True, text=True).stdout.strip()
        return h + (" + 커밋 안 된 수정" if dirty else "")
    except Exception:
        return "?"


# ── 저장(capture) ──────────────────────────────────────────────────
def capture(root, replace=False):
    root = Path(root)
    if (root / "meta.json").exists():
        if not replace:
            sys.exit(f"이미 저장 자료가 있습니다: {root}\n새로 만들려면 --replace (옛 자료는 옆 폴더에 날짜를 붙여 보관)")
        old = json.loads((root / "meta.json").read_text(encoding="utf-8"))
        keep = root.with_name(root.name + "_" + old["captured_at"][:16].replace("-", "").replace(":", "").replace("T", "_"))
        keep.mkdir(parents=True, exist_ok=False)
        for name in ("pages", "files", "meta.json", "index.json", "expected.json", "expected_이전.json",
                     "prev_jobs.json", "capture_explain.json", "capture_log.txt"):
            if (root / name).exists():
                shutil.move(str(root / name), str(keep / name))
        print(f"옛 자료 보관: {keep}")
    (root / "pages").mkdir(parents=True, exist_ok=True)
    (root / "files").mkdir(parents=True, exist_ok=True)
    _tessdata(root)
    _low_priority()
    from crawler import main as M, fetch as F, attach as A

    started = datetime.now(KST)
    shutil.copyfile(M.OUT, root / "prev_jobs.json")      # 어제 목록(NEW·처음 본 날·안전만료 판정의 기준)
    index = {"pages": {}, "files": {}}
    orig_fetch, orig_dl = F.fetch, A._download

    def rec_fetch(url, engine, settings, timeout=None):
        html = orig_fetch(url, engine, settings, timeout=timeout)
        k = _key(url, engine)
        (root / "pages" / (k + ".html.gz")).write_bytes(gzip.compress((html or "").encode("utf-8")))
        index["pages"][k] = [url, engine]
        return html

    def rec_dl(cl, url, referer):
        b = orig_dl(cl, url, referer)
        if b is not None and len(b) <= MAX_FILE:
            k = _key(url)
            (root / "files" / (k + ".bin")).write_bytes(b)
            index["files"][k] = url
        return b

    F.fetch, A._download = rec_fetch, rec_dl
    argv = sys.argv
    sys.argv = ["crawler.main", "--crawl", "--explain", str(root / "capture_explain.json")]
    try:
        M.main()
    finally:
        sys.argv = argv
        F.fetch, A._download = orig_fetch, orig_dl
        if isinstance(sys.stdout, M._Tee):
            (root / "capture_log.txt").write_text(sys.stdout.text(), encoding="utf-8")
            sys.stdout = sys.stdout.orig
    meta = {"captured_at": started.isoformat(timespec="seconds"), "code": _git_desc(),
            "pages": len(index["pages"]), "files": len(index["files"])}
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    (root / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n저장: 화면 {meta['pages']}개 · 첨부 {meta['files']}개 → {root}")

    # 저장 자료로 다시 돌린 결과가 실제 수집과 같은지(도구 자체의 충실도) 확인한 뒤 승인값으로
    res = replay(root)
    cap = json.loads((root / "capture_explain.json").read_text(encoding="utf-8"))
    gap = compare(_summary({"rows": cap, "jobs": []}), _summary({"rows": res["rows"], "jobs": []}))
    print(f"실제 수집과 다시 돌린 결과의 후보 판정 차이: {len(gap)}건")
    for d in gap[:30]:
        print("  " + d)
    _write_expected(root, res)
    return 0


# ── 다시 돌리기(replay) ─────────────────────────────────────────────
def replay(root):
    root = Path(root)
    meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    frozen = datetime.fromisoformat(meta["captured_at"])
    _tessdata(root)
    from crawler import main as M, fetch as F, attach as A, parsers as P, classify as C, records as R

    class _FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen.astimezone(tz) if tz else frozen.replace(tzinfo=None)

    class _FrozenDate(date):
        @classmethod
        def today(cls):
            return frozen.date()

    misses = []

    def fake_fetch(url, engine, settings, timeout=None):
        p = root / "pages" / (_key(url, engine) + ".html.gz")
        if not p.exists():
            misses.append((url, engine))   # 저장할 때는 안 연 화면 — 코드가 바뀌어 새로 여는 화면(다시 돌릴 땐 '본문 열기 실패')
            raise RuntimeError("회귀시험 자료에 없는 화면")
        return gzip.decompress(p.read_bytes()).decode("utf-8")

    file_misses = []

    def fake_dl(cl, url, referer):
        p = root / "files" / (_key(url) + ".bin")
        if not p.exists():
            file_misses.append((url, referer))
            return None
        return p.read_bytes()

    saved = [(M, "_now"), (M, "time"), (M, "OUT"), (P, "datetime"), (C, "datetime"), (A, "date"),
             (F, "fetch"), (A, "_download"), (R, "fetch_shared"), (R, "collect_library_portals"), (R, "collect")]
    orig = [(mod, name, getattr(mod, name)) for mod, name in saved]
    M._now = lambda: frozen
    M.time = types.SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic)
    M.OUT = root / "prev_jobs.json"
    P.datetime = C.datetime = _FrozenDT
    A.date = _FrozenDate
    F.fetch, A._download = fake_fetch, fake_dl
    R.fetch_shared = lambda *a, **k: {}
    R.collect_library_portals = lambda *a, **k: []
    R.collect = lambda *a, **k: []
    buf = io.StringIO()
    try:
        with tempfile.TemporaryDirectory() as td:
            out, ex = Path(td) / "jobs.json", Path(td) / "explain.json"
            with contextlib.redirect_stdout(buf):
                M.crawl(M.load(), details=True, out=out, explain=str(ex))
            rows = json.loads(ex.read_text(encoding="utf-8"))
            jobs = json.loads(out.read_text(encoding="utf-8"))["jobs"]
    finally:
        for mod, name, val in orig:
            setattr(mod, name, val)
    return {"rows": rows, "jobs": jobs, "log": buf.getvalue(), "misses": misses, "file_misses": file_misses}


# ── 비교 ──────────────────────────────────────────────────────────
def _summary(res):
    cands = {}
    for r in res["rows"]:
        cands.setdefault(r["sid"], []).append([r["url"], r["title"], r["why"], r["deadline"]])
    jobs = sorted(([j.get("sid") or "", j.get("url") or "", j.get("title") or "", j.get("deadline"),
                    j.get("status")] for j in res["jobs"]), key=lambda x: (x[0], x[1]))
    return {"candidates": cands, "jobs": jobs}


def compare(exp, cur):
    diffs = []
    for sid in sorted(set(exp["candidates"]) | set(cur["candidates"])):
        e = {u: (t, w, d) for u, t, w, d in exp["candidates"].get(sid, [])}
        c = {u: (t, w, d) for u, t, w, d in cur["candidates"].get(sid, [])}
        for u in sorted(e.keys() - c.keys()):
            diffs.append(f"[후보 사라짐] {sid} — {(e[u][0] or '')[:50]} (전: {e[u][1]})")
        for u in sorted(c.keys() - e.keys()):
            diffs.append(f"[후보 생김] {sid} — {(c[u][0] or '')[:50]} (지금: {c[u][1]})")
        for u in sorted(e.keys() & c.keys()):
            if e[u] != c[u]:
                (t0, w0, d0), (t1, w1, d1) = e[u], c[u]
                what = f"{w0}{' ' + d0 if d0 else ''} → {w1}{' ' + d1 if d1 else ''}"
                if t0 != t1:
                    what += f" / 제목 「{(t0 or '')[:30]}」 → 「{(t1 or '')[:30]}」"
                diffs.append(f"[판정 바뀜] {sid} — {(t1 or '')[:50]}: {what}")
    ej = {(j[0], j[1]): j for j in exp["jobs"]}
    cj = {(j[0], j[1]): j for j in cur["jobs"]}
    for k in sorted(ej.keys() - cj.keys()):
        diffs.append(f"[목록에서 빠짐] {k[0]} — {ej[k][2][:50]} (마감 {ej[k][3]})")
    for k in sorted(cj.keys() - ej.keys()):
        diffs.append(f"[목록에 들어옴] {k[0]} — {cj[k][2][:50]} (마감 {cj[k][3]})")
    for k in sorted(ej.keys() & cj.keys()):
        if ej[k] != cj[k]:
            diffs.append(f"[목록 값 바뀜] {k[0]} — {cj[k][2][:50]}: 제목·마감·상태 {ej[k][2:]} → {cj[k][2:]}")
    return diffs


def _write_expected(root, res):
    root = Path(root)
    p = root / "expected.json"
    if p.exists():
        shutil.copyfile(p, root / "expected_이전.json")
    cur = _summary(res)
    cur["accepted_at"] = datetime.now(KST).isoformat(timespec="seconds")
    cur["code"] = _git_desc()
    p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    n = sum(len(v) for v in cur["candidates"].values())
    print(f"승인값 저장: 소스 {len(cur['candidates'])}곳 · 후보 {n}건 · 목록 {len(cur['jobs'])}건 → {p}")


def check(root):
    root = Path(root)
    if not (root / "expected.json").exists():
        print(f"저장 자료가 없습니다: {root}\n먼저: py tools/regress.py capture")
        return 2
    exp = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    t0 = time.monotonic()
    res = replay(root)
    cur = _summary(res)
    diffs = compare(exp, cur)
    n = sum(len(v) for v in cur["candidates"].values())
    print(f"회귀 시험 — 자료 {meta['captured_at'][:16]} · 승인 {exp.get('accepted_at', '?')[:16]} "
          f"({exp.get('code', '?')}) · 소스 {len(cur['candidates'])}곳 · 후보 {n}건 · 목록 {len(cur['jobs'])}건 "
          f"· {time.monotonic() - t0:.0f}초")
    if res["misses"]:
        print(f"※ 저장 자료에 없는 화면 {len(res['misses'])}개를 열려고 함 — 코드가 바뀌어 새로 여는 화면이라 다시 돌릴 땐 "
              f"'본문 열기 실패'로 나온다(실제 수집에서는 정상 판정). 많아지면 capture --replace 로 자료를 새로:")
        for u, _e in res["misses"][:10]:
            print("    " + u[:150])
        print("  → 그 화면만 지금 받아 자료에 보태려면: py tools/regress.py fill")
    if not diffs:
        print("차이 없음")
        return 0
    for d in diffs:
        print("  " + d)
    print(f"\n차이 {len(diffs)}건 — 원문과 대조해 새 값이 맞으면: py tools/regress.py accept")
    return 1


def fill(root, rounds=3):
    """지금 코드가 열려고 하는데 저장 자료에 없는 화면·첨부만 지금 받아 보탠다(있는 것은 덮어쓰지 않음).
    판정 규칙을 고쳐 예전엔 안 열던 글을 열게 됐을 때, 자료 전체를 다시 저장(capture, 30-40분)하지 않고 메우는 용도."""
    root = Path(root)
    _low_priority()
    from crawler import main as M, fetch as F, attach as A
    import httpx
    settings = M.load()["settings"]
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    for n in range(rounds):
        res = replay(root)
        todo_p = [m for m in dict.fromkeys(res["misses"])]
        todo_f = [m for m in dict.fromkeys(res["file_misses"])]
        if not todo_p and not todo_f:
            print("메울 화면·첨부 없음" if n == 0 else "다 메움")
            break
        print(f"{n + 1}회차: 화면 {len(todo_p)}개 · 첨부 {len(todo_f)}개 받기")
        for url, engine in todo_p:
            try:
                html = F.fetch(url, engine, settings)
            except Exception as e:
                print(f"  ✗ 화면 못 받음({type(e).__name__}): {url[:120]}")
                html = ""          # 빈 화면으로 저장 — 다음 회차에 또 받으려 하지 않게(실제 수집에서도 실패할 화면)
            k = _key(url, engine)
            (root / "pages" / (k + ".html.gz")).write_bytes(gzip.compress((html or "").encode("utf-8")))
            index["pages"][k] = [url, engine]
            time.sleep(1)
        with httpx.Client(headers={"User-Agent": A.UA}, timeout=30, follow_redirects=True,
                          verify=getattr(F, "_SSL", False)) as cl:
            for url, referer in todo_f:
                try:
                    cl.get(A._ascii(referer))
                except Exception:
                    pass
                b = A._download(cl, url, referer)
                if b is not None and len(b) <= MAX_FILE:
                    k = _key(url)
                    (root / "files" / (k + ".bin")).write_bytes(b)
                    index["files"][k] = url
                else:
                    print(f"  ✗ 첨부 못 받음: {url[:120]}")
        (root / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    meta["filled_at"] = datetime.now(KST).isoformat(timespec="seconds")
    meta["pages"], meta["files"] = len(index["pages"]), len(index["files"])
    (root / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"자료: 화면 {meta['pages']}개 · 첨부 {meta['files']}개 — 이제 py tools/regress.py 로 비교")
    return 0


def main():
    ap = argparse.ArgumentParser(description="실제 공고 화면으로 하는 회귀 시험")
    ap.add_argument("cmd", nargs="?", default="check", choices=["check", "capture", "accept", "fill"])
    ap.add_argument("--dir", default=str(DEFAULT_DIR), help="저장 자료 폴더(기본 = 저장소 옆 _근거/회귀시험)")
    ap.add_argument("--replace", action="store_true", help="capture: 옛 자료를 보관하고 새로 저장")
    a = ap.parse_args()
    if a.cmd == "capture":
        return capture(a.dir, a.replace)
    if a.cmd == "fill":
        return fill(a.dir)
    if a.cmd == "accept":
        _write_expected(a.dir, replay(a.dir))
        return 0
    return check(a.dir)


if __name__ == "__main__":
    sys.exit(main())
