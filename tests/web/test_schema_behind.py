# tests/web/test_schema_behind.py
# ---------------------------------------------------------------
# A database that was not brought up to date with the code answers
# with what to run, not with a bare 500.
# ---------------------------------------------------------------

import asyncio
import json
from types import SimpleNamespace

import psycopg

from web.api import main


def test_a_missing_column_says_how_to_update_the_database():
    request = SimpleNamespace(method="DELETE", url=SimpleNamespace(path="/api/benchmarks/ANY"))
    exc = psycopg.errors.UndefinedColumn("column c.fx_divisor_series_id does not exist")
    response = asyncio.run(main.schema_behind(request, exc))
    assert response.status_code == 500
    detail = json.loads(response.body)["detail"]
    assert "Crear base.bat" in detail and "fx_divisor_series_id" in detail


def test_the_handler_is_registered_for_missing_columns_and_tables():
    handlers = main.app.exception_handlers
    assert handlers[psycopg.errors.UndefinedColumn] is main.schema_behind
    assert handlers[psycopg.errors.UndefinedTable] is main.schema_behind
