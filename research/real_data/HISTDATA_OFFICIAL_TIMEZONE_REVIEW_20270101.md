# HistData official timezone documentation vs. archive evidence

**Review date:** 2027-01-01  
**Scope:** EURUSD M1 HistData timestamp interpretation  
**Decision:** Documentation-only evidence note. The source contract remains `HOLD`.

## 1. Official HistData statements

Two first-party HistData pages state that timestamps are in Eastern Standard Time (EST) **without daylight-saving adjustments**:

1. [HistData.com — F.A.Q. / Support](https://www.histdata.com/f-a-q/)  
   The answer to “What is the timeZone of the dates in the .csv files?” says:  
   > “Eastern Standard Time (EST) time-zone WITHOUT Day Light Savings adjustments.”  
   The same page says bar-based OHLC values are based on Bid prices (FAQ sections on price data and timezone).

2. [HistData.com — Data Files: Detailed Specification](https://www.histdata.com/f-a-q/data-files-detailed-specification/)  
   The specification repeats the fixed-EST/no-DST statement for Generic ASCII M1 bars, Generic ASCII ticks, Excel M1, MetaTrader M1, MetaStock M1 and NinjaTrader formats. The M1 and tick examples also document the timestamp field layout.

The first-party documentation therefore describes a **fixed UTC−05:00 timestamp basis throughout the year**, not a seasonal `America/New_York` clock that moves to UTC−04:00 during US daylight-saving time.

These pages were reviewed on 2027-01-01. No publication/revision date was visible in the reviewed page content, so this note does not assert when the policy was first introduced or whether every historical archive was generated under the same implementation.

## 2. Why the source contract must still remain HOLD

The existing `HISTDATA_TIMEZONE_CONTRACT_STATUS.json` records empirical findings that do not consistently agree with the official documentation:

- **2026 seasonal comparison:** Fixed EST aligned in January, both sampled March windows, pre-autumn-DST October and post-DST-end November, but not in the July 1–4 window: 69/3,820 comparable rows were within 0.5 pip under fixed EST, while `America/New_York` matched 3,880/3,880.
- **2026 duplicate variants:** Across 16 same-timestamp variants, `America/New_York` matched 12/16 within 0.5 pip (4 exact); fixed EST matched 2/16 (1 exact). Some variants matched neither mapping. No variant should be selected arbitrarily.
- **2022–2025 multi-year comparison:** Across 28 sampled real-data windows, early/mid-July windows aligned with `America/New_York` (11,096/11,096 and 10,290/10,290 comparable rows), while fixed EST aligned in pre-autumn-DST and post-spring-DST windows (17,056/17,056 and 15,939/15,939). The competing mapping matched only 384/17,236 and 312/15,939 in those latter windows, respectively.
- **Duplicates and coverage:** Annual archives for 2022, 2023 and 2025 contain 60 groups per year of identical duplicate timestamp rows (no OHLC conflicts); 2024 has no such duplicates. The 2026 monthly archives separately contain conflicting variants. Several reference windows have incomplete Dukascopy overlap.

The first-party specification is strong evidence of the *declared* timezone policy. It does **not** explain why some historical windows empirically align with a daylight-saving offset, nor does it establish whether archive-generation logic, revisions, source semantics or historical processing changed over time. The incomplete overlap also limits what can be inferred from individual windows.

## 3. Contract and research controls

This note does not modify or supersede the machine-enforced source contract:

- HistData status remains `HOLD`.
- `approved_for_research` remains `false`.
- `effective_timestamp_timezone` remains `null`.
- No fixed-EST or daylight-saving conversion is newly enabled in ingestion or normalization code.
- Conflicting duplicate variants remain preserved; no arbitrary winner is selected.
- No HistData-derived strategy performance result is admissible while the source contract is on HOLD.

The existing Dukascopy route remains a separate `DIAGNOSTIC_ONLY` source path. It is not official G13 OOS evidence and does not approve HistData.

## 4. Evidence needed to resolve the discrepancy

Before changing the contract, the project still needs:

1. Written first-party clarification from HistData on whether the fixed-EST/no-DST statement applied to the exact 2022–2026 EURUSD M1 archives under review, and whether historical archives were regenerated or revised.
2. Archive-level provenance (original archive bytes and checksums, retrieval dates, format, and any available revision metadata) for the discrepant months and duplicate variants.
3. Repeated cross-feed comparisons using only independently confirmed, complete UTC reference windows, including windows surrounding US spring and autumn DST transitions.
4. A deterministic conversion and duplicate-handling rule that explains every retained window and variant without choosing rows to maximize alignment.

**Until all of those conditions are met, the correct machine state remains HOLD.** The official documentation narrows the question to a concrete discrepancy; it does not resolve it.
