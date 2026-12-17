#!/usr/bin/env python3
"""スイング(約2週間)向け 銘柄調査 Web アプリ。標準ライブラリのみ。
- 数字の計算(値動き・過去成績・金額配分)は計算ルール、銘柄の最終選定と説明はClaude(Opus)がニュース・経済イベントを調べて行う。
- AIの呼び出しはこのMacの `claude` コマンド(ユーザー自身のログイン)を使う。発注・ログイン・パスワード入力は一切しない。
- データ: Yahoo Finance 無料API(日足1年、約5分遅延)。日本株+米国株。
起動: python3 swing/app.py  → http://127.0.0.1:8765
"""
import bisect, http.cookiejar, json, math, os, re, shutil, subprocess, threading, time, urllib.error, urllib.parse, urllib.request, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent   # リポジトリの直下
CACHE = ROOT / "cache"; CACHE.mkdir(exist_ok=True)
PORT = 8765
AI_MODEL = os.environ.get("SWING_AI_MODEL", "claude-opus-5-5")   # Opus 5.5。上位モデルに変える場合は環境変数で指定
AI_TIMEOUT = 2400

STOP_X, TP_X, HOLD_DAYS = 1.5, 2.5, 20
MIN_VOL_PCT = 2.0
POOL_N = 12         # 市場ごとにAIへ渡す候補数(全上場銘柄を計算で絞った上位)

# ---------------- データ ----------------
UA = {"User-Agent": "Mozilla/5.0"}
MIN_TV = {"JP": 5e8, "US": 3e9}    # 直近20日の平均売買代金(円)がこれ未満の銘柄は売買が薄いので対象外(日本5億円・米国30億円=約2000万ドル)

def http_get(url, timeout=25, tries=4):
    """取得できなければNone。404は存在しない銘柄としてすぐ諦め、混雑(429)などは待って再試行する。"""
    for k in range(tries):
        try: return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            time.sleep(2 * (k + 1))
        except Exception: time.sleep(1.2)
    return None

def fetch(mkt, code, rng="1y", itv="1d"):
    """株価データは毎回取り直す(使い回さない)。"""
    sym = f"{code}.T" if mkt == "JP" else code
    raw = http_get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval={itv}&range={rng}")
    if not raw: return None
    try:
        r = json.loads(raw)["chart"]["result"][0]; q = r["indicators"]["quote"][0]; rows = []
        for i, t in enumerate(r["timestamp"]):
            if None in (q["open"][i], q["high"][i], q["low"][i], q["close"][i]): continue
            d = dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%d")
            rows.append([d, q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i] or 0])
        m = r["meta"]
        return {"bars": rows, "price": m.get("regularMarketPrice"), "cur": m.get("currency", "JPY"), "prev": m.get("chartPreviousClose"),
                "name": m.get("longName") or m.get("shortName") or code}
    except Exception: return None

def usdjpy():
    raw = http_get("https://query1.finance.yahoo.com/v8/finance/chart/JPY=X?interval=1d&range=5d")
    try: return json.loads(raw)["chart"]["result"][0]["meta"]["regularMarketPrice"]
    except Exception: return 150.0

def universe(progress):
    """対象は、取得できる上場株すべて。米国=NASDAQ公式の上場銘柄一覧(ETF・テスト銘柄を除く)、日本=4桁コード全部を試して存在するもの。"""
    progress("上場銘柄の一覧を取得しています")
    us = []
    for u in ("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"):
        raw = http_get(u)
        if not raw: continue
        for ln in raw.decode("utf-8", "ignore").splitlines()[1:]:
            p = ln.split("|")
            if len(p) < 7 or not re.fullmatch(r"[A-Z]{1,5}", p[0]): continue
            etf = p[6] if "nasdaqlisted" in u else p[4]; test = p[3] if "nasdaqlisted" in u else p[6]
            nm = p[1].lower()
            if etf == "Y" or test == "Y" or any(w in nm for w in ("warrant", "right", "unit", "preferred", "depositary", "note", " etf")): continue
            us.append(p[0])
    jf = CACHE / "jp_codes.json"                               # 存在する日本株コードの一覧だけを1週間覚える(株価ではない)
    if jf.exists() and time.time() - jf.stat().st_mtime < 7 * 86400: jp = json.loads(jf.read_text())
    else: jp = [str(n) for n in range(1300, 10000)]
    return [("JP", c) for c in jp] + [("US", t) for t in dict.fromkeys(us)]

_Y = {"op": None, "crumb": None, "lock": threading.Lock()}
def crumb():
    with _Y["lock"]:
        if _Y["crumb"]: return _Y["op"], _Y["crumb"]
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        try: op.open(urllib.request.Request("https://fc.yahoo.com", headers=UA), timeout=20)
        except Exception: pass
        _Y["crumb"] = op.open(urllib.request.Request("https://query1.finance.yahoo.com/v1/test/getcrumb", headers=UA), timeout=20).read().decode()
        _Y["op"] = op; return op, _Y["crumb"]

