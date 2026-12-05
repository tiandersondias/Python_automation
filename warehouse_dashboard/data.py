import atexit
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict

import psycopg
from psycopg_pool import ConnectionPool

DEFAULT_ROW_LIMIT = 500
DEFAULT_POOL_MIN_SIZE = 0
DEFAULT_POOL_MAX_SIZE = 10
DEFAULT_POOL_TIMEOUT_SECONDS = 5
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5
DEFAULT_STATEMENT_TIMEOUT_MS = 10_000
DEFAULT_LOCK_TIMEOUT_MS = 5_000

_pool: ConnectionPool | None = None
_pool_url: str | None = None
_pool_lock = threading.Lock()


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value >= minimum else default


def row_limit() -> int:
    """Return the maximum number of rows sent to the browser per dataset."""
    return _env_int("DASHBOARD_ROW_LIMIT", DEFAULT_ROW_LIMIT, minimum=1)


def _build_pool(database_url: str) -> ConnectionPool:
    min_size = _env_int("DB_POOL_MIN_SIZE", DEFAULT_POOL_MIN_SIZE)
    max_size = max(
        min_size,
        _env_int("DB_POOL_MAX_SIZE", max(DEFAULT_POOL_MAX_SIZE, min_size), minimum=1),
    )
    statement_timeout = _env_int(
        "DB_STATEMENT_TIMEOUT_MS", DEFAULT_STATEMENT_TIMEOUT_MS, minimum=1
    )
    lock_timeout = _env_int("DB_LOCK_TIMEOUT_MS", DEFAULT_LOCK_TIMEOUT_MS, minimum=1)
    return ConnectionPool(
        conninfo=database_url,
        min_size=min_size,
        max_size=max_size,
        timeout=_env_int("DB_POOL_TIMEOUT", DEFAULT_POOL_TIMEOUT_SECONDS, minimum=1),
        kwargs={
            "connect_timeout": _env_int(
                "DB_CONNECT_TIMEOUT",
                DEFAULT_CONNECT_TIMEOUT_SECONDS,
                minimum=1,
            ),
            "options": (
                f"-c statement_timeout={statement_timeout} "
                f"-c lock_timeout={lock_timeout}"
            ),
        },
        name="warehouse-dashboard",
        open=True,
    )


def _get_pool() -> ConnectionPool:
    global _pool, _pool_url

    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")

    with _pool_lock:
        if _pool is None or _pool_url != database_url:
            if _pool is not None:
                _pool.close()
            _pool = _build_pool(database_url)
            _pool_url = database_url
    return _pool


def _close_pool() -> None:
    global _pool, _pool_url

    with _pool_lock:
        if _pool is not None:
            _pool.close()
        _pool = None
        _pool_url = None


atexit.register(_close_pool)


@contextmanager
def _connection(operator: str | None = None) -> Iterator[psycopg.Connection]:
    with _get_pool().connection() as conn:
        if operator:
            conn.execute("SELECT set_config('app.user', %s, true)", (operator,))
        yield conn


class DashboardMetrics(TypedDict):
    open_orders: int
    units_on_hand: int
    replenishment_alerts: int
    pick_accuracy: float


class InventoryItem(TypedDict):
    sku: str
    description: str
    location: str
    on_hand: str
    reorder_point: str
    status: str


class OrderItem(TypedDict):
    order_id: str
    line_count: str
    units: str
    status: str


class PickBatchItem(TypedDict):
    batch_id: str
    order_id: str
    sku: str
    location: str
    zone: str
    quantity: str
    batch_units: str


class BatchSummaryItem(TypedDict):
    batch_id: str
    orders: str
    units: str
    zones: str


class ReportRow(TypedDict):
    cells: list[str]


@dataclass
class _BatchAccumulator:
    orders: set[str] = field(default_factory=set)
    zones: list[str] = field(default_factory=list)
    units: int = 0


