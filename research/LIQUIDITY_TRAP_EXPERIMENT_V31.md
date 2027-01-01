# ForexAI v31 — Liquidity Sweep, Stop-Run and Failed-Breakout Research

**Status:** isolated experimental research module; not a promoted strategy.  
**Instrument/timeframe:** EURUSD M5.  
**Data:** real HistData M5, mandatory SHA-256 manifest.  
**Window:** 2022–2024 discovery; 2025 validation; 2026+ strictly held out.

## 1. What the evidence supports — and what it does not

The phrase *stop hunt* is often used as if a trader can identify an institution deliberately moving price to trigger retail stops. OHLC candles do not reveal intent, and a single retail FX feed does not expose the global stop book. ForexAI therefore treats a “liquidity sweep” as a **price-action proxy**: price trades through a pre-defined reference level and either reclaims it, fails to hold a breakout, or accelerates beyond it.

There is empirical support for the underlying market mechanism. Carol Osler's New York Fed research reports that FX stop-loss orders were clustered around predictable levels, often round numbers, and that reaching those levels was associated with unusually rapid moves and stop-loss cascades. The effects were statistically clearer over hours than over days. This supports testing both reversal-after-reclaim and continuation-after-breakout hypotheses; it does not establish that every wick beyond a high/low is a stop hunt. [New York Fed Staff Report 150](https://www.newyorkfed.org/research/staff_reports/sr150) · [New York Fed Staff Report 125](https://www.newyorkfed.org/research/staff_reports/sr125)

