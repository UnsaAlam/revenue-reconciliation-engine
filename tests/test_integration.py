"""Integration smoke: the real end-to-end flow — datagen -> ingest -> run -> match.

This is the seam where the Day-1 "settled vs succeeded" bug lived: vocabulary and
formats must agree across module boundaries. If any two modules drift, this fails.
"""
import json

from app import ingest
from app.datagen import generate
from app.db import connect, init_schema
from app.matcher import create_run, run_match


def test_full_pipeline_seed_42(conn, tmp_path):
    orders_csv, charges_csv = generate(tmp_path / "data", seed=42)
    assert ingest.ingest_orders(conn, orders_csv) > 0
    assert ingest.ingest_charges(conn, charges_csv) > 0

    run_id = create_run(conn)
    result = run_match(conn, run_id)

    total_orders = conn.execute(
        "SELECT COUNT(*) c FROM platform_orders").fetchone()["c"]
    order_side = conn.execute(
        "SELECT COUNT(*) c FROM exceptions WHERE run_id=? AND side='order'",
        (run_id,)).fetchone()["c"]
    # every order is either matched or in the review queue — nothing silently dropped
    assert result["matched"] + order_side == total_orders

    # every persisted match carries a full scoring vector within [0, 1]
    for m in conn.execute("SELECT * FROM matches WHERE run_id=?", (run_id,)):
        for col in ("email_score", "time_score", "amount_score", "score"):
            assert 0.0 <= m[col] <= 1.0, f"{col}={m[col]} out of range"

    # every persisted reference actually exists (FKs on, so IntegrityError if not)
    run = conn.execute(
        "SELECT * FROM reconciliation_runs WHERE id=?", (run_id,)).fetchone()
    assert run["matched_count"] == result["matched"]
    assert run["exceptions_count"] == result["exceptions"]
    # the snapshot records the thresholds that actually produced this run
    assert json.loads(run["params_json"])["AUTO_MATCH_THRESHOLD"] == 0.75

    # a second run on the same raw data reproduces the first run exactly
    run_id2 = create_run(conn)
    assert run_match(conn, run_id2) == result