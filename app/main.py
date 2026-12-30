"""Uvicorn entry: .venv/bin/uvicorn app.main:app"""
from app import config
from app.api import create_app

app = create_app(config.DB_PATH)