def summary(mkt, code):
    """決算・指標・株主・空売り・業績予想など(Yahoo Financeの無料データ)。取れない項目は空。"""
    sym = f"{code}.T" if mkt == "JP" else code
    mods = "price,summaryDetail,defaultKeyStatistics,financialData,incomeStatementHistory,incomeStatementHistoryQuarterly,earningsTrend,majorHoldersBreakdown,calendarEvents,recommendationTrend,institutionOwnership"
    for k in range(3):
        try:
            op, cr = crumb()
            raw = op.open(urllib.request.Request(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules={mods}&crumb={urllib.parse.quote(cr)}", headers=UA), timeout=25).read()
            return json.loads(raw)["quoteSummary"]["result"][0]
        except Exception: _Y["crumb"] = None; time.sleep(1.5)
    return {}

def gv(d, *path):
    for p in path:
        if not isinstance(d, dict): return None
        d = d.get(p)
    return d.get("raw") if isinstance(d, dict) else d

def money(v, cur):
    if v is None: return "データなし"
    u = "円" if cur == "JPY" else "ドル"
    return f"{v/1e8:,.0f}億{u}" if abs(v) >= 1e8 else f"{v:,.0f}{u}"

def pct(v, mult=100): return "データなし" if v is None else f"{v*mult:.1f}%"
def num(v, f="{:.2f}"): return "データなし" if v is None else f.format(v)

def detail_text(c, s, allt):
    """AIに渡す、1銘柄ぶんの詳しいデータ。"""
    cur = c["cur"]; ch = c["chart"]; L = []
    pr, sd, ks, fd = s.get("price", {}), s.get("summaryDetail", {}), s.get("defaultKeyStatistics", {}), s.get("financialData", {})
    shares = gv(ks, "sharesOutstanding"); av = gv(sd, "averageVolume"); vol = gv(pr, "regularMarketVolume")
    L.append(f"  値動き: 始値{num(gv(pr,'regularMarketOpen'))} 前日終値{num(gv(pr,'regularMarketPreviousClose'))} 現在値{c['px']:.2f} 出来高{num(vol,'{:,.0f}')}株(平均{num(av,'{:,.0f}')}株) "
             f"売買代金(20日平均){c['tv']/1e8:,.1f}億円 回転率{pct(av/shares if av and shares else None)} 本日の値幅{num(gv(pr,'regularMarketDayLow'))}〜{num(gv(pr,'regularMarketDayHigh'))} 買い気配{num(gv(sd,'bid'))}×{num(gv(sd,'bidSize'),'{:.0f}')} 売り気配{num(gv(sd,'ask'))}×{num(gv(sd,'askSize'),'{:.0f}')}")
    L.append(f"  水準: 時価総額{money(gv(sd,'marketCap'), cur)} 株式数{num(shares,'{:,.0f}')} 浮動株{num(gv(ks,'floatShares'),'{:,.0f}')} 売買単位{'100株' if c['mkt']=='JP' else '1株'} "
             f"52週高値{num(gv(sd,'fiftyTwoWeekHigh'))} 52週安値{num(gv(sd,'fiftyTwoWeekLow'))} 上場来高値{num(allt[0])} 上場来安値{num(allt[1])} ベータ{num(gv(sd,'beta'))}")
    L.append(f"  割安度: PER直近{num(gv(sd,'trailingPE'))} 予想{num(gv(ks,'forwardPE') or gv(sd,'forwardPE'))} PBR{num(gv(ks,'priceToBook'))} 配当利回り{pct(gv(sd,'dividendYield'))} 1株配当{num(gv(sd,'dividendRate'))} 配当性向{pct(gv(sd,'payoutRatio'))}")
    inc = (s.get("incomeStatementHistory", {}) or {}).get("incomeStatementHistory", []) or []
    yrs = " → ".join(f"{(x.get('endDate',{}) or {}).get('fmt','?')[:4]}年 売上{money(gv(x,'totalRevenue'),cur)}・純利益{money(gv(x,'netIncome'),cur)}" for x in reversed(inc[:4]))
    L.append(f"  決算書(年次): {yrs or 'データなし'}")
    q = (s.get("incomeStatementHistoryQuarterly", {}) or {}).get("incomeStatementHistory", []) or []
    L.append("  決算書(四半期): " + (" → ".join(f"{(x.get('endDate',{}) or {}).get('fmt','?')[:7]} 売上{money(gv(x,'totalRevenue'),cur)}・営業利益{money(gv(x,'operatingIncome'),cur)}・純利益{money(gv(x,'netIncome'),cur)}" for x in reversed(q[:4])) or "データなし"))
    ni0 = gv(inc[0], "netIncome") if inc else None; eps_prev = ni0 / shares if ni0 and shares else None
    L.append(f"  前期の利益から見た割安度: 前期の1株利益{num(eps_prev)} 前期PER{num(c['px'] / eps_prev if eps_prev and eps_prev > 0 else None)}")
    L.append(f"  テクニカル総合: {c['tech']}")
    L.append(f"  成長と利益率: 売上成長{pct(gv(fd,'revenueGrowth'))} 利益成長{pct(gv(fd,'earningsGrowth'))} 営業利益率{pct(gv(fd,'operatingMargins'))} 純利益率{pct(gv(fd,'profitMargins'))} ROE{pct(gv(fd,'returnOnEquity'))} 負債比率{num(gv(fd,'debtToEquity'))}")
    tr = {t.get("period"): t for t in (s.get("earningsTrend", {}) or {}).get("trend", []) or []}
    def est(p):
        t = tr.get(p) or {}; return f"1株利益予想{num(gv(t,'earningsEstimate','avg'))}(成長{pct(gv(t,'earningsEstimate','growth'))}) 売上予想成長{pct(gv(t,'revenueEstimate','growth'))}"
    L.append(f"  業績予想: 今期 {est('0y')} / 来期 {est('+1y')} / 目標株価(平均){num(gv(fd,'targetMeanPrice'))} アナリスト{num(gv(fd,'numberOfAnalystOpinions'),'{:.0f}')}人 推奨{fd.get('recommendationKey','データなし')}")
    ce = ((s.get("calendarEvents", {}) or {}).get("earnings", {}) or {}).get("earningsDate", []) or []
    ed = ", ".join(dt.datetime.fromtimestamp(x["raw"]).strftime("%Y/%m/%d") for x in ce[:2] if isinstance(x, dict) and "raw" in x)
    L.append(f"  次の決算発表: {ed or 'データなし'}")
    mh = s.get("majorHoldersBreakdown", {}) or {}
    top = ", ".join(f"{x.get('organization','?')}({pct(gv(x,'pctHeld'))}・{num(gv(x,'position'),'{:,.0f}')}株)" for x in ((s.get('institutionOwnership', {}) or {}).get('ownershipList', []) or [])[:4])
    L.append(f"  需給と株主: 空売り(浮動株比){pct(gv(ks,'shortPercentOfFloat'))} 空売り株数{num(gv(ks,'sharesShort'),'{:,.0f}')}株(前月{num(gv(ks,'sharesShortPriorMonth'),'{:,.0f}')}株) 空売り日数{num(gv(ks,'shortRatio'))} "
             f"機関投資家持株比率{pct(gv(mh,'institutionsPercentHeld'))}(機関{num(gv(mh,'institutionsCount'),'{:.0f}')}社) 内部者比率{pct(gv(mh,'insidersPercentHeld'))} 大株主: {top or 'データなし'}")
    return "\n".join(L)

# ---------------- 指標 ----------------
def sma(a, n): return [None if i + 1 < n else sum(a[i + 1 - n:i + 1]) / n for i in range(len(a))]

def rsi(c, n=14):
    out = [None] * len(c); g = l = 0.0
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]; g_, l_ = max(d, 0), max(-d, 0)
        if i <= n:
            g += g_ / n; l += l_ / n
            if i < n: continue
        else: g = (g * (n - 1) + g_) / n; l = (l * (n - 1) + l_) / n
        out[i] = 100 if l == 0 else 100 - 100 / (1 + g / l)
    return out

def atr(h, l, c, n=14):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    out = [None] * len(c); v = None
    for i, t in enumerate(tr):
        if i + 1 < n: continue
        v = sum(tr[:n]) / n if i + 1 == n else (v * (n - 1) + t) / n
        out[i] = v
    return out

def indicators(bars):
    c = [b[4] for b in bars]
    return dict(o=[b[1] for b in bars], h=[b[2] for b in bars], l=[b[3] for b in bars], c=c, v=[b[5] for b in bars],
                s20=sma(c, 20), s50=sma(c, 50), rsi=rsi(c), atr=atr([b[2] for b in bars], [b[3] for b in bars], c))

def ema(a, n):
    k = 2 / (n + 1); out = []; v = None
    for x in a: v = x if v is None else x * k + v * (1 - k); out.append(v)
    return out

def tech_text(X):
    """テクニカル指標の総合(MACD・ボリンジャーバンド・ストキャスティクス・移動平均の並び・上昇日と下落日の出来高比)を、AIに渡す文章にする。"""
    c = X["c"]; i = len(c) - 1; L = []
    m = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]; sg = ema(m, 9); h = m[i] - sg[i]; hp = m[i - 1] - sg[i - 1]
    L.append(f"MACD{'が signal を上抜け(買いの合図)' if hp < 0 <= h else 'が signal を下抜け(売りの合図)' if hp > 0 >= h else ('はsignalの上(上向き)' if h > 0 else 'はsignalの下(下向き)')}")
    w = c[-20:]; mu = sum(w) / 20; sd = (sum((x - mu) ** 2 for x in w) / 20) ** 0.5
    if sd: L.append(f"ボリンジャーバンド上の位置{(c[i] - (mu - 2 * sd)) / (4 * sd) * 100:.0f}%(0%=下限・100%=上限)・幅{4 * sd / mu * 100:.1f}%")
    hh = max(X["h"][-14:]); ll = min(X["l"][-14:])
    if hh > ll: L.append(f"ストキャスティクス{(c[i] - ll) / (hh - ll) * 100:.0f}(80超は買われすぎ、20未満は売られすぎ)")
    s5, s25, s75 = (sum(c[-n:]) / n for n in (5, 25, 75))
    L.append("移動平均の並び: " + ("5日>25日>75日(上昇の形)" if s5 > s25 > s75 else "5日<25日<75日(下落の形)" if s5 < s25 < s75 else "入り乱れ") + f"・25日線との差{(c[i] / s25 - 1) * 100:+.1f}%")
    up = sum(X["v"][j] for j in range(i - 19, i + 1) if c[j] >= c[j - 1]); dn = sum(X["v"][j] for j in range(i - 19, i + 1) if c[j] < c[j - 1])
    L.append(f"積極売買の傾向(20日の上昇日の出来高÷下落日の出来高){up / dn:.2f}倍" if dn else "積極売買の傾向: 下落日なし")
    L.append(f"1日の値幅(5日平均){sum((X['h'][j] - X['l'][j]) / c[j] for j in range(i - 4, i + 1)) / 5 * 100:.1f}%")
    return " / ".join(L)

