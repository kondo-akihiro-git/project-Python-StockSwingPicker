#!/usr/bin/env python3
"""デイトレ用 シグナル分析 / バックテスト / ペーパートレード (標準ライブラリのみ)。
実発注・ログイン・送金は一切行わない。データは Yahoo Finance の無料公開チャートAPI(5分足、直近約60日)。
使い方: python3 daytrade.py {fetch|signal|backtest|paper|report|all}
"""
import csv, json, sys, time, urllib.request, datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # リポジトリの直下
DATA = ROOT / "data"; OUT = ROOT / "output"
DATA.mkdir(exist_ok=True); OUT.mkdir(exist_ok=True)

CFG = {
    "symbols": {"7203": "トヨタ", "8306": "三菱UFJ", "9432": "NTT", "8058": "三菱商事",
                "6758": "ソニーG", "9984": "ソフトバンクG", "6501": "日立", "8035": "東エレ"},
    "capital": 1_000_000,     # 仮想資金(円)
    "risk_pct": 0.01,         # 1トレードの許容損失(資金比)
    "or_bars": 6,             # オープニングレンジ=最初の6本(9:00-9:30)
    "tp_r": 1.5,              # 利確=リスクのN倍
    "min_stop_pct": 0.002,    # 最小損切り幅(価格比)
    "slip": 0.0003,           # 片道スリッページ
    "last_entry": "14:00",    # これ以降は新規建てしない
    "force_exit": "15:10",    # この足の終値で強制手仕舞い
    "allow_short": True,
    "lot": 100,
}

# ---------------- データ取得 ----------------
def fetch(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}.T?interval=5m&range=60d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for k in range(5):  # 通信途中切断(IncompleteRead)対策で再試行
        try:
            r = json.loads(urllib.request.urlopen(req, timeout=30).read())["chart"]["result"][0]; break
        except Exception:
            if k == 4: raise
            time.sleep(1.5)
    q = r["indicators"]["quote"][0]; rows = []
    for i, t in enumerate(r["timestamp"]):
        if None in (q["open"][i], q["high"][i], q["low"][i], q["close"][i]): continue
        d = dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=9)))
        rows.append([d.strftime("%Y-%m-%d"), d.strftime("%H:%M"), q["open"][i], q["high"][i],
                     q["low"][i], q["close"][i], q["volume"][i] or 0])
    with open(DATA / f"{sym}.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["date", "time", "o", "h", "l", "c", "v"]); w.writerows(rows)
    return len(rows)

def load(sym):
    days = {}
    with open(DATA / f"{sym}.csv") as f:
        for r in csv.DictReader(f):
            days.setdefault(r["date"], []).append(
                (r["time"], float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r["v"])))
    return days

# ---------------- 戦略: ORブレイク + VWAP ----------------
def vwap_series(bars):
    pv = v = 0.0; out = []
    for _, o, h, l, c, vol in bars:
        pv += (h + l + c) / 3 * vol; v += vol; out.append(pv / v if v else c)
    return out

def find_signal(bars, cfg):
    """確定足を順に見て最初のエントリーシグナルを返す(なければNone)。"""
    n = len(bars); k = cfg["or_bars"]
    if n <= k: return None
    hi = max(b[2] for b in bars[:k]); lo = min(b[3] for b in bars[:k]); mid = (hi + lo) / 2
    vw = vwap_series(bars)
    for i in range(k, n):
        t, o, h, l, c, v = bars[i]
        if t > cfg["last_entry"]: break
        side = "買い" if (c > hi and c > vw[i]) else ("売り" if (cfg["allow_short"] and c < lo and c < vw[i]) else None)
        if not side: continue
        dist = max(abs(c - mid), c * cfg["min_stop_pct"])
        if side == "買い": stop, tp = c - dist, c + dist * cfg["tp_r"]
        else: stop, tp = c + dist, c - dist * cfg["tp_r"]
        return dict(side=side, idx=i, entry=c, stop=stop, tp=tp, or_hi=hi, or_lo=lo, vwap=vw[i])
    return None

def simulate_day(bars, cfg, sig):
    """シグナルの次足始値で約定→損切り/利確/強制手仕舞い。同一足で両方届けば損切り優先(保守的)。"""
    j = sig["idx"] + 1
    if j >= len(bars): return None
    s = 1 if sig["side"] == "買い" else -1
    ent = bars[j][1] * (1 + s * cfg["slip"])
    if (s == 1 and ent <= sig["stop"]) or (s == -1 and ent >= sig["stop"]): return None
    r = abs(sig["entry"] - sig["stop"]); stop = ent - s * r; tp = ent + s * r * cfg["tp_r"]
    for i in range(j, len(bars)):
        t, o, h, l, c, v = bars[i]
        hit_stop = l <= stop if s == 1 else h >= stop
        hit_tp = h >= tp if s == 1 else l <= tp
        if hit_stop: ex, why = stop, "損切り"
        elif hit_tp: ex, why = tp, "利確"
        elif t >= cfg["force_exit"] or i == len(bars) - 1: ex, why = c, "引け前手仕舞い"
        else: continue
        ex = ex * (1 - s * cfg["slip"])
        return dict(entry=ent, exit=ex, reason=why, entry_time=bars[j][0], exit_time=t, risk=r)
    return None

