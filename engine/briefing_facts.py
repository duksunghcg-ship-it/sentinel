#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
briefing_facts.py v1.0 (2026-12-14) — 데일리 브리핑 사실 수집기

데일리 브리핑 세션이 글을 쓰기 전에 숫자, 일정, 원인 문단을 코드로 한 번에 모은다.
2026-12-07~12 발행분 6회 모두 원인·일정 출처 4곳이 「옛 저장본」으로 실패했다. 원인은 출처가 아니라
읽는 도구였다(무인 실행의 웹 읽기 권한 대기, Exa 본문 읽기의 오래된 캐시, 브라우저에서만 그려지는 일정 표).
같은 출처를 코드로 직접 읽으면 당일 내용이 온다(2026-12-14 실측). 이 파일은 판정을 하지 않고 사실만 모은다.

출력: 표준 출력에 사람이 읽는 블록, --json 경로가 있으면 같은 내용을 JSON으로.
항목마다 출처와 기준 시각을 붙이고, 못 읽은 항목은 「확인 실패 — 경로, 사유」로 적고 계속한다.
사용: python3 briefing_facts.py [--date YYYY-MM-DD] [--json out.json]
"""
import argparse, calendar, csv, html, io, json, re, ssl, sys, time, urllib.request
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

VERSION = "briefing_facts v1.0"
KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9,ko;q=0.8", "Accept": "application/json, text/html, */*"}
WD = "월화수목금토일"
OUT = {"version": VERSION, "sections": {}, "failures": []}


# ---------------------------------------------------------------- 공통
def get(url, timeout=25):
    """요청 1회, 일시 오류면 3초 뒤 1회만 다시. 차단 응답(403·418·429 반복)은 우회하지 않는다."""
    for i in range(2):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if i == 1:
                raise
            time.sleep(3)


def jget(url, timeout=25):
    return json.loads(get(url, timeout))


def fail(section, item, route, err):
    msg = f"{item} — 확인 실패 — {route}, {type(err).__name__} {str(err)[:70]}"
    OUT["failures"].append(msg)
    print(f"  {msg}")


def kday(d):
    return f"{d:%Y-%m-%d}({WD[d.weekday()]})"


def num(s):
    return float(str(s).replace(",", "").replace("+", ""))


def pct(a, b):
    return (a / b - 1) * 100


# ---------------------------------------------------------------- 1. 날짜
def section_dates(today):
    d1 = today - dt.timedelta(days=1)
    while d1.weekday() > 4:
        d1 -= dt.timedelta(days=1)
    kind = {0: "월요일판", 5: "토요일판", 6: "일요일 — 발행 안 함"}.get(today.weekday(), "평일판")
    print(f"[날짜] 오늘(D) {kday(today)} · 직전영업일(D-1) {kday(d1)} · 발행 유형 {kind}")
    OUT["sections"]["dates"] = {"D": today.isoformat(), "D_1": d1.isoformat(), "kind": kind}
    return d1


# ---------------------------------------------------------------- 2. 시세와 기준선
def yahoo_hist(sym, rng="1y"):
    r = jget(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1d")["chart"]["result"][0]
    tz = ZoneInfo(r["meta"].get("exchangeTimezoneName") or "America/New_York")
    pts = []
    for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c is not None:
            pts.append((dt.datetime.fromtimestamp(t, tz).date(), float(c)))
    seen = {}
    for d, c in pts:          # 같은 날 중복 행은 마지막 값
        seen[d] = c
    pts = sorted(seen.items())
    mt = dt.datetime.fromtimestamp(r["meta"]["regularMarketTime"], KST)
    return pts, mt


def naver_index(idx):
    rows = jget(f"https://m.stock.naver.com/api/index/{idx}/price?pageSize=2&page=1")
    d = dt.date.fromisoformat(rows[0]["localTradedAt"][:10])
    return d, num(rows[0]["closePrice"]), num(rows[1]["closePrice"])


def on_or_before(pts, day):
    v = [c for d, c in pts if d <= day]
    return v[-1] if v else None


def position(pts, unit="%"):
    """마지막 값이 몇 거래일 만의 최고·최저인지. 10거래일 미만이면 문구 없음."""
    d0, c0 = pts[-1]
    for kind, cmp in (("최고", lambda c: c >= c0), ("최저", lambda c: c <= c0)):
        j = None
        for k in range(len(pts) - 2, -1, -1):
            if cmp(pts[k][1]):
                j = k
                break
        gap = (len(pts) - 1 - j) if j is not None else len(pts) - 1
        if gap >= 10:
            if j is None:
                return f"조회 구간({pts[0][0]:%Y-%m-%d}~) 내 {kind}"
            return f"{pts[j][0]:%Y-%m-%d} 이후 {kind}({gap}거래일 만)"
    return "—"


def baseline(pts):
    d0, c0 = pts[-1]
    wk = on_or_before(pts, d0 - dt.timedelta(days=7))
    mo = on_or_before(pts, d0 - dt.timedelta(days=30))
    ytd = on_or_before(pts, dt.date(d0.year - 1, 12, 31))
    f = lambda b: f"{pct(c0, b):+.1f}%" if b else "—"
    return f(wk), f(mo), f(ytd), position(pts)


def section_prices(d1):
    print("[시세] 항목 | 종가 | 전일 대비 | 주간 | 1개월 | 연초 대비 | 위치 | 출처·기준")
    res = {}
    specs = [("코스피", "^KS11", "KOSPI"), ("코스닥", "^KQ11", "KOSDAQ"), ("S&P500", "^GSPC", None),
             ("나스닥 종합", "^IXIC", None), ("다우", "^DJI", None), ("VIX", "^VIX", None),
             ("달러인덱스", "DX-Y.NYB", None), ("WTI", "CL=F", None), ("브렌트", "BZ=F", None),
             ("원/달러 실시간(표에 쓰지 않음)", "KRW=X", None)]
    with ThreadPoolExecutor(8) as ex:
        futs = {name: ex.submit(yahoo_hist, sym) for name, sym, _ in specs}
        nav = {name: ex.submit(naver_index, nidx) for name, _, nidx in specs if nidx}
    for name, sym, nidx in specs:
        try:
            pts, mt = futs[name].result()
            src = f"Yahoo {sym}, 시세 시각 {mt:%m-%d %H:%M} KST"
            if nidx:   # 한국 지수 최신 종가는 네이버(Yahoo 지수 일봉은 최근일이 빌 수 있음)
                try:
                    nd, nc, npv = nav[name].result()
                    pts = [p for p in pts if p[0] < nd] + [(nd, nc)]
                    src = f"네이버 지수 {nd:%m-%d} 종가, 기준선 Yahoo {sym}"
                except Exception as e:
                    fail("prices", f"{name} 네이버", "m.stock.naver.com", e)
            d0, c0 = pts[-1]
            cp = pts[-2][1]
            w, m, y, pos = baseline(pts)
            line = f"{name} | {c0:,.2f} | {c0 - cp:+,.2f} ({pct(c0, cp):+.2f}%) | {w} | {m} | {y} | {pos} | {src}, 마감일 {d0:%m-%d}"
            print("  " + line)
            res[name] = dict(date=d0.isoformat(), close=round(c0, 4), prev=round(cp, 4), chg_pct=round(pct(c0, cp), 3),
                             wk=w, mo=m, ytd=y, pos=pos, src=src)
        except Exception as e:
            fail("prices", name, f"Yahoo {sym}", e)
    # 미 국채 10년물(재무부 연간 CSV, 연초에는 전년도도 읽음)
    try:
        now = dt.datetime.now(KST)
        rows = []
        for y in (now.year, now.year - 1):
            t = get("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
                    f"{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")
            rows += list(csv.DictReader(io.StringIO(t)))
            if len(rows) > 30:
                break
        pts = sorted((dt.datetime.strptime(r["Date"], "%m/%d/%Y").date(), float(r["10 Yr"])) for r in rows if r.get("10 Yr"))
        d0, c0 = pts[-1]
        cp = pts[-2][1]
        wk = on_or_before(pts, d0 - dt.timedelta(days=7))
        ytd = on_or_before(pts, dt.date(d0.year - 1, 12, 31))
        line = (f"미 10년물 | {c0:.2f}% | {(c0 - cp) * 100:+.0f}bp | {((c0 - wk) * 100 if wk else 0):+.0f}bp | — | "
                f"{((c0 - ytd) * 100 if ytd else 0):+.0f}bp | {position(pts)} | 미 재무부, 기준일 {d0:%m-%d}")
        print("  " + line)
        res["미 10년물"] = dict(date=d0.isoformat(), close=c0, prev=cp, chg_bp=round((c0 - cp) * 100), pos=position(pts))
    except Exception as e:
        fail("prices", "미 10년물", "재무부 금리 CSV", e)
    # 원/달러 서울 종가(한국은행 ECOS 731Y003 「원/달러(종가 15:30)」, 견본 키는 10행 한도라 11일 창)
    try:
        end = dt.datetime.now(KST).date()
        j = jget("https://ecos.bok.or.kr/api/StatisticSearch/sample/json/kr/1/10/731Y003/D/"
                 f"{end - dt.timedelta(days=11):%Y%m%d}/{end:%Y%m%d}/0000003")
        rows = j["StatisticSearch"]["row"]
        a, b = float(rows[-1]["DATA_VALUE"]), float(rows[-2]["DATA_VALUE"])
        dd = rows[-1]["TIME"]
        print(f"  원/달러 서울 종가 | {a:,.1f}원 | {a - b:+.1f}원 | — | — | — | — | 한국은행 ECOS 종가(15:30), 기준일 {dd[4:6]}-{dd[6:]}")
        res["원/달러 서울 종가"] = dict(value=a, prev=b, date=f"{dd[:4]}-{dd[4:6]}-{dd[6:]}")
    except Exception as e:
        fail("prices", "원/달러 서울 종가", "ECOS 731Y003", e)
    # 마감일 확인
    ks, us = res.get("코스피", {}).get("date"), res.get("S&P500", {}).get("date")
    chk = lambda d: "✓" if d == d1.isoformat() else f"⚠ D-1({d1}) 아님 — 휴장 여부 확인"
    print(f"[마감일 확인] 코스피 {ks} {chk(ks)} · 미국 {us} {chk(us)}")
    OUT["sections"]["prices"] = res
    return res


# ---------------------------------------------------------------- 3. 수급
def section_flows():
    res = {}
    for idx, name in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        try:
            j = jget(f"https://m.stock.naver.com/api/index/{idx}/integration")
            t, p = j.get("dealTrendInfo") or {}, j.get("programTrendInfo") or {}
            d = t.get("bizdate", "")
            line = (f"{name} {d[:4]}-{d[4:6]}-{d[6:]} 개인 {t.get('personalValue')} / 외국인 {t.get('foreignValue')} / "
                    f"기관 {t.get('institutionalValue')} (억원) · 프로그램 합계 {p.get('indexTotalReal', '—')}")
            print(f"[수급] {line} — 네이버 투자자별 동향(거래소 집계, 잠정·확정 표기 없음)")
            res[name] = dict(t, program=p)
        except Exception as e:
            fail("flows", f"{name} 수급", "네이버 지수 통합 데이터", e)
    OUT["sections"]["flows"] = res


# ---------------------------------------------------------------- 4. 연준
MCODE = "FGHJKMNQUVXZ"


def fomc_meetings():
    s = get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm")
    out = []
    for yb in re.split(r'(?=<h4><a id="\d+">)', s):
        ym = re.match(r'<h4><a id="\d+">(\d{4}) FOMC Meetings', yb)
        if not ym:
            continue
        year = int(ym.group(1))
        for mon, day in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', yb, re.S):
            mon = mon.strip().split("/")[-1]
            day = re.sub(r"[^\d-]", "", day).split("-")[-1]
            try:
                m = [calendar.month_name[i] for i in range(1, 13)].index(mon) + 1
            except ValueError:
                m = [calendar.month_abbr[i] for i in range(1, 13)].index(mon[:3]) + 1
            out.append(dt.date(year, m, int(day)))
    return sorted(set(out))


def zq_hist(y, m):
    sym = f"ZQ{MCODE[m - 1]}{y % 100:02d}.CBT"
    pts, _ = yahoo_hist(sym, "1mo")
    return {d: 100 - c for d, c in pts}      # 월평균 실효금리(%)


def fed_tree(meetings, avg, ref, base_lo):
    """CME FedWatch 방식: 회의 다음 달이 회의 없는 달이면 그 달 선물로 회의 뒤 금리를, 아니면 회의 달 선물로 푼다."""
    mset = {(d.year, d.month) for d in meetings}
    nxt = lambda y, m: (y + (m == 12), m % 12 + 1)
    dist = {0: 1.0}
    pre = None
    out = []
    for md in meetings:
        y, m = md.year, md.month
        N = calendar.monthrange(y, m)[1]
        dpre = md.day                      # 결정일까지는 이전 금리(다음 날부터 적용)
        aM = avg.get((y, m), {}).get(ref)
        y2, m2 = nxt(y, m)
        aN = avg.get((y2, m2), {}).get(ref)
        if aM is None:
            break
        if (y2, m2) not in mset and aN is not None:
            post = aN
            if pre is None:
                pre = (aM * N - post * (N - dpre)) / dpre
        else:
            if pre is None:
                break
            post = (aM * N - pre * dpre) / (N - dpre)
        step = (post - pre) / 0.25
        lo = int(step // 1)
        p_hi = step - lo
        nd = {}
        for k, pk in dist.items():
            for kk, pp in ((k + lo, 1 - p_hi), (k + lo + 1, p_hi)):
                if pp > 1e-9:
                    nd[kk] = nd.get(kk, 0) + pk * pp
        dist = nd
        out.append(dict(date=md, step=step, dist=dict(sorted(dist.items())),
                        ranges={f"{base_lo + 0.25 * k:.2f}~{base_lo + 0.25 * (k + 1):.2f}%": round(v * 100, 1)
                                for k, v in sorted(dist.items()) if v >= 0.0005}))
        pre = post
    return out


def section_fed(today):
    res = {}
    try:
        e = jget("https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json")["refRates"][0]
        lo, hi = float(e["targetRateFrom"]), float(e["targetRateTo"])
        print(f"[연준] 현행 목표 범위 {lo:.2f}~{hi:.2f}% · 실효금리 {e['percentRate']}% ({e['effectiveDate']}, 뉴욕 연은)")
        res["target"] = dict(lo=lo, hi=hi, effr=e["percentRate"], date=e["effectiveDate"])
    except Exception as ex:
        fail("fed", "현행 목표 범위", "뉴욕 연은 EFFR API", ex)
        return
    try:
        allm = fomc_meetings()
        fut = [d for d in allm if d >= today]
        past = [d for d in allm if d < today]
        sched = []
        for d in fut[:3]:
            k = dt.datetime(d.year, d.month, d.day, 14, 0, tzinfo=ET).astimezone(KST)
            sched.append(f"{kday(d)} 결정(동부 14:00) → 한국시각 {k:%m-%d}({WD[k.weekday()]}) {k:%H:%M}")
        print("  다음 회의: " + " · ".join(sched) + f" — 연준 회의 일정표(직전 회의 {past[-1] if past else '—'})")
        res["meetings"] = [d.isoformat() for d in fut[:3]]
    except Exception as ex:
        fail("fed", "FOMC 일정", "federalreserve.gov 일정표", ex)
        return
    try:
        months = set()
        for d in fut[:3]:
            months.add((d.year, d.month))
            months.add((d.year + (d.month == 12), d.month % 12 + 1))
        with ThreadPoolExecutor(6) as ex:
            fs = {ym: ex.submit(zq_hist, *ym) for ym in sorted(months)}
        avg = {}
        for ym, f in fs.items():
            try:
                avg[ym] = f.result()
            except Exception:
                pass
        days = sorted(set.intersection(*[set(v) for v in avg.values()])) if avg else []
        if not days:
            raise ValueError("선물 가격 공통 기준일 없음")
        ref = days[-1]
        tree = fed_tree(fut[:2], avg, ref, res["target"]["lo"])
        for t in tree:
            rngs = " / ".join(f"{k} {v}%" for k, v in t["ranges"].items())
            print(f"  {t['date']:%m-%d} 회의 뒤 목표 범위 확률: {rngs} (연방기금 선물 {ref:%m-%d} 종가로 산출)")
        # 다음 회의 한 번만 놓고 본 인상(인하) 확률의 추이: 오늘·전일·1주 전
        trend = []
        for lab, d in (("오늘", ref), ("전일", days[-2] if len(days) > 1 else None),
                       ("1주 전", max([x for x in days if x <= ref - dt.timedelta(days=7)], default=None))):
            if d is None:
                continue
            tt = fed_tree(fut[:1], avg, d, res["target"]["lo"])
            if tt:
                s = tt[0]["step"]
                trend.append(f"{lab}({d:%m-%d}) {'인상' if s >= 0 else '인하'} {abs(s) * 100:.1f}%")
        print(f"  {fut[0]:%m-%d} 회의 25bp 움직임 확률(그 회의 한 번 기준): " + " · ".join(trend))
        res["probs"] = [dict(date=t["date"].isoformat(), ranges=t["ranges"]) for t in tree]
        res["trend"] = trend
        print("  주: CME FedWatch와 같은 방식의 자체 산출(Yahoo 연방기금 선물). 2026-12-11 기준 Investing 표시값과 1%p 안팎으로 일치 실측")
    except Exception as ex:
        fail("fed", "FOMC 확률", "Yahoo 연방기금 선물(ZQ)", ex)
    OUT["sections"]["fed"] = res


# ---------------------------------------------------------------- 5. 경제 일정·컨센서스
US_KEYS = {"CPI", "Core CPI", "PPI", "Core PPI", "Nonfarm Payrolls", "Unemployment Rate", "Average Hourly Earnings",
           "Retail Sales", "Core Retail Sales", "GDP", "PCE Price index", "Core PCE Price Index", "PCE price index",
           "ISM Manufacturing PMI", "ISM Non-Manufacturing PMI", "ISM Services PMI", "Fed Interest Rate Decision",
           "FOMC Meeting Minutes", "Initial Jobless Claims", "Michigan Consumer Sentiment", "JOLTs Job Openings",
           "JOLTS Job Openings", "Industrial Production", "Durable Goods Orders", "Personal Spending",
           "Philadelphia Fed Manufacturing Index", "NY Empire State Manufacturing Index", "Building Permits",
           "Housing Starts", "New Home Sales", "Existing Home Sales", "CB Consumer Confidence", "ADP Nonfarm Employment Change"}
KR_KEYS = {"Interest Rate Decision", "CPI", "Exports", "Imports", "Trade Balance", "GDP", "Unemployment Rate",
           "Industrial Production", "PPI", "Manufacturing PMI", "Retail Sales"}
ANCHOR = {"Initial Jobless Claims": 3, "MBA Mortgage Applications": 2, "3-Month Bill Auction": 0}


def nasdaq_day(q):
    j = jget(f"https://api.nasdaq.com/api/calendar/economicevents?date={q:%Y-%m-%d}", timeout=40)
    return (j.get("data") or {}).get("rows") or []


def clean(v):
    v = html.unescape(str(v or "")).replace("\xa0", " ").strip()
    return v or "—"


def parse_val(v):
    m = re.match(r"^\s*([-+]?[\d,]*\.?\d+)\s*([KMBT%]?)", v or "")
    if not m:
        return None
    x = float(m.group(1).replace(",", ""))
    return x * {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}.get(m.group(2), 1)


def section_calendar(today):
    # 나스닥 경제 일정(원 출처 Investing). 조회 날짜 q의 결과는 미 동부 날짜 q-1의 일정으로 오는 것이 실측(2026-12-14).
    # 요일이 고정된 일정(신규 실업수당 청구=목, MBA=수, 3개월 국채 입찰=월)으로 매번 다시 확인한다.
    qs = [today + dt.timedelta(days=k) for k in range(-7, 8)]
    with ThreadPoolExecutor(8) as ex:
        fs = {q: ex.submit(nasdaq_day, q) for q in qs}
    got, votes = {}, {0: 0, -1: 0}
    for q, f in fs.items():
        try:
            got[q] = f.result()
        except Exception as e:
            fail("calendar", f"일정 {q}", "api.nasdaq.com", e)
    for q, rows in got.items():
        for r in rows:
            wd = ANCHOR.get(r.get("eventName"))
            if wd is not None and r.get("country") == "United States":
                for off in (0, -1):
                    if (q + dt.timedelta(days=off)).weekday() == wd:
                        votes[off] += 1
    off = -1 if votes[-1] >= votes[0] else 0
    note = f"날짜 보정 {off}일(요일 고정 일정 일치 {votes[off]}건, 불일치 {votes[0 if off == -1 else -1]}건)"
    events = []
    for q, rows in sorted(got.items()):
        etd = q + dt.timedelta(days=off)
        seen = {}
        for r in rows:
            c, n = r.get("country"), (r.get("eventName") or "").strip()
            if not ((c == "United States" and n in US_KEYS) or (c == "South Korea" and n in KR_KEYS)):
                continue
            hm = (r.get("gmt") or "").strip()
            try:
                hh, mm = [int(x) for x in hm.split(":")]
                k = dt.datetime(etd.year, etd.month, etd.day, hh, mm, tzinfo=ET).astimezone(KST)
            except Exception:
                k = dt.datetime(etd.year, etd.month, etd.day, 0, 0, tzinfo=ET).astimezone(KST)
                hm = ""
            key = (c, n, hm)
            seen[key] = seen.get(key, 0) + 1
            events.append(dict(kst=k, has_time=bool(hm), country="미국" if c == "United States" else "한국",
                               name=n, nth=seen[key], actual=clean(r.get("actual")),
                               cons=clean(r.get("consensus")), prev=clean(r.get("previous"))))
    groups = {}
    for e in events:
        groups.setdefault((e["country"], e["name"], e["kst"]), []).append(e)
    for grp in groups.values():
        if len(grp) < 2:
            continue
        rep_v = lambda e: next((v for v in (e["prev"], e["cons"], e["actual"]) if v != "—"), "—")
        pcts = [(e, abs(parse_val(rep_v(e)) or 0)) for e in grp if "%" in rep_v(e)]
        for e in grp:
            if rep_v(e) != "—" and "%" not in rep_v(e):
                e["label"] = "수준"
        if len(pcts) >= 2:
            pcts.sort(key=lambda x: x[1])
            pcts[0][0]["label"] = "전월·전분기비 추정"
            for e, _ in pcts[1:]:
                e["label"] = "전년비 추정"
        elif len(pcts) == 1:
            pcts[0][0]["label"] = "변화율"
        for e in grp:
            e["name"] += f" ({e.get('label') or str(e['nth']) + '번째'})"
    now = dt.datetime.now(KST)
    start_today = dt.datetime(today.year, today.month, today.day, tzinfo=KST)
    past = [e for e in events if e["kst"] < start_today and e["kst"] >= start_today - dt.timedelta(days=7) and e["actual"] != "—"]
    ahead = [e for e in events if e["kst"] >= start_today - dt.timedelta(hours=0) and e["kst"] < start_today + dt.timedelta(days=7)]
    print(f"[일정] 앞으로 7일(한국시각) — 시각 | 나라 | 항목 | 컨센서스 | 직전 · 나스닥 경제 일정(원 출처 Investing), {note}")
    for e in sorted(ahead, key=lambda x: x["kst"]):
        t = f"{e['kst']:%m-%d}({WD[e['kst'].weekday()]}) {e['kst']:%H:%M}" if e["has_time"] else f"{e['kst']:%m-%d} 시각 미표기"
        print(f"  {t} | {e['country']} | {e['name']} | {e['cons']} | {e['prev']}")
    if not ahead:
        print("  (해당 일정 없음 또는 미수신)")
    print("[지난 7일 결과] 시각 | 나라 | 항목 | 실제 | 컨센서스 | 판정(수치 비교만, 좋고 나쁨은 해석하지 않음)")
    for e in sorted(past, key=lambda x: x["kst"]):
        a, c = parse_val(e["actual"]), parse_val(e["cons"])
        j = "컨센서스 없음" if c is None or a is None else ("부합" if abs(a - c) < 1e-9 else ("상회" if a > c else "하회"))
        print(f"  {e['kst']:%m-%d}({WD[e['kst'].weekday()]}) {e['kst']:%H:%M} | {e['country']} | {e['name']} | {e['actual']} | {e['cons']} | {j}")
    print("  주: 원 출처가 같은 이름으로 낸 여러 줄은 직전값 크기로 전월·전분기비/전년비/수준을 추정해 붙임(「추정」)")
    OUT["sections"]["calendar"] = dict(note=note, ahead=[{**e, "kst": e["kst"].isoformat()} for e in ahead],
                                       past=[{**e, "kst": e["kst"].isoformat()} for e in past])


# ---------------------------------------------------------------- 6. 원인 문단(Trading Economics, 코드 열람)
TE = [("코스피", "south-korea/stock-market"), ("미국 증시", "united-states/stock-market"),
      ("미 10년물", "united-states/government-bond-yield"), ("달러", "united-states/currency"),
      ("WTI", "commodity/crude-oil"), ("브렌트", "commodity/brent-crude-oil"),
      ("연준", "united-states/interest-rate"), ("한국은행", "south-korea/interest-rate")]
EN_WD = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def te_desc(path):
    s = get(f"https://tradingeconomics.com/{path}")
    d = re.search(r'id="description"[^>]*>(.*?)</div>', s, re.S)
    if not d:
        raise ValueError("설명 문단 없음")
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", d.group(1)))).strip()


def section_te(d1):
    res = {}
    with ThreadPoolExecutor(8) as ex:
        fs = {lab: ex.submit(te_desc, p) for lab, p in TE}
    print(f"[원인 문단] Trading Economics(코드로 직접 열람, 당일 내용). 문단 첫 요일과 D-1 요일({EN_WD[d1.weekday()]})을 대조함")
    for lab, p in TE:
        try:
            t = fs[lab].result()
            w = re.search(r"\b(" + "|".join(EN_WD) + r")\b", t[:300])
            mark = "" if not w else ("✓" if w.group(1) == EN_WD[d1.weekday()] else f"⚠ 문단 요일 {w.group(1)}")
            print(f"  {lab} {mark}: {t[:800]}")
            res[lab] = dict(text=t, weekday=w.group(1) if w else "")
        except Exception as e:
            fail("te", f"원인 문단 {lab}", f"tradingeconomics.com/{p}", e)
    OUT["sections"]["te"] = res
    return res


def te_move(text):
    m = re.search(r"\b(fell|dropped|declined|slipped|tumbled|plunged|sank|lost|eased|rose|gained|climbed|jumped|"
                  r"surged|rallied|advanced|added|edged (?:up|down|higher|lower))\b[^.%]{0,30}?([\d.]+)%", text)
    if not m:
        return None
    sign = -1 if m.group(1) in ("fell", "dropped", "declined", "slipped", "tumbled", "plunged", "sank", "lost",
                                "eased") or "down" in m.group(1) or "lower" in m.group(1) else 1
    return sign * float(m.group(2))


def section_oil_check(prices, te):
    out = []
    for lab in ("WTI", "브렌트"):
        p = prices.get(lab)
        t = te.get(lab, {}).get("text", "")
        if not p:
            continue
        need = abs(p["chg_pct"]) > 5 or (prices.get("WTI", {}).get("chg_pct", 0) * prices.get("브렌트", {}).get("chg_pct", 0) < 0)
        mv = te_move(t) if t else None
        if mv is None:
            out.append(f"{lab} Yahoo {p['chg_pct']:+.2f}% / TE 변동률 문구 없음" + (" — 대조 필요 항목" if need else ""))
            continue
        ok = abs(p["chg_pct"] - mv) <= 1.5
        out.append(f"{lab} Yahoo {p['chg_pct']:+.2f}% / TE 문단 {mv:+.1f}% → {'일치' if ok else '불일치'}"
                   + ("" if ok else " — 표에 「출처 간 불일치(Yahoo·TE)」 표기, 근월물 교체 의심"))
    print("[유가 대조] " + (" · ".join(out) if out else "대상 없음"))
    OUT["sections"]["oil_check"] = out


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="오늘(KST) 대신 쓸 날짜, 시험용")
    ap.add_argument("--json", help="같은 내용을 JSON으로 저장할 경로")
    a = ap.parse_args()
    now = dt.datetime.now(KST)
    today = dt.date.fromisoformat(a.date) if a.date else now.date()
    print(f"[수집기] {VERSION} · 실행 {now:%Y-%m-%d %H:%M} KST")
    d1 = section_dates(today)
    if today.weekday() == 6:
        print("일요일 — 발행 없음")
        return 0
    prices = section_prices(d1)
    section_flows()
    section_fed(today)
    section_calendar(today)
    te = section_te(d1)
    section_oil_check(prices, te)
    print("[실패 요약] " + (" / ".join(OUT["failures"]) if OUT["failures"] else "없음"))
    if a.json:
        OUT["generated_at"] = now.isoformat()
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(OUT, f, ensure_ascii=False, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
