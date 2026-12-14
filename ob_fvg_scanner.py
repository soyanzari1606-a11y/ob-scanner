"""
OB + FVG + CHoCH Scanner (ALERT ONLY - koi trade nahi leta)

Setup:   pip install yfinance pandas requests
Run 1x:  python ob_fvg_scanner.py
Loop:    python ob_fvg_scanner.py --loop
Telegram alerts: env variables TELEGRAM_TOKEN, TELEGRAM_CHAT_ID

HTF scenario (BUY):
  1. Pehle downtrend (lower highs) tha
  2. Swing low bana (lower low), uske baad bullish FVG
  3. CHoCH: price ne last lower high ke upar close kiya
  4. Price wapis us swing low candle (OB) ke zone me aaya (pehla touch)
  5. Sweep (optional): OB candle ne pichla low todke wapis upar close kiya
LTF confirmation (BUY): zone ke andar LTF par bhi CHoCH upar ki taraf.
SELL = bilkul mirror image.
"""
import os, sys, json, time
import pandas as pd
import requests
import yfinance as yf

PAIRS = ["XAUUSD", "EURGBP", "EURJPY", "USDJPY", "EURUSD"]
SETUPS = {"4h": ["1h", "15m"], "1h": ["15m"], "15m": ["5m"]}   # HTF: [confirmation LTFs]
SWING_N = 3         # HTF swing: left/right candles
LTF_SWING_N = 2     # LTF swing: left/right candles
ZONE_MODE = "full"  # "full" = wick ke saath, "body" = sirf body
LOOKBACK = {"4h": 120, "1h": 200, "15m": 500}  # HTF me kitni purani candles tak dekhna
ACTIVE_CANDLES = {"4h": 2, "1h": 2, "15m": 4}  # zone ka pehla touch last itni HTF candles me
RECENT_LTF = {"1h": 3, "15m": 3, "5m": 4}  # LTF CHoCH last itni candles me
ALERT_ON_CHOCH = True  # HTF par CHoCH hote hi turant alert (zone touch se pehle)
CHOCH_RECENT = {"4h": 3, "1h": 3, "15m": 4}  # HTF CHoCH last itni candles me
CHECK_EVERY_MIN = 10
SEEN_FILE = "seen.json"

_cache = {}


def raw(sym, interval):
    key = (sym, interval)
    if key not in _cache:
        t = "GC=F" if sym == "XAUUSD" else sym + "=X"
        period = "59d" if interval in ("15m", "5m") else "60d"
        df = yf.Ticker(t).history(period=period, interval=interval)
        if df.empty:
            _cache[key] = None
        else:
            df = df[["Open", "High", "Low", "Close"]]
            df.columns = ["o", "h", "l", "c"]
            _cache[key] = df
    return _cache[key]