The 2025 BIS review describes spot FX as decentralised and fragmented, with substantial customer trading internalised in dealer liquidity pools. No single chart or venue should therefore be treated as a complete view of FX liquidity. [BIS, FX trade execution landscape through the 2025 Triennial Survey](https://www.bis.org/publications/qr-202512/fx-trade-execution-landscape-through-prism-2025-bis-triennial-survey)

A high-frequency study of FX spot limit-order submissions documents short-term liquidity withdrawal and a possible “liquidity illusion” in electronic FX venues. This is a reason to stress-test execution costs and not assume visible liquidity is always firm. [Stenfors & Susai, 2019](https://doi.org/10.1016/j.intfin.2018.11.010)

**Important distinction:** a stop order becoming executable after its trigger is normal order mechanics. Spoofing/layering is different: it concerns non-genuine orders entered to mislead other participants and then cancelled. A price sweep alone is not evidence of spoofing or manipulation. [CME stop-order mechanics](https://www.cmegroup.com/education/courses/things-to-know-before-trading-cme-futures/futures-order-types) · [SEC description of layering/spoofing](https://www.sec.gov/newsroom/press-releases/2014-67)

## 2. Experimental setup families

| Family | Rule under test | Intended behaviour |
|---|---|---|
| `sweep_reclaim` | Wick trades beyond a reference pool by an ATR-scaled amount, then the same closed candle closes back inside with a rejection wick | Reversal after a failed liquidity probe |
| `sweep_mss` | A sweep/reclaim occurs, then one of the next six closed M5 bars (bars +1 through +6; bar +7 is excluded) closes beyond the prior three-bar micro-structure in the reversal direction | Reversal only after a short-term structure shift |
| `failed_breakout` | A candle closes outside the saved level, but one of the next six closed bars (bars +1 through +6; bar +7 is excluded) closes back through that original level | Failed breakout / bull-trap or bear-trap fade |
| `breakout_continuation` | A closed candle breaks the reference pool with ATR-sized range, directional body and close near its extreme | Momentum continuation / stop-run cascade hypothesis |

## 3. Reference liquidity-pool proxies

- `rolling_24` and `rolling_48`: highest high / lowest low of the preceding 24 or 48 M5 candles, excluding the signal candle.
- `prior_ny_session`: previous completed 17:00–17:00 New York session high/low, with New York DST applied.
- `asia_utc_00_07`: fixed UTC 00:00–07:00 range, made available only from 07:00 UTC onward. This is an explicit UTC convention, not a universal session boundary.
- `equal_swing_96`: the latest confirmed swing point must have at least one earlier confirmed swing within a two-pip band in the preceding 96 bars. Pivot confirmation is delayed to avoid look-ahead.
- `round_50pip`: nearest strictly-above and strictly-below levels on a 0.0050 EURUSD price grid (a 50-pip grid). This is an empirical hypothesis motivated by round-number clustering, not a measured stop map.

## 4. Backtest contract

- 384 pre-declared combinations; no OOS-based parameter search.
- Signal is calculated only after the M5 candle closes; entry is the next M5 open.
- Stops are based on the swept extreme or saved break level plus an ATR buffer; trades with implausibly small or large stop distance are skipped.
- A single position at a time; maximum holding period is 24 or 48 M5 bars.
- HistData bar OHLC is Bid-only; Ask and tick-level spread are unavailable in M1 bars. The simulator therefore applies an explicit full Bid/Ask spread assumption: long entry = next Bid open + spread + slippage; short entry = next Bid open − slippage; long exit = Bid − slippage; short exit = Bid + spread + slippage. Short stop/target triggers are evaluated against synthetic Ask OHLC (Bid + assumed spread). This charges one full spread per round trip, not once on each side, while applying adverse slippage on each fill. Base assumptions: 0.5-pip full spread + 0.2-pip slippage per fill (0.9-pip round trip); stress: 0.8 + 0.4 (1.6-pip round trip). Slippage is conservatively applied to target fills too.
- If stop and target are both crossed in the same candle, stop is assumed first. Gaps through a stop are filled at the worse opening price.
- Position risk is fixed at 0.5% of equity per trade for the research accounting model.
- Candidate gates require at least 100 trades per year, PF at least 1.05, positive expectancy and total R, and drawdown no higher than 35% in each of 2022–2024. The stress-cost variant must also remain positive with PF at least 1.0 and drawdown no higher than 40%.
- A finalist is evaluated once on 2025 using fixed parameters. Validation requires PF at least 1.10, at least 100 trades, positive expectancy/return and drawdown no higher than 35%; stress costs must also remain positive.
- The engine records the full number passing the discovery gates as `pre_oos_qualified_count`, caps the actual validation shortlist at 50 in `pre_oos_shortlist_count`, and evaluates those fixed candidates once on 2025. The report sets `pre_oos_shortlisting_performed = true`, while `final_champion_selected = false`, `promotion_performed = false`, `selection_performed = false`, and `champion = null`. Here `selection_performed` means final champion selection only; it does not mean that no pre-OOS shortlist exists. Passing this screen is not Promotion and does not authorise EA generation.

## 5. Fail-closed controls

The main-branch workflow is autonomous but gated: after merge, a relevant push to `main` starts a short bootstrap job. It looks for an official G13 OOS Watchdog run on that exact SHA; if one is already queued/running, it leaves it alone. If no run appears after a 60-second grace period, it dispatches the official Watchdog once using a narrowly scoped `actions: write` token. The G13 Watchdog itself dispatches v31 only after the entire official chain—including Demo Readiness—has succeeded, passing the exact main SHA and its own run ID as required inputs. v31 verifies the Watchdog name, workflow path, branch, run status, conclusion, run ID and SHA, and checks that `main` is still that SHA before and after HistData ingestion. If any official G13 gate fails or `main` moves, no research data is downloaded and no experiment is run. There is no long-lived polling runner; the two workflows communicate through explicit `workflow_dispatch` events. A manual v31 dispatch must supply the same exact-SHA G13 evidence and passes identical validation. The workflow also stores complete HistData source ZIPs in a versioned cache from an always-run, best-effort save step; cache-save failures do not override the research result, and later runs can restore prior archives.

The workflow requires a HistData EURUSD M5 manifest with `quality_status=PASS`, source and data hashes, and exact byte-level SHA-256 verification. It also runs the strict New York session M5 completeness validator. Missing expected session bars are not filled or synthesised; if the dataset cannot demonstrate complete session coverage, the experiment stops and reports the data-quality blocker. Public holidays are not silently excused in this version, so some full-range runs may stop pending a separately sourced calendar policy.

2026 is not ingested into the strategy evaluator. No synthetic bars, inferred order-book levels, live orders, demo trades or EA permissions are enabled.

## 6. Known limitations / follow-on experiments

1. HistData M5 volume is tick activity, not consolidated traded volume. The current variants do not interpret it as global volume or dealer flow.
2. The research uses candle bars, not full depth/order-book data. Actual stop placement and order intent remain unobservable.
3. A 50-pip grid and fixed UTC Asia window are deliberately labelled hypotheses. They should be retained only if they survive 2025 validation and independent later testing.
4. FVG/OB filters are not included in this first experiment because their definitions vary materially across discretionary trading sources. A future module can preregister exact geometric definitions and test whether they add incremental value beyond sweep + structure confirmation.
5. The 384-candidate search creates multiple-testing risk. A later Promotion proposal must include a fresh holdout, parameter-stability checks, cost sensitivity, and an independent parity audit; the best historical candidate must not be selected merely because it tops this screen.

HistData's official specification states that bar-based OHLC prices are based on tick Bid, Ask is included only in Tick Generic ASCII, and timestamps are fixed EST without DST. The ingest parser and execution model now explicitly follow those source conventions. [HistData FAQ](https://www.histdata.com/f-a-q/).

**No profitability result is asserted until the real-data workflow has actually completed.**


## 6. Mandatory HistData source-contract approval gate

**Current data status: HOLD — v31 market-data ingestion is blocked.** A six-window real-data audit compared original HistData archives with UTC Dukascopy candles across winter, both sides of the spring DST change, summer, and both sides of the autumn DST change. Fixed EST aligned in January, March 2–5, March 9–12, October 26–29, and November 2–5. The July 1–4 window is an isolated anomaly: fixed EST yielded only 69/3,820 matched timestamps within 0.5 pip, while America/New_York yielded 3,880/3,880. The other DST-period windows (post-spring and pre-autumn) matched fixed EST, not New York DST. This is therefore **not evidence of a consistent DST-aware HistData policy**; it is an unresolved July cross-feed alignment anomaly.

The full monthly archives additionally contain eight conflicting duplicate timestamp groups / sixteen source rows across July (4 groups/8 rows), October (2/4) and November (2/4). All variants remain preserved and quarantined. These empirical observations neither supersede the published fixed-EST/no-DST source specification nor authorize a silent timezone change or arbitrary duplicate-row selection.

The repository now stores the explicit status in `research/real_data/HISTDATA_TIMEZONE_CONTRACT_STATUS.json`. The v31 workflow must call `research.real_data.source_contract` before ingesting any HistData bars. Unless the source contract is explicitly marked `VERIFIED`, approved for research, scoped to EURUSD M1/M5, and accompanied by a timezone plus verification evidence, the workflow exits with `REAL_DATA_SOURCE_CONTRACT_HOLD` and preserves the status artifact. Unit tests cover the HOLD, missing evidence and approved states.

This gate is not a relaxation or replacement of the OHLCV quality validator. Both source-contract verification and the existing strict real-data validation must pass before any candidate statistics can be produced. A structurally PASS manifest alone is insufficient to establish correct UTC alignment.

## 7. Separate Dukascopy diagnostic route — 2027-01-01

The HistData-backed v31 workflow remains blocked by the unresolved HistData source-contract HOLD. That gate is not changed by this diagnostic route.

A separate, exact-main push workflow may consume real Dukascopy EURUSD BID M1, validate its UTC timestamps and complete session bars, and deterministically resample complete M1 groups into M5. It then runs the same four v31 setup families and the same 384 predeclared combinations using the existing BID-side execution model and fixed base/stress costs.

This route is explicitly **DIAGNOSTIC_ONLY**:
- it is not official G13 OOS evidence and does not resolve or override HistData HOLD;
- it uses 2022–2024 for discovery and 2025 for fixed-candidate validation;
- 2026 is not loaded or evaluated;
- M1 parent bytes, M1 manifest, M5 data and M5 manifest are bound by SHA-256 in a diagnostic bundle;
- per-family accounting reports the 96 predeclared combinations for each of the four setup families, pre-OOS qualification counts, validation shortlist counts and validation pass counts;
- no Champion is selected, no Promotion is performed, and EA/demo/live permissions remain false.

The workflow waits for the exact-SHA official G13 Watchdog and any exact-SHA OOS run to become terminal before ingesting data. It rechecks that main has not moved before and after the study. A successful diagnostic can show comparative research evidence, but cannot authorize production use.
