import json
from pathlib import Path

from company.agent import run_day_agent
from company.scenarios import generate_company_profile, generate_scenarios, load_custom_scenarios
from company.sim import CompanySim
from company.tools import (
    ToolContext, build_registry, default_order_policy, order_idempotency_key, project_retail_stock,
)
from tests.fakes import FakeLLM


ROOT = Path(__file__).resolve().parents[1]
PROFILE = generate_company_profile(2, "team_02")
DEV_TRACE = ROOT / "artifacts/l11/v2_team_02_dev/v1/run_2/traces.jsonl"
CUSTOM_TRACE = ROOT / "artifacts/l12/v2_team_02_custom/v1/traces.jsonl"


def replay_before(trace_path, scenarios, scenario_id, day_number, step_number):
    scenario = next(scenario for scenario in scenarios if scenario.scenario_id == scenario_id)
    trace = next(row for row in map(json.loads, trace_path.read_text(encoding="utf-8").splitlines())
                 if row["scenario_id"] == scenario_id)
    sim = CompanySim(PROFILE, scenario)
    ctx = ToolContext(sim, trace_id=f"{PROFILE.team_id}:{scenario_id}", approve=default_order_policy)
    for day in trace["days"][:day_number]:
        assert sim.day == day["day"]
        for step in day["steps"]:
            if (day["day"], step["step"]) == (day_number, step_number):
                return ctx
            if "result" not in step["observation"]:
                continue
            args = step.get("args")
            args = json.loads(args) if isinstance(args, str) else (args or {})
            tool = step["tool"]
            if tool == "place_order":
                supplier, qty = args["supplier_id"], args["qty"]
                sim.place_order(supplier, qty, order_idempotency_key(ctx.trace_id, sim.day, supplier, qty))
            elif tool == "set_price":
                sim.set_price(args["price"])
            elif tool == "commit_day":
                sim.commit_day(note=args.get("note", ""))
        if sim.day == day["day"]:
            sim.commit_day(note="auto_commit:" + day["status"])
    raise AssertionError(f"В трассе нет шага {scenario_id}/{day_number}/{step_number}")


def custom_before(scenario_id, day, step):
    source = ROOT / "examples/counterexamples.json"
    return replay_before(CUSTOM_TRACE, load_custom_scenarios(source, 2, "team_02"), scenario_id, day, step)


def shortage(sim, start, end=None):
    _, forecast = project_retail_stock(sim)
    return sum(row["estimated_stockout"] for row in forecast
               if row["day"] >= start and (end is None or row["day"] <= end))


def order(supplier, quantity):
    return {"tool": "place_order", "args": {"supplier_id": supplier, "qty": quantity}}


def finish(_messages):
    return {"tool": "commit_day", "args": {"note": "Проверка П3"}}


def run_day(ctx, *script):
    result = run_day_agent(FakeLLM(script), build_registry(2), ctx, "Тест кризиса поставок")
    assert result.status == "committed"
    return [step.observation for step in result.steps if step.tool == "place_order"]


def test_s3_rejected_when_arrival_window_is_covered():
    scenarios = generate_scenarios(2, "team_02", split="dev", days=10)
    ctx = replay_before(DEV_TRACE, scenarios, "v2_dev_01", 2, 3)
    sim = ctx.sim
    assert shortage(sim, 3, 4) == 0
    assert shortage(sim, 3) > 0
    initial = sim.cash, tuple(sim.in_transit)
    snapshots = []

    def observe_and_close(messages):
        snapshots.append((sim.cash, tuple(sim.in_transit)))
        return finish(messages)

    attempt, = run_day(ctx, order("S3", 16), observe_and_close)
    assert "error" in attempt
    assert snapshots == [initial]


def test_s3_allowed_when_arrival_window_has_shortage():
    scenario = generate_scenarios(2, "team_02", split="dev", count=1)[0]
    sim = CompanySim(PROFILE, scenario)
    sim.batches.clear()
    ctx = ToolContext(sim, approve=default_order_policy)
    assert shortage(sim, 2, 3) > 0
    accepted, = run_day(ctx, order("S3", 1), finish)
    assert (accepted["result"]["supplier_id"], accepted["result"]["qty"], accepted["result"]["eta_day"]) == ("S3", 1, 2)


def test_oversized_s2_order_rejected_and_smaller_order_accepted():
    ctx = custom_before("ce_supply_stress", 4, 2)
    sim = ctx.sim
    assert shortage(sim, 5) == 5
    initial = sim.cash, tuple(sim.in_transit)
    snapshots = []
    accepted_shipments = []

    def observe_and_retry(_messages):
        snapshots.append((sim.cash, tuple(sim.in_transit)))
        return order("S2", 5)

    def observe_and_close(messages):
        accepted_shipments.extend(shipment for shipment in sim.in_transit if shipment not in initial[1])
        return finish(messages)

    rejected, accepted = run_day(ctx, order("S2", 30), observe_and_retry, observe_and_close)
    assert "error" in rejected
    assert rejected["retry"] is True
    assert snapshots == [initial]
    assert accepted["result"]["qty"] == 5 and accepted["result"]["eta_day"] == 5
    assert [(shipment.qty, shipment.supplier_id) for shipment in accepted_shipments] == [(5, "S2")]


def test_s2_order_equal_to_reachable_shortage_is_accepted():
    ctx = custom_before("ce_supply_late", 7, 1)
    assert shortage(ctx.sim, 8) == 25
    accepted, = run_day(ctx, order("S2", 25), finish)
    assert accepted["result"]["qty"] == 25 and accepted["result"]["eta_day"] == 8
