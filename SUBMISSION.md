**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine  
**Candidate Name:** Dhruv Deepak  
**Institution & Roll Identifier:** VIT | 23BCE9187  
**GitHub Repository Link:** https://github.com/dhruv-deepak/yubi-challenge-dhruv-deepak  
**Target Commit Hash:** `badc5425697222295591c814033eb163c99fab3b` (code freeze)

## 1. Problem Definition
Price fixed-rate bonds deterministically and fast: parse term sheets (day count, calendar, stubs, amortisation, step-ups, record dates), generate cash flows, convert price ⇄ yield, compute risk, value against a market-data curve, and quantify how primary demand responds to price.

## 2. Solution Approach with use case
A desk prices an Indian NCD book on a T+1 Friday trade:
1. Term sheets load as immutable, validated `Bond`s; amounts are exact decimals (floats rejected).
2. Quotes are screened; bad ticks (stale, crossed, NaN, fat-finger, future-dated, duplicate) are rejected with reasons.
3. A sovereign zero curve is bootstrapped; each bond gets yield, accrued, duration, convexity, DV01, Z-spread.
4. A new issue's book is cleared (cut-off yield, pro-rata whole lots); a demand curve is fitted and the green-shoe yield solved.

Trade-off: exact `Fraction` arithmetic for cash flows/accrual (auditable to the paisa), float64 for discounting (speed); a 50-digit Decimal oracle bounds the error.

## 3. User Interface
CLI (`run`, `price`, `bench`), JSON HTTP API (`/price`, `/yield`), Markdown/JSON reports; no GUI (system consumers).

## 4. System Architecture & Technical Approach
* Dirty price `P(y)=Σ aᵢ(1+y/m)^(−eᵢ)`, `eᵢ` = street-convention time in compounding periods (current period ACT/ACT-ICMA against its notional period).
* **Compile/kernel split**: `(bond, settle)` → memoised flows (calendar-heavy, Python, process-parallel); then a pure NumPy kernel over a **ragged CSR layout** (no padding to the longest schedule; `np.bincount` accumulation, so results are bit-identical regardless of batch composition).
* **Yield solver in log space**: `h(L)=ln P−ln P*`, `L=ln(1+y/m)`. `h` is convex (log-sum-exp) with slope in `[−e_max,−e_min]`, so one evaluation brackets the root and Newton from the left converges monotonically; no overflow, no singularity at `y=−m`.
* Curve: log-linear discount factors (piecewise-flat forwards), bisection bootstrap; Z-spread by safeguarded Newton.
* Demand: integer-lot clearing; `ln Q = a + ε ln P` OLS fit with standard error.

## 5. Invariants, Concurrency & Edge Conditions
Property-tested (Hypothesis over every convention):
* principal sum == face exactly; accrued within [0, coupon] (negative inside record date)
* par bond prices 100 on coupon dates; round trip < 1e-11; price decreasing and convex
* float vs Decimal-50 parity < 1e-13; batch vs scalar < 1e-13
* bit-identical results under permutation, sub-batching, threads, serial vs multi-process compile
* curve recovers a random arbitrage-free generating curve; arbitrage quotes refused
* book never over-allocated, whole lots, order-independent

Edge cases: settlement on issue/coupon date/maturity−1, record-date windows, Feb-29/EOM, stubs, yields −190% to 10⁶%, NaN/∞/zero. Frozen objects and pure kernels make concurrency lock-free.

## 6. Empirical Benchmarks
Environment: i7-12650H, Windows 11, Python 3.12.10, NumPy 2.1.3, single-threaded kernels; seeded out-of-sample universe of 50,000 random bonds (2.87M cash flows).

| stage | result |
|---|---|
| batch dirty price | 828k bonds/s (47.6M flows/s) |
| batch yield solve | 64k bonds/s, max round-trip error 1.7e-13 |
| batch full risk | 556k bonds/s |
| compile, cold (serial / 8 processes) | 1.7k / 6.1k bonds/s |
| scalar price / yield p50 (p99) | 7 µs (37) / 69 µs (614) |
| parity vs Decimal-50 | 4.8e-16 max relative |

Sample run: curve reprices instruments to 2.4e-13; 7/7 bad ticks caught. Docker one-command build+tests+run: 48 s on a GitHub Actions runner.

## 7. Trade-Off Analysis & Scalability Limits
* Exactness vs speed: Fractions cost ~0.6 ms/bond at compile; repricing never recompiles.
* Ragged CSR vs dense: no padding; costs a gather per evaluation.
* Scope: FRNs and callables (OAS) excluded; the compile/kernel split extends to them.

At 10× (500k bonds): compile is the bottleneck (~5 min serial). Remediation: compile once per bond per day in a worker pool, persisting flows keyed by `(bond, settle)`; kernels are memory-bandwidth bound, so shard bonds across cores/nodes (bit-identical under sharding) or port to Numba/GPU.

## 8. AI Assistance Audit Log
Tool: Claude Code (Claude Opus 5.5) for design, code and tests; output reviewed and test-verified.

Flaws caught:
1. **Sub-ulp Newton step**: generated solver checked the bracket before step size; a step below one ulp equalled the bracket edge, was "rejected", and fell back to ~45 bisections. Found by per-iteration tracing (54 → 15 kernel passes).
2. **Price-space Newton**: Hypothesis found a 29y monthly bond at −1.56% needing >200 iterations (Newton on an exponential far from the root makes linear progress). Reformulated in log space.
3. **Tolerance below float resolution**: a 1e-16 tolerance on `L≈1` is below one ulp, so 653/45k stress solves never converged. Made tolerance ulp-aware; regression tests added.
4. Quote staleness was measured from settlement, not trade date, rejecting a valid T−1 quote.
5. **Benchmark artefact**: on Linux, forked workers inherited the parent's warm compile cache, reporting 44k bonds/s. Each timing now starts cold.
