# 일회용 접근 점검: 자동 실행 환경에서 비정량 출처에 닿는지 확인 (검증 후 삭제)
import re, urllib.request, ssl, io, json, sys
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}
out = []
def get(u, binary=False):
    req = urllib.request.Request(u, headers=UA)
    with urllib.request.urlopen(req, timeout=30, context=ssl.create_default_context()) as r:
        b = r.read()
        return r.status, (b if binary else b.decode("utf-8", "replace"))
def snip(s, kw, n=2, w=300):
    res = []
    for m in list(re.finditer(kw, s))[:n]:
        res.append(re.sub(r"\s+", " ", s[max(0, m.start()-w):m.start()+w]))
    return res
for name, u, kws in [
    ("multpl", "https://www.multpl.com/shiller-pe/table/by-month", ["Current Shiller", "<td"]),
    ("guru", "https://www.gurufocus.com/stock-market-valuations.php", ["Buffett", "Total Market", "GDP", "ratio"]),
    ("finra", "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics", [r"\.xlsx", "Debit Balances"]),
    ("ren", "https://www.renaissancecapital.com/IPO-Center/Stats", ["SPAC IPOs", "There have been"]),
]:
    try:
        st, s = get(u)
        out.append(f"## {name} {st} len={len(s)}")
        for k in kws:
            for x in snip(s, k):
                out.append(f"[{k}] {x}")
        if name == "finra":
            links = sorted(set(re.findall(r'href="([^"]+\.xlsx)"', s)))
            out.append("links: " + json.dumps(links))
            for l in links[:2]:
                if l.startswith("/"): l = "https://www.finra.org" + l
                try:
                    st2, b = get(l, binary=True)
                    import openpyxl
                    wb = openpyxl.load_workbook(io.BytesIO(b), read_only=True, data_only=True)
                    for ws in wb.worksheets[:2]:
                        rows = list(ws.iter_rows(values_only=True))
                        out.append(f"xlsx {l} sheet={ws.title} rows={len(rows)} head={rows[:3]} tail={rows[-2:]}")
                except Exception as e:
                    out.append(f"xlsx fail {l}: {type(e).__name__} {e}")
    except Exception as e:
        out.append(f"## {name} FAIL {type(e).__name__} {str(e)[:200]}")
open("probe/result.txt", "w").write("\n".join(out))
print("\n".join(out)[:3000])
