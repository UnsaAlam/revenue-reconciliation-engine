"""CLI entry points. Thin: parse args, call services, print."""
import argparse
from decimal import Decimal

from app import config, datagen, ingest, matcher, revenue
from app.db import connect, init_schema


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    return {"generate": _generate, "reconcile": _reconcile}[args.command](args) or 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="app.cli", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    g = sub.add_parser("generate", help="generate + ingest sample CSVs")
    g.add_argument("--seed", type=int, default=None)
    sub.add_parser("reconcile", help="run matching, write output CSVs, print summary")
    return p


def _generate(args) -> None:
    orders_csv, charges_csv = datagen.generate(config.DATA_DIR, seed=args.seed)
    conn = connect(config.DB_PATH)
    init_schema(conn)  # idempotent (IF NOT EXISTS)
    n_orders = ingest.ingest_orders(conn, orders_csv)
    n_charges = ingest.ingest_charges(conn, charges_csv)
    conn.close()
    print(f"ingested {n_orders} orders, {n_charges} charges")


def _reconcile(args) -> int:
    conn = connect(config.DB_PATH)
    init_schema(conn)  # idempotent: reconcile on a never-generated DB gets a clean error
    n_orders = conn.execute("SELECT COUNT(*) c FROM platform_orders").fetchone()["c"]
    if n_orders == 0:
        # a run over an empty DB is a mistake (no generate yet), not a 0-revenue result
        print("no orders ingested - run 'generate' first")
        return 1
    run_id = matcher.create_run(conn)
    result = matcher.run_match(conn, run_id)
    summary = revenue.build_outputs(conn, run_id, config.OUTPUT_DIR)
    dollars = (Decimal(summary["total_net_revenue_usd_cents"]) / 100).quantize(
        Decimal("0.01"))
    print(f"run {run_id}: matched {result['matched']}, "
          f"exceptions {result['exceptions']}, "
          f"net revenue ${dollars} USD")


if __name__ == "__main__":
    raise SystemExit(main())