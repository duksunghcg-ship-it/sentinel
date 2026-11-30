#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nonquant_compute.py v1.0 (2026-11-30) — 비정량 신호(S1·S2·S3) 코드 판정

SSOT §2-⑤(카운트 확정 권한은 저장소 자동 산출 단독)에 맞춰, 사람이나 주간 브리핑이 판정하던
비정량 신호를 임계표 §1·§1-2 규칙대로 코드가 판정한다. run_sentinel.py 직전에 돈다.

  입력  state/nonquant.json(직전 판정) · state/nonquant_observed.json(주간 브리핑 관측값)
        ssot/ref/cape_monthly.csv · ssot/ref/finra_margin_debit.csv · cache/cache_GDP.csv
  출력  state/nonquant.json 갱신, ssot/ref/*.csv 에 새 달 추가, cache/cache_GDP.csv 갱신

  S1 CAPE      관측값 > 월간 전 기간 분포의 80백분위(SSOT §2-⑧ 선형보간, 엄격 부등호)
  S2 버핏(미)  관측값 > 150
  S3 신용잔고  (FINRA 차변 잔고 ÷ 명목 GDP) 최신 달 > 1997-01 이후 전 기간 평균 + 1표준편차
  S5           기준 분포 미보유 — 판정하지 않고 직전 판정을 그대로 둔다(미결 항목에서 다룸)

관측값이 없거나 묵었으면 직전 판정을 승계하고 stale=true 를 붙인다. 이월 값으로 상태를 바꾸지 않는다.
이 스크립트가 실패해도 nonquant.json 은 그대로 남고 일간 산출은 계속된다(워크플로에서 실패 허용).
"""
import argparse, csv, json, os, statistics, sys, urllib.request
from datetime import date, datetime, timezone

STALE_DAYS = {"S1": 14, "S2": 14, "S3": 75}


def load(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return d


def pctl(vals, p):
    s = sorted(vals)
    x = p * (len(s) - 1)
    lo = int(x)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (x - lo)


def age_days(d, today):
    d = d if len(d) == 10 else d + "-01"
    return (today - date.fromisoformat(d)).days


def refresh_gdp(path, log):
    key = os.environ.get("FRED_API_KEY")
    url = (f"https://api.stlouisfed.org/fred/series/observations?series_id=GDP&api_key={key}&file_type=json"
           if key else "https://fred.stlouisfed.org/graph/fredgraph.csv?id=GDP")
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "sentinel-bot"}),
                                     timeout=20).read().decode("utf-8")
        if key:
            obs = [(o["date"], o["value"]) for o in json.loads(raw)["observations"] if o["value"] != "."]
        else:
            obs = [tuple(l.split(",")) for l in raw.strip().splitlines()[1:]]
        if len(obs) > 300:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write("observation_date,GDP\n" + "".join(f"{d},{v}\n" for d, v in obs))
            log.append(f"GDP 갱신 {obs[-1][0]}")
    except Exception as e:
        log.append(f"GDP 갱신 실패({type(e).__name__}) — 캐시 사용")
    gdp = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            gdp[r["observation_date"][:7]] = float(r["GDP"])
    return gdp


def append_ref(path, field, rows_new, src_col=None, src=None):
    with open(path, encoding="utf-8") as f:
        rd = list(csv.DictReader(f))
    have = {r["ym"] for r in rd}
    add = [(ym, v) for ym, v in sorted(rows_new.items()) if ym not in have]
    if add:
        with open(path, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            for ym, v in add:
                w.writerow([ym, v] + ([src] if src_col else []))
    return [a[0] for a in add]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state")
    ap.add_argument("--ref", default="ssot/ref")
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--today")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    today = date.fromisoformat(a.today) if a.today else date.today()
    nq_path = os.path.join(a.state, "nonquant.json")
    nq = load(nq_path, None)
    if nq is None:
        print("nonquant.json 없음 — 건너뜀"); return 0
    obs = load(os.path.join(a.state, "nonquant_observed.json"), {"signals": {}}).get("signals", {})
    sig = nq.setdefault("signals", {})
    log, changed = [], False
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ── S1 CAPE ─────────────────────────────────────────
    cape_path = os.path.join(a.ref, "cape_monthly.csv")
    o = obs.get("S1")
    cur = sig.get("S1", {})
    if o and (not cur.get("as_of") or o["as_of"] >= cur.get("as_of", "")):
        if not a.dry_run:
            added = append_ref(cape_path, "cape", {o["as_of"][:7]: o["value"]}, src_col=True, src="주간 관측")
            if added:
                log.append(f"S1 기준 분포에 {added} 추가")
        with open(cape_path, encoding="utf-8") as f:
            vals = [float(r["cape"]) for r in csv.DictReader(f)]
        cut = pctl(vals, 0.80)
        v = float(o["value"])
        rank = sum(x < v for x in vals) / len(vals) * 100
        st = "active" if v > cut else "inactive"
        sig["S1"] = dict(cur, state=st, value=v, as_of=o["as_of"], source="multpl.com", stale=False,
                         cut=round(cut, 2), pct_rank=round(rank, 1), headroom_pct=round(abs(v - cut) / v * 100, 1),
                         method=f"월간 {len(vals)}개월 분포 80백분위 {cut:.2f} 대비(현재 {rank:.1f}백분위)",
                         judged_at=stamp, note=f"코드 판정 {today}")
        log.append(f"S1 {v} > {cut:.2f}? → {st}")
        changed = True

    # ── S2 버핏(미국) ───────────────────────────────────
    o = obs.get("S2")
    cur = sig.get("S2", {})
    if o and (not cur.get("as_of") or o["as_of"] >= cur.get("as_of", "")):
        v = float(o["value"])
        st = "active" if v > 150 else "inactive"
        sig["S2"] = dict(cur, state=st, value=v, as_of=o["as_of"], source="GuruFocus", stale=False, cut=150,
                         headroom_pct=round(abs(v - 150) / v * 100, 1), method="고정 임계 150% 대비",
                         judged_at=stamp, note=f"코드 판정 {today}. KR 버핏지표는 참고치(카운트 미산입)")
        log.append(f"S2 {v} > 150? → {st}")
        changed = True

    # ── S3 신용잔고/GDP ─────────────────────────────────
    finra_path = os.path.join(a.ref, "finra_margin_debit.csv")
    o = obs.get("S3") or {}
    if o.get("months") and not a.dry_run:
        added = append_ref(finra_path, "debit_mm", {k: int(v) for k, v in o["months"].items()})
        if added:
            log.append(f"S3 기준 파일에 {added} 추가")
    with open(finra_path, encoding="utf-8") as f:
        debit = {r["ym"]: int(r["debit_mm"]) for r in csv.DictReader(f)}
    gdp = refresh_gdp(os.path.join(a.cache, "cache_GDP.csv"), log) if not a.dry_run else \
        {r["observation_date"][:7]: float(r["GDP"]) for r in csv.DictReader(open(os.path.join(a.cache, "cache_GDP.csv")))}
    gq = sorted(gdp)

    def gdp_for(ym):
        y, m = map(int, ym.split("-"))
        q = f"{y}-{((m - 1) // 3) * 3 + 1:02d}"
        c = [k for k in gq if k <= q]
        return gdp[c[-1]] if c else None

    ratio = [(k, debit[k] / 1000 / gdp_for(k) * 100) for k in sorted(debit) if gdp_for(k)]
    vals = [r for _, r in ratio]
    mu, sd = statistics.mean(vals), statistics.stdev(vals)
    cut = mu + sd
    last_ym, last = ratio[-1]
    cur = sig.get("S3", {})
    if cur.get("as_of") != last_ym or cur.get("cut") != round(cut, 3) or "ratio" not in cur:
        st = "active" if last > cut else "inactive"
        sig["S3"] = dict(cur, state=st, value=round(debit[last_ym] / 1e6, 3), as_of=last_ym, source="FINRA",
                         ratio=round(last, 3), cut=round(cut, 3), stale=False,
                         headroom_pct=round(abs(last - cut) / last * 100, 1),
                         method=f"GDP 대비 {last:.2f}%, 기준 평균+1σ {cut:.2f}%({ratio[0][0]}~{last_ym} {len(vals)}개월)",
                         judged_at=stamp, note=f"코드 판정 {today}. 값은 조 달러, 판정은 GDP 대비 비율")
        log.append(f"S3 {last_ym} {last:.3f}% > {cut:.3f}%? → {st}")
        changed = True

    # ── 신선도: 관측이 끊기면 상태는 승계, stale 표시 ─────
    for k, lim in STALE_DAYS.items():
        s = sig.get(k)
        if s and s.get("as_of"):
            old = age_days(s["as_of"], today) > lim
            if bool(s.get("stale")) != old:
                s["stale"] = old
                changed = True
                if old:
                    log.append(f"{k} 값 기준일 {s['as_of']} 이 {lim}일 넘게 묵음 — 직전 판정 승계")
    if "S5" in sig and not sig["S5"].get("method"):
        sig["S5"]["method"] = "기준 분포 미보유 — 직전 판정 유지(미결 항목 참조)"
        changed = True

    if changed and not a.dry_run:
        nq["as_of"] = today.isoformat()
        nq["_설명"] = ("비정량 신호의 현행 판정. S1·S2·S3은 engine/nonquant_compute.py 가 임계표 §1-2 규칙으로 판정하고, "
                     "값은 주간 브리핑이 state/nonquant_observed.json 에 남긴 관측값을 쓴다. S5와 pending은 사람이 PR로 고친다. "
                     "state = active | inactive | carry | manual_missing")
        with open(nq_path, "w", encoding="utf-8") as f:
            json.dump(nq, f, ensure_ascii=False, indent=2)
    print("\n".join(log) if log else "비정량: 변경 없음")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # 일간 산출을 막지 않는다
        print(f"::warning::nonquant_compute 실패 — 직전 판정 유지: {type(e).__name__} {e}")
        sys.exit(0)