def entry_rule(X, i):
    s20, s50, a, r = X["s20"][i], X["s50"][i], X["atr"][i], X["rsi"][i]
    if None in (s20, s50, a, r): return False
    c = X["c"][i]
    return c > s50 and s20 > s50 and 42 <= r <= 68 and s20 - 0.5 * a <= c <= s20 + 1.5 * a

def backtest(X):
    res = []; i = 51; n = len(X["c"])
    while i < n - 2:
        if not entry_rule(X, i): i += 1; continue
        a = X["atr"][i]; ent = X["o"][i + 1]; stop = ent - STOP_X * a; tp = ent + TP_X * a; ex = None; j = i + 1
        for j in range(i + 1, min(i + 1 + HOLD_DAYS, n)):
            if X["l"][j] <= stop: ex = stop; break
            if X["h"][j] >= tp: ex = tp; break
        if ex is None: j = min(i + HOLD_DAYS, n - 1); ex = X["c"][j]
        res.append((ex - ent) / ent * 100); i = j + 1
    return res

def horizons(X):
    """条件に合った日に買った場合の、1〜20営業日後の値上がり率を、その銘柄の1日の動き(%)で割った値(推測用)。"""
    out = []; n = len(X["c"])
    for i in range(51, n - 21):
        if not entry_rule(X, i): continue
        ent = X["o"][i + 1]; v = X["atr"][i] / X["c"][i] * 100
        out.append([(X["c"][i + k] - ent) / ent * 100 / v for k in range(1, 21)])
    return out

def stat(rs):
    if not rs: return dict(n=0, win=0.0, avg=0.0)
    return dict(n=len(rs), win=sum(1 for x in rs if x > 0) / len(rs), avg=sum(rs) / len(rs))

