# yubi-challenge — Problem 1: High-Precision Bond Pricing Engine

A deterministic, high-throughput fixed-income pricing engine: term-sheet conventions,
day counts, business-day calendars, cash-flow schedules (stubs, amortisation,
step-ups, record dates), price ⇄ yield, risk, curve bootstrapping, Z-spreads, and
primary-issue **price elasticity of demand** (book-build clearing + demand-curve fit).

Pure Python 3.12 + NumPy. No other runtime dependency.

## One-command run

```bash
docker build -t yubi-bond-engine . && docker run --rm yubi-bond-engine
```

(or `make run`). The build installs hash-pinned dependencies, **runs the full test suite
(the image does not build if any invariant fails)**, then the container runs the
end-to-end pipeline on `data/sample` and a 20,000-bond out-of-sample benchmark,
printing the report. Typical time: well under 3 minutes (≈1 min on a GitHub Actions runner).

### Web dashboard

```bash
docker build -t yubi-bond-engine . && docker run --rm -p 8080:8080 yubi-bond-engine serve --host 0.0.0.0
```

(or `make ui`), then open **http://localhost:8080**. Without Docker:
`PYTHONPATH=src python -m bondengine serve` (Windows: `$env:PYTHONPATH="src"; python -m bondengine serve`).

| tab | what it shows |
|---|---|
| Overview | headline numbers, bootstrapped zero curve, execution flow, runtime self-checks |
| Market data | every rejected tick with its reason, accepted quotes, curve repricing errors |
| Portfolio | sortable analytics for every priced bond (click a row to open it in the pricer), Z-spread chart |
| New issue | order book vs fitted constant-elasticity demand curve, cut-off and green-shoe, pro-rata allocation per bid |
| Pricer | any term sheet (presets or edited JSON): price ⇄ yield, risk, price/yield curve, discounted cash-flow schedule |
| Benchmark | runs the throughput / latency / parity benchmark on demand |

The UI is plain HTML/CSS/JS with hand-drawn SVG charts, served by the engine's stdlib HTTP
server: no Node build, no CDN, nothing extra to pin, works offline. All numbers come from the
same engine calls as the CLI.

Without Docker (Python 3.12):

```bash
python -m venv .venv && .venv/bin/pip install --require-hashes --no-deps -r requirements.lock   # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python -m bondengine run --data data/sample --out out                  # Windows: $env:PYTHONPATH="src"
```

Other commands:

| command | what it does |
|---|---|
| `python -m bondengine run --data DIR --out OUT [--bench-size N]` | full pipeline, writes `OUT/report.json` + `OUT/report.md`; exits non-zero if a runtime self-check fails |
| `python -m bondengine price --bond bond.json --settle 2026-12-07 --clean 101.25` (or `--yield 7.1`) | one bond: yield, clean/dirty/accrued, Macaulay/modified duration, convexity, DV01, yield elasticity |
| `python -m bondengine bench --size 50000` | throughput / latency / parity benchmark |
| `python -m bondengine serve --data DIR --port 8080` | web dashboard + JSON API: `GET /api/report`, `POST /api/price`, `POST /api/yield`, `POST /api/bench`, compact `POST /price` / `POST /yield`, `GET /health` |
| `python scripts/make_sample_data.py` | regenerate the seeded sample quotes and bids |

## Architecture and execution flow

```
 term_sheets.json ─► Bond (frozen, validated)          quotes.csv ─► marketdata.validate_quotes
                        │                                             (unknown / stale / future / crossed /
                        ▼                                              non-finite / wide / implausible / dup)
   calendars + schedule.generate_schedule                                     │ accepted mids
   (anchor-based dates, stubs, EOM, BDC)                                       ▼
                        │                               ┌──── curve.bootstrap (benchmarks) ──► ZeroCurve
                        ▼                               │                                       │
   cashflows.cashflows  (exact Fractions)               │                                       ▼
                        │                               │                       z_spread / curve price
                        ▼                               │
   cashflows.compile_flows(bond, settle)  ──────────────┤   memoised; amounts + discount exponents,
                        │                               │   exact AND float64 mirrors
            ┌───────────┴─────────────┐                 │
            ▼                         ▼                 ▼
   pricing (scalar, fsum)     fast (NumPy, ragged CSR batch)        reference (Decimal, 50 digits)
   price/yield/risk           price/yield/risk for N bonds          test oracle only
            │                         │
            └──────► pipeline.run_pipeline ◄── demand (book clearing, elasticity fit) ◄── bids.csv
                                │
                    ┌───────────┴────────────┐
                    ▼                        ▼
   out/report.json, out/report.md     server (stdlib HTTP) ─► web dashboard
         (+ self-checks)                 /api/report, /api/price, /api/yield, /api/bench
```

