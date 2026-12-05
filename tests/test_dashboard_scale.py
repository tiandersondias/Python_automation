from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from warehouse_dashboard import data


class FakeCursor:
    def __init__(self, rows, description=None):
        self.rows = rows
        self.description = description
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def execute(self, sql, params=None):
        self._cursor.execute(sql, params)


def patch_connection(monkeypatch, cursor):
    connection = FakeConnection(cursor)

    @contextmanager
    def fake_connection(operator=None):
        if operator:
            connection.execute("SELECT set_config('app.user', %s, true)", (operator,))
        yield connection

    monkeypatch.setattr(data, "_connection", fake_connection)


def test_pool_uses_connect_and_statement_timeouts(monkeypatch):
    captured = {}

    class FakePool:
        def close(self):
            pass

    def fake_pool(**kwargs):
        captured.update(kwargs)
        return FakePool()

    monkeypatch.setattr(data, "ConnectionPool", fake_pool)
    for name in (
        "DB_POOL_MIN_SIZE",
        "DB_POOL_MAX_SIZE",
        "DB_POOL_TIMEOUT",
        "DB_CONNECT_TIMEOUT",
        "DB_STATEMENT_TIMEOUT_MS",
        "DB_LOCK_TIMEOUT_MS",
    ):
        monkeypatch.delenv(name, raising=False)

    data._build_pool("postgresql://example/warehouse")

    assert captured["conninfo"] == "postgresql://example/warehouse"
    assert captured["min_size"] == data.DEFAULT_POOL_MIN_SIZE
    assert captured["max_size"] == data.DEFAULT_POOL_MAX_SIZE
    assert captured["timeout"] == data.DEFAULT_POOL_TIMEOUT_SECONDS
    assert captured["kwargs"]["connect_timeout"] == (
        data.DEFAULT_CONNECT_TIMEOUT_SECONDS
    )
    assert "statement_timeout=10000" in captured["kwargs"]["options"]
    assert "lock_timeout=5000" in captured["kwargs"]["options"]
    assert captured["name"] == "warehouse-dashboard"
    assert captured["open"] is True


def test_pool_respects_environment_overrides(monkeypatch):
    captured = {}

    class FakePool:
        def close(self):
            pass

    monkeypatch.setattr(
        data,
        "ConnectionPool",
        lambda **kwargs: captured.update(kwargs) or FakePool(),
    )
    monkeypatch.setenv("DB_POOL_MIN_SIZE", "3")
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "8")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "9")
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "7")
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "2500")
    monkeypatch.setenv("DB_LOCK_TIMEOUT_MS", "1500")

    data._build_pool("postgresql://example/warehouse")

    assert captured["min_size"] == 3
    assert captured["max_size"] == 8
    assert captured["timeout"] == 9
    assert captured["kwargs"]["connect_timeout"] == 7
    assert "statement_timeout=2500" in captured["kwargs"]["options"]
    assert "lock_timeout=1500" in captured["kwargs"]["options"]


def test_pool_is_reused_and_replaced_when_database_changes(monkeypatch):
    created = []

    class FakePool:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    monkeypatch.setattr(
        data,
        "ConnectionPool",
        lambda **_kwargs: created.append(FakePool()) or created[-1],
    )
    monkeypatch.setattr(data, "_pool", None)
    monkeypatch.setattr(data, "_pool_url", None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://one/warehouse")

    first = data._get_pool()
    second = data._get_pool()

    assert first is second
    assert len(created) == 1

    monkeypatch.setenv("DATABASE_URL", "postgresql://two/warehouse")
    third = data._get_pool()

    assert third is not first
    assert first.closed is True
    assert len(created) == 2

    data._close_pool()
    assert third.closed is True


def test_row_limit_parses_environment_and_falls_back(monkeypatch):
    monkeypatch.setenv("DASHBOARD_ROW_LIMIT", "25")
    assert data.row_limit() == 25

    monkeypatch.setenv("DASHBOARD_ROW_LIMIT", "0")
    assert data.row_limit() == data.DEFAULT_ROW_LIMIT

    monkeypatch.setenv("DASHBOARD_ROW_LIMIT", "not-a-number")
    assert data.row_limit() == data.DEFAULT_ROW_LIMIT


def test_inventory_query_is_limited(monkeypatch):
    cursor = FakeCursor([("SKU-1", "Item", "A-01-01", 4, 2)])
    patch_connection(monkeypatch, cursor)
    monkeypatch.setenv("DASHBOARD_ROW_LIMIT", "25")

    inventory = data.get_inventory(operator="operator")

    assert inventory[0]["sku"] == "SKU-1"
    assert cursor.executed[0][0].startswith("SELECT set_config(")
    sql, params = cursor.executed[-1]
    assert "LIMIT %s" in sql
    assert params == (25,)


def test_pick_batches_fail_closed_when_open_lines_exceed_the_limit(monkeypatch):
    cursor = FakeCursor(
        [
            (1001, "SKU-1", "A-01-01", "A", 1),
            (1002, "SKU-1", "A-01-01", "A", 1),
            (1003, "SKU-1", "A-01-01", "A", 1),
            (1004, "SKU-1", "A-01-01", "A", 1),
        ]
    )
    patch_connection(monkeypatch, cursor)
    monkeypatch.setenv("DASHBOARD_ROW_LIMIT", "3")

    with pytest.raises(ValueError, match="dashboard limit of 3"):
        data.get_pick_batches(max_units=100)

    assert cursor.executed[-1][1] == (4,)


def test_report_query_is_wrapped_with_a_limit(monkeypatch):
    cursor = FakeCursor(
        [("SKU-1",)],
        description=[SimpleNamespace(name="sku")],
    )
    patch_connection(monkeypatch, cursor)
    monkeypatch.setenv("DASHBOARD_ROW_LIMIT", "75")

    headers, rows = data.get_report("ABC slotting")

    assert headers == ["sku"]
    assert rows == [{"cells": ["SKU-1"]}]
    sql, params = cursor.executed[-1]
    assert "AS report_result LIMIT 75" in sql
    assert params is None


def test_report_sql_limit_strips_trailing_statement_terminator():
    limited = data._limit_report_sql("SELECT 1;\n", 10)

    assert limited.endswith("LIMIT 10")
    assert "SELECT 1;\n" not in limited
