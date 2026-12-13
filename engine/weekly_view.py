#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
weekly_view.py v1.0 (2026-11-30) — 주간 브리핑용 읽기 전용 뷰

state/latest.json 과 state/history.csv 를 읽어 브리핑에 그대로 붙일 재료를 낸다.
  - 결론 줄(카운트·유효 신호 수·단계·전주 대비)
  - 신호별 위치 표(정확히 8행, 저장소 신호 목록을 그대로 순회)
  - 4주 방향(날짜별로 묶어 28일 전 값과 비교, 이력 28일 미만이면 붙이지 않음)
  - 다음 주 감시 후보(만료일·적용일·여유 5% 미만·비정량 갱신 예정)
  - 대기 중인 결정(경과 일수)
  - 신선도 경고
판정·카운트를 새로 계산하지 않는다(SSOT §2-⑤). 저장소 값을 모양만 바꿔 낸다.

사용: python3 engine/weekly_view.py [--state state] [--today YYYY-MM-DD]
     원격 읽기: python3 weekly_view.py --url https://raw.githubusercontent.com/<id>/sentinel/main/state
"""
import argparse, csv, io, json, os, sys, time, urllib.request
from datetime import date, timedelta

ARROW_PCT = 1.0          # 4주 변화가 ±1% 이내면 →
DIR_DAYS = 28
NQ_MAX_AGE = {"S1": 10, "S2": 10, "S3": 75, "S5": 120}   # 비정량 값 기준일 허용 경과일(갱신 주기 반영)
NQ_NAME = {"S1": "S1 CAPE", "S2": "S2 버핏(미)", "S3": "S3 신용잔고", "S5": "S5 IPO·SPAC"}
SRC_SHORT = {"multpl.com": "multpl", "multpl": "multpl", "GuruFocus": "GuruFocus", "FINRA": "FINRA",
             "Renaissance": "Renaissance", "CBOE VIX_History": "CBOE", "FRED API": "FRED",
             "CBOE daily P/C (MA20)": "CBOE", "Fed H.10 JRXWTFB_N.B": "Fed"}


def load(args):
    if args.url:
        t = int(time.time())
        rd = lambda n: urllib.request.urlopen(f"{args.url}/{n}?t={t}", timeout=20).read().decode("utf-8")
        try:
            fs = json.loads(rd("nonquant_fetch_status.json"))
        except Exception:
            fs = None
        return json.loads(rd("latest.json")), rd("history.csv"), fs
    with open(os.path.join(args.state, "latest.json"), encoding="utf-8") as f:
        lj = json.load(f)
    try:
        with open(os.path.join(args.state, "nonquant_fetch_status.json"), encoding="utf-8") as f:
            fs = json.load(f)
    except Exception:
        fs = None
    with open(os.path.join(args.state, "history.csv"), encoding="utf-8") as f:
        return lj, f.read(), fs


def history_by_date(text):
    """{date: {signal: row}} — 같은 날 여러 번 돈 경우 마지막 행을 쓴다."""
    h = {}
    for r in csv.DictReader(io.StringIO(text)):
        h.setdefault(r["date"], {})[r["signal"]] = r
    return h


def val_on_or_before(h, d, sig):
    for k in sorted((x for x in h if x <= d), reverse=True):
        r = h[k].get(sig)
        if r and r.get("value") not in (None, "") and r["state"] != "carry":
            try:
                return k, float(r["value"])
            except ValueError:
                return None
    return None


def arrow(h, today, sig, cur):
    dates = sorted(h)
    if not dates or cur is None:
        return ""
    if (date.fromisoformat(today) - date.fromisoformat(dates[0])).days < DIR_DAYS:
        return ""
    past = val_on_or_before(h, (date.fromisoformat(today) - timedelta(days=DIR_DAYS)).isoformat(), sig)
    if not past or not past[1]:
        return ""
    ch = (cur / past[1] - 1) * 100
    return " ↑" if ch > ARROW_PCT else (" ↓" if ch < -ARROW_PCT else " →")


def mmdd(d):
    if not d:
        return "—"
    return d[5:10] if len(d) >= 10 else f"{int(d[5:7])}월"   # 월간 값은 「10월」


def fmt(v):
    if v is None or v == "":
        return "—"
    v = float(v)
    return f"{v:,.0f}" if abs(v) >= 1000 else (f"{v:.1f}" if abs(v) >= 10 else f"{v:.2f}")


def state_ko(st):
    return {"active": "활성", "inactive": "비활성", "carry": "유보(승계)",
            "manual_missing": "미입력"}.get(st, st or "—")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state")
    ap.add_argument("--url")
    ap.add_argument("--today")
    a = ap.parse_args()
    lj, htxt, fs = load(a)
    h = history_by_date(htxt)
    today = a.today or date.today().isoformat()
    sig = lj.get("signals", {})
    nq = lj.get("nonquant", {})
    warns = []

    # ── 결론 ─────────────────────────────────────────────
    asof = lj.get("as_of")
    lag = (date.fromisoformat(today) - date.fromisoformat(asof)).days if asof else None
    week_ago = (date.fromisoformat(asof) - timedelta(days=7)).isoformat() if asof else None
    prev = None
    if week_ago:
        for k in sorted((x for x in h if x <= week_ago), reverse=True):
            if "COUNT" in h[k]:
                prev = (k, int(float(h[k]["COUNT"]["value"])), h[k]["COUNT"]["state"])
                break
    cnt, live, stg = lj.get("count"), lj.get("denominator_live"), lj.get("stage")
    concl = f"{stg} · {cnt}/8 (유효 {live}종)"
    if prev:
        concl += (f" — 1주 전({prev[0][5:]}) {prev[1]}/8 {prev[2]}에서 "
                  + ("변동 없음" if prev[1] == cnt else f"{'상승' if cnt > prev[1] else '하락'}"))
    if lag is not None and lag >= 3:
        concl += f" (산출 지연 {lag}일)"
        warns.append(f"자동 산출 기준일 {asof}, {lag}일 경과")

    # ── 표 8행 ───────────────────────────────────────────
    rows, notes = [], []
    for k in ("S1", "S2", "S3"):
        rows.append(nq_row(k, nq.get(k), today, warns, notes))

    lo, hi = sig.get("S4_VIX_LOW", {}), sig.get("S4_VIX_HIGH", {})
    if lo.get("state") == "carry" or hi.get("state") == "carry":
        rows.append(["S4 VIX", "—", "유보(승계)", "—", "CBOE"])
    else:
        if hi.get("state") == "active":
            lab, leg = "활성·고변동", hi
        elif lo.get("state") == "active":
            lab, leg = "활성·저변동", lo
        else:
            lab, leg = "비활성", min((lo, hi), key=lambda x: x.get("headroom_pct") or 999)
        rows.append(["S4 VIX", f"{fmt(hi.get('value'))} {mmdd(hi.get('as_of'))}",
                     lab + arrow(h, today, "S4_VIX_HIGH", hi.get("value")),
                     f"{leg.get('headroom_pct')}%", "CBOE"])
        other = lo if leg is hi else hi
        notes.append(f"S4 반대 방향 레그 {state_ko(other.get('state'))}(여유 {other.get('headroom_pct')}%)")

    rows.append(nq_row("S5", nq.get("S5"), today, warns, notes))
    rows.append(q_row("S6 풋콜", sig.get("S6_PC_LOW", {}), h, today, "S6_PC_LOW"))
    rows.append(q_row("S7 HY OAS", sig.get("S7_HY_OAS", {}), h, today, "S7_HY_OAS"))

    lvl, chg = sig.get("S8_DXY_LVL", {}), sig.get("S8_DXY_CHG", {})
    if lvl.get("state") == "carry":
        rows.append(["S8 달러", "—", "유보(승계)", "—", "Fed"])
    else:
        act = lvl.get("state") == "active" or chg.get("state") == "active"
        which = "레벨" if lvl.get("state") == "active" else ("변화" if chg.get("state") == "active" else "")
        room = f"{lvl.get('headroom_pct')}%" + (f"·만료 {mmdd(chg.get('expires'))}" if chg.get("expires") else "")
        rows.append(["S8 달러", f"{fmt(lvl.get('value'))} {mmdd(lvl.get('as_of'))}",
                     (f"활성·{which}" if act else "비활성") + arrow(h, today, "S8_DXY_LVL", lvl.get("value")),
                     room, "Fed"])
        notes.append(f"S8 변화 레그 {state_ko(chg.get('state'))}" + (f", 만료 {chg['expires']}" if chg.get("expires") else ", 등록 사건 없음"))

    for k, s in sig.items():
        if s.get("state") == "carry":
            warns.append(f"{k} 판정유보(직전 확정 승계): {s.get('reason', '')[:60]}")
        if s.get("tier") and s["tier"] != "1차":
            warns.append(f"{k} 1차 취득 실패, {s['tier']} 사용")

    # ── 비정량 자동 읽기 상태 ────────────────────────────
    if fs is None:
        warns.append("비정량 자동 읽기 기록 없음(자동 읽기 미설정 또는 미실행)")
    else:
        age = (date.fromisoformat(today) - date.fromisoformat(fs["at"])).days
        if age > 3:
            warns.append(f"비정량 자동 읽기 마지막 실행 {fs['at']}({age}일 전)")
        if fs.get("reason"):
            warns.append(f"비정량 자동 읽기 안 됨 — {fs['reason']}")
        elif fs.get("missing"):
            warns.append(f"비정량 자동 읽기 실패: {', '.join(fs['missing'])}")
        if fs.get("rejected"):
            warns.append(f"비정량 관측값 거부(사람 확인 필요): {fs['rejected'][:120]}")

    # ── 감시 후보 ────────────────────────────────────────
    watch = []
    if chg.get("expires"):
        watch.append(f"{chg['expires']} S8 변화 만료 — 달력 효과(시장 개선이 아님)")
    for p in lj.get("pending", []):
        if p.get("due") and 0 <= (date.fromisoformat(p["due"]) - date.fromisoformat(today)).days <= 14:
            watch.append(f"{p['due']} 적용일: {short(p['item'])} — 미실시 시 {p.get('default', '')}")
    for k, s in sig.items():
        hp = s.get("headroom_pct")
        if hp is not None and hp < 5 and s.get("state") != "carry":
            watch.append(f"{k} 컷값까지 여유 {hp}% — 근접")
    s3 = nq.get("S3", {})
    if s3.get("as_of"):
        watch.append("FINRA 신용잔고 전월분 — 매월 셋째 주 게시")

    # ── 대기 결정 ────────────────────────────────────────
    pend = []
    for p in lj.get("pending", []):
        el = (date.fromisoformat(today) - date.fromisoformat(p["since"])).days if p.get("since") else "?"
        pend.append(f"{short(p['item'])} — 경과 {el}일 — {p.get('owner', '')} (적용일 {p.get('due', '—')}, 기본값: {p.get('default', '—')})")

    # ── 출력 ─────────────────────────────────────────────
    print(f"[산출 기준] as_of {asof} / 비정량 {lj.get('nonquant_as_of')} / 엔진 {lj.get('engine_version')}")
    print(f"[결론] {concl}")
    print("[표]")
    print("| 신호 | 값(기준일) | 판정 | 여유·만료 | 소스 |")
    print("| --- | --- | --- | --- | --- |")
    for r in rows:
        print("| " + " | ".join(r) + " |")
    print("[표 주석] " + "; ".join(notes) + ("; 화살표는 28일 전 대비(±1% 이내 →)" if any("↑" in r[2] or "↓" in r[2] or "→" in r[2] for r in rows) else "; 4주 방향은 이력 28일 미만이라 생략"))
    print("[감시 후보] " + (" | ".join(watch[:5]) if watch else "없음"))
    print("[대기 결정]")
    for p in pend:
        print("- " + p)
    print("[경고] " + (" | ".join(warns) if warns else "없음"))
    return 0


def short(s, n=60):
    s = s.split(":")[0] if len(s) > n and ":" in s[:n] else s
    return s if len(s) <= n else s[:n] + "…"


def nq_row(k, v, today, warns, notes):
    if not v:
        return [NQ_NAME[k], "미입력", "이월", "—", "—"]
    st = v.get("state")
    lab = state_ko(st)
    if v.get("stale"):
        lab += "(승계)"
    if k == "S5":
        val = f"{int(float(v.get('value', 0)))}건 {mmdd(v.get('as_of'))}"
    elif k == "S3":
        val = f"{float(v.get('value')):.2f}조$ {mmdd(v.get('as_of'))}"
    elif k == "S2":
        val = f"{float(v.get('value')):.1f}% {mmdd(v.get('as_of'))}"
    else:
        val = f"{fmt(v.get('value'))} {mmdd(v.get('as_of'))}"
    room = v.get("headroom_pct")
    src = SRC_SHORT.get(v.get("source", ""), v.get("source", "—"))
    d = v.get("as_of")
    if d:
        dd = date.fromisoformat(d if len(d) == 10 else d + "-01")
        age = (date.fromisoformat(today) - dd).days
        if age > NQ_MAX_AGE.get(k, 30):
            warns.append(f"{k} 값 기준일 {d}, {age}일 경과(허용 {NQ_MAX_AGE[k]}일)")
    if v.get("method"):
        notes.append(f"{k} {v['method']}")
    return [NQ_NAME[k], val, lab, f"{room}%" if room is not None else "—", src]


def q_row(name, s, h, today, key):
    if not s:
        return [name, "결번", "이월", "—", "—"]
    if s.get("state") == "carry":
        return [name, "—", "유보(승계)", "—", SRC_SHORT.get(s.get("source", ""), "—")]
    return [name, f"{fmt(s.get('value'))} {mmdd(s.get('as_of'))}",
            state_ko(s["state"]) + arrow(h, today, key, s.get("value")),
            f"{s.get('headroom_pct')}%", SRC_SHORT.get(s.get("source", ""), s.get("source", "—"))]


if __name__ == "__main__":
    sys.exit(main())
