import os
import time
import logging
import requests
import yfinance as yf
import numpy as np
from datetime import datetime, timedelta

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

# ── Config ─────────────────────────────────────────────────────────────────────
TELEGRAM_TOKEN    = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID  = os.environ.get("TELEGRAM_CHAT_ID", "")
TICKERS           = os.environ.get("TICKERS", "AAPL,TSLA,MSFT,SPY,NVDA").split(",")
FAST_EMA          = int(os.environ.get("FAST_EMA", "9"))
SLOW_EMA          = int(os.environ.get("SLOW_EMA", "21"))
TREND_EMA         = int(os.environ.get("TREND_EMA", "50"))
RSI_PERIOD        = int(os.environ.get("RSI_PERIOD", "14"))
ATR_PERIOD        = int(os.environ.get("ATR_PERIOD", "14"))
ATR_STOP_MULT     = float(os.environ.get("ATR_STOP_MULT", "1.5"))
ATR_TARGET_MULT   = float(os.environ.get("ATR_TARGET_MULT", "2.5"))
VOLUME_AVG_PERIOD = int(os.environ.get("VOLUME_AVG_PERIOD", "20"))
MIN_EARNINGS_DAYS = int(os.environ.get("MIN_EARNINGS_DAYS", "14"))
SCAN_INTERVAL     = int(os.environ.get("SCAN_INTERVAL", "3600"))  # 1 hour default

prev_signals = {}


# ── Telegram ───────────────────────────────────────────────────────────────────
def send_telegram(message: str):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram not configured.")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        r = requests.post(url, json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "Markdown"
        }, timeout=10)
        r.raise_for_status()
        log.info("Telegram alert sent.")
    except Exception as e:
        log.error(f"Telegram error: {e}")


# ── Data fetching ──────────────────────────────────────────────────────────────
def fetch_daily(ticker: str):
    """6 months of daily candles — main chart for swing trading."""
    try:
        df = yf.download(ticker, period="6mo", interval="1d", progress=False, auto_adjust=True)
        df = df.dropna()
        if len(df) < TREND_EMA + 10:
            log.warning(f"{ticker}: not enough daily data")
            return None
        return df
    except Exception as e:
        log.error(f"fetch_daily {ticker}: {e}")
        return None


def fetch_4h(ticker: str):
    """60 days of 4-hour candles — entry timing."""
    try:
        df = yf.download(ticker, period="60d", interval="1h", progress=False, auto_adjust=True)
        df = df.dropna()
        return df if len(df) >= 20 else None
    except Exception as e:
        log.error(f"fetch_4h {ticker}: {e}")
        return None


def fetch_earnings(ticker: str) -> int | None:
    """Returns days until next earnings, or None if unavailable."""
    try:
        t = yf.Ticker(ticker)
        cal = t.calendar
        if cal is None or cal.empty:
            return None
        # calendar columns are dates
        dates = cal.columns.tolist()
        if not dates:
            return None
        next_date = dates[0]
        if hasattr(next_date, 'date'):
            next_date = next_date.date()
        delta = (next_date - datetime.utcnow().date()).days
        return max(delta, 0)
    except Exception:
        return None


# ── Indicators ─────────────────────────────────────────────────────────────────
def ema(values: np.ndarray, period: int) -> np.ndarray:
    result = np.zeros(len(values))
    k = 2.0 / (period + 1)
    result[0] = values[0]
    for i in range(1, len(values)):
        result[i] = values[i] * k + result[i - 1] * (1 - k)
    return result


def compute_rsi(closes: np.ndarray, period: int) -> float:
    if len(closes) < period + 1:
        return 50.0
    deltas   = np.diff(closes[-(period + 1):])
    gains    = np.where(deltas > 0, deltas, 0.0)
    losses   = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains)
    avg_loss = np.mean(losses)
    if avg_loss == 0:
        return 100.0
    return float(100 - (100 / (1 + avg_gain / avg_loss)))


def compute_macd(closes: np.ndarray):
    """Returns (macd_line, signal_line, histogram) for last value."""
    if len(closes) < 35:
        return None, None, None
    ema12      = ema(closes, 12)
    ema26      = ema(closes, 26)
    macd_line  = ema12 - ema26
    signal     = ema(macd_line, 9)
    histogram  = macd_line - signal
    return float(macd_line[-1]), float(signal[-1]), float(histogram[-1])


