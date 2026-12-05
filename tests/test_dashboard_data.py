from warehouse_dashboard.data import (
    InventoryItem,
    PickBatchItem,
    build_watchlist,
    summarize_pick_batches,
)


def inventory_item(sku: str, status: str) -> InventoryItem:
    return {
        "sku": sku,
        "description": f"{sku} description",
        "location": "A-01-01",
        "on_hand": "10 units",
        "reorder_point": "20 units",
        "status": status,
    }


def test_build_watchlist_returns_only_low_stock_items():
    items = [
        inventory_item("SKU-CRITICAL", "Critical"),
        inventory_item("SKU-HEALTHY", "Healthy"),
        inventory_item("SKU-REORDER", "Reorder"),
    ]

    assert [item["sku"] for item in build_watchlist(items)] == [
        "SKU-CRITICAL",
        "SKU-REORDER",
    ]


def test_build_watchlist_respects_limit():
    items = [
        inventory_item("SKU-1", "Critical"),
        inventory_item("SKU-2", "Reorder"),
        inventory_item("SKU-3", "Reorder"),
    ]

    assert [item["sku"] for item in build_watchlist(items, limit=2)] == [
        "SKU-1",
        "SKU-2",
    ]
    assert build_watchlist(items, limit=0) == []


def pick_line(
    batch_id: str, order_id: str, zone: str, batch_units: str
) -> PickBatchItem:
    return {
        "batch_id": batch_id,
        "order_id": order_id,
        "sku": "SKU-1",
        "location": "A-01-01",
        "zone": zone,
        "quantity": "10 units",
        "batch_units": batch_units,
    }


def test_summarize_pick_batches_groups_orders_and_zones():
    summaries = summarize_pick_batches(
        [
            pick_line("Batch 1", "1001", "A", "40 units"),
            pick_line("Batch 1", "1001", "B", "40 units"),
            pick_line("Batch 1", "1002", "A", "40 units"),
            pick_line("Batch 2", "1003", "C", "25 units"),
        ]
    )

    assert summaries == [
        {
            "batch_id": "Batch 1",
            "orders": "2 orders",
            "units": "40 units",
            "zones": "A, B",
        },
        {
            "batch_id": "Batch 2",
            "orders": "1 order",
            "units": "25 units",
            "zones": "C",
        },
    ]
