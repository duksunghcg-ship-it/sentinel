#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ms_calls_score.py v1.1 (2026-12-15) — Master Strategist 판단 원장 자동 채점

목적  MS가 낸 확률 판단(「S&P500이 2027-06-30까지 고점 대비 20% 이상 빠질 확률 25%」 같은 것)이
      맞았는지를 사람 손 없이 채점한다. 잔고 화면이 없어도 돈다.
입력  ms/calls.csv      판단 원장(세션이 행 추가만 함. 형식은 ms/README.md)
시세  Yahoo Finance v8/finance/chart(1950년부터 일봉 종가). 기호가 「FRED:」로 시작하면 FRED API(비밀값 FRED_API_KEY,
      판정 산출과 같은 경로), 실패하면 저장소 cache/cache_<계열>.csv(판정 산출이 1차 취득분만 저장).
      FRED 웹 호스트(fredgraph)는 자동 실행 환경에서 상시 차단(sentinel_compute v1.3 실측)이라 쓰지 않는다.
출력  ms/scores.csv     판단 1건당 1행, 매 실행 시 전량 재생성
      ms/score.json     요약(월간 실행과 시작 점검이 읽음)
      ms/SCOREBOARD.md  사람이 읽는 성적표
채점  브라이어 점수 = (확률 − 결과)². 비교 기준은 두 가지:
      동전(0.25)과 역사 빈도(같은 사건이 기록일 이전 전체 역사에서 같은 기간 안에 일어난 비율.
      기록일 이전 자료만 쓰므로 판단 시점에 알 수 있던 기준임). 기준보다 낮아야 판단이 값을 더한 것이다.
      기록일 이전 자료가 10년이 안 되면(예: FRED 신용 스프레드는 최근 3년만 제공) 한 국면의 겹치는 표본이라 내지 않는다.
v1.1 FRED 예비 경로를 차단된 웹 호스트에서 저장소 캐시로 바꾸고, 10년 미만 자료의 역사 빈도를 내지 않음.
사건  drawdown  기록일 뒤 종가가 「고점」 대비 threshold% 이상 하락(고점 = peak 칸, 비우면 기록일까지의 최고 종가.
                기록일 뒤 새 고점이 나면 그 고점 기준). 일어나면 그날 확정, 마감일까지 없으면 0.
      above     기록일 뒤 마감일까지 종가가 threshold 이상인 날이 있음
      below     기록일 뒤 마감일까지 종가가 threshold 이하인 날이 있음
      end_above 마감일(휴장이면 직전 거래일) 종가가 threshold 이상
미취득·미확정은 추정으로 채우지 않는다. 상태는 진행·확정·오류 3종.
사용: python engine/ms_calls_score.py --dir ms [--no-fetch]
"""
import argparse
import bisect
import csv
import json
import os
import subprocess
import urllib.parse
import urllib.request
from collections import deque
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
KINDS = {"drawdown", "above", "below", "end_above"}
CALL_COLS = ["id", "recorded", "source", "claim", "kind", "symbol", "threshold",
             "peak", "deadline", "prob", "replaces", "note"]
SCORE_COLS = ["id", "recorded", "registered_at", "reg", "kind", "symbol", "threshold",
              "peak", "deadline", "prob", "clim_p", "clim_n", "status", "outcome",
              "resolved_on", "brier", "clim_brier", "last_date", "last_close",
              "progress", "error"]
CLIM_BAND = 0.025      # drawdown 역사 빈도: 기록일의 고점 대비 거리 ±2.5%p 안의 날만 표본으로 씀
MIN_CLIM_N = 200       # 역사 표본이 이보다 적으면 역사 빈도를 내지 않음
MIN_CLIM_YEARS = 10    # 기록일 이전 자료가 이보다 짧으면 역사 빈도를 내지 않음(한 국면만 담긴 표본)
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cache")
TRADING_PER_CAL = 252 / 365.25
FETCH_RETRY = 3
SETTLE_GRACE_SEC = 3600


def d(s):
    return datetime.strptime(s.strip(), "%Y-%m-%d").date()


def fetch_yahoo(symbol):
    """일자(date) → 종가. 실패 시 None. 마감 전 당일 봉은 버린다."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?period1=-631152000&period2={int(datetime.now(timezone.utc).timestamp()) + 86400}&interval=1d")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for i in range(FETCH_RETRY):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                js = json.loads(r.read().decode("utf-8"))
            res = js["chart"]["result"][0]
            off = res["meta"].get("gmtoffset", 0)
            reg_end = res["meta"].get("currentTradingPeriod", {}).get("regular", {}).get("end")
            now = datetime.now(timezone.utc).timestamp()
            today = datetime.fromtimestamp(now + off, tz=timezone.utc).date()
            settled = reg_end is not None and now >= reg_end + SETTLE_GRACE_SEC
            out = {}
            for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
                if c is None:
                    continue
                day = datetime.fromtimestamp(t + off, tz=timezone.utc).date()
                if day > today or (day == today and not settled):
                    continue
                out[day] = float(c)
            return out
        except Exception as e:  # noqa: BLE001
            print(f"[ms] {symbol} 시세 취득 실패({i + 1}/{FETCH_RETRY}): {e}")
    return None


