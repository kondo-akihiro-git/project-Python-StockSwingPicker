#!/usr/bin/env python3
"""スイング(約2週間)向け 銘柄調査 Web アプリ。標準ライブラリのみ。
- 数字の計算(値動き・過去成績・金額配分)は計算ルール、銘柄の最終選定と説明はClaude(Opus)がニュース・経済イベントを調べて行う。
- AIの呼び出しはこのMacの `claude` コマンド(ユーザー自身のログイン)を使う。発注・ログイン・パスワード入力は一切しない。
- データ: Yahoo Finance 無料API(日足1年、約5分遅延)。日本株+米国株。
起動: python3 swing/app.py  → http://127.0.0.1:8765
"""
import json, math, os, re, shutil, subprocess, threading, time, urllib.request, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo

ROOT = Path(__file__).parent
CACHE = ROOT / "cache"; CACHE.mkdir(exist_ok=True)
TTL = 10800                  # 株価データは3時間使い回す(調査のたびに数字が動いて順位が入れ替わらないように)
RESULT_TTL = 10800           # 同じ投入金額の調査結果も3時間使い回す
PORT = 8765
AI_MODEL = os.environ.get("SWING_AI_MODEL", "claude-opus-5-5")   # Opus 5.5。上位モデルに変える場合は環境変数で指定
AI_TIMEOUT = 1500

JP_NAMES = {
    "7203": "トヨタ自動車", "6758": "ソニーグループ", "8306": "三菱UFJ", "9984": "ソフトバンクG", "6861": "キーエンス",
    "8035": "東京エレクトロン", "9432": "NTT", "8058": "三菱商事", "6501": "日立製作所", "7974": "任天堂",
    "4063": "信越化学", "6098": "リクルート", "9983": "ファーストリテイリング", "8316": "三井住友FG",
    "8001": "伊藤忠商事", "8031": "三井物産", "4502": "武田薬品", "6367": "ダイキン", "6954": "ファナック",
    "7267": "ホンダ", "7741": "HOYA", "6902": "デンソー", "6981": "村田製作所", "6594": "ニデック",
    "4519": "中外製薬", "4568": "第一三共", "2914": "JT", "9433": "KDDI", "9434": "ソフトバンク",
    "8766": "東京海上HD", "8411": "みずほFG", "5401": "日本製鉄", "6857": "アドバンテスト", "6920": "レーザーテック",
    "6146": "ディスコ", "4661": "オリエンタルランド", "3382": "セブン&アイ", "6301": "コマツ", "7011": "三菱重工業",
    "7012": "川崎重工業", "7013": "IHI", "8801": "三井不動産", "8802": "三菱地所", "9020": "JR東日本",
    "9022": "JR東海", "2802": "味の素", "4543": "テルモ", "6723": "ルネサスエレクトロニクス", "6762": "TDK",
    "4755": "楽天グループ", "2413": "エムスリー", "6702": "富士通", "6752": "パナソニックHD", "5108": "ブリヂストン",
    "1605": "INPEX", "5020": "ENEOS", "7201": "日産自動車", "7270": "SUBARU", "9101": "日本郵船", "9104": "商船三井",
    "9201": "日本航空", "9202": "ANA HD", "4385": "メルカリ", "5253": "カバー", "6526": "ソシオネクスト",
}
JP_EXTRA = ("1332 1801 1802 1803 1925 1928 2269 2501 2502 2503 2768 2801 3086 3289 3401 3402 3407 3436 3659 3861 "
            "4005 4021 4151 4183 4188 4452 4503 4507 4523 4578 4684 4689 4704 4751 4901 4911 5019 5101 5201 5332 5333 "
            "5411 5713 5802 5803 6113 6178 6201 6273 6302 6326 6361 6471 6473 6479 6504 6506 6645 6701 6724 6728 6753 "
            "6770 6841 6869 6963 6971 6976 7202 7211 7261 7269 7272 7309 7532 7733 7751 7752 7832 7911 7912 7951 8002 "
            "8015 8053 8113 8267 8309 8591 8604 8630 8697 8725 8750 8795 8830 9005 9007 9021 9064 9107 9501 9502 9503 "
            "9531 9532 9735 9766 9843 9962 2127 4062 7735 6988 4443 3697 4004").split()