# ---------------- 数字の下調べ(上場株すべてを計算) ----------------
def one_symbol(mkt, code, fx, amount):
    """1銘柄ぶんの計算。戻り値=(存在したか, 結果または None)。重いデータは返さず、必要な数字だけ返す。"""
    d = fetch(mkt, code)
    if not d or not d["bars"]: return False, None
    bars = d["bars"]
    if len(bars) < 120 or d["cur"] not in ("JPY", "USD"): return True, None
    k = fx if d["cur"] == "USD" else 1.0; px = d["price"] or bars[-1][4]; pj = px * k
    tv = sum(b[4] * b[5] for b in bars[-20:]) / 20 * k
    if tv < MIN_TV[mkt] or pj < (1 if mkt == "JP" else 100): return True, None      # 売買が薄い・極端な安値株は対象外
    if mkt == "JP" and pj > amount: return True, None                                 # 日本株は投入金額で1株買えるものだけ
    X = indicators(bars); i = len(X["c"]) - 1
    if X["atr"][i] is None or X["s50"][i] is None or i < 61: return True, None
    c = X["c"][i]; a = X["atr"][i]; vol = a / c * 100
    if vol < MIN_VOL_PCT: return True, None
    ok = entry_rule(X, i)
    if not ok and not (mkt == "JP" and amount <= 3000 and X["rsi"][i] is not None and 35 <= X["rsi"][i] <= 75): return True, None
    bt = backtest(X); h_ = horizons(X)
    v20 = sum(X["v"][i - 19:i + 1]) / 20; hi52 = max(X["h"][-250:]); lo52 = min(X["l"][-250:])
    return True, dict(mkt=mkt, code=code, name=d["name"], cur=d["cur"], px=px, pj=pj, tv=tv, a=a, c=c, vol=vol, ok=ok, bt=bt, h_=h_, mom=c / X["c"][i - 60] - 1,
                      rsi=X["rsi"][i], vr=(sum(X["v"][i - 4:i + 1]) / 5) / v20 if v20 else 1, tp=px + TP_X * a, stop=px - STOP_X * a,
                      chart=dict(closes=[round(x, 1) for x in X["c"][-25:]], d20=(c / X["s20"][i] - 1) * 100, d50=(c / X["s50"][i] - 1) * 100,
                                 hi=(c / hi52 - 1) * 100, lo=(c / lo52 - 1) * 100, vr=(sum(X["v"][i - 4:i + 1]) / 5) / v20 if v20 else 1), tech=tech_text(X))

def screen(amount, progress):
    fx = usdjpy(); uni = universe(progress); rows = []; valid_jp = []; n = [0]; lock = threading.Lock()
    def work(u):
        try: ok, r = one_symbol(u[0], u[1], fx, amount)
        except Exception: ok, r = False, None
        with lock:
            n[0] += 1
            if n[0] % 250 == 0: progress(f"全上場銘柄の株価を取得・計算しています({n[0]:,}/{len(uni):,})")
            if ok and u[0] == "JP": valid_jp.append(u[1])
            if r: rows.append(r)
    with ThreadPoolExecutor(14) as ex: list(ex.map(work, uni))
    if valid_jp: (CACHE / "jp_codes.json").write_text(json.dumps(sorted(valid_jp)))
    if not rows: raise RuntimeError("この金額で買える、条件に合う銘柄がありませんでした")
    pooled = [x for r in rows for x in r["bt"]]; hz = [h for r in rows for h in r["h_"]]
    moms = sorted(r["mom"] for r in rows)
    exps = sorted(stat(r["bt"])["avg"] * len(r["bt"]) / (len(r["bt"]) + 5) for r in rows)
    pm = [sum(h[k] for h in hz) / len(hz) if hz else 0.0 for k in range(20)]
    rank = lambda arr, v: bisect.bisect_left(arr, v) / max(len(arr) - 1, 1)
    cands = []
    for r in rows:
        st = stat(r["bt"]); sh = st["avg"] * st["n"] / (st["n"] + 5)
        score = 40 * rank(exps, sh) + 25 * rank(moms, r["mom"]) + 25 * min(r["vol"] / 5, 1) + 10 * min(r["vr"], 1.5) / 1.5
        n_ = len(r["h_"]); mu = [((sum(h[k] for h in r["h_"]) if n_ else 0.0) + 40 * pm[k]) / (n_ + 40) for k in range(20)]
        r.update(mult=mu, hist=st, score=round(score * (1 if r["ok"] else 0.6), 1), strict=r["ok"]); del r["bt"], r["h_"]
        cands.append(r)
    cands.sort(key=lambda x: (-x["score"], x["code"]))
    return cands, len(uni), fx

# ---------------- AI(Claude Opus)による採点 ----------------
FACTORS = [  # (記号, 配点, 説明)
 ("N1", 8, "好材料の強さ(新製品・大型契約・業績上振れ・買収・増配など。最近の強い好材料があるほど高い)"),
 ("N2", 8, "悪材料の少なさ(不祥事・訴訟・システム障害・規制・下方修正・大株主の売りがあれば減点。重大なら0)"),
 ("N3", 4, "ニュースの勢い(直近2週間の報道の量と、好意的な報道の割合。報道が見つからなければ3)"),
 ("N4", 6, "決算内容(直近の売上・純利益が前年や予想より良いか。決算書の数字を使う)"),
 ("N5", 5, "業績予想と目標株価(会社・アナリストの予想が上向きか。来期の予想成長も見る)"),
 ("N6", 3, "業界・テーマの追い風(その会社の業界に、今後2週間続きそうな需要や政策の追い風があるか)"),
 ("N7", 3, "金利・為替・経済イベントとの相性(日銀・FRB・円相場・物価や雇用の発表の影響を受けにくいか、受けて得か)"),
 ("C1", 6, "トレンドの向き(中期・短期とも上向きか)"),
 ("C2", 5, "平均線との位置(上昇中の押し目で買いやすい=高い。平均線から離れすぎ・割り込みは低い)"),
 ("C3", 4, "高値・安値との位置(52週・上場来の高値を超える余地があるか。高値圏の重さがあれば低い)"),
 ("C4", 4, "出来高の勢い(出来高が増えながら上昇=高い。出来高が減る上昇は低い)"),
 ("C5", 3, "過熱感のなさ(買われすぎ度が低いほど高い)"),
 ("C6", 3, "直近の値動きの形(25日の終値の並び。下げ止まり・小さな押し目からの再上昇などの株の経験則)"),
 ("F1", 4, "利益率と財務の安定(利益率・負債・売上と純利益の4年の推移)"),
 ("F2", 4, "割安度(PER・PBRが成長や業界に見合って低いか)"),
 ("F3", 2, "配当と株主還元(配当利回り・増配・自社株買い)"),
 ("S1", 5, "空売り・需給(空売りが少ない=高い。空売りが多く減り始めているなら買い戻しの期待として加点も可)"),
 ("S2", 3, "株主構成(機関投資家・大株主が多く安定しているか)"),
 ("S3", 4, "売買の活発さ(売買代金・回転率・買い気配と売り気配の厚み)"),
 ("E1", 6, "予定との相性(決算発表・日銀会合・FRB会合・雇用統計の前に売り切れる日を選べるか)"),
]
W_AI = sum(w for _, w, _ in FACTORS)       # 90点。残り10点は計算ルールの点数