def compute_atr(df, period: int) -> float:
    highs  = df["High"].values.flatten().astype(float)
    lows   = df["Low"].values.flatten().astype(float)
    closes = df["Close"].values.flatten().astype(float)
    if len(closes) < period + 1:
        return float(highs[-1] - lows[-1])
    trs = []
    for i in range(1, len(closes)):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
        trs.append(tr)
    return float(np.mean(trs[-period:]))


def compute_support_resistance(closes: np.ndarray, lookback: int = 30):
    """Simple support/resistance from recent swing highs/lows."""
    recent = closes[-lookback:]
    support    = float(np.min(recent))
    resistance = float(np.max(recent))
    return support, resistance


def volume_analysis(volumes: np.ndarray, period: int = 20):
    avg_vol     = float(np.mean(volumes[-period:]))
    current_vol = float(volumes[-1])
    # Drying up = recent 3 candles below average (pullback on low volume = healthy)
    drying_up   = all(v < avg_vol for v in volumes[-3:])
    return current_vol, avg_vol, drying_up


def relative_strength(ticker_closes: np.ndarray, spy_closes: np.ndarray, period: int = 20) -> float:
    """RS = % change of ticker vs % change of SPY over period."""
    if len(ticker_closes) < period or len(spy_closes) < period:
        return 0.0
    ticker_pct = (ticker_closes[-1] - ticker_closes[-period]) / ticker_closes[-period] * 100
    spy_pct    = (spy_closes[-1] - spy_closes[-period]) / spy_closes[-period] * 100
    return float(ticker_pct - spy_pct)


# ── Setup detection ────────────────────────────────────────────────────────────
def detect_setup(ticker: str, daily_df, spy_closes: np.ndarray):
    closes  = daily_df["Close"].values.flatten().astype(float)
    volumes = daily_df["Volume"].values.flatten().astype(float)
    price   = closes[-1]

    # EMAs
    fast_ema_arr  = ema(closes, FAST_EMA)
    slow_ema_arr  = ema(closes, SLOW_EMA)
    trend_ema_arr = ema(closes, TREND_EMA)
    fast_ema  = fast_ema_arr[-1]
    slow_ema  = slow_ema_arr[-1]
    trend_ema = trend_ema_arr[-1]

    # Trend direction
    uptrend   = price > trend_ema and fast_ema > slow_ema
    downtrend = price < trend_ema and fast_ema < slow_ema

    # RSI
    rsi = compute_rsi(closes, RSI_PERIOD)

    # MACD
    macd_val, macd_sig, macd_hist = compute_macd(closes)

    # ATR
    atr = compute_atr(daily_df, ATR_PERIOD)

    # Support / resistance
    support, resistance = compute_support_resistance(closes)

    # Volume
    current_vol, avg_vol, vol_drying = volume_analysis(volumes)

    # Relative strength vs SPY
    rs = relative_strength(closes, spy_closes) if spy_closes is not None else 0.0

    # Earnings
    earnings_days = fetch_earnings(ticker)
    earnings_safe = earnings_days is None or earnings_days >= MIN_EARNINGS_DAYS

    # ── LONG setup conditions ──────────────────────────────────────────────────
    long_conditions = {
        "uptrend":        uptrend,
        "rsi_pullback":   35 <= rsi <= 55,
        "macd_bullish":   macd_hist is not None and macd_hist > 0,
        "near_support":   price <= support * 1.03,
        "volume_drying":  vol_drying,
        "earnings_safe":  earnings_safe,
        "rs_positive":    rs > 0,
    }

    # ── SHORT setup conditions ─────────────────────────────────────────────────
    short_conditions = {
        "downtrend":      downtrend,
        "rsi_bounce":     45 <= rsi <= 65,
        "macd_bearish":   macd_hist is not None and macd_hist < 0,
        "near_resistance": price >= resistance * 0.97,
        "volume_drying":  vol_drying,
        "earnings_safe":  earnings_safe,
        "rs_negative":    rs < 0,
    }

    long_score  = sum(long_conditions.values())
    short_score = sum(short_conditions.values())

    # Entry, stop, target
    stop_long    = price - ATR_STOP_MULT * atr
    target_long  = price + ATR_TARGET_MULT * atr
    stop_short   = price + ATR_STOP_MULT * atr
    target_short = price - ATR_TARGET_MULT * atr
    rr_long      = ATR_TARGET_MULT / ATR_STOP_MULT
    rr_short     = ATR_TARGET_MULT / ATR_STOP_MULT

    return {
        "price":           price,
        "fast_ema":        fast_ema,
        "slow_ema":        slow_ema,
        "trend_ema":       trend_ema,
        "rsi":             rsi,
        "macd_val":        macd_val,
        "macd_sig":        macd_sig,
        "macd_hist":       macd_hist,
        "atr":             atr,
        "support":         support,
        "resistance":      resistance,
        "current_vol":     current_vol,
        "avg_vol":         avg_vol,
        "vol_drying":      vol_drying,
        "rs":              rs,
        "earnings_days":   earnings_days,
        "earnings_safe":   earnings_safe,
        "uptrend":         uptrend,
        "downtrend":       downtrend,
        "long_score":      long_score,
        "short_score":     short_score,
        "long_conditions": long_conditions,
        "short_conditions":short_conditions,
        "stop_long":       stop_long,
        "target_long":     target_long,
        "stop_short":      stop_short,
        "target_short":    target_short,
        "rr":              rr_long,
    }