US_LIST = ("AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO COST NFLX AMD ADBE PEP CSCO TMUS INTC QCOM TXN AMGN INTU AMAT ISRG "
           "BKNG HON SBUX GILD ADP VRTX MDLZ LRCX ADI REGN PANW MU KLAC SNPS CDNS MRVL CRWD ABNB PYPL MELI FTNT ORLY "
           "CTAS MAR WDAY ADSK NXPI MNST PCAR ROP KDP DASH TEAM DDOG ZS PLTR COIN SHOP UBER LLY JPM V MA WMT XOM JNJ PG "
           "HD BAC KO ORCL CRM MCD DIS NKE BA GE CAT GS MS LMT RTX PFE MRK ABBV TMO ABT UNH CVX T VZ IBM F GM UPS SPGI "
           "BLK AXP SCHW C WFC DE MMM TGT LOW CVS MDT BMY SOFI HOOD RIVN SNOW NET RBLX U AFRM ARM SMCI MSTR SPOT TTD ROKU "
           "ON ENPH FSLR ANET DELL HPE WDC STX LULU DECK CMG DKNG CVNA APP").split()
JP_CHEAP = ("1721 1812 1808 1820 1860 1890 1893 1944 2121 2651 2670 3048 3050 3099 3105 3141 3180 3349 3402 3407 3655 3835 3844 3863 3993 3994 "
            "4056 4382 4478 4563 4565 4575 4587 4592 4880 5016 5017 5021 5706 5711 5714 5727 6089 6101 6103 6368 6379 6395 6432 6455 6460 "
            "6465 6532 6544 6572 6727 6740 6743 6754 6769 6785 7003 7004 7014 7172 7342 7388 7453 7550 8111 8114 8136 8174 8233 8252 8473 "
            "8601 8616 8628 8704 9166 9348 9552 9501 9502 9503 3436 2432 4755 3092 3774 3817 4348 4373 4477 4483 4488 4575 4596 4980 "
            "5032 5243 5574 5586 6055 6200 6254 6269 6335 6579 6590 6659 6890 6914 7085 7092 7148 7186 7253 7313 7826 8001 8041 8086 "
            "8125 8218 8279 8282 8359 8365 8368 8381 8383 8418 8473 8522 8524 8542 8570 8584 8585 8593 8595 8600 8609 8613 8621 8622 "
            "8892 8897 8923 8944 8960 8963 8967 9035 9041 9042 9044 9045 9046 9142 9005 9020 9066 9070 9072 9075 9076 9302 9303 9304 "
            "9318 9368 9381 9401 9404 9412 9413 9418 9434 9435 9437 9449 9467 9468 9470 9684 9686 9697 9706 9722 9744 9749 9759 9783").split()
UNIVERSE = [("JP", c) for c in dict.fromkeys(list(JP_NAMES) + JP_EXTRA + JP_CHEAP)] + [("US", t) for t in dict.fromkeys(US_LIST)]
STOP_X, TP_X, HOLD_DAYS = 1.5, 2.5, 20
MIN_VOL_PCT = 2.0
POOL_N = 8          # 市場ごとにAIへ渡す候補数

# ---------------- データ ----------------
def fetch(mkt, code):
    f = CACHE / f"{mkt}_{code}.json"
    if f.exists() and time.time() - f.stat().st_mtime < TTL: return json.loads(f.read_text())
    sym = f"{code}.T" if mkt == "JP" else code
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=1y"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}); err = None
    for _ in range(4):
        try:
            r = json.loads(urllib.request.urlopen(req, timeout=30).read())["chart"]["result"][0]
            q = r["indicators"]["quote"][0]; rows = []
            for i, t in enumerate(r["timestamp"]):
                if None in (q["open"][i], q["high"][i], q["low"][i], q["close"][i]): continue
                d = dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%d")
                rows.append([d, q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i] or 0])
            m = r["meta"]
            out = {"bars": rows, "price": m.get("regularMarketPrice"), "cur": m.get("currency", "JPY"),
                   "name": m.get("longName") or m.get("shortName") or code}
            f.write_text(json.dumps(out)); return out
        except Exception as e: err = e; time.sleep(1.2)
    if f.exists(): return json.loads(f.read_text())
    raise err

