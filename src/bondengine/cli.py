"""Command-line interface.

    python -m bondengine run   --data data/sample --out out [--bench-size 20000]
    python -m bondengine price --bond bond.json --settle 2026-12-07 (--yield 7.1 | --clean 101.25)
    python -m bondengine bench --size 50000
    python -m bondengine serve --data data/sample --port 8080   (web dashboard)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .bond import Bond, parse_date
from .benchmark import run_benchmark
from .pipeline import run_pipeline
from .pricing import analytics, yield_from_price


def _render_markdown(report: dict) -> str:
    lines = [
        "# Bond Pricing Engine - run report",
        "",
        f"Trade date **{report['trade_date']}**, settlement **{report['settlement_date']}**.",
        "",
        "## Market data validation",
        "",
        f"{report['market_data']['accepted']} quotes accepted of {report['market_data']['rows']} rows.",
        "",
        "| row | id | reason |",
        "|---|---|---|",
    ]
    lines += [f"| {r['row']} | {r['id']} | {r['reason']} |" for r in report["market_data"]["rejected"]]
    lines += ["", "## Bootstrapped zero curve (continuous compounding)", "", "| t (y) | zero % |", "|---:|---:|"]
    lines += [f"| {n['t_years']:.4f} | {n['zero_cc_pct']:.4f} |" for n in report["curve"]["nodes"]]
    lines += ["", f"Max |repricing error| of curve instruments: {report['curve']['max_abs_repricing_error']:.2e}", ""]
    lines += [
        "## Priced bonds (per 100 outstanding face)",
        "",
        "| id | role | DC | f | clean | accrued | dirty | YTM % | ModDur | Convexity | DV01 | Z-spr bp |",
        "|---|---|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for b in report["bonds"]:
        lines.append(
            f"| {b['bond_id']} | {b['role']} | {b['day_count']} | {b['frequency']} | {b['clean']:.4f} | "
            f"{b['accrued']:.6f} | {b['dirty']:.4f} | {b['yield'] * 100:.4f} | {b['modified']:.4f} | "
            f"{b['convexity']:.3f} | {b['dv01']:.5f} | {b['z_spread_bps']:.2f} |"
        )
    ni = report["new_issue"]
    lines += [
        "",
        "## New issue book-build and price elasticity of demand",
        "",
        f"- Issue size {ni['size']:,} vs demand {ni['total_demand']:,} ({ni['subscription_x']}x)",
        f"- Cut-off yield / coupon: **{ni['cutoff_yield_pct']}%**, allocated {ni['allocated']:,}",
        f"- Demand elasticity eps = {ni['elasticity']['epsilon']} (se {ni['elasticity']['stderr']}, "
        f"R^2 {ni['elasticity']['r2']}): {ni['elasticity']['interpretation']}",
        f"- Yield needed to absorb green-shoe size {ni['greenshoe']['size']:,.0f}: "
        f"{ni['greenshoe']['yield_to_clear_pct']}%",
    ]
    if "benchmark" in report:
        bm = report["benchmark"]
        lines += [
            "",
            "## Benchmark (seeded out-of-sample universe)",
            "",
            "```json",
            json.dumps(bm, indent=2),
            "```",
        ]
    return "\n".join(lines) + "\n"


def cmd_run(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    report = run_pipeline(Path(args.data))
    if args.bench_size > 0:
        report["benchmark"] = run_benchmark(args.bench_size)
    report["wall_seconds"] = round(time.perf_counter() - t0, 3)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2, default=str))
    md = _render_markdown(report)
    (out / "report.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"Reports written to {out.resolve()} in {report['wall_seconds']}s")
    # Runtime self-checks: the run fails loudly rather than emitting bad numbers.
    failures = []
    if report["curve"]["max_abs_repricing_error"] > 1e-8:
        failures.append("curve does not reprice its instruments")
    ni = report["new_issue"]
    if ni["allocated"] > ni["size"]:
        failures.append("book over-allocated")
    for b in report["bonds"]:
        if abs(b["dirty"] - b["clean"] - b["accrued"]) > 1e-9:
            failures.append(f"{b['bond_id']}: dirty != clean + accrued")
    if "benchmark" in report:
        bm = report["benchmark"]
        if bm["batch_yield_solve"]["max_roundtrip_yield_error"] > 1e-10:
            failures.append("yield round-trip error too large")
        if bm["parity"]["max_rel_diff_scalar_vs_decimal50"] > 1e-12:
            failures.append("float engine diverges from Decimal reference")
        if not bm["compile_parallel"]["bit_identical_to_serial"]:
            failures.append("parallel compile differs from serial")
    for f in failures:
        print(f"SELF-CHECK FAILED: {f}", file=sys.stderr)
    return 1 if failures else 0


def cmd_price(args: argparse.Namespace) -> int:
    bond = Bond.from_dict(json.loads(Path(args.bond).read_text()))
    settle = parse_date(args.settle)
    if (args.yld is None) == (args.clean is None):
        print("give exactly one of --yield or --clean", file=sys.stderr)
        return 2
    y = args.yld / 100 if args.yld is not None else yield_from_price(bond, settle, args.clean)
    print(json.dumps(analytics(bond, settle, y).as_dict(), indent=2))
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    print(json.dumps(run_benchmark(args.size, seed=args.seed), indent=2))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    serve(args.host, args.port, args.data)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bondengine", description="High-precision bond pricing engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="end-to-end run on a data directory")
    r.add_argument("--data", default="data/sample")
    r.add_argument("--out", default="out")
    r.add_argument("--bench-size", type=int, default=20000)
    r.set_defaults(fn=cmd_run)
    p = sub.add_parser("price", help="price one bond from a term-sheet JSON")
    p.add_argument("--bond", required=True)
    p.add_argument("--settle", required=True)
    p.add_argument("--yield", dest="yld", type=float, help="yield in percent")
    p.add_argument("--clean", type=float, help="clean price per 100")
    p.set_defaults(fn=cmd_price)
    b = sub.add_parser("bench", help="throughput benchmark")
    b.add_argument("--size", type=int, default=50000)
    b.add_argument("--seed", type=int, default=7)
    b.set_defaults(fn=cmd_bench)
    s = sub.add_parser("serve", help="web dashboard + JSON HTTP API")
    s.add_argument("--data", default="data/sample")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.set_defaults(fn=cmd_serve)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