def build_prompt(mkt, pool, details, today):
    jp = mkt == "JP"; mname = "日本株" if jp else "米国株"; blocks = []
    for c in pool:
        ch = c["chart"]; m = c["mult"]; v = c["vol"]
        blocks.append(f'■ {c["code"]} {c["name"]}\n  計算結果: 1日の動き{v:.1f}% | 3か月{c["mom"]*100:+.0f}% | 20日平均との差{ch["d20"]:+.1f}% 50日平均との差{ch["d50"]:+.1f}% | '
                      f'1年高値から{ch["hi"]:+.0f}% 1年安値から{ch["lo"]:+.0f}% | 買われすぎ度{c["rsi"]:.0f} | 出来高(直近5日/20日){ch["vr"]:.2f}倍 | '
                      f'過去の同条件で買った場合の平均値上がり(営業日:%) ' + " ".join(f'{k}日:{m[k-1]*v:+.1f}' for k in (1, 2, 3, 5, 7, 10)) +
                      f' | 直近25日の終値 ' + ",".join(str(x) for x in ch["closes"]) + "\n" + details[c["code"]])
    fl = "\n".join(f"- {k}(配点{w}): {d}" for k, w, d in FACTORS)
    mk_hint = "日本の相場の状況を1行ずつ(各30字以内、2行。日銀・円相場・日経平均)" if jp else "米国の相場の状況を1行ずつ(各30字以内、2行。FRB・米国株・人工知能関連株)"
    return f"""あなたは{mname}の調査担当です。今日は{today}。ユーザーはmoomoo証券で、最長2週間(10営業日)以内に必ず売る前提で、値上がりを狙います。
下の{len(pool)}個の{mname}は、全上場銘柄を計算ルールで事前に絞った候補です(数字は無料データで約5分遅れ。決算書・指標・需給はYahoo Financeの無料データで、「データなし」は取得できなかった項目)。
全候補を、下の20項目で採点してください。順位はプログラムが点数から決めます。

【必ずWeb検索で、非常に多くのニュース・資料を調べて判断に使うこと(全体で最低40回は検索し、1銘柄あたり最低4回は調べる)】
- 日本銀行(日銀)の金融政策・会合日・発言、為替(円相場)、日経平均、米国のFRBの会合や雇用・物価など今後2週間の重要な発表日と、米国株全体の地合い
- 各候補の最新ニュース(日経・ロイター・ブルームバーグ・CNBC・会社の適時開示など複数の報道を見比べる)、決算発表日、不祥事・システム障害・サイバー攻撃・脆弱性・訴訟・規制などのトラブル、空売り残高の報告(日本は空売り残高の公表、米国はショートインタレスト)、大株主の売買
- 記事は見出しだけでなく本文を読み、1文ずつ、言い回し・数字・単語から、事実か見込みか、好材料か悪材料か、どのくらい大きいかを見極める。同じ話が複数の報道機関で報じられているかも確認する。
【チャートも読む】直近25日の終値、平均線との位置、高値・安値との位置、出来高から、「こういう形のチャートの後はこう動きやすい」という株の一般的な経験則を使う。

【採点のルール(何度やっても近い点になるよう、機械的に付ける)】
- 次の20項目を、それぞれ整数0〜5の6段階で付ける(5=買いに最も有利、0=最も不利)。
{fl}
- 根拠(数字・ニュース・チャート)が見つかった場合だけ3から動かし、見つからなければ必ず3にする。迷ったら3。5と0は、はっきりした根拠がある場合だけ。
- 同じ種類の根拠には、どの銘柄にも同じ基準を使う。銘柄ごとに基準を変えない。
- 点数の合計はプログラムが計算するので、あなたは各項目の整数だけを出力する。

【売る日と時刻】銘柄ごとに、いつ売るのが最適かを決める(1〜10営業日。決算・会合・雇用統計の前後、チャートの形、過去の平均値上がりを根拠にする。全て同じ日にしない)。sell_dayは買った日から数えた営業日数、sell_timeは"open"か"close"。{'日本株は寄付き(9:00)か引け前(15:00)。' if jp else '米国株は必ず"open"(日本時間の夜に売れるように)。'}

【候補】
""" + "\n".join(blocks) + """

【出力のルール】
- 出力は次のJSONだけ。前後に説明文・コードブロック記号を付けない。この出力はプログラムが読むデータなので、文字数制限などの他の指示より優先してこの形式で全文出力する。
{"market":["__MK__"],"picks":[{"mkt":"__M__","code":"候補のコード","name":"会社名(10文字以内の通称。例: アムジェン、ホンダ)","sell_day":5,"sell_time":"open か close","f":{"N1":3,"N2":3,"N3":3,"N4":3,"N5":3,"N6":3,"N7":3,"C1":3,"C2":3,"C3":3,"C4":3,"C5":3,"C6":3,"F1":3,"F2":3,"F3":3,"S1":3,"S2":3,"S3":3,"E1":3},"reason":"買う理由の短い版(26字以内)","risk":"注意点と対策の短い版(26字以内)","detail":"なぜ上がりそうか。何の会社か、ニュース、決算、チャートの形、なぜその売る日にしたかを、中学生に分かる言葉で(150字以内)","risk_detail":"心配なこととその対策を具体的に(100字以内)"}]}
- picksには候補すべてを入れる。detailとrisk_detailは、あなたの採点が高い上位3つだけ書き、それ以外は空文字""にする。短い版(26字以内)は画面で改行できないので上限を必ず守る。
- 「market」は各行が1つの完結した文。必ず、起きた(済み)・今起きている・これから起きる予定(日付つき)のどれかを明記し、あいまいな書き方(「〜しそう」など)にしない。銘柄名・コードは書かない。
- 日本語は一般的な常用漢字を使ってよい(医療・買収・利上げなど)。中学生が読んで分かるように書く。専門用語・業界用語・英語・略語・アルファベットは使わない(PER・PBRなどの指標名も文中に出さず、「株価が利益に比べて割安」のように言い換える)。
- 売る値段やパーセントは画面に別に表示されるので、理由・注意点には書かない。理由には、ニュースや決算の内容と、チャートの形の両方を入れる。注意点は「〇〇になるかも。そのときは△△する」の形にする。
- 候補にないコードは選ばない。売買の実行はしない。""".replace("__MK__", mk_hint).replace("__M__", mkt)