DASHBOARD_METRICS_SQL = """
WITH recent_demand AS (
    SELECT
        sku,
        AVG(qty) AS average_daily_demand
    FROM daily_demand
    WHERE day >= CURRENT_DATE - INTERVAL '30 days'
    GROUP BY sku
),
inventory AS (
    SELECT
        st.sku,
        st.system_qty,
        COALESCE(rd.average_daily_demand, 0) * s.lead_time_days
            AS reorder_point
    FROM stock AS st
    JOIN sku AS s USING (sku)
    LEFT JOIN recent_demand AS rd USING (sku)
)
SELECT
    (SELECT COUNT(*) FROM orders WHERE status = 'OPEN')::int AS open_orders,
    (SELECT COALESCE(SUM(system_qty), 0) FROM stock)::int AS units_on_hand,
    (
        SELECT COUNT(*)
        FROM inventory
        WHERE system_qty <= reorder_point
    )::int AS replenishment_alerts,
    COALESCE(
        100.0 * COUNT(*) FILTER (WHERE status = 'PICKED')
        / NULLIF(COUNT(*) FILTER (WHERE status IN ('PICKED', 'SHORT')), 0),
        0
    )::float AS pick_accuracy
FROM pick_lines
WHERE pick_date >= CURRENT_DATE - INTERVAL '30 days';
"""


def get_dashboard_metrics(operator: str | None = None) -> DashboardMetrics:
    """Read the overview metrics from PostgreSQL."""
    with _connection(operator) as conn:
        with conn.cursor() as cursor:
            cursor.execute(DASHBOARD_METRICS_SQL)
            row = cursor.fetchone()

    if row is None:
        raise RuntimeError("The dashboard metrics query returned no data")

    return {
        "open_orders": int(row[0] or 0),
        "units_on_hand": int(row[1] or 0),
        "replenishment_alerts": int(row[2] or 0),
        "pick_accuracy": float(row[3] or 0),
    }


INVENTORY_SQL = """
WITH recent_demand AS (
    SELECT
        sku,
        AVG(qty) AS average_daily_demand
    FROM daily_demand
    WHERE day >= CURRENT_DATE - INTERVAL '30 days'
    GROUP BY sku
)
SELECT
    st.sku,
    s.description,
    st.location_id,
    st.system_qty,
    COALESCE(rd.average_daily_demand, 0) * s.lead_time_days AS reorder_point
FROM stock AS st
JOIN sku AS s USING (sku)
LEFT JOIN recent_demand AS rd USING (sku)
ORDER BY st.system_qty - (
    COALESCE(rd.average_daily_demand, 0) * s.lead_time_days
), st.sku, st.location_id
LIMIT %s;
"""


def get_inventory(operator: str | None = None) -> list[InventoryItem]:
    """Read stock balances and calculated reorder points from PostgreSQL."""
    with _connection(operator) as conn:
        with conn.cursor() as cursor:
            cursor.execute(INVENTORY_SQL, (row_limit(),))
            rows = cursor.fetchall()

    inventory: list[InventoryItem] = []
    for sku, description, location, on_hand, reorder_point in rows:
        on_hand_value = int(on_hand or 0)
        reorder_point_value = float(reorder_point or 0)
        if on_hand_value == 0:
            status = "Critical"
        elif on_hand_value <= reorder_point_value:
            status = "Reorder"
        else:
            status = "Healthy"
        inventory.append(
            {
                "sku": str(sku),
                "description": str(description),
                "location": str(location),
                "on_hand": f"{on_hand_value} units",
                "reorder_point": f"{reorder_point_value:.1f} units",
                "status": status,
            }
        )
    return inventory


ORDERS_SQL = """
SELECT
    o.order_id,
    COUNT(p.pick_line_id) AS line_count,
    COALESCE(SUM(p.qty), 0) AS units
FROM orders AS o
LEFT JOIN pick_lines AS p
    ON p.order_id = o.order_id AND p.status = 'OPEN'
WHERE o.status = 'OPEN'
GROUP BY o.order_id
ORDER BY o.created_at, o.order_id
LIMIT %s;
"""


OPEN_PICK_LINES_SQL = """
SELECT
    p.order_id,
    p.sku,
    p.location_id,
    l.zone,
    p.qty
FROM pick_lines AS p
JOIN location AS l USING (location_id)
JOIN orders AS o USING (order_id)
WHERE p.status = 'OPEN' AND o.status = 'OPEN'
ORDER BY p.order_id, l.zone, l.pick_sequence, p.location_id
LIMIT %s;
"""


def get_open_orders(operator: str | None = None) -> list[OrderItem]:
    """Read open orders and their current open pick-line totals."""
    with _connection(operator) as conn:
        with conn.cursor() as cursor:
            cursor.execute(ORDERS_SQL, (row_limit(),))
            rows = cursor.fetchall()
    return [
        {
            "order_id": str(order_id),
            "line_count": f"{int(line_count or 0)} lines",
            "units": f"{int(units or 0)} units",
            "status": "Ready" if line_count else "No open lines",
        }
        for order_id, line_count, units in rows
    ]