def fetch_fred(series):
    """FRED 계열. 1순위 FRED API(FRED_API_KEY), 2순위 저장소 캐시. 웹 호스트(fredgraph)는 쓰지 않는다."""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        url = (f"https://api.stlouisfed.org/fred/series/observations?series_id={urllib.parse.quote(series)}"
               f"&api_key={key}&file_type=json")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        for i in range(FETCH_RETRY):
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    obs = json.loads(r.read().decode("utf-8"))["observations"]
                out = {d(o["date"]): float(o["value"]) for o in obs if o.get("value") not in ("", ".", None)}
                if out:
                    return out
            except Exception as e:  # noqa: BLE001
                print(f"[ms] FRED API {series} 취득 실패({i + 1}/{FETCH_RETRY}): {str(e).replace(key, '***')}")
    else:
        print(f"[ms] FRED_API_KEY 없음 — {series}는 저장소 캐시로만 채점")
    path = os.path.join(CACHE_DIR, f"cache_{series}.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            out = {}
            for row in list(csv.reader(f))[1:]:
                try:
                    out[d(row[0])] = float(row[1])
                except (ValueError, IndexError):
                    continue
        if out:
            print(f"[ms] {series}: 저장소 캐시 사용(마지막 {max(out)})")
            return out
    return None


def fetch(symbol):
    if symbol.upper().startswith("FRED:"):
        return fetch_fred(symbol.split(":", 1)[1])
    return fetch_yahoo(symbol)


def registered_at(path, cid):
    """그 id가 원장에 처음 들어온 커밋 시각(없으면 빈 문자열). 기록을 나중에 고쳐도 최초 시각은 바뀌지 않는다."""
    try:
        out = subprocess.run(["git", "log", "--reverse", "--format=%cI", "-S", f"{cid},", "--", path],
                             capture_output=True, text=True, timeout=30).stdout.split()
        return out[0] if out else ""
    except Exception:  # noqa: BLE001
        return ""


def validate(r):
    if r["kind"] not in KINDS:
        return f"사건 종류 「{r['kind']}」는 없는 종류"
    try:
        rec, dl = d(r["recorded"]), d(r["deadline"])
    except Exception:  # noqa: BLE001
        return "날짜 형식 오류(YYYY-MM-DD)"
    if dl <= rec:
        return "마감일이 기록일보다 늦어야 함"
    try:
        p = float(r["prob"])
        float(r["threshold"])
        if r.get("peak"):
            float(r["peak"])
    except Exception:  # noqa: BLE001
        return "확률, 기준값, 고점은 숫자여야 함"
    if not 1 <= p <= 99:
        return "확률은 1~99(%)"
    if not r["symbol"]:
        return "종목 기호 없음"
    return ""


# ---------- 역사 빈도(기록일 이전 자료만) ----------

def clim_drawdown(days, closes, rec, peak, pct, horizon_days):
    idx = bisect.bisect_right(days, rec)
    if idx < 2 or (days[idx - 1] - days[0]).days < MIN_CLIM_YEARS * 365:
        return None, 0
    c0 = closes[idx - 1]
    d0 = c0 / peak - 1
    ath, dd = [], []
    m = 0.0
    for c in closes[:idx]:
        m = max(m, c)
        ath.append(m)
        dd.append(c / m - 1)
    # 각 날 뒤에 처음으로 사상 최고치 대비 pct% 이하가 되는 날
    nxt = [None] * idx
    nh = None
    for i in range(idx - 1, -1, -1):
        nxt[i] = nh
        if dd[i] <= -pct / 100:
            nh = i
    hit = n = 0
    for i in range(idx):
        if abs(dd[i] - d0) > CLIM_BAND or dd[i] <= -pct / 100:
            continue
        if (days[idx - 1] - days[i]).days < horizon_days:   # 결과를 아직 알 수 없는 표본은 뺌
            continue
        n += 1
        j = nxt[i]
        if j is not None and (days[j] - days[i]).days <= horizon_days:
            hit += 1
    return (hit / n if n >= MIN_CLIM_N else None), n


def clim_touch(days, closes, rec, ratio, horizon_days, kind):
    idx = bisect.bisect_right(days, rec)
    k = max(1, round(horizon_days * TRADING_PER_CAL))
    if idx <= k + 1 or (days[idx - 1] - days[0]).days < MIN_CLIM_YEARS * 365:
        return None, 0
    hit = n = 0
    if kind == "end_above":
        for i in range(idx - k):
            n += 1
            hit += closes[i + k] >= closes[i] * ratio
    else:
        better = (lambda a, b: a >= b) if kind == "above" else (lambda a, b: a <= b)
        dq = deque()   # i+1..i+k 구간의 최댓값(above) 또는 최솟값(below) 후보
        for i in range(idx - 2, -1, -1):
            j = i + 1
            while dq and better(closes[j], closes[dq[-1]]):
                dq.pop()
            dq.append(j)
            while dq[0] > i + k:
                dq.popleft()
            if i + k >= idx:
                continue
            n += 1
            ext = closes[dq[0]]
            hit += (ext >= closes[i] * ratio) if kind == "above" else (ext <= closes[i] * ratio)
    return (hit / n if n >= MIN_CLIM_N else None), n


# ---------- 채점 ----------

def score(r, series, today):
    out = {c: r.get(c, "") for c in SCORE_COLS}
    rec, dl = d(r["recorded"]), d(r["deadline"])
    p = float(r["prob"]) / 100
    thr = float(r["threshold"])
    days = sorted(series)
    closes = [series[x] for x in days]
    idx0 = bisect.bisect_right(days, rec)
    if idx0 == 0:
        out.update(status="오류", error="기록일 이전 시세 없음")
        return out
    peak = float(r["peak"]) if r.get("peak") else max(closes[:idx0])
    out["peak"] = f"{peak:.4f}" if r["kind"] == "drawdown" else ""
    horizon = (dl - rec).days
    if r["kind"] == "drawdown":
        cp, cn = clim_drawdown(days, closes, rec, peak, thr, horizon)
    else:
        cp, cn = clim_touch(days, closes, rec, thr / closes[idx0 - 1], horizon, r["kind"])
    out["clim_p"] = "" if cp is None else f"{cp:.3f}"
    out["clim_n"] = str(cn)

    after = [(x, series[x]) for x in days[idx0:] if x <= dl]
    last = days[-1]
    out["last_date"], out["last_close"] = last.isoformat(), f"{series[last]:.4f}"
    outcome, when = None, None
    run_peak = peak
    for x, c in after:
        if r["kind"] == "drawdown":
            run_peak = max(run_peak, c)
            if c <= run_peak * (1 - thr / 100):
                outcome, when = 1, x
                break
        elif r["kind"] == "above" and c >= thr:
            outcome, when = 1, x
            break
        elif r["kind"] == "below" and c <= thr:
            outcome, when = 1, x
            break
    if outcome is None and last >= dl:
        if r["kind"] == "end_above":
            fin = [c for x, c in after]
            if fin:
                outcome, when = int(fin[-1] >= thr), dl
        else:
            outcome, when = 0, dl
    # 진행 표시: 조건까지 남은 거리
    cur = series[last]
    if r["kind"] == "drawdown":
        rp = max([peak] + [c for _, c in after])
        out["progress"] = f"고점 {rp:,.2f} 대비 {cur / rp - 1:+.1%}(조건 −{thr:g}%)"
    else:
        out["progress"] = f"현재 {cur:,.2f}, 기준 {thr:,.2f}까지 {thr / cur - 1:+.1%}"
    if outcome is None:
        out["status"] = "진행"
        return out
    out.update(status="확정", outcome=str(outcome), resolved_on=when.isoformat(),
               brier=f"{(p - outcome) ** 2:.4f}",
               clim_brier="" if cp is None else f"{(cp - outcome) ** 2:.4f}")
    return out


def summarize(rows):
    done = [r for r in rows if r["status"] == "확정"]
    with_clim = [r for r in done if r["clim_brier"]]
    def mean(xs):
        return sum(xs) / len(xs) if xs else None
    b = mean([float(r["brier"]) for r in done])
    bc = mean([float(r["clim_brier"]) for r in with_clim])
    bm = mean([float(r["brier"]) for r in with_clim])
    return {
        "n_total": len(rows),
        "n_open": sum(r["status"] == "진행" for r in rows),
        "n_resolved": len(done),
        "n_error": sum(r["status"] == "오류" for r in rows),
        "n_retro": sum(r["reg"] == "소급" for r in rows),
        "brier": None if b is None else round(b, 4),
        "brier_vs_clim_ms": None if bm is None else round(bm, 4),
        "brier_vs_clim_clim": None if bc is None else round(bc, 4),
        "skill_vs_clim": None if not bc or bm is None else round(1 - bm / bc, 3),
        "coin": 0.25,
    }


def line_for_card(s):
    if s["n_resolved"] == 0:
        return f"판단 채점: 원장 {s['n_total']}건, 확정 0건(진행 {s['n_open']}건)"
    t = f"판단 채점: 확정 {s['n_resolved']}건 브라이어 {s['brier']:.3f}(동전 0.250"
    if s["brier_vs_clim_clim"] is not None:
        t += f", 같은 건의 역사 빈도 {s['brier_vs_clim_clim']:.3f}"
    return t + f"), 진행 {s['n_open']}건"


def write_board(path, rows, s, errors, now):
    sk = "산출 전" if s["skill_vs_clim"] is None else format(s["skill_vs_clim"], "+.1%")
    L = [line_for_card(s),
         f"역사 빈도 대비 개선도: {sk} (양수면 판단이 역사 빈도보다 나음)",
         f"소급 등재 {s['n_retro']}건 · 형식 오류 {len(errors)}건",
         "",
         "# MS 판단 성적표",
         "",
         f"갱신 {now:%Y-%m-%d %H:%M} 한국시각 · 자동 생성 파일이므로 직접 편집하지 않음 · 형식과 판독은 `ms/README.md`",
         "",
         "## 진행 중인 판단",
         "",
         "| id | 기록일 | 사건 | 확률 | 역사 빈도 | 마감일 | 지금 |",
         "|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["status"] != "진행":
            continue
        cl = "—" if not r["clim_p"] else format(float(r["clim_p"]), ".0%")
        L.append(f"| {r['id']} | {r['recorded']} | {r['kind']} {r['symbol']} {r['threshold']} | {r['prob']}% | "
                 f"{cl} | {r['deadline']} | {r['progress']} |")
    L += ["", "## 확정된 판단", "", "| id | 확률 | 결과 | 확정일 | 브라이어 | 역사 빈도의 브라이어 |", "|---|---|---|---|---|---|"]
    for r in rows:
        if r["status"] == "확정":
            L.append(f"| {r['id']} | {r['prob']}% | {'일어남' if r['outcome'] == '1' else '안 일어남'} | "
                     f"{r['resolved_on']} | {r['brier']} | {r['clim_brier'] or '—'} |")
    if errors:
        L += ["", "## 형식 오류(채점하지 않음)", ""] + [f"- {e}" for e in errors]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="ms")
    ap.add_argument("--no-fetch", action="store_true")
    a = ap.parse_args()
    calls_path = os.path.join(a.dir, "calls.csv")
    with open(calls_path, encoding="utf-8") as f:
        # 따옴표 밖 쉼표로 칸이 넘친 줄은 남는 값을 _extra에 모아 형식 오류로 처리한다(프로그램이 멈추지 않게).
        calls = [r for r in csv.DictReader(f, restkey="_extra") if (r.get("id") or "").strip()]
    replaced = {r["replaces"].strip() for r in calls if (r.get("replaces") or "").strip()}
    now = datetime.now(KST)
    errors, rows, cache = [], [], {}
    seen = set()
    for r in calls:
        extra = r.pop("_extra", None)
        r = {k: (v or "").strip() for k, v in r.items()}
        if r["id"] in seen:
            errors.append(f"{r['id']}: id 중복")
            continue
        seen.add(r["id"])
        if r["id"] in replaced:
            continue
        err = validate(r)
        if extra and not err:
            err = f"칸 수 초과({len(CALL_COLS) + len(extra)}칸). 쉼표가 든 칸은 큰따옴표로 감싸야 함"
        base ={c: r.get(c, "") for c in SCORE_COLS}
        reg = registered_at(calls_path, r["id"])
        base["registered_at"] = reg
        if reg:
            gap = (datetime.fromisoformat(reg).astimezone(KST).date() - d(r["recorded"])).days if not err else 0
            base["reg"] = "적시" if gap <= 1 else "소급"
        else:
            base["reg"] = "미확인"
        if err:
            errors.append(f"{r['id']}: {err}")
            base.update(status="오류", error=err)
            rows.append(base)
            continue
        if a.no_fetch:
            base.update(status="진행", error="시세 미취득(--no-fetch)")
            rows.append(base)
            continue
        if r["symbol"] not in cache:
            cache[r["symbol"]] = fetch(r["symbol"])
        series = cache[r["symbol"]]
        if not series:
            base.update(status="오류", error="시세 취득 실패")
            rows.append(base)
            continue
        out = score(r, series, now.date())
        out["registered_at"], out["reg"] = base["registered_at"], base["reg"]
        rows.append(out)
    with open(os.path.join(a.dir, "scores.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SCORE_COLS)
        w.writeheader()
        w.writerows(rows)
    s = summarize(rows)
    s["updated"] = now.isoformat(timespec="seconds")
    s["card_line"] = line_for_card(s)
    with open(os.path.join(a.dir, "score.json"), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    write_board(os.path.join(a.dir, "SCOREBOARD.md"), rows, s, errors, now)
    print(s["card_line"])
    for e in errors:
        print(f"[ms] 형식 오류 {e}")


if __name__ == "__main__":
    main()