def usdjpy():
    f = CACHE / "FX.json"
    try:
        if f.exists() and time.time() - f.stat().st_mtime < TTL: return json.loads(f.read_text())["v"]
        req = urllib.request.Request("https://query1.finance.yahoo.com/v8/finance/chart/JPY=X?interval=1d&range=5d", headers={"User-Agent": "Mozilla/5.0"})
        v = json.loads(urllib.request.urlopen(req, timeout=30).read())["chart"]["result"][0]["meta"]["regularMarketPrice"]
        f.write_text(json.dumps({"v": v})); return v
    except Exception: return 150.0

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

# ---------------- 数字の下調べ ----------------
def screen(amount, progress):
    fx = usdjpy()
    def one(u):
        try: return u, fetch(*u)
        except Exception: return u, None
    progress("株価データを集めています(初回は1〜2分)")
    with ThreadPoolExecutor(10) as ex: data = list(ex.map(one, UNIVERSE))
    rows = []; pooled = []; hz = []
    for (mkt, code), d in data:
        if not d or len(d["bars"]) < 120: continue
        X = indicators(d["bars"]); i = len(X["c"]) - 1
        if X["atr"][i] is None or X["s50"][i] is None: continue
        bt = backtest(X); h_ = horizons(X); pooled += bt; hz += h_; rows.append((mkt, code, d, X, i, bt, h_))
    moms = sorted(r[3]["c"][r[4]] / r[3]["c"][r[4] - 60] - 1 for r in rows)
    exps = sorted(stat(r[5])["avg"] * len(r[5]) / (len(r[5]) + 5) for r in rows)
    jp_cap = max((amount - 1500) / 3, amount * 0.3) if amount > 3000 else amount   # 日本株3つ+米国株3つが予算内に収まりやすい価格帯
    pm = [sum(h[k] for h in hz) / len(hz) if hz else 0.0 for k in range(20)]
    cands = []
    for mkt, code, d, X, i, bt, h_ in rows:
        c = X["c"][i]; a = X["atr"][i]; px = d["price"] or c; k = usdjpy_k = fx if d["cur"] == "USD" else 1.0
        vol = a / c * 100
        if vol < MIN_VOL_PCT: continue
        pj = px * k
        if mkt == "JP" and pj > amount: continue
        ok = entry_rule(X, i)
        if not ok and not (mkt == "JP" and amount <= 3000 and X["rsi"][i] is not None and 35 <= X["rsi"][i] <= 75): continue   # 少額だと買える日本株が少ないため、条件をゆるめた候補で補う
        mom = c / X["c"][i - 60] - 1; mom_pct = moms.index(mom) / max(len(moms) - 1, 1)
        st = stat(bt); sh = st["avg"] * st["n"] / (st["n"] + 5)
        exp_pct = exps.index(sh) / max(len(exps) - 1, 1)
        v20 = sum(X["v"][i - 19:i + 1]) / 20; vr = (sum(X["v"][i - 4:i + 1]) / 5) / v20 if v20 else 1
        score = 40 * exp_pct + 25 * mom_pct + 25 * min(vol / 5, 1) + 10 * min(vr, 1.5) / 1.5
        n_ = len(h_); mu = [((sum(h[k] for h in h_) if n_ else 0.0) + 40 * pm[k]) / (n_ + 40) for k in range(20)]   # 全体平均で補正した推測
        hi52 = max(X['h'][-250:]); lo52 = min(X['l'][-250:])
        chart = dict(closes=[round(x, 1) for x in X['c'][-25:]], d20=(c / X['s20'][i] - 1) * 100, d50=(c / X['s50'][i] - 1) * 100,
                     hi=(c / hi52 - 1) * 100, lo=(c / lo52 - 1) * 100, vr=vr)
        cands.append(dict(mult=mu, chart=chart, mkt=mkt, code=code, name=(JP_NAMES.get(code) or d["name"]) if mkt == "JP" else d["name"],
                          cur=d["cur"], px=px, pj=pj, tp=px + TP_X * a, stop=px - STOP_X * a, tp_pct=TP_X * vol, stop_pct=STOP_X * vol,
                          vol=vol, mom=mom * 100, rsi=X["rsi"][i], hist=st, score=round(score * (1 if ok else 0.6), 1), strict=ok))
    cands.sort(key=lambda x: -x["score"])
    return cands, stat(pooled), len(rows), fx

