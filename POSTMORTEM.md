# NIFTY Options Backtest Postmortem

## What was built

The repository contains a Python backtesting platform using DhanHQ market data, NIFTY 50 EMA 9/21 signals, CE/PE option execution simulation, stop-loss and trailing exits, CSV/JSON reporting, and a Streamlit dashboard.

The strategy rules were not changed during the data-provider refactor. The existing engine remains responsible for signal and exit behaviour; provider adapters normalize input candles.

## What was validated

The original implementation successfully retrieved NIFTY index and rolling CE/PE candles, generated EMA crossover signals, simulated trades, and produced diagnostics and dashboard outputs.

The latest one-month run reported 73 combined trades, net P&L of -₹8,303.38, and a maximum drawdown of -₹12,406.17.

These figures are diagnostic only, not evidence of a deployable trading edge.

## Why the Dhan rolling ATM-2 P&L is not reliable

Dhan's rolling ATM-2 endpoint is a dynamic series. The selected strike can change as the underlying moves. The original simulator detected observed strike changes and closed positions at the preceding candle's close, but the feed did not establish a verified fixed historical contract ID and expiry for every candle.

This means a rolling-series boundary exit cannot be treated as an ordinary executable exit from the same option contract.

In the recorded CE-only run:
- Total CE P&L was +₹6,017.
- ₹6,656 of P&L came from rolling boundary exits.
- Non-boundary CE P&L was -₹638.

The boundary-exit contribution exceeded the total CE profit, so the apparent CE result was not robust.

In the same run, PE lost approximately ₹14,869 across 41 trades (21.95% win rate). Its non-boundary P&L was approximately -₹15,204.

The combined result was -₹8,303.38. The data limitation means neither positive nor negative boundary-exit P&L should be interpreted as contract-accurate performance.

## Replacement data-source acceptance criteria

Any replacement source, including Stolo, must pass all of the following before full migration:

1. **Contract identity:** exact symbol, option type, strike, expiry, exchange/security ID and contract ID on every candle.
2. **Contract continuity:** every trade's entry and exit must belong to the same contract ID, strike and expiry.
3. **Timestamp integrity:** timezone-aware IST timestamps, unique timestamps, correct 5-minute alignment and explicit handling of missing bars.
4. **Session completeness:** expected 09:15–15:30 IST bars must be present or missing intervals must be explicitly reported. No silent forward-filling.
5. **Data integrity:** valid OHLC relationships, volume availability/semantics, no duplicate or out-of-order records.
6. **Corporate and lot-size adjustments:** historical lot-size changes and symbol/contract adjustments must be documented and represented correctly.
7. **Liquidity and execution realism:** volume and bid/ask or spread data must be available where possible; illiquid strikes must be flagged rather than assuming close-price fills.
8. **Reproducibility:** obtain a sample export and independently reconcile selected contracts and timestamps before paying for a full plan.

## Parity process

Run the unchanged strategy engine in two stages:

- **Stage 1:** zero slippage and zero fees. Compare signal events, entry/exit timestamps and fixed-contract continuity.
- **Stage 2:** configurable slippage and round-trip brokerage, STT, exchange and other charges. Evaluate net expectancy, drawdown and performance across CE and PE separately, multiple expiries and different market regimes.

Do not optimize strategy parameters until the data passes contract-identity, timestamp and continuity checks.
