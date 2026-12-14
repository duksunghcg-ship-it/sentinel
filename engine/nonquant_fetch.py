#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nonquant_fetch.py v1.0 (2026-11-30) — 비정량 관측값을 자동 실행에서 Exa로 직접 읽는다

자동 실행 환경에서 multpl·GuruFocus·FINRA 직접 접근은 막혀 있고(2026-11-30 실측),
예약 작업 세션은 저장소에 쓸 권한이 없다(2026-11-30 실측). 그래서 값 읽기를 자동 실행이
Exa 본문 읽기 API로 직접 하고, 검증·기록은 nonquant_observe.py 에 넘긴다. 판정은 하지 않는다.

환경변수 EXA_API_KEY 가 없으면 아무것도 하지 않고 끝낸다(직전 관측값 유지).
사용: python engine/nonquant_fetch.py [--dry-run] [--from-file 응답.json]
"""
import argparse, json, os, re, subprocess, sys, urllib.request
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
URLS = {
    "S1": "https://www.multpl.com/shiller-pe",
    "S2": "https://www.gurufocus.com/stock-market-valuations.php",
    "S3": "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics",
}
MON = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}


def parse_s1(text, today):
    m = re.search(r"Current Shiller PE Ratio:\s*([\d.]+)", text)
    d = re.search(r"(?:AM|PM)\s+E[SD]T,\s+\w{3}\s+([A-Z][a-z]{2})\s+(\d{1,2})", text)
    if not (m and d and d.group(1) in MON):
        return None
    y = today.year
    dt = date(y, MON[d.group(1)], int(d.group(2)))
    if dt > today:
        dt = date(y - 1, dt.month, dt.day)
    return float(m.group(1)), dt.isoformat()


def parse_s2(text):
    v = re.search(r"total market cap over GDP \(currently at ([\d.]+)%", text)
    d = re.search(r"As of (\d{4}-\d{2}-\d{2})", text)
    return (float(v.group(1)), d.group(1)) if v and d else None


def parse_s3(text):
    rows = re.findall(r"\|\s*([A-Z][a-z]{2})-(\d{2})\s*\|\s*([\d,]+)\s*\|", text)
    out = {}
    for mon, yy, val in rows:
        if mon in MON:
            out[f"20{yy}-{MON[mon]:02d}"] = int(val.replace(",", ""))
    return out or None


def exa_contents(key):
    body = json.dumps({"urls": list(URLS.values()), "text": {"maxCharacters": 20000}, "maxAgeHours": 24}).encode()
    req = urllib.request.Request("https://api.exa.ai/contents", data=body, method="POST",
                                 headers={"x-api-key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from-file")
    ap.add_argument("--today")
    a = ap.parse_args()
    today = date.fromisoformat(a.today) if a.today else date.today()
    if a.from_file:
        resp = json.load(open(a.from_file, encoding="utf-8"))
    else:
        key = os.environ.get("EXA_API_KEY")
        if not key:
            print("EXA_API_KEY 없음 — 비정량 자동 읽기 건너뜀(직전 관측값 유지)")
            write_status(dict(at=today.isoformat(), got=[], missing=["S1", "S2", "S3"], rejected="",
                              reason="저장소 비밀값 EXA_API_KEY 미등록(사용자 손 작업: Settings › Secrets and variables › Actions)"),
                         a.dry_run)
            return 0
        resp = exa_contents(key)
    texts = {}
    for r in resp.get("results", []):
        for k, u in URLS.items():
            if r.get("url", "").rstrip("/").startswith(u.rstrip("/")) or r.get("id", "") == u:
                texts[k] = r.get("text", "")
    for s in resp.get("statuses", []):
        if s.get("status") != "success":
            print(f"읽기 실패: {s.get('id')} {s.get('error')}")

    args, got = [], []
    s1 = parse_s1(texts.get("S1", ""), today)
    if s1:
        args += ["--s1", str(s1[0]), "--s1-asof", s1[1]]; got.append(f"S1 {s1[0]}({s1[1]})")
    s2 = parse_s2(texts.get("S2", ""))
    if s2:
        args += ["--s2", str(s2[0]), "--s2-asof", s2[1]]; got.append(f"S2 {s2[0]}%({s2[1]})")
    s3 = parse_s3(texts.get("S3", ""))
    if s3:
        args += ["--s3", ",".join(f"{k}:{v}" for k, v in sorted(s3.items(), reverse=True))]
        got.append(f"S3 {len(s3)}개월(최신 {max(s3)})")
    missing = [k for k, v in (("S1", s1), ("S2", s2), ("S3", s3)) if not v]
    print("읽음: " + ("; ".join(got) if got else "없음") + (f" / 못 읽음: {', '.join(missing)}" if missing else ""))
    status = dict(at=today.isoformat(), got=got, missing=missing, rejected="")
    if not args or a.dry_run:
        write_status(status, a.dry_run)
        return 0
    r = subprocess.run([sys.executable, os.path.join(HERE, "nonquant_observe.py")] + args,
                       capture_output=True, text=True)
    print(r.stdout.strip())
    if r.returncode == 2:   # 검증 거부: 통과한 신호만 다시 기록
        status["rejected"] = r.stdout.split("[참고]")[0].replace("[거부]", "").strip()[:300]
        bad = set(re.findall(r"(S[123])", r.stdout.split("[참고]")[0]))
        keep, i = [], 0
        while i < len(args):
            sig = args[i][2:4].upper()
            n = 4 if args[i] in ("--s1", "--s2") else 2
            if sig not in bad:
                keep += args[i:i + n]
            i += n
        if keep:
            r2 = subprocess.run([sys.executable, os.path.join(HERE, "nonquant_observe.py")] + keep,
                                capture_output=True, text=True)
            print("재기록(거부 신호 제외): " + r2.stdout.strip())
    write_status(status, False)
    return 0


def write_status(status, dry):
    """주간 브리핑이 [경고]로 볼 수 있게 읽기 결과를 남긴다."""
    if dry:
        return
    p = os.path.join(os.path.dirname(HERE), "state", "nonquant_fetch_status.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"::warning::nonquant_fetch 실패 — 직전 관측값 유지: {type(e).__name__} {str(e)[:160]}")
        sys.exit(0)
