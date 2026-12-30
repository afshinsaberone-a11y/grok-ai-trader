# ForexAI v25 — Bid/Ask Execution Correction

**Status:** implementation correction only; no strategy candidate is promoted.

## Why this correction was required

The v25 engine consumes HistData OHLC bars whose price basis is Bid. Its previous shared execution helper charged the full assumed 0.5-pip spread on both entry and exit, and applied the same adverse cost to both sides. It also checked short stop/target triggers against Bid highs/lows rather than synthetic Ask prices.

The previous v25 run on 2026-12-30 (GitHub Actions run 52701434213, SHA f8cd3d355851189cb9ef1afe78b0c7c1b231965c) reported 432 candidates and zero discovery-qualified candidates with a 1.4-pip round-trip assumption. Those results are retained as historical diagnostics only and must not be interpreted as a definitive strategy rejection.

## Corrected execution convention

For an assumed full spread of 0.5 pips and adverse slippage of 0.2 pips per fill:

- Long entry: next Bid open + full spread + entry slippage (Ask).
- Short entry: next Bid open - entry slippage (Bid).
- Long exit: Bid quote - exit slippage.
- Short exit: synthetic Ask quote (Bid + full spread) + exit slippage.
- Long stops/targets trigger on Bid OHLC; short stops/targets trigger on synthetic Ask OHLC.
- If stop and target are both crossed in one bar, stop is resolved first. Stop gaps fill at the worse opening quote.
- The full spread is charged once per round trip, while slippage is charged on both fills.

The resulting base round-trip cost is 0.5 + 2 × 0.2 = **0.9 pips**. The execution contract shared by G13 and other research modules is not modified.

## Current data restriction

HistData's source timestamp contract remains **HOLD** pending resolution of the documented July alignment anomaly and conflicting duplicate source rows. The v25 workflow now checks the source-contract status before downloading any data. While it remains HOLD, the workflow uploads the status evidence and skips market-data ingestion/backtesting. It does not substitute synthetic data or silently change timezone handling. After the source contract is eventually verified, the CLI also requires the adjacent HistData dataset manifest, validates symbol/timeframe/source/UTC/quality metadata, verifies row count and time bounds, reruns the real-data quality validator, and recomputes SHA-256 over the exact CSV bytes. A missing or mismatched manifest blocks the run.

## What this does not change

The 432-candidate catalog, strategy definitions, 2022–2024 discovery window, 2025 validation window, 2026+ holdout, risk model, acceptance thresholds, and Promotion policy remain unchanged. A new real-data run is required after the source contract is verified. No OOS result, champion, profitability claim, EA, demo trade, or live order is authorised by this correction.