def run(cfg, equity_mode="portfolio", symbols=None):
    """日付順に全銘柄をリプレイ。資金は銘柄数で等分、1トレードのリスクは資金のrisk_pct。"""
    symbols = [s for s in (symbols or cfg["symbols"]) if (DATA / f"{s}.csv").exists()]
    data = {s: load(s) for s in symbols}
    dates = sorted(set(d for s in symbols for d in data[s]))
    equity = cfg["capital"]; trades = []; curve = []
    for d in dates:
        base = equity if equity_mode == "portfolio" else cfg["capital"]
        alloc = base / len(symbols); day_pnl = 0.0
        for s in symbols:
            bars = data[s].get(d)
            if not bars or len(bars) < 40: continue
            sig = find_signal(bars, cfg)
            if not sig: continue
            res = simulate_day(bars, cfg, sig)
            if not res: continue
            qty = int(base * cfg["risk_pct"] / res["risk"] // cfg["lot"]) * cfg["lot"]
            qty = min(qty, int(alloc / res["entry"] // cfg["lot"]) * cfg["lot"])
            if qty < cfg["lot"]: continue
            sgn = 1 if sig["side"] == "買い" else -1
            pnl = (res["exit"] - res["entry"]) * sgn * qty
            day_pnl += pnl
            trades.append(dict(date=d, symbol=s, name=cfg["symbols"][s], side=sig["side"], qty=qty,
                               entry_time=res["entry_time"], entry=round(res["entry"], 1),
                               stop=round(res["entry"] - sgn * res["risk"], 1),
                               tp=round(res["entry"] + sgn * res["risk"] * cfg["tp_r"], 1),
                               exit_time=res["exit_time"], exit=round(res["exit"], 1),
                               reason=res["reason"], pnl=round(pnl)))
        equity += day_pnl; curve.append((d, round(equity)))
    return trades, curve

def stats(trades, curve, cap):
    n = len(trades)
    if not n: return dict(n=0)
    w = [t["pnl"] for t in trades if t["pnl"] > 0]; l = [t["pnl"] for t in trades if t["pnl"] <= 0]
    peak = cap; mdd = 0
    for _, e in curve: peak = max(peak, e); mdd = max(mdd, (peak - e) / peak)
    return dict(n=n, win=len(w) / n, total=sum(t["pnl"] for t in trades),
                pf=(sum(w) / -sum(l)) if l and sum(l) else float("inf"),
                avg_win=sum(w) / len(w) if w else 0, avg_loss=sum(l) / len(l) if l else 0,
                mdd=mdd, final=curve[-1][1], ret=(curve[-1][1] - cap) / cap)

def write_trades(trades, path):
    if not trades: return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(trades[0])); w.writeheader(); w.writerows(trades)

# ---------------- コマンド ----------------
def cmd_fetch():
    for s in CFG["symbols"]:
        try: print(s, CFG["symbols"][s], fetch(s), "本"); time.sleep(0.5)
        except Exception as e: print(s, "取得失敗:", e)

def cmd_signal():
    """最新の確定足までで本日のシグナル候補を表示(発注は人間が行う)。"""
    for s, name in CFG["symbols"].items():
        days = load(s); d = max(days); bars = days[d]
        sig = find_signal(bars, CFG); last = bars[-1]
        if sig:
            print(f"[{d} {last[0]}] {s} {name}: 【{sig['side']}候補】 {bars[sig['idx']][0]}足確定 参考値{sig['entry']:.1f} "
                  f"損切り{sig['stop']:.1f} 利確{sig['tp']:.1f} (OR {sig['or_lo']:.1f}-{sig['or_hi']:.1f}, VWAP {sig['vwap']:.1f})")
        else:
            print(f"[{d} {last[0]}] {s} {name}: シグナルなし (終値{last[4]:.1f})")
    print("※参考情報です。発注はご自身で行ってください。")

def cmd_backtest():
    rows = []
    for tp in (1.0, 1.5, 2.0):
        for sh in (True, False):
            t, c = run(dict(CFG, tp_r=tp, allow_short=sh), "fixed"); st = stats(t, c, CFG["capital"])
            rows.append((tp, sh, st)); print(f"TP={tp}R short={sh}: {st}")
    json.dump([dict(tp=a, short=b, **s) for a, b, s in rows], open(OUT / "backtest_variants.json", "w"), ensure_ascii=False, indent=1)
    per = {}
    for s in CFG["symbols"]:
        t, c = run(CFG, "fixed", [s]); per[s] = stats(t, c, CFG["capital"] / len(CFG["symbols"]))
    json.dump(per, open(OUT / "backtest_by_symbol.json", "w"), ensure_ascii=False, indent=1)
    return rows, per

def cmd_paper():
    t, c = run(CFG, "portfolio"); write_trades(t, OUT / "paper_trades.csv")
    json.dump(c, open(OUT / "paper_equity.json", "w")); st = stats(t, c, CFG["capital"])
    print("ペーパートレード結果:", st); return t, c, st

def cmd_report():
    rows, per = cmd_backtest(); t, c, st = cmd_paper()
    days = sorted({d for s in CFG["symbols"] for d in load(s)})
    pct = lambda x: f"{x*100:.1f}%"; yen = lambda x: f"{x:,.0f}円"
    L = ["# デイトレ ペーパートレード/バックテスト レポート", "",
         f"- 作成日: {dt.date.today()}  期間: {days[0]} 〜 {days[-1]}（{len(days)}営業日, 5分足）",
         f"- 戦略: オープニングレンジ(9:00-9:30)ブレイク + VWAP方向一致。損切り=ORの中値(最小{CFG['min_stop_pct']*100:.1f}%)、利確=リスクの{CFG['tp_r']}倍、{CFG['force_exit']}に引け前手仕舞い、1銘柄1日1回",
         f"- 仮想資金 {yen(CFG['capital'])}、1回の許容損失{pct(CFG['risk_pct'])}、現物相当(レバなし)、100株単位、スリッページ片道{CFG['slip']*100:.2f}%、手数料0円と仮定",
         "- 対象: " + "、".join(f"{k} {v}" for k, v in CFG["symbols"].items()),
         "- データ: Yahoo Finance無料API(非公式)。遅延・欠損・仕様変更あり。実取引の根拠にしない。", "",
         "## ペーパートレード結果(複利・基準設定)", "",
         "| 取引数 | 勝率 | 合計損益 | PF | 平均利益 | 平均損失 | 最大DD | 最終資金 | 収益率 |", "|--|--|--|--|--|--|--|--|--|"]
    if st["n"]:
        L.append(f"| {st['n']} | {pct(st['win'])} | {yen(st['total'])} | {st['pf']:.2f} | {yen(st['avg_win'])} | {yen(st['avg_loss'])} | {pct(st['mdd'])} | {yen(st['final'])} | {pct(st['ret'])} |")
    L += ["", "取引明細: `output/paper_trades.csv`、資産推移: `output/paper_equity.json`", "",
          "## パラメータ比較(資金固定)", "", "| 利確R | 売り許可 | 取引数 | 勝率 | 合計損益 | PF | 最大DD |", "|--|--|--|--|--|--|--|"]
    for tp, sh, s in rows:
        if s["n"]: L.append(f"| {tp} | {'あり' if sh else 'なし'} | {s['n']} | {pct(s['win'])} | {yen(s['total'])} | {s['pf']:.2f} | {pct(s['mdd'])} |")
    L += ["", "## 銘柄別(基準設定、資金は等分)", "", "| 銘柄 | 取引数 | 勝率 | 合計損益 | PF |", "|--|--|--|--|--|"]
    for s, p in per.items():
        if p["n"]: L.append(f"| {s} {CFG['symbols'][s]} | {p['n']} | {pct(p['win'])} | {yen(p['total'])} | {p['pf']:.2f} |")
    L += ["", "## 解釈と注意", "",
          "- 検証期間は直近約2〜3か月のみ。相場環境への依存が大きく、過剰適合の恐れがある。数字が良くても将来の利益を示さない。",
          "- 約定は次足始値で単純化。実際は板の薄さ・約定遅延・空売り規制/貸株料・手数料で成績は悪化しうる。",
          "- 同一足で損切りと利確の両方に届く場合は損切り扱い(保守的)。",
          "- 本ツールはシグナル候補表示と架空売買の記録のみ。実発注・ログイン・入出金はユーザー本人が証券会社画面で行う。投資判断は自己責任。"]
    (OUT / "report.md").write_text("\n".join(L), encoding="utf-8"); print("→ output/report.md")

if __name__ == "__main__":
    c = sys.argv[1] if len(sys.argv) > 1 else "all"
    {"fetch": cmd_fetch, "signal": cmd_signal, "backtest": cmd_backtest, "paper": cmd_paper,
     "report": cmd_report, "all": lambda: (cmd_fetch(), cmd_report(), cmd_signal())}[c]()
