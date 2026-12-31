"""FastAPI routes. Thin: every handler is one service call."""
import json

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from app import config, datagen, ingest, matcher, revenue
from app.auth import CHALLENGE, check_basic_header
from app.db import connect, init_schema


def create_app(db_path: str) -> FastAPI:
    app = FastAPI(title="Revenue Reconciliation Engine")
    app.state.conn = connect(db_path)
    init_schema(app.state.conn)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        if not check_basic_header(request.headers.get("authorization", "")):
            return Response("Login required", status_code=401, headers=CHALLENGE)
        return await call_next(request)
    # ponytail: one connection for the app's lifetime; a pool if concurrency matters

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/docs")

    @app.post("/generate", status_code=201)
    def generate_sample_data(seed: int | None = None):
        orders_csv, charges_csv = datagen.generate(config.DATA_DIR, seed=seed)
        return {"orders": ingest.ingest_orders(app.state.conn, orders_csv),
                "charges": ingest.ingest_charges(app.state.conn, charges_csv)}

    @app.post("/runs", status_code=201)
    def reconcile():
        run_id = matcher.create_run(app.state.conn)
        result = matcher.run_match(app.state.conn, run_id)
        summary = revenue.build_outputs(app.state.conn, run_id, config.OUTPUT_DIR)
        return {"run_id": run_id, "matched": result["matched"],
                "exceptions": result["exceptions"],
                "net_revenue_usd_cents": summary["total_net_revenue_usd_cents"]}

    @app.get("/runs")
    def list_runs():
        return [_run_json(r) for r in app.state.conn.execute(
            "SELECT * FROM reconciliation_runs ORDER BY id").fetchall()]

    @app.get("/runs/{run_id}")
    def get_run(run_id: int):
        r = app.state.conn.execute(
            "SELECT * FROM reconciliation_runs WHERE id=?", (run_id,)).fetchone()
        if r is None:
            raise HTTPException(status_code=404, detail="run not found")
        return _run_json(r)

    @app.get("/runs/{run_id}/matched.csv")
    def matched_csv(run_id: int):
        return _csv_response(run_id, 0)

    @app.get("/runs/{run_id}/exceptions.csv")
    def exceptions_csv(run_id: int):
        return _csv_response(run_id, 1)

    def _run_json(row):
        d = dict(row)
        d["run_id"] = d.pop("id")
        d["params_json"] = json.loads(d["params_json"])
        return d

    def _csv_response(run_id: int, which: int):
        if app.state.conn.execute("SELECT 1 FROM reconciliation_runs WHERE id=?",
                                  (run_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="run not found")
        return Response(revenue.run_csvs(app.state.conn, run_id)[which],
                        media_type="text/csv")

    return app