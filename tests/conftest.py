"""Shared fixtures: in-memory DB with the full schema."""
import pytest

from app.db import connect, init_schema


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_schema(c)
    return c