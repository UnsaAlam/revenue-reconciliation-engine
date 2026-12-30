"""CLI entry points: the two-command demo surface."""
import csv

from app import cli, config
from app.db import connect


def test_generate_then_reconcile_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "recon.db"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))

    cli.main(["generate", "--seed", "42"])
    assert "orders" in capsys.readouterr().out

    cli.main(["reconcile"])
    out = capsys.readouterr().out
    assert "matched" in out and "exceptions" in out and "$" in out

    with open(tmp_path / "output" / "matched_transactions.csv") as f:
        assert len(list(csv.DictReader(f))) > 0
    with open(tmp_path / "output" / "exceptions_queue.csv") as f:
        assert csv.DictReader(f).fieldnames is not None

    # reconcile twice -> two runs (comparability through the CLI too)
    cli.main(["reconcile"])
    capsys.readouterr()
    n = connect(str(tmp_path / "recon.db")).execute(
        "SELECT COUNT(*) c FROM reconciliation_runs").fetchone()["c"]
    assert n == 2


def test_generate_twice_is_idempotent(tmp_path, monkeypatch, capsys):
    # a second generate must not crash on existing tables/indexes
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "recon.db"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))

    cli.main(["generate", "--seed", "42"])
    assert "orders" in capsys.readouterr().out
    cli.main(["generate", "--seed", "42"])
    assert "ingested 0" in capsys.readouterr().out

def test_reconcile_fresh_db_no_ingest_clean_error_exit_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "recon.db"))
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    assert cli.main(["reconcile"]) == 1
    assert "generate" in capsys.readouterr().out.lower()
    # nothing was written: no run row, no output CSVs
    n = connect(str(tmp_path / "recon.db")).execute(
        "SELECT COUNT(*) c FROM reconciliation_runs").fetchone()["c"]
    assert n == 0
    assert not (tmp_path / "output" / "matched_transactions.csv").exists()