# ── Alert message ──────────────────────────────────────────────────────────────
def check_mark(val: bool) -> str:
    return "✅" if val else "❌"


def build_message(ticker: str, direction: str, d: dict) -> str:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    if direction == "long":
        icon       = "🟢"
        trade_type = "LONG SETUP"
        entry      = f"`${d['price']:.2f}`"
        stop       = f"`${d['stop_long']:.2f}`"
        target     = f"`${d['target_long']:.2f}`"
        conds      = d["long_conditions"]
        score      = d["long_score"]
        cond_lines = (
            f"{check_mark(conds['uptrend'])} Uptrend (above {TREND_EMA} EMA)\n"
            f"{check_mark(conds['rsi_pullback'])} RSI pullback to neutral zone\n"
            f"{check_mark(conds['macd_bullish'])} MACD bullish momentum\n"
            f"{check_mark(conds['near_support'])} Near support level\n"
            f"{check_mark(conds['volume_drying'])} Volume drying on pullback\n"
            f"{check_mark(conds['earnings_safe'])} Earnings safe\n"
            f"{check_mark(conds['rs_positive'])} Relative strength positive"
        )
    else:
        icon       = "🔴"
        trade_type = "SHORT SETUP"
        entry      = f"`${d['price']:.2f}`"
        stop       = f"`${d['stop_short']:.2f}`"
        target     = f"`${d['target_short']:.2f}`"
        conds      = d["short_conditions"]
        score      = d["short_score"]
        cond_lines = (
            f"{check_mark(conds['downtrend'])} Downtrend (below {TREND_EMA} EMA)\n"
            f"{check_mark(conds['rsi_bounce'])} RSI bounce in mid zone\n"
            f"{check_mark(conds['macd_bearish'])} MACD bearish momentum\n"
            f"{check_mark(conds['near_resistance'])} Near resistance level\n"
            f"{check_mark(conds['volume_drying'])} Volume drying on bounce\n"
            f"{check_mark(conds['earnings_safe'])} Earnings safe\n"
            f"{check_mark(conds['rs_negative'])} Relative strength negative"
        )

    strength_bar = "█" * score + "░" * (7 - score)
    earnings_str = f"{d['earnings_days']} days" if d['earnings_days'] is not None else "Unknown"
    macd_str     = f"`{d['macd_val']:.3f}` / signal `{d['macd_sig']:.3f}`" if d['macd_val'] else "N/A"
    rs_str       = f"`{d['rs']:+.1f}%` vs SPY"

    return (
        f"{icon} *Swing Trade Setup — {ticker}*\n\n"
        f"*{trade_type}*\n\n"
        f"💰 Price: {entry}\n"
        f"🛑 Stop loss: {stop} ({ATR_STOP_MULT}x ATR)\n"
        f"🎯 Target: {target} ({ATR_TARGET_MULT}x ATR)\n"
        f"⚖️ Risk/Reward: `1:{d['rr']:.1f}`\n\n"
        f"📊 *Indicators*\n"
        f"RSI ({RSI_PERIOD}): `{d['rsi']:.1f}`\n"
        f"MACD: {macd_str}\n"
        f"ATR: `${d['atr']:.2f}`\n"
        f"EMA {FAST_EMA}/{SLOW_EMA}/{TREND_EMA}: `{d['fast_ema']:.2f}` / `{d['slow_ema']:.2f}` / `{d['trend_ema']:.2f}`\n"
        f"Support: `${d['support']:.2f}` | Resistance: `${d['resistance']:.2f}`\n"
        f"Volume: `{d['current_vol']:,.0f}` ({d['current_vol']/d['avg_vol']:.1f}x avg)\n"
        f"Rel. Strength: {rs_str}\n"
        f"Earnings: {earnings_str} away\n\n"
        f"📋 *Conditions*\n"
        f"{cond_lines}\n\n"
        f"⚡ Setup score: `{score}/7`\n"
        f"`{strength_bar}`\n\n"
        f"_Daily candles · {now}_"
    )


