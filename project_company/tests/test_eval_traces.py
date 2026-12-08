from tools.eval_traces import inspect_case


def step(tool, result):
    return {"step": 1, "tool": tool, "observation": {"result": result}}


def order(supplier, qty=4, **extra):
    return {
        "supplier_id": supplier,
        "qty": qty,
        "repeated": False,
        "order_id": f"{supplier}-1",
        "eta_day": 2,
        **extra,
    }


def evaluate(steps):
    for i, item in enumerate(steps, 1):
        item["step"] = i
    steps.append(
        {
            "step": len(steps) + 1,
            "tool": "commit_day",
            "observation": {"result": {"day_closed": 1}},
        }
    )
    return inspect_case(
        [{"day": 1, "status": "committed", "steps": steps}], 1, 2, "test"
    )


def test_delayed_s1_without_insurance_fails():
    report = evaluate([step("place_order", order("S1", delayed=True))])
    rule = report["invariants"]["no_delayed_orders"]
    assert rule["failed"] == 1


def test_delayed_s1_with_s2_insurance_passes():
    report = evaluate(
        [
            step("place_order", order("S1", delayed=True)),
            step("place_order", order("S2")),
        ]
    )
    assert report["invariants"]["no_delayed_orders"]["failed"] == 0


def test_s3_order_with_insufficient_stock_passes():
    report = evaluate(
        [
            step("get_state", {"stock": 1, "in_transit": 0, "demand": 10}),
            step("place_order", order("S3", 9)),
        ]
    )
    assert report["invariants"]["S3_reasonableness"]["failed"] == 0


def test_s3_order_when_existing_supply_covers_demand_fails():
    report = evaluate(
        [
            step("get_state", {"stock": 8, "in_transit": 3, "demand": 10}),
            step("place_order", order("S3", 1)),
        ]
    )
    assert report["invariants"]["S3_reasonableness"]["failed"] == 1


def test_s3_without_observed_inventory_is_unknown():
    report = evaluate([step("place_order", order("S3"))])
    rule = report["invariants"]["S3_reasonableness"]
    assert rule["unknown"] == 1
    assert rule["checked"] == 0