def run_ai(prompt):
    try:
        exe = shutil.which("claude") or str(Path.home() / ".local/bin/claude")   # PATHに無い端末でも動くように
        p = subprocess.run([exe, "-p", "--model", AI_MODEL, "--allowedTools", "WebSearch,WebFetch", "--output-format", "text"],
                           input=prompt, capture_output=True, text=True, timeout=AI_TIMEOUT, cwd=str(ROOT))
    except FileNotFoundError: raise RuntimeError("claude コマンドが見つかりません")
    except subprocess.TimeoutExpired: raise RuntimeError("AIの調査が時間内に終わりませんでした")
    out = (p.stdout or "").strip()
    if "Not logged in" in out or "/login" in out[:80]:
        raise RuntimeError("AIがログインされていません。ターミナルで claude を起動して /login を行ってください")
    dec = json.JSONDecoder(); best = None
    for m in re.finditer(r"\{", out):                      # 前後に余計な文字があっても、JSONとして読める最初の{...}を使う
        try:
            obj, _ = dec.raw_decode(out[m.start():])
            if isinstance(obj, dict) and "picks" in obj: best = obj; break
        except ValueError: continue
    if p.returncode != 0 or best is None: raise RuntimeError("AIの返答を読み取れませんでした: " + out[:200])
    return best

def allocate(chosen, amount):
    """AIが選んだ順に、最低1株(米国株は最低約500円)ずつ買える分だけ残し、残りの金額をスコア比で配って使い切る。"""
    kept = []; need = 0; dropped = []
    for c in chosen:
        m = c["pj"] if c["mkt"] == "JP" else min(c["pj"], 500)
        if need + m <= amount: kept.append(c); need += m
        else: dropped.append(c["name"])
    for c in kept: c["q"] = 1 if c["mkt"] == "JP" else round(500 / c["pj"], 2)
    spent = sum(c["q"] * c["pj"] for c in kept); open_ = list(kept)
    while open_:
        c = min(open_, key=lambda x: x["q"] * x["pj"] / max(x["score"], 1))
        inc = 1 if c["mkt"] == "JP" else max(0.01, round(100 / c["pj"], 2))
        if spent + inc * c["pj"] <= amount + 1e-9:
            c["q"] = round(c["q"] + inc, 2) if c["mkt"] == "US" else c["q"] + inc; spent += inc * c["pj"]
        else: open_.remove(c)
    return kept, dropped

def fmt(v, cur): return f"{v:,.0f}円" if cur == "JPY" else f"{v:,.2f}ドル"

JST = ZoneInfo("Asia/Tokyo"); ET = ZoneInfo("America/New_York")
WD = "月火水木金土日"

HOL = {"JP": {"2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03", "2027-01-11", "2027-02-11", "2027-02-23"},
       "US": {"2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15"}}   # 取引のない祝日(2027年2月まで)

def is_biz(mkt, d): return d.weekday() < 5 and d.isoformat() not in HOL[mkt]

def next_biz(d, mkt):
    d += dt.timedelta(days=1)
    while not is_biz(mkt, d): d += dt.timedelta(days=1)
    return d

def buy_day(mkt, now):
    """次に市場が開く日(日本: 9:00、米国: 現地9:30)。"""
    tz, op = (JST, dt.time(9, 0)) if mkt == "JP" else (ET, dt.time(9, 30))
    t = now.astimezone(tz); d = t.date()
    if not is_biz(mkt, d) or t.time() >= op: d = next_biz(d, mkt)
    return d

def jst_text(mkt, d, kind):
    """市場の日付dの開始直後(open)/終了の少し前(close)を、日本時間の「M/D(曜) H:MM」で返す。"""
    if mkt == "JP": t = dt.datetime.combine(d, dt.time(9, 0) if kind == "open" else dt.time(15, 0), JST)
    else: t = dt.datetime.combine(d, dt.time(9, 30) if kind == "open" else dt.time(15, 50), ET)
    j = t.astimezone(JST)
    return f"{j.month}/{j.day}({WD[j.weekday()]}) {j.hour}:{j.minute:02d}"

RUNS = 2            # 同じ候補を独立にAIへ採点させる回数(平均して、1回ごとの偶然のぶれを小さくする)

def all_time(c):
    d = fetch(c["mkt"], c["code"], "max", "1mo")
    if not d or not d["bars"]: return (None, None)
    return (max(b[2] for b in d["bars"]), min(b[3] for b in d["bars"]))