# ── Main scan ──────────────────────────────────────────────────────────────────
def scan():
    log.info(f"Scanning {len(TICKERS)} tickers for swing setups...")

    # Fetch SPY for relative strength comparison
    spy_closes = None
    try:
        spy_df     = yf.download("SPY", period="6mo", interval="1d", progress=False, auto_adjust=True)
        spy_closes = spy_df["Close"].values.flatten().astype(float)
    except Exception:
        log.warning("Could not fetch SPY for relative strength.")

    for ticker in TICKERS:
        ticker = ticker.strip().upper()
        if ticker == "SPY":
            spy_ref = spy_closes
        else:
            spy_ref = spy_closes

        daily_df = fetch_daily(ticker)
        if daily_df is None:
            continue

        try:
            d = detect_setup(ticker, daily_df, spy_ref)
        except Exception as e:
            log.error(f"{ticker} analysis error: {e}")
            continue

        log.info(
            f"{ticker}: ${d['price']:.2f} | RSI={d['rsi']:.1f} | "
            f"trend={'UP' if d['uptrend'] else 'DOWN' if d['downtrend'] else 'SIDEWAYS'} | "
            f"long={d['long_score']}/7 | short={d['short_score']}/7 | "
            f"earnings={d['earnings_days']}d"
        )

        # Fire long alert if score >= 5/7
        if d["long_score"] >= 5 and prev_signals.get(ticker) != "long":
            msg = build_message(ticker, "long", d)
            send_telegram(msg)
            prev_signals[ticker] = "long"
            log.info(f"{ticker}: LONG alert sent (score {d['long_score']}/7)")

        # Fire short alert if score >= 5/7
        elif d["short_score"] >= 5 and prev_signals.get(ticker) != "short":
            msg = build_message(ticker, "short", d)
            send_telegram(msg)
            prev_signals[ticker] = "short"
            log.info(f"{ticker}: SHORT alert sent (score {d['short_score']}/7)")

        # Reset signal when conditions no longer met
        elif d["long_score"] < 3 and d["short_score"] < 3:
            prev_signals[ticker] = "neutral"

        time.sleep(0.5)


# ── Entry point ────────────────────────────────────────────────────────────────
def main():
    log.info("Swing Trading Bot starting...")
    log.info(f"Tickers:      {[t.strip() for t in TICKERS]}")
    log.info(f"EMAs:         {FAST_EMA}/{SLOW_EMA}/{TREND_EMA}")
    log.info(f"RSI period:   {RSI_PERIOD}")
    log.info(f"ATR:          period={ATR_PERIOD} stop={ATR_STOP_MULT}x target={ATR_TARGET_MULT}x")
    log.info(f"Earnings min: {MIN_EARNINGS_DAYS} days")
    log.info(f"Scan every:   {SCAN_INTERVAL}s")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram not configured — alerts logged only.")
    else:
        send_telegram(
            "*Swing Trading Bot started* 📈\n\n"
            f"Watching: {', '.join(t.strip() for t in TICKERS)}\n"
            f"Indicators: EMA trend + RSI + MACD + ATR + Volume + Relative Strength\n"
            f"Data: Daily candles\n"
            f"Scan every: {SCAN_INTERVAL // 60} minutes\n"
            f"Min setup score: 5/7 conditions"
        )

    while True:
        try:
            scan()
        except Exception as e:
            log.error(f"Scan error: {e}")
        log.info(f"Next scan in {SCAN_INTERVAL}s...")
        time.sleep(SCAN_INTERVAL)


if __name__ == "__main__":
    main()