# ---------------- AI(Claude Opus)で最終選定 ----------------
def build_prompt(pool, amount, today):
    lines = []
    for c in pool:
        ch = c["chart"]; m = c["mult"]; v = c["vol"]
        lines.append(f'{c["mkt"]} {c["code"]} {c["name"]} | 1日の動き{v:.1f}% | 3か月{c["mom"]:+.0f}% | 20日平均との差{ch["d20"]:+.1f}% 50日平均との差{ch["d50"]:+.1f}% | '
                     f'1年高値から{ch["hi"]:+.0f}% 1年安値から{ch["lo"]:+.0f}% | 買われすぎ度{c["rsi"]:.0f} | 出来高(直近5日/20日){ch["vr"]:.2f}倍 | '
                     f'過去の同条件で買った場合の平均値上がり(営業日:%) ' + " ".join(f'{k}日:{m[k-1]*v:+.1f}' for k in (1, 2, 3, 5, 7, 10)) +
                     f' | 直近25日の終値 ' + ",".join(str(x) for x in ch["closes"]) +
                     (f' | 前回の判断: {c["prev"]["score"]:.0f}点・売る日{c["prev"]["sell_day"]}営業日後' if c.get("prev") else ''))
    return f"""あなたは株の調査担当です。今日は{today}。ユーザーはmoomoo証券で、投入金額{amount}円で、最長2週間(10営業日)以内に必ず売る前提(ニュースで株価が変わりやすいので短いほどよい。1日・3日・1週間など、根拠のある最短の日を選ぶ)で、値上がりを狙います。
下の候補は計算ルールで事前に絞った銘柄です(数字は無料データで約5分遅れ)。下の候補すべて(日本株・米国株とも)を、次の配点で採点してください。順位はプログラムが点数から決めます。少額のため、候補の中に条件がゆるいもの(上昇傾向でないもの)が混ざっていることがある。その場合は悪材料やチャートの形を特に厳しく確かめる。

【必ずWeb検索で、非常に多くのニュースを調べて判断に使うこと(最低20回は検索し、多くの記事を読む)】
- 日本銀行(日銀)の金融政策・会合日・発言、為替(円相場)、日経平均の最近の動きと今後の予定
- 米国の経済ニュース、FRBの会合や雇用・物価など今後2週間の重要な発表日、米国株全体の地合い
- 各候補の最新ニュース、決算発表日(2週間以内にあれば避けるか、その前に売る)、不祥事・システム障害・サイバー攻撃・脆弱性・訴訟・規制などのトラブル
- 複数の報道機関(日経、ロイター、ブルームバーグ、CNBCなど)を見比べる。悪材料がある銘柄は選ばない。
【チャートも読むこと】各候補の直近25日の終値、平均線との位置、高値・安値との位置、出来高から、「こういう形のチャートの後はこう動きやすい」という株の一般的な経験則(上昇の途中の押し目は買われやすい、高値圏の過熱は反落しやすい、出来高を伴う上昇は続きやすい、など)を使って判断する。

【前回の判断がある候補】12時間以内の前回の点数と売る日が表に付いている。新しいニュース・大きな株価の動き・新しい予定がなければ、前回の点数と売る日をそのまま使う(何度調べても同じ結果にするため)。変える場合は、変えた理由になる新しい出来事をreasonかriskに入れる。

【採点の基準(各候補を100点満点・5点刻み。同じ情報なら何度やっても同じ点になるよう、この配点で機械的に付ける)】
- ニュース・悪材料 40点: 好材料が確かで新しいほど高い。不祥事・訴訟・システム障害・決算の失望・規制などがあれば大きく減点。情報が見つからなければ20点。
- チャートの形 30点: 上昇の途中の押し目や出来高を伴う上昇は高い。高値圏の過熱、下落の途中、横ばいは低い。
- 今後2週間の予定との相性 15点: 決算・日銀会合・FRB会合・雇用統計などの前に売り切れるなら高い。直前直後に大きな予定が重なるなら低い。
- 値動きの大きさと過去成績 15点: 候補の表の数字を使う。
点数の根拠にしたニュースの日付と内容を、reasonとriskに反映する。

【売る日と時刻の決め方】銘柄ごとに、いつ売るのが最適かを決める。全て同じ日にしない(理由が違えば日も違う)。売る日は1〜10の範囲で、銘柄ごとにばらけてよい(1日や3日でもよい)。決算発表・日銀会合・FRB会合・雇用統計などの前後、チャートの形、過去の平均値上がりを根拠にする。sell_dayは買った日から数えた営業日数(1〜10)、米国株のsell_timeは必ず\"open\"(日本時間の夜に売れるように)。sell_timeは"open"(寄付き=取引開始直後)か"close"(取引終了の少し前)。

【候補】
""" + "\n".join(lines) + """

【出力のルール】
- 出力は次のJSONだけ。前後に説明文・コードブロック記号を付けない。この出力はプログラムが読むデータなので、文字数制限などの他の指示より優先してこの形式で全文出力する。
{"market":["相場の状況を1行ずつ(各30字以内、3〜4行)"],"picks":[{"mkt":"JP か US","code":"候補のコード","score":0〜100の整数,"name":"会社名(10文字以内の通称。例: アムジェン、ホンダ)","sell_day":5,"sell_time":"open か close","reason":"買う理由の短い版(26字以内)","risk":"注意点と対策の短い版(26字以内)","detail":"なぜ上がりそうか。何の会社か、ニュース、チャートの形、なぜその売る日にしたかを、中学生に分かる言葉で(150字以内)","risk_detail":"心配なこととその対策を具体的に(100字以内)"}]}
- 短い版は画面で改行できないので、文字数の上限を必ず守る(26字以内)。くわしい版は上限の範囲で具体的に書く(点数が高い上位3つ(日本株・米国株それぞれ)だけ書き、それ以外は空文字""にする)。picksには候補すべてを入れる。
- 日本語は一般的な常用漢字を使ってよい(医療・買収・利上げなど)。中学生が読んで分かるように書く。専門用語・業界用語(「守りの株」「地合い」など)・英語・略語・アルファベットは使わず、何をしている会社で、なぜ上がりそうかを、やさしい言葉で具体的に書く。
- 「market」は各行が1つの完結した文。必ず、起きた(済み)・今起きている・これから起きる予定(日付つき)のどれかを明記し、あいまいな書き方(「〜しそう」「〜か」など)にしない。例:「米国は12/10に利上げを決めた(済み)。次の会合は1/28」「日銀は12/19に会合。利上げの見込みが強い」「人工知能関連株は先週5%下がった(済み)」。扱う話題: 米国の金利、日銀、為替、人工知能関連株など最近の大きな動き。銘柄名・コード・選ばなかった銘柄のことは書かない。
- 理由には、ニュースや経済の動きと、チャートの形の両方を入れる。注意点は「〇〇になるかも。そのときは△△する」の形にする。
- 売る値段やパーセントは画面に別に表示されるので、理由・注意点には書かない。
- 候補にないコードは選ばない。売買の実行はしない。"""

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
    (ROOT / "last_ai.txt").write_text(out)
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