def analyze(amount, progress):
    cands, n_all, fx = screen(amount, progress)
    jp = [c for c in cands if c["mkt"] == "JP"][:POOL_N]; us = [c for c in cands if c["mkt"] == "US"][:POOL_N]
    pool = jp + us
    if not pool: raise RuntimeError("この金額で買える、条件に合う銘柄がありませんでした")
    progress(f"候補{len(pool)}銘柄の決算書・指標・空売り・株主などを集めています")
    det = {}
    def enrich(c): det[(c["mkt"], c["code"])] = detail_text(c, summary(c["mkt"], c["code"]), all_time(c))
    with ThreadPoolExecutor(6) as ex: list(ex.map(enrich, pool))
    progress(f"AI({AI_MODEL})が{len(pool)}銘柄を、大量のニュースとチャートで採点しています({RUNS}回ずつ・日米を並行。10〜20分)")
    today = dt.date.today().strftime("%Y年%m月%d日"); jobs = []; results = {"JP": [], "US": []}; errs = []
    with ThreadPoolExecutor(RUNS * 2) as ex:
        for m, pl in (("JP", jp), ("US", us)):
            if not pl: continue
            pr = build_prompt(m, pl, {c["code"]: det[(m, c["code"])] for c in pl}, today)
            jobs += [(m, ex.submit(run_ai, pr)) for _ in range(RUNS)]
        for m, f in jobs:
            try: results[m].append(f.result())
            except Exception as e: errs.append(str(e))
    if not any(results.values()): raise RuntimeError(errs[0] if errs else "AIの採点に失敗しました")
    chosen = []; mk = []
    for m, pl in (("JP", jp), ("US", us)):
        runs = results[m]
        if not runs: continue
        mk0 = runs[0].get("market", []); mk += ([mk0] if isinstance(mk0, str) else [str(x) for x in mk0])[:2]
        by = {c["code"]: c for c in pl}; per = {}
        for r in runs:
            for p in r.get("picks", []):
                if p.get("mkt") == m and str(p.get("code")) in by: per.setdefault(str(p["code"]), []).append(p)
        for code, ps in per.items():
            c = by[code]; f = {}
            for k, w, _ in FACTORS:
                v = [min(max(float(p["f"][k]), 0), 5) for p in ps if isinstance(p.get("f"), dict) and isinstance(p["f"].get(k), (int, float))]
                f[k] = sum(v) / len(v) if v else 3.0
            ai = sum(w * f[k] / 5 for k, w, _ in FACTORS)
            sds = []; 
            for p in ps:
                try: sds.append(min(max(int(p.get("sell_day", 5)), 1), 10))
                except Exception: pass
            txt = next((p for p in ps if p.get("detail")), ps[0])
            c.update(f=f, ai=ai, final=ai + 0.1 * min(c["score"], 100), runs=len(ps), sell_day=round(sum(sds) / len(sds)) if sds else 5,
                     sell_time="open" if (m == "US" or txt.get("sell_time") == "open") else "close", name=txt.get("name") or c["name"],
                     reason=txt.get("reason", ""), risk=txt.get("risk", ""), detail=txt.get("detail") or txt.get("reason", ""),
                     risk_detail=txt.get("risk_detail") or txt.get("risk", ""))
            chosen.append(c)
    chosen.sort(key=lambda c: (-c["final"], c["code"]))                       # 点数の高い順。同点はコード順
    top = [c for c in chosen if c["mkt"] == "JP"][:3] + [c for c in chosen if c["mkt"] == "US"][:3]
    now = dt.datetime.now(JST); out = []
    for c in top:                                                            # 各銘柄に投入金額を全額入れた場合で計算
        c["q"] = int(amount // c["pj"]) if c["mkt"] == "JP" else int(amount / c["pj"] * 10000) / 10000
        cost = c["q"] * c["pj"]; bd = buy_day(c["mkt"], now); sd = bd
        for _ in range(c["sell_day"]): sd = next_biz(sd, c["mkt"])
        est = c["mult"][c["sell_day"] - 1] * c["vol"]; gain = cost * est / 100
        tp = max(1.2 * c["vol"] * math.sqrt(c["sell_day"]), est * 1.5); sp = 0.8 * c["vol"] * math.sqrt(c["sell_day"])   # 保有日数に合わせた利益確定・損切りの幅
        out.append(dict(mkt=c["mkt"], code=c["code"], name=c["name"], qty=f'{c["q"]}株', cost=round(cost),
                        buy_at=jst_text(c["mkt"], bd, "open"), sell_at=jst_text(c["mkt"], sd, c["sell_time"]), days=c["sell_day"],
                        est_total=round(cost + gain), est_gain=round(gain), est_pct=round(est, 1),
                        up_total=round(cost * (1 + tp / 100)), up_gain=round(cost * tp / 100),
                        down_total=round(cost * (1 - sp / 100)), down_loss=round(cost * sp / 100),
                        reason=c["reason"], risk=c["risk"], detail=c["detail"], risk_detail=c["risk_detail"], rank=0, score=round(c["final"])))
    for m in ("JP", "US"):
        for r, t in enumerate([t for t in out if t["mkt"] == m], 1): t["rank"] = r
    return dict(asof=dt.datetime.now().strftime("%Y年%m月%d日 %H:%M"), amount=amount, model=AI_MODEL, market=mk, picks=out, n_all=n_all, n_pool=len(pool),
                goal=goal(amount, [t for t in out if t["rank"] == 1]))

def goal(amount, tops):
    """swing/goal.json(個人設定・git管理外)があれば、目標までに必要なペースを計算する。例: {"birth":"2000-01-01","target_age":35,"target_yen":100000000}"""
    gf = ROOT / "goal.json"
    if not gf.exists(): return None
    cfg = json.loads(gf.read_text()); by, bm, bd = map(int, cfg["birth"].split("-")); T = float(cfg["target_yen"])
    today = dt.date.today(); target = dt.date(by + int(cfg["target_age"]), bm, bd); months = max((target - today).days / 30.4, 1)
    res = dict(months=round(months), need=round(((T / amount) ** (1 / months) - 1) * 100, 1), age=(today - dt.date(by, bm, bd)).days // 365,
               target_age=int(cfg["target_age"]), target_ym=f"{target.year}年{target.month}月", target_yen=T)
    g = [t["est_pct"] / 100 for t in tops if t["est_pct"] > 0]; d = [t["days"] for t in tops]
    if g:
        gm = sum(g) / len(g); dm = sum(d) / len(d) * 1.4      # 1回あたりの平均保有(暦日)
        per_month = (1 + gm) ** (30.4 / dm) - 1               # 毎回この予想どおり、利益も続けて買いに回した場合の月の増え方
        n = lambda tgt: math.log(tgt / amount) / math.log(1 + gm)
        yrs = math.log(T / amount) / math.log(1 + per_month) / 12
        res.update(per=round(gm * 100, 1), month=round(per_month * 100, 1), n10=round(n(amount * 10)), n100=round(n(amount * 100)),
                   yrs=round(yrs, 1), age_at=round(res["age"] + yrs))
    return res

# ---------------- 実行ジョブ ----------------
JOB = {"state": "idle", "msg": "", "result": None, "error": ""}
def start(amount):
    if JOB["state"] == "running": return
    JOB.update(state="running", msg="開始", result=None, error="")
    def work():
        try: JOB["result"] = analyze(amount, lambda m: JOB.update(msg=m)); JOB["state"] = "done"
        except Exception as e: JOB.update(state="error", error=str(e))
    threading.Thread(target=work, daemon=True).start()

# ---------------- Web ----------------
HTML = r"""<!doctype html><html lang=ja><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>銘柄調査</title>
<style>
*{box-sizing:border-box}html,body{height:100%;margin:0}body{background:#fff;color:#222;font:clamp(8.5px,1.2vh,12.5px)/1.38 -apple-system,"Hiragino Sans",sans-serif;display:flex;flex-direction:column;padding:5px 10px;gap:2px;overflow:hidden}
.top{display:flex;gap:6px;align-items:center;white-space:nowrap}.top h1{font-size:1.4em;margin:0 6px 0 0}
.top input{border:1px solid #ccd0d8;border-radius:5px;padding:2px 6px;font-size:1.05em;width:70px}
button{background:#1a56db;color:#fff;border:0;border-radius:5px;padding:3px 12px;font-size:1.05em;cursor:pointer}button:disabled{opacity:.5}
.st{color:#667}.mk{background:#f3f5f8;border-radius:6px;padding:3px 8px}.mk div{margin:1px 0}
h2{margin:1px 0 0;font-size:1.1em;color:#1a56db}
.card{background:#f8f9fb;border:1px solid #e1e4ea;border-radius:7px;padding:2px 8px;margin-top:2px;cursor:pointer}
.hd{display:flex;justify-content:space-between;font-weight:700;white-space:nowrap}.hd span{font-weight:400;color:#556}
.l{white-space:nowrap}.l b{margin-right:5px}
.goal{border-top:1px solid #e1e4ea;margin-top:3px;padding-top:2px}.goal b{color:#1a56db}
#md{display:none;position:fixed;inset:0;background:rgba(0,0,0,.35);padding:14px}#md div{background:#fff;border-radius:10px;padding:12px 14px;max-height:100%;overflow:auto;font-size:1.1em;line-height:1.6}
#md h3{margin:0 0 6px}#md p{margin:6px 0}#md button{margin-top:6px}
</style>
<div class=top><h1>銘柄調査</h1>投入金額<input id=amt type=number value=1000 step=1000>円<button id=go onclick=run()>調査する</button></div>
<div class=st id=st>投入金額=1銘柄に入れる金額です。押すたびに、全上場銘柄から最新のデータで調べ直します。</div>
<div class=mk id=mk>「調査する」を押すと、日本株3つ・米国株3つを順位つきで選びます。</div>
<div id=out></div><div class=goal id=goal></div><div id=md onclick="this.style.display='none'"><div id=mdb></div></div>
<script>
const $=id=>document.getElementById(id),fm=x=>Math.round(x).toLocaleString();let tm,R=[];
const sg=x=>(x>=0?'+':'−')+fm(Math.abs(x))+'円',pc=x=>(x>=0?'+':'−')+Math.abs(x)+'%';
function card(t,i){return `<div class=card onclick="det(${i})"><div class=hd><b>${t.rank}位 ${t.name}</b><span>${fm(t.cost)}円分(${t.qty})</span></div>
<div class=l><b>日時</b>買う ${t.buy_at} → 売る ${t.sell_at}</div>
<div class=l><b>予想</b>${fm(t.est_total)}円になる見込み(${sg(t.est_gain)}・${pc(t.est_pct)})</div>
<div class=l><b>途中で売る</b>${fm(t.up_total)}円以上 または ${fm(t.down_total)}円以下</div>
<div class=l><b>理由</b>${t.reason}</div><div class=l><b>注意</b>${t.risk}</div></div>`}
function det(i){const t=R[i];$('mdb').innerHTML=`<h3>${t.rank}位 ${t.name}(${t.mkt=='JP'?'日本株':'米国株'})</h3>
<p><b>買う:</b> ${t.buy_at}(日本時間)に、${fm(t.cost)}円分(${t.qty})を買ってください。</p>
<p><b>売る:</b> ${t.sell_at}(日本時間・買ってから${t.days}営業日後)に売ってください。そのとき${fm(t.est_total)}円(${sg(t.est_gain)}、${pc(t.est_pct)})になる見込みです。これは過去の似た場面の平均から計算した予想で、確実ではありません。</p>
<p><b>途中で売る:</b> 売る日より前でも、持っている分の合計が${fm(t.up_total)}円以上(${sg(t.up_gain)})になったら、利益を確保するためにすぐ売ってください。${fm(t.down_total)}円以下(${sg(-t.down_loss)})になったら、損を大きくしないためにすぐ売ってください。</p>
<p><b>なぜ上がりそうか:</b> ${t.detail}</p><p><b>心配なこと:</b> ${t.risk_detail}</p><button onclick="$('md').style.display='none'">閉じる</button>`;$('md').style.display='block'}
function show(r){const J=r.picks.filter(t=>t.mkt=='JP'),U=r.picks.filter(t=>t.mkt=='US');R=[...J,...U];
 $('mk').innerHTML=r.market.map(x=>'<div>'+x+'</div>').join('');
 $('out').innerHTML='<h2>日本株 おすすめ順位</h2>'+J.map((t,i)=>card(t,i)).join('')+'<h2>米国株 おすすめ順位</h2>'+U.map((t,i)=>card(t,i+J.length)).join('');
 const g=r.goal,a=r.amount;if(!g){$('goal').innerHTML='';}else{const T=g.target_yen>=1e8?(g.target_yen/1e8)+'億円':fm(g.target_yen)+'円';let h=`<b>目標</b> ${g.age}歳の今、${fm(a)}円を、${g.target_age}歳(${g.target_ym})までに${T}にする。<br>そのために必要なペース: 毎月 約+${g.need}% を${g.months}か月続ける。`;
 if(g.per!==undefined)h+=`<br>1位の予想(1回+${g.per}%)を毎回当てて利益も買いに回すと、1万円まで約${g.n10}回、10万円まで約${g.n100}回。<br>この調子だと${T}は約${g.yrs}年後(${g.age_at}歳)${g.age_at>g.target_age?'で、'+g.target_age+'歳には届きません':'です'}。`;
 $('goal').innerHTML=h;}
 $('st').textContent='調査日時 '+r.asof+'(時刻は日本時間・カードを押すと詳細)';}
async function poll(){const s=await (await fetch('/api/status')).json();
 if(s.state=='running'){$('st').textContent=s.msg+'…';return}
 clearInterval(tm);$('go').disabled=false;
 if(s.state=='done')show(s.result);else $('st').textContent='エラー: '+s.error;}
async function run(){$('go').disabled=true;$('st').textContent='開始しています…';
 await fetch('/api/start?amount='+$('amt').value);tm=setInterval(poll,3000)}
</script></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, obj, code=200, ctype="application/json"):
        b = obj.encode() if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/": self.send(HTML, ctype="text/html")
        elif u.path == "/api/start":
            start(max(int(parse_qs(u.query).get("amount", ["1000"])[0]), 1000)); self.send({"ok": True})
        elif u.path == "/api/status": self.send(JOB)
        else: self.send({"error": "not found"}, 404)

if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT} を開いてください (終了: Ctrl+C)")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