def get_data(sym, tf):
    if tf == "4h":
        df = raw(sym, "1h")
        if df is None:
            return None
        return df.resample("4h").agg(
            {"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
    return raw(sym, tf)


def swings(h, l, k):
    sh, sl = [], []
    for i in range(k, len(h) - k):
        if h[i] > h[i - k:i].max() and h[i] > h[i + 1:i + k + 1].max():
            sh.append(i)
        if l[i] < l[i - k:i].min() and l[i] < l[i + 1:i + k + 1].min():
            sl.append(i)
    return sh, sl


def htf_zones(df, tf="4h"):
    """kind='base'         : CHoCH banane wala swing low/high (OB + FVG)
       kind='continuation' : CHoCH ke BAAD naya swing low/high jiske baad FVG bana
       stage='pending' (sirf base): CHoCH abhi hua, zone touch nahi hua
       stage='active'             : zone touch hua, LTF confirmation ka wait"""
    o, h, l, c = (df[x].values for x in "ohlc")
    n = len(df)
    sh, sl = swings(h, l, SWING_N)
    ssh, ssl = set(sh), set(sl)
    start = max(SWING_N, n - LOOKBACK.get(tf, 120))
    active_n = ACTIVE_CANDLES.get(tf, 2)
    out, bases, used = [], [], set()

    def bounds(i):
        if ZONE_MODE == "body":
            return min(o[i], c[i]), max(o[i], c[i])
        return l[i], h[i]

    for i in range(start, n - SWING_N):
        lo, hi = bounds(i)
        hb = [k for k in sh if k < i]
        lb = [k for k in sl if k < i]
        cand = None

        # BUY base: downtrend -> swing low + bullish FVG + CHoCH up
        if i in ssl and l[i + 2] > h[i] and len(hb) >= 2 and lb:
            H1, H0, L0 = hb[-1], hb[-2], lb[-1]
            if h[H1] < h[H0] and l[i] < l[L0] and not any(c[j] < lo for j in range(i + 1, n)):
                cj = next((j for j in range(i + 1, n) if c[j] > h[H1]), None)
                f = next((j for j in range(i + 3, n) if l[j] <= hi), None)
                cand = ("BUY", cj, f, bool(c[i] > l[L0]), l[i])

        # SELL base: uptrend -> swing high + bearish FVG + CHoCH down
        if i in ssh and h[i + 2] < l[i] and len(lb) >= 2 and hb:
            L1, L0, H0 = lb[-1], lb[-2], hb[-1]
            if l[L1] > l[L0] and h[i] > h[H0] and not any(c[j] > hi for j in range(i + 1, n)):
                cj = next((j for j in range(i + 1, n) if c[j] < l[L1]), None)
                f = next((j for j in range(i + 3, n) if h[j] >= lo), None)
                cand = ("SELL", cj, f, bool(c[i] < h[H0]), h[i])

        if cand and cand[1] is not None:
            side, cj, f, sweep, extreme = cand
            bases.append((side, cj, extreme))
            z = dict(side=side, time=df.index[i], lo=lo, hi=hi, sweep=sweep, kind="base")
            if f is None and cj >= n - CHOCH_RECENT.get(tf, 3):
                out.append(dict(z, stage="pending"))
            elif f is not None and f >= n - active_n and cj < f:
                out.append(dict(z, stage="active", touch=df.index[f]))

    # Continuation OB: CHoCH ke baad bana naya swing + FVG (base ke extreme ke andar nahi tootta)
    for side, bcj, extreme in bases:
        for i in range(max(start, bcj + 1), n - SWING_N):
            if (side, i) in used:
                continue
            lo, hi = bounds(i)
            if side == "BUY":
                if i not in ssl or l[i] <= extreme or l[i + 2] <= h[i]:
                    continue
                if any(c[j] < lo for j in range(i + 1, n)):
                    continue
                f = next((j for j in range(i + 3, n) if l[j] <= hi), None)
                prev = [k for k in sl if k < i]
                sweep = bool(prev and l[i] < l[prev[-1]] and c[i] > l[prev[-1]])
            else:
                if i not in ssh or h[i] >= extreme or h[i + 2] >= l[i]:
                    continue
                if any(c[j] > hi for j in range(i + 1, n)):
                    continue
                f = next((j for j in range(i + 3, n) if h[j] >= lo), None)
                prev = [k for k in sh if k < i]
                sweep = bool(prev and h[i] > h[prev[-1]] and c[i] < h[prev[-1]])
            if f is None or f < n - active_n:
                continue
            used.add((side, i))
            out.append(dict(side=side, time=df.index[i], lo=lo, hi=hi, sweep=sweep,
                            kind="continuation", stage="active", touch=df.index[f]))
    return out


def ltf_confirm(z, ldf, ltf="1h"):
    """Zone ke andar LTF CHoCH (sirf closed candles)."""
    ldf = ldf.iloc[:-1]
    if len(ldf) < 2 * LTF_SWING_N + 2:
        return False
    h, l, c = (ldf[x].values for x in "hlc")
    n = len(ldf)
    pos = ldf.index.searchsorted(z["touch"])
    sh, sl = swings(h, l, LTF_SWING_N)
    if z["side"] == "BUY":
        t = next((j for j in range(pos, n) if l[j] <= z["hi"]), None)
        if t is None or any(c[j] < z["lo"] for j in range(t, n)):
            return False
        m = t + int(l[t:].argmin())
        ref = [k for k in sh if k < m]
        if not ref:
            return False
        return any(c[j] > h[ref[-1]] for j in range(max(m + 1, n - RECENT_LTF.get(ltf, 3)), n))
    t = next((j for j in range(pos, n) if h[j] >= z["lo"]), None)
    if t is None or any(c[j] > z["hi"] for j in range(t, n)):
        return False
    m = t + int(h[t:].argmax())
    ref = [k for k in sl if k < m]
    if not ref:
        return False
    return any(c[j] < l[ref[-1]] for j in range(max(m + 1, n - RECENT_LTF.get(ltf, 3)), n))


def notify(msg):
    print(msg, flush=True)
    tok, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          data={"chat_id": chat, "text": msg}, timeout=15)
        except Exception as e:
            print("Telegram error:", e)


def run_once():
    _cache.clear()
    seen = set(json.load(open(SEEN_FILE))) if os.path.exists(SEEN_FILE) else set()
    for sym in PAIRS:
        for htf, ltfs in SETUPS.items():
            try:
                df = get_data(sym, htf)
                if df is None or len(df) < 30:
                    continue
                for z in htf_zones(df, htf):
                    if z["stage"] == "pending":
                        key = f"{sym}|{z['side']}|{htf}|choch|{z['time']}"
                        if ALERT_ON_CHOCH and key not in seen:
                            seen.add(key)
                            notify(f"CHoCH ALERT: {sym} ({htf})\n"
                                   f"{z['side']} bias: CHoCH hua, OB + FVG bana\n"
                                   f"OB zone: {z['lo']:.5f} - {z['hi']:.5f}\n"
                                   f"Liquidity sweep: {'Haan' if z['sweep'] else 'Nahi'}\n"
                                   f"Ab wait karo: price zone me aaye, phir {'/'.join(ltfs)} "
                                   f"confirmation alert aayega.")
                        continue
                    for ltf in ltfs:
                        ldf = get_data(sym, ltf)
                        if ldf is None or not ltf_confirm(z, ldf, ltf):
                            continue
                        key = f"{sym}|{z['side']}|{htf}|{ltf}|{z['time']}"
                        if key in seen:
                            continue
                        seen.add(key)
                        sl = (f"{z['lo']:.5f} ke neeche" if z["side"] == "BUY"
                              else f"{z['hi']:.5f} ke upar")
                        notify(f"{z['side']} ENTRY SETUP: {sym}\n"
                               f"HTF {htf}: {'Continuation OB (CHoCH ke baad)' if z['kind'] == 'continuation' else 'OB + FVG + CHoCH'}\n"
                               f"OB zone: {z['lo']:.5f} - {z['hi']:.5f}\n"
                               f"Confirmation: {ltf} CHoCH\n"
                               f"Liquidity sweep: {'Haan' if z['sweep'] else 'Nahi'}\n"
                               f"SL idea: {sl}\n"
                               f"Chart par confirm karke trade lo.")
            except Exception as e:
                print(sym, htf, "error:", e)
    json.dump(sorted(seen), open(SEEN_FILE, "w"))


if __name__ == "__main__":
    if "--loop" in sys.argv:
        while True:
            run_once()
            time.sleep(CHECK_EVERY_MIN * 60)
    else:
        run_once()
