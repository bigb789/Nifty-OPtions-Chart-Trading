# NIFTY Rolling Options Backtest (DhanHQ v2)

Historical-data-only research project. It does not submit, modify, or cancel orders and contains no order-placement calls.

## Project modules

- `config.py` — local Dhan access-token placeholder and strategy parameters.
- `dhan_client.py` — read-only Dhan intraday and rolling expired-options data retrieval.
- `strategy.py` — EMA 9/21 entries, initial/trailing SL, trailing TP, EMA exit, EOD exit, slippage and capital-aware lot sizing.
- `main.py` — interactive period, slippage and capital inputs; fetches the rolling option series and prints the summary and complete trade log.

## Setup

```bash
pip install requests pandas
python main.py
```

Set `NiftyBacktestConfig.access_token` in `config.py` locally. Do not commit a real token to this public repository. Keep any real token out of screenshots and terminal history.

## Interactive inputs

Choose 1, 3, 6, or 12 months, then enter:
- Slippage percentage per side (default 0.10%). Adverse slippage is applied to entry and exit fills.
- Backtest capital (default ₹100,000). The strategy sizes whole lots based on option premium and available capital, capped by `Config.lots`; it does not assume leverage.

## Historical option data model

The backtest now calls Dhan's rolling expired-options endpoint:

`POST https://api.dhan.co/v2/charts/rollingoption`

- Underlying: NIFTY 50 (`securityId=13`).
- Instrument: `OPTIDX`, exchange segment `NSE_FNO`.
- Expiry: weekly near expiry (`expiryFlag=WEEK`, `expiryCode=1`). Dhan documents rolling endpoint expiry codes as 1=near, 2=next, 3=far.
- Strike: `ATM-2`, i.e. two strikes below the contemporaneous ATM. For NIFTY's usual 50-point strike interval this is approximately 100 index points below ATM. The strike is relative and rolls with spot; it is not a fixed absolute strike.
- Option side: `CE` by default; change `option_type` in `config.py` to `PE`.
- Candle interval: 5 minutes by default.
- Date windows: requested in chunks of no more than 30 days; Dhan documents a maximum 30-day range per request and up to five years of rolling expired-option history.
- The program prints actual first/last candle timestamps, candle count and any returned historical strike values.

Dhan rolling-options data is a continuous ATM-relative series across changing strikes/expiries. It is not the same as holding one fixed absolute-strike contract. The strategy backtests the returned continuous option-price series; it does not simulate contract-by-contract expiry settlement, expiry-day exercise/assignment, or contract-specific lot-size changes.

## Strategy and execution assumptions

- Entry: EMA 9 crosses above EMA 21; entry on the next candle open.
- Initial stop: 15 option points.
- Trailing stop: 12 points.
- Trailing take-profit arms at +25 points and trails by 8 points.
- Other exits: bearish EMA cross or EOD 15:20 IST.
- Fee: simplified ₹40 per completed trade.
- Slippage: adverse percentage applied to both entry and exit.
- If stop and target barriers are both touched in one candle, stop loss takes priority.
- Capital sizing: whole lots only, using entry premium × configured lot size; max lots capped by `Config.lots`.

## Important limitations before interpreting results

- Dhan API access entitlement and returned coverage must be confirmed on the user's account. A successful HTTP response does not by itself prove every requested trading session is represented.
- ATM-relative `ATM-2` means the absolute strike changes as spot changes. This models a rolling moneyness rule, not a fixed-strike strategy.
- The API expiry selector is near weekly expiry. A different expiry rule (monthly, next, or far) will produce a different series and should be tested separately.
- Fees are simplified and exclude the complete exchange, brokerage, STT, GST, stamp-duty and other statutory charge schedule.
- The strategy's fills are candle-based assumptions; they do not model bid/ask spread, queue position, partial fills, latency or market impact.
- Review the printed data coverage and the full trade log before treating any result as meaningful. No historical performance is guaranteed or validated by the unit tests.

## Tests

```bash
pytest -q
```

Tests validate parsing, request parameters, 30-day chunking and deterministic strategy behavior using mocked data. They do not call Dhan or validate the user's live API entitlement.


## Fixed-contract historical ZIP data

`data_provider.py` includes `ZipOptionDataProvider` for archives containing
one CSV per option contract, with members such as:

- `20260630/25000CE_20260630.csv`
- `20260630/25000PE_20260630.csv`
- `20260630/nifty_spot.csv`

Naive source timestamps are treated as India time. One-minute option candles
are resampled to the configured interval (normally five minutes), and the
matching expiry folder's NIFTY spot close is joined by timestamp. Zero-volume
bars are retained rather than silently treated as tradable.

The ZIP stays local; do not commit the historical data archive to GitHub.
Place it in the Codespace workspace and run a fixed-contract parity check:

```bash
python validate.py --zip Nifty.zip \
  --expiry 2026-06-30 --strike 25000 \
  --start "2026-06-01 09:15" --end "2026-06-30 15:25" \
  --capital 45000 --slippage-pct 0.5
```

The ZIP mode automatically reads and resamples the matching expiry folder's
`nifty_spot.csv`. You can override it with `--index-csv` if you have a separate
independent index export. Use `--csv` instead of `--zip` for a consolidated
canonical options CSV; in that mode `--index-csv` is required. The validator loads the same strike and
expiry for CE and PE and reports candle-quality and trade-continuity findings.

**Scope limitation:** this is a fixed-strike/fixed-expiry parity check, not yet
the full dynamic ATM contract-selection backtest. It does not automatically
roll to the nearest expiry or select a new strike at each signal. That needs a
separate contract-selection layer before its P&L can be treated as a realistic
strategy result. The ZIP provider does not place live orders.
