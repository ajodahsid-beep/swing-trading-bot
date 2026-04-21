# Swing Trading Bot

Scans for high-probability swing trade setups using 7 conditions across multiple indicators.
Sends Telegram alerts with full trade details including entry, stop loss, target and risk/reward.

## Indicators used
- EMA 9/21/50 — trend direction and crossovers
- RSI (14) — pullback to neutral zone (35–55 for longs)
- MACD (12/26/9) — momentum confirmation
- ATR (14) — stop loss and target calculation
- Volume — drying up on pullback confirms healthy setup
- Relative Strength vs SPY — stock stronger than market
- Earnings date — avoids holding through earnings

## Setup scoring
A setup fires when 5 or more of 7 conditions are met.
Score of 7/7 = highest conviction trade.

## Deploy to Railway
1. Push all 4 files to a GitHub repo named `swing-trading-bot`
2. Connect repo to Railway (railway.app)
3. Add environment variables (see below)
4. Redeploy

## Environment variables

| Variable | Default | Description |
|---|---|---|
| TELEGRAM_TOKEN | — | BotFather token |
| TELEGRAM_CHAT_ID | — | Your chat ID |
| TICKERS | AAPL,TSLA,MSFT,SPY,NVDA | Comma-separated tickers |
| FAST_EMA | 9 | Fast EMA period |
| SLOW_EMA | 21 | Slow EMA period |
| TREND_EMA | 50 | Trend EMA period |
| RSI_PERIOD | 14 | RSI lookback |
| ATR_PERIOD | 14 | ATR lookback |
| ATR_STOP_MULT | 1.5 | Stop = price - 1.5x ATR |
| ATR_TARGET_MULT | 2.5 | Target = price + 2.5x ATR |
| MIN_EARNINGS_DAYS | 14 | Skip if earnings within N days |
| SCAN_INTERVAL | 3600 | Seconds between scans (3600 = 1hr) |

## Example alert
```
🟢 Swing Trade Setup — AAPL

LONG SETUP

💰 Price: $183.50
🛑 Stop loss: $180.20 (1.5x ATR)
🎯 Target: $191.00 (2.5x ATR)
⚖️ Risk/Reward: 1:2.5

📊 Indicators
RSI (14): 46.2
MACD: 0.142 / signal 0.089
ATR: $2.20
EMA 9/21/50: 184.10 / 183.20 / 179.50
Support: $181.00 | Resistance: $192.00
Volume: 45,200,000 (0.7x avg)
Rel. Strength: +1.8% vs SPY
Earnings: 22 days away

📋 Conditions
✅ Uptrend (above 50 EMA)
✅ RSI pullback to neutral zone
✅ MACD bullish momentum
✅ Near support level
✅ Volume drying on pullback
✅ Earnings safe
❌ Relative strength positive

⚡ Setup score: 6/7
██████░
```
