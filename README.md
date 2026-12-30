# NIFTY ATM-100 Options Backtest (DhanHQ v2)

Historical-data-only research project. It does not submit, modify, or cancel orders and contains no order-placement calls.

## Project modules

- `config.py` — Dhan token placeholder and strategy parameters.
- `dhan_client.py` — read-only scrip-master and intraday-candle retrieval.
- `strategy.py` — EMA 9/21 entries, initial/trailing SL, trailing TP, EMA exit, EOD exit, percentage slippage and capital-return metrics.
- `main.py` — interactive period, slippage and capital inputs; prints summary and complete trade log.

## Setup

```bash
pip install requests pandas
python main.py
```

Set `NiftyBacktestConfig.access_token` in `config.py` locally. Do not commit a real token to this public repository. Keep any real token out of screenshots and terminal history.

## Interactive backtest inputs

At launch, choose:
- 1 month
- 3 months
- 6 months
- 1 year

Then enter:
- Slippage percentage per side (default 0.10%). The model applies adverse slippage to both entry and exit fills.
- Capital in INR (default ₹100,000). Capital is used to calculate return on capital; it does not currently change position size. Position size remains configured as `lot_size * lots` in `config.py`.

## Strategy and contract

- Underlying: NIFTY 50.
- Strike: latest spot rounded to nearest 50, then minus 100.
- Option type: `CE` by default; change `option_type` to `PE` in `config.py`.
- Quantity: one configured lot, default 65 units.
- Candle interval: 5 minutes.
- Entry: EMA 9 crosses above EMA 21; entry on next candle open.
- Exits: initial SL 15 points, trailing SL 12 points, trailing TP arms at +25 points and trails by 8 points, bearish EMA cross, or EOD 15:20 IST.
- Fee: ₹40 per completed trade.
- If stop and target barriers are both touched in one candle, stop loss takes priority.

## Critical historical-data limitation

The program selects one currently active option contract from the current Dhan scrip master and requests its candles over the selected date range in 30-day chunks. A particular option contract does not remain active for 3, 6, or 12 months. Dhan may therefore return only a partial period or no data for the older portion.

The program prints actual first/last candle timestamps and candle count. This is **not** a valid rolling-expiry 3/6/12-month options backtest unless historical contract/security-ID mapping is added for each date and an expiry-roll rule is defined. Do not compare periods as if they cover complete windows when the printed coverage does not.

The capital input is a reporting denominator only; it does not model margin, lot affordability, or compounding. Fees are a simplified ₹40 per completed position and do not include the full exchange/statutory charge schedule.