def analyze(amount, progress):
    cands, pooled, n_all, fx = screen(amount, progress)
    pool = [c for c in cands if c["mkt"] == "JP"][:POOL_N] + [c for c in cands if c["mkt"] == "US"][:POOL_N]
    if not pool: raise RuntimeError("この金額で買える、条件に合う銘柄がありませんでした")
    progress(f"AI({AI_MODEL})が多くのニュースとチャートを調べています(3〜10分)")
    pf = CACHE / "ai_prev.json"
    try: prev = json.loads(pf.read_text()) if pf.exists() else {}
    except Exception: prev = {}
    for c in pool:
        v = prev.get(f'{c["mkt"]}:{c["code"]}')
        if v and time.time() - v["t"] < 12 * 3600: c["prev"] = v
    ai = run_ai(build_prompt(pool, amount, dt.date.today().strftime("%Y年%m月%d日")))
    by = {(c["mkt"], c["code"]): c for c in pool}; chosen = []
    for p in ai.get("picks", []):
        c = by.get((p.get("mkt"), str(p.get("code"))))
        if c and c not in chosen:
            try: sd = min(max(int(p.get("sell_day", 5)), 1), 10)
            except Exception: sd = 10
            try: sc = float(p.get("score", 50))
            except Exception: sc = 50.0
            c.update(ai_score=sc, reason=p.get("reason", ""), risk=p.get("risk", ""), detail=p.get("detail", ""), risk_detail=p.get("risk_detail", ""), name=(c.get("prev") or {}).get("name") or p.get("name") or c["name"],   # 名前は前回のものを使い、表記ゆれを防ぐ
                     
                     sell_day=sd, sell_time="open" if (p.get("sell_time") == "open" or c["mkt"] == "US") else "close"); chosen.append(c)   # 米国株は日本時間の夜23:30(取引開始)に売る
    for c in chosen: prev[f'{c["mkt"]}:{c["code"]}'] = dict(t=time.time(), score=c["ai_score"], sell_day=c["sell_day"], sell_time=c["sell_time"], name=c["name"])
    pf.write_text(json.dumps(prev))
    for c in chosen: c["final"] = 0.6 * c["ai_score"] + 0.4 * min(c["score"], 100)   # AIの採点6割+計算ルールの点数4割。同点はコード順で固定
    chosen.sort(key=lambda c: (-c["final"], c["code"]))
    us = [c for c in chosen if c["mkt"] == "US"][:3]; jp = [c for c in chosen if c["mkt"] == "JP"][:3]
    now = dt.datetime.now(JST); out = []
    for c in jp + us:                                               # 各銘柄に投入金額を全額入れた場合で計算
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
                        reason=c["reason"], risk=c["risk"], detail=c["detail"] or c["reason"], risk_detail=c["risk_detail"] or c["risk"], rank=0, score=round(c["final"])))
    for m in ("JP", "US"):                                          # 点数の高い順が順位(chosenは点数順に並べ済み)
        for r, t in enumerate([t for t in out if t["mkt"] == m], 1): t["rank"] = r
    mk = ai.get("market", []); mk = [mk] if isinstance(mk, str) else [str(x) for x in mk]
    return dict(asof=dt.datetime.now().strftime("%Y年%m月%d日 %H:%M"), amount=amount, model=AI_MODEL, market=mk,
                picks=out, goal=goal(amount, [t for t in out if t["rank"] == 1]))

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
def start(amount, fresh=False):
    if JOB["state"] == "running": return
    rf = CACHE / f"result_{amount}.json"
    if not fresh and rf.exists() and time.time() - rf.stat().st_mtime < RESULT_TTL:   # 同じ条件なら前回の結果をそのまま返す
        JOB.update(state="done", msg="", result=json.loads(rf.read_text()), error=""); return
    JOB.update(state="running", msg="開始", result=None, error="")
    def work():
        try:
            JOB["result"] = analyze(amount, lambda m: JOB.update(msg=m)); JOB["state"] = "done"
            rf.write_text(json.dumps(JOB["result"], ensure_ascii=False))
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
<div class=top><h1>銘柄調査</h1>投入金額<input id=amt type=number value=1000 step=1000>円<button id=go onclick=run()>調査する</button><button id=fr onclick="run(1)" style="background:#667">調べ直す</button></div>
<div class=st id=st>投入金額=1銘柄に入れる金額です。同じ条件は3時間、前回の結果を使います(最新で調べるなら「調べ直す」)。</div>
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
async function run(f){$('go').disabled=true;$('st').textContent='開始しています…';
 await fetch('/api/start?amount='+$('amt').value+(f?'&fresh=1':''));tm=setInterval(poll,3000)}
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
            q = parse_qs(u.query); start(max(int(q.get("amount", ["1000"])[0]), 1000), q.get("fresh", ["0"])[0] == "1"); self.send({"ok": True})
        elif u.path == "/api/status": self.send(JOB)
        else: self.send({"error": "not found"}, 404)

if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT} を開いてください (終了: Ctrl+C)")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
