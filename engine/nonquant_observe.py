#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nonquant_observe.py v1.0 (2026-11-30) — 주간 브리핑이 웹에서 읽은 비정량 관측값을 검증해 기록한다

자동 실행 환경(GitHub Actions)에서는 multpl·GuruFocus·FINRA가 막혀 있어(2026-11-30 실측),
값 읽기만 주간 브리핑 세션(Exa 본문 읽기)이 맡고 판정은 nonquant_compute.py 가 코드로 한다.
이 스크립트는 판정하지 않는다. 값이 그럴듯한지만 확인해 state/nonquant_observed.json 에 쓰고
state/nonquant_observed_log.csv 에 한 줄씩 남긴다.

사용(예):
  python3 engine/nonquant_observe.py --s1 38.21 --s1-asof 2026-11-23 \
      --s2 220.5 --s2-asof 2026-11-27 \
      --s3 "2026-10:1448360,2026-09:1480054,2026-08:1453832"
  값을 못 읽은 신호는 인자를 빼면 된다(직전 관측 유지).
검증 실패 시 종료 코드 2와 사유를 출력하고 파일을 고치지 않는다.
"""
import argparse, csv, json, os, sys
from datetime import date, datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OBS = os.path.join(ROOT, "state", "nonquant_observed.json")
LOG = os.path.join(ROOT, "state", "nonquant_observed_log.csv")
FINRA = os.path.join(ROOT, "ssot", "ref", "finra_margin_debit.csv")
NQ = os.path.join(ROOT, "state", "nonquant.json")

RANGE = {"S1": (5, 70), "S2": (50, 400)}
MAX_JUMP = {"S1": 0.15, "S2": 0.15}       # 직전 값 대비 15% 넘게 다르면 오독 의심


def load(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return d


def date_error(s, name):
    try:
        d = date.fromisoformat(s)
    except Exception:
        return f"{name} 기준일 형식 오류: {s} (YYYY-MM-DD)"
    if d > date.today():
        return f"{name} 기준일이 미래임: {s}"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--s1", type=float); ap.add_argument("--s1-asof")
    ap.add_argument("--s2", type=float); ap.add_argument("--s2-asof")
    ap.add_argument("--s3", help="YYYY-MM:금액(백만 달러) 쉼표 구분, FINRA 표의 Debit Balances 열")
    a = ap.parse_args()

    obs = load(OBS, {"signals": {}})
    nq = load(NQ, {"signals": {}}).get("signals", {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    errs, log = [], []

    for k, v, d, src in (("S1", a.s1, a.s1_asof, "multpl.com"), ("S2", a.s2, a.s2_asof, "GuruFocus")):
        if v is None:
            continue
        if not d:
            errs.append(f"{k} 기준일 없음"); continue
        e = date_error(d, k)
        if e:
            errs.append(e); continue
        lo, hi = RANGE[k]
        if not lo <= v <= hi:
            errs.append(f"{k} 값 {v} 이 허용 범위 {lo}~{hi} 밖"); continue
        prev = (obs["signals"].get(k) or nq.get(k) or {}).get("value")
        if prev and abs(v / float(prev) - 1) > MAX_JUMP[k]:
            errs.append(f"{k} 값 {v} 이 직전 {prev} 대비 {abs(v/float(prev)-1)*100:.0f}% 차이 — 오독 의심"); continue
        obs["signals"][k] = dict(value=v, as_of=d, source=src, observed_at=now)
        log.append([now, k, v, d, src])

    if a.s3:
        ref = {r["ym"]: int(r["debit_mm"]) for r in csv.DictReader(open(FINRA, encoding="utf-8"))}
        months = {}
        for part in a.s3.split(","):
            try:
                ym, val = part.strip().split(":")
                datetime.strptime(ym, "%Y-%m")
                months[ym] = int(float(val.replace("_", "")))
            except Exception:
                errs.append(f"S3 항목 형식 오류: {part}")
        overlap = [m for m in months if m in ref]
        bad = [f"{m}: 입력 {months[m]:,} / 기준 {ref[m]:,}" for m in overlap if months[m] != ref[m]]
        # FINRA는 과거 달을 고쳐 게시하기도 하므로, 겹치는 달이 다르면 자동 반영하지 않고 사람에게 넘긴다
        if bad:
            errs.append("S3 겹치는 달 값 불일치(오독 또는 FINRA 정정 — 확인 필요): " + "; ".join(bad))
        elif not overlap and months:
            errs.append("S3 기준 파일과 겹치는 달이 없어 대조 불가 — 표의 최근 13개월을 모두 넣을 것")
        else:
            new = {m: v for m, v in months.items() if m not in ref}
            last = max(ref)
            for m in sorted(new):
                y, mo = map(int, last.split("-"))
                nxt = f"{y + (mo == 12)}-{mo % 12 + 1:02d}"
                if m != nxt:
                    errs.append(f"S3 새 달 {m} 이 기준 파일 마지막 달 {last} 바로 다음이 아님"); break
                last = m
            else:
                obs["signals"]["S3"] = dict(months=new, overlap_checked=len(overlap), source="FINRA", observed_at=now)
                for m, v in sorted(new.items()):
                    log.append([now, "S3", v, m, "FINRA"])
                if not new:
                    obs["signals"]["S3"] = dict(months={}, overlap_checked=len(overlap), source="FINRA",
                                                observed_at=now, note="새 달 없음")
                    log.append([now, "S3", "", "새 달 없음", "FINRA"])

    if errs:
        print("[거부] " + " | ".join(errs))
        if log:
            print("[참고] 검증을 통과한 항목도 이번에는 기록하지 않음 — 문제 항목을 빼고 다시 실행할 것")
        return 2
    if not log:
        print("[변경 없음] 넣은 값이 없음")
        return 0
    obs["as_of"] = now
    with open(OBS, "w", encoding="utf-8") as f:
        json.dump(obs, f, ensure_ascii=False, indent=2)
    new_log = not os.path.exists(LOG)
    with open(LOG, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new_log:
            w.writerow(["observed_at", "signal", "value", "as_of", "source"])
        w.writerows(log)
    print("[기록] " + "; ".join(f"{r[1]} {r[2]} ({r[3]})" for r in log))
    return 0


if __name__ == "__main__":
    sys.exit(main())
