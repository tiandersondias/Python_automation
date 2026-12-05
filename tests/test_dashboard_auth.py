import asyncio
import logging
import threading
import time

import pytest

from warehouse_dashboard import warehouse_dashboard as app


def run(coro):
    return asyncio.run(coro)


def make_state() -> app.DashboardState:
    return app.DashboardState(_reflex_internal_init=True)


def stub_data(monkeypatch):
    monkeypatch.setattr(
        app,
        "get_dashboard_metrics",
        lambda operator=None: {
            "open_orders": 1,
            "units_on_hand": 2,
            "replenishment_alerts": 3,
            "pick_accuracy": 99.5,
        },
    )
    monkeypatch.setattr(app, "get_inventory", lambda operator=None: [])
    monkeypatch.setattr(app, "get_open_orders", lambda operator=None: [])
    monkeypatch.setattr(app, "get_pick_batches", lambda capacity, operator=None: [])
    monkeypatch.setattr(app, "get_report", lambda name, operator=None: ([], []))


def test_data_handlers_do_not_query_without_authentication(monkeypatch):
    def unexpected_call(*_args, **_kwargs):
        pytest.fail("warehouse data was queried before authentication")

    for name in (
        "get_dashboard_metrics",
        "get_inventory",
        "get_open_orders",
        "get_pick_batches",
        "get_report",
    ):
        monkeypatch.setattr(app, name, unexpected_call)

    state = make_state()
    run(state.load_dashboard())
    run(state.load_inventory())
    run(state.load_orders())
    run(state.load_batches())
    run(state.load_report())
    run(state.select_report("ABC slotting"))
    run(state.select_view("Reports"))
    run(state.refresh())
    state.set_search("SKU-1")

    assert state.authenticated is False
    assert state.active_view == "Overview"
    assert state.search == ""


def test_login_requires_configured_credentials(monkeypatch):
    monkeypatch.delenv("WAREHOUSE_USERNAME", raising=False)
    monkeypatch.delenv("WAREHOUSE_PASSWORD", raising=False)

    state = make_state()
    run(state.login({"username": "operator", "password": "secret"}))

    assert state.authenticated is False
    assert "not configured" in state.login_error


def test_password_is_not_stored_in_state():
    assert "login_password" not in app.DashboardState.vars
    assert "login_username" not in app.DashboardState.vars


def test_login_succeeds_and_loads_data(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_USERNAME", "operator")
    monkeypatch.setenv("WAREHOUSE_PASSWORD", "correct horse battery staple")
    stub_data(monkeypatch)

    state = make_state()
    run(
        state.login(
            {"username": "operator", "password": "correct horse battery staple"}
        )
    )

    assert state.authenticated is True
    assert state.operator == "operator"
    assert state.open_orders == 1
    assert state.login_failures == 0


def test_login_locks_out_after_repeated_failures(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_USERNAME", "operator")
    monkeypatch.setenv("WAREHOUSE_PASSWORD", "correct horse battery staple")
    stub_data(monkeypatch)

    state = make_state()
    for _ in range(app.LOGIN_MAX_FAILURES):
        run(state.login({"username": "operator", "password": "wrong"}))

    assert state.authenticated is False
    assert state.login_locked_until > time.time()

    run(
        state.login(
            {"username": "operator", "password": "correct horse battery staple"}
        )
    )
    assert state.authenticated is False
    assert "Too many" in state.login_error

    state.login_locked_until = time.time() - 1
    run(
        state.login(
            {"username": "operator", "password": "correct horse battery staple"}
        )
    )
    assert state.authenticated is True
    assert state.login_locked_until == 0.0


def test_logout_clears_warehouse_data(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_USERNAME", "operator")
    monkeypatch.setenv("WAREHOUSE_PASSWORD", "correct horse battery staple")
    stub_data(monkeypatch)

    state = make_state()
    run(
        state.login(
            {"username": "operator", "password": "correct horse battery staple"}
        )
    )
    state.search = "SKU-1"
    state.logout()

    assert state.authenticated is False
    assert state.operator == ""
    assert state.search == ""
    assert state.active_view == "Overview"
    assert state.open_orders == 0


def test_login_events_are_logged_without_credentials(monkeypatch, caplog):
    monkeypatch.setenv("WAREHOUSE_USERNAME", "operator")
    monkeypatch.setenv("WAREHOUSE_PASSWORD", "correct horse battery staple")
    stub_data(monkeypatch)
    caplog.set_level(logging.INFO, logger="warehouse")

    state = make_state()
    run(state.login({"username": "operator", "password": "wrong password"}))
    run(
        state.login(
            {"username": "operator", "password": "correct horse battery staple"}
        )
    )

    assert "login_failed username=operator" in caplog.text
    assert "login_succeeded operator=operator" in caplog.text
    assert "wrong password" not in caplog.text
    assert "correct horse battery staple" not in caplog.text


def test_database_work_runs_off_the_event_loop(monkeypatch):
    stub_data(monkeypatch)
    worker_threads = []

    def record_thread(operator=None):
        worker_threads.append(threading.current_thread())
        return {
            "open_orders": 1,
            "units_on_hand": 2,
            "replenishment_alerts": 3,
            "pick_accuracy": 99.5,
        }

    monkeypatch.setattr(app, "get_dashboard_metrics", record_thread)

    state = make_state()
    state.authenticated = True
    state.operator = "operator"
    run(state.load_dashboard())

    assert worker_threads
    assert worker_threads[0] is not threading.main_thread()
