# NIFTY ATM-100 Options Backtest (DhanHQ v2)

This repository contains a **historical-data-only** backtest. It does not submit, modify, or cancel orders and contains no order-placement calls.

## Project modules

- `config.py` — strategy parameters and the Dhan access-token placeholder.
- `dhan_client.py` — read-only scrip-master and intraday-candle retrieval.
- `strategy.py` — EMA 9/21 entries, initial/trailing stop, trailing take-profit, EMA exit, and EOD exit.
- `main.py` — orchestration and printed summary/trade log.

## Setup

Install dependencies:

```bash
pip install requests pandas
```

Set `NiftyBacktestConfig.access_token` in `config.py` to your Dhan access token. The placeholder is intentionally empty. Do not commit a real token to a public repository. For a private deployment, inject the token through your platform's supported secret mechanism and adapt the configuration loader without adding it to source control.

Run:

```bash
python main.py
```

## Contract selection

The program fetches the NIFTY 50 index candles from Dhan (`IDX_I`, security ID `13`), rounds the latest spot to the nearest 50, subtracts 100 points, then resolves the nearest non-expired NIFTY `OPTIDX` contract of the configured `CE` or `PE` type from Dhan's scrip master CSV.

The configured lot quantity defaults to 65 units (one lot). The actual master lot size is printed for verification; adjust `lot_size` if the exchange lot size changes.

## Data-history limitation

Dhan's intraday chart API documents data for active instruments. The selected option contract is resolved from the **current** scrip master and may have been listed only recently or expire before the 90-day window ends. Therefore a single currently selected option security ID may return fewer than 90 days of candles. This implementation reports an API/no-data error rather than fabricating history. A true 90-day rolling-contract options backtest requires historical contract/security-ID mapping for each trading date and a defined expiry-roll rule.

The API request window is split into 30-day chunks, with a 5-minute interval by default.

## Execution assumptions

- Entry signal: EMA 9 crosses above EMA 21 on candle close; entry at the next candle open.
- Exit checks use candle OHLC. If stop and target barriers are both touched in one candle, stop loss takes priority.
- Trailing levels are calculated from highs known before the current candle to avoid same-candle look-ahead.
- Slippage of 1 point is applied to trailing SL and trailing TP exits only.
- Fee of ₹40 is deducted per completed trade.
- No position is carried overnight; EOD exit is at/after 15:20 IST.
- Net P&L = (exit price − entry price) × quantity − fee.

This is a research backtest, not a prediction of future returns. Validate candle timestamps, contract history, brokerage/taxes, and fill assumptions before relying on results.