def get_pick_batches(
    max_units: int = 100, operator: str | None = None
) -> list[PickBatchItem]:
    """Build complete-order picking batches from open PostgreSQL pick lines."""
    if max_units <= 0:
        raise ValueError("max_units must be greater than zero")

    limit = row_limit()
    with _connection(operator) as conn:
        with conn.cursor() as cursor:
            cursor.execute(OPEN_PICK_LINES_SQL, (limit + 1,))
            rows = cursor.fetchall()

    if len(rows) > limit:
        raise ValueError(
            "Open pick lines exceed the dashboard limit of "
            f"{limit}. Raise DASHBOARD_ROW_LIMIT or reduce the open workload."
        )

    orders: dict[int, int] = {}
    for order_id, _sku, _location, _zone, quantity in rows:
        orders[order_id] = orders.get(order_id, 0) + int(quantity)
    oversized = [order_id for order_id, units in orders.items() if units > max_units]
    if oversized:
        raise ValueError(
            "Orders exceed batch capacity: "
            + ", ".join(str(order_id) for order_id in oversized)
        )

    order_batches: dict[int, int] = {}
    batch_id = 1
    batch_units = 0
    for order_id, units in orders.items():
        if batch_units and batch_units + units > max_units:
            batch_id += 1
            batch_units = 0
        order_batches[order_id] = batch_id
        batch_units += units

    batch_totals: dict[int, int] = {}
    for order_id, units in orders.items():
        batch_totals[order_batches[order_id]] = (
            batch_totals.get(order_batches[order_id], 0) + units
        )

    return [
        {
            "batch_id": f"Batch {order_batches[order_id]}",
            "order_id": str(order_id),
            "sku": str(sku),
            "location": str(location),
            "zone": str(zone),
            "quantity": f"{int(quantity)} units",
            "batch_units": f"{batch_totals[order_batches[order_id]]} units",
        }
        for order_id, sku, location, zone, quantity in rows
    ]


def build_watchlist(items: list[InventoryItem], limit: int = 5) -> list[InventoryItem]:
    """Select the lowest-stock items that are at or below their reorder point."""
    if limit <= 0:
        return []
    return [item for item in items if item["status"] != "Healthy"][:limit]


def summarize_pick_batches(
    batches: list[PickBatchItem],
) -> list[BatchSummaryItem]:
    """Aggregate pick-line rows into one summary per batch."""
    grouped: dict[str, _BatchAccumulator] = {}
    for item in batches:
        summary = grouped.setdefault(item["batch_id"], _BatchAccumulator())
        summary.orders.add(item["order_id"])
        if item["zone"] not in summary.zones:
            summary.zones.append(item["zone"])
        units_text = item["batch_units"].split(" ", 1)[0]
        summary.units = int(units_text) if units_text.isdigit() else 0

    def plural(count: int, label: str) -> str:
        return f"{count} {label}" if count == 1 else f"{count} {label}s"

    return [
        {
            "batch_id": batch_id,
            "orders": plural(len(summary.orders), "order"),
            "units": plural(summary.units, "unit"),
            "zones": ", ".join(summary.zones),
        }
        for batch_id, summary in grouped.items()
    ]


REPORT_SQL = {
    "ABC slotting": (
        Path(__file__).resolve().parent.parent / "sql" / "abc_slotting.sql"
    ),
    "Inventory accuracy": (
        Path(__file__).resolve().parent.parent / "sql" / "inventory_accuracy_checks.sql"
    ),
}


def _limit_report_sql(sql_text: str, limit: int) -> str:
    return (
        "SELECT * FROM (\n"
        + sql_text.strip().rstrip(";")
        + f"\n) AS report_result LIMIT {int(limit)}"
    )


def get_report(
    name: str, operator: str | None = None
) -> tuple[list[str], list[ReportRow]]:
    """Execute one of the reviewed SQL reports and format its result."""
    try:
        report_path = REPORT_SQL[name]
    except KeyError as exc:
        raise ValueError(f"Unknown report: {name}") from exc

    with _connection(operator) as conn:
        with conn.cursor() as cursor:
            cursor.execute(_limit_report_sql(report_path.read_text(), row_limit()))
            rows = cursor.fetchall()
            headers = [column.name for column in cursor.description or ()]

    return headers, [
        {"cells": [str(value) if value is not None else "—" for value in row]}
        for row in rows
    ]
