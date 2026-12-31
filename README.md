# Revenue Reconciliation Engine

a Revenue Reconciliation Engine that automatically matches sales orders to payment processor charges when the two systems share no transaction ID.

The system ingests order and charge CSV exports, normalises emails and timestamps to UTC, and applies hard gates before scoring every candidate pair on time and amount. Orders are auto-matched only when the confidence score and the lead over the runner-up are clear, and each charge is claimed by one order only. Anything uncertain goes to an exceptions queue under one of six typed reasons, with full scoring evidence attached. It also calculates net revenue in USD cents after fees and currency conversion.

Built with Python, FastAPI, SQLite and pytest, it exposes a command line and a six-route REST API, produces matched-transactions and exceptions CSV reports, and snapshots the thresholds of every run for a complete audit trail.

## Tech Stack

| Area | Tools |
|---|---|
| Language | Python |
| API | FastAPI, Uvicorn |
| Data | SQLite, CSV |
| Testing and deployment | pytest, Vercel |

## Architecture

```mermaid
flowchart LR
  O[Orders CSV] --> I[Ingest and normalise]
  C[Charges CSV] --> I
  I --> DB[(SQLite)] --> M[Matcher]
  M -->|confident| R[Net revenue]
  M -->|uncertain| X[Review queue]
  API[FastAPI and CLI] --> M
```

## Components

| Part | What it does |
|---|---|
| `app/ingest.py` | Loads the CSV files |
| `app/normalize.py` | Cleans emails, amounts and dates |
| `app/matcher.py` | Scoring and matching |
| `app/revenue.py` | Outputs and FX conversion |
| `app/datagen.py` | Generates sample data |
| `app/config.py` | Thresholds and rates |

## Run it

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env           # then fill in the values
uvicorn app.main:app
```

## Access

Every page and endpoint needs a username and password. Set them in `.env` (or your host's environment settings), never in the code:

```
APP_USERS=name1:a-long-password,name2:another-long-password
```

If `APP_USERS` is empty, nobody can sign in. Use HTTPS when deployed.

The command line tool runs locally and needs no login.

## Notes

Figures produced by the included generator come from sample data. Exchange rates are a fixed table.

Tests: `pytest`