1. **Ingest & validate**: term sheets are parsed into immutable `Bond` objects; numbers are
   parsed as exact decimals (floats are rejected). Quotes are screened; each bad tick is
   rejected with a reason, never silently priced.
2. **Compile**: `(bond, settlement)` → exact cash flows and street-convention discount
   exponents, memoised. This is the calendar-heavy step; it can be sharded across processes
   (`fast.compile_batch(..., workers=N)`), bit-identical to the serial path.
3. **Price**: scalar engine for single-bond requests; vectorised kernel for universes
   (no Python loop over bonds or cash flows).
4. **Curve**: bootstrap a zero curve (log-linear discount factors) from the sovereign
   benchmarks; Z-spread every credit bond.
5. **New issue**: clear the electronic book (cut-off yield, pro-rata or time priority, whole
   lots), fit the constant-elasticity demand curve, and solve the yield needed for the green-shoe.

## Supported conventions

* **Day counts**: ACT/360, ACT/365F, ACT/ACT ISDA, ACT/ACT ICMA (with notional periods
  for short and long stubs), 30/360 Bond Basis, 30/360 US (SIA Feb rules), 30E/360.
* **Calendars**: weekends + rule-based fixed holidays (India: 26 Jan, 1 May, 15 Aug, 2 Oct,
  25 Dec) + dated holidays from data (`holidays.json`: the sample dates are illustrative).
  Following / Modified Following / Preceding / Modified Preceding / Unadjusted.
* **Schedules**: frequencies 1, 2, 3, 4, 6, 12 and zero-coupon; backward from maturity
  (short or long first stub) or forward from an explicit first coupon (short final stub);
  end-of-month rule; unadjusted accrual, adjusted payment.
* **Term sheets**: staggered redemptions (exact 100% check), step-up coupons,
  ex-coupon / record-date windows (negative accrued), settlement lag, compounding override.
* **Yield**: street convention, compounding at coupon frequency, fractional first period
  measured ACT/ACT-ICMA against its notional period. Prices are per 100 of outstanding face.

## Tests (`tests/`, 142 tests incl. property-based)

Property tests use Hypothesis over a generator that covers every convention above
(derandomised: every machine checks the same cases; `HYPOTHESIS_EXAMPLES=1000` for stress).
Core invariants:

* principal repaid == face **exactly** (rational arithmetic); accrued ∈ [0, coupon]
  (or [−coupon, 0] inside a record-date window); every compiled flow is strictly in the future
* par bond on a coupon date prices at exactly 100; textbook / closed-form values for annuities and zeros
* price ⇄ yield round trip to < 1e-11; price strictly decreasing and convex in yield
* duration / convexity agree with finite differences; dirty = clean + accrued
* **numerical parity**: float engine vs 50-digit Decimal reference < 1e-13 relative;
  NumPy batch vs scalar < 1e-13
* **determinism**: a bond's batch price is bit-identical under any permutation or
  sub-selection of the batch, across threads, and with serial vs multi-process compilation
* bootstrapped curve recovers a random arbitrage-free generating curve and reprices its
  instruments; arbitrage-inconsistent quotes are refused
* book clearing never over-allocates, fills inside the cut-off, zero outside, whole lots,
  within one lot of exact pro-rata, independent of bid order
* every class of bad market-data tick is rejected with its reason
* dashboard API: every term sheet prices, cash-flow PVs sum to the dirty price, bad input is a 400 (never a 500)

## Repository layout

```
src/bondengine/   daycount, calendars, schedule, bond, cashflows, pricing, fast, reference,
                  curve, marketdata, demand, generator, benchmark, pipeline, cli, server
src/bondengine/web/  dashboard (index.html, app.js, style.css; no third-party code)
tests/            unit, edge-case and property/invariant suites
data/sample/      term sheets, quotes (with deliberate bad ticks), bids, config, holidays
scripts/          seeded sample-data generator
Dockerfile        digest-pinned base image, hash-pinned deps, tests gate the build
requirements.lock pip-compile --generate-hashes output (pyproject.toml pins direct deps)
```

See `SUBMISSION.md` for the design write-up and benchmarks.
