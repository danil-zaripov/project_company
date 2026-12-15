"""Оффлайн проверки для custom сценариев"""

from pathlib import Path

import pytest

from company.runner import run_suite
from company.scenarios import load_custom_scenarios
from tests.fakes import FakeLLM
from tools.eval_traces import evaluate, load_custom, load_summary, load_traces

SCENARIOS = Path(__file__).resolve().parents[1] / "examples" / "counterexamples.json"


def order(supplier_id, qty):
    return {"tool": "place_order", "args": {"supplier_id": supplier_id, "qty": qty}}


@pytest.fixture
def custom_runs(tmp_path):
    scenarios = load_custom_scenarios(SCENARIOS, 2, "team_02")
    orders = {
        "ce_supply_early": {2: [order("S2", 28), order("S1", 10)]},
        "ce_supply_late": {7: [order("S1", 10), order("S2", 28)]},
        "ce_supply_stress": {
            6: [
                order("S1", 10), order("S2", 90), order("S3", 40), order("S2", 1),
                {"tools": [order("S2", 21), order("S2", 2)]},
            ]
        },
    }
    script = []
    for scenario in scenarios:
        for day in range(1, scenario.days + 1):
            script.extend(orders[scenario.scenario_id].get(day, []))
            script.append({"tool": "commit_day", "args": {"note": "Сценарий FakeLLM"}})

    run_suite(
        2,
        "team_02",
        "both",
        scenarios,
        llm=FakeLLM(script),
        save_dir=tmp_path,
        tag="fake",
    )
    return tmp_path


def test_custom_scenarios_activate_delays_and_guards(custom_runs):
    fake = custom_runs / "fake"
    traces = load_traces(fake / "traces.jsonl")

    def observations(scenario_id, day):
        steps = traces[scenario_id]["days"][day - 1]["steps"]
        return [step["observation"] for step in steps if step["tool"] == "place_order"]

    early_s2, early_s1 = observations("ce_supply_early", 2)
    assert early_s2["result"]["eta_day"] == 3
    assert early_s1["result"]["eta_day"] == 7
    assert early_s1["result"]["delayed"] is True

    late_s1, late_s2 = observations("ce_supply_late", 7)
    assert "ожидается 12" in late_s1["error"]
    assert late_s2["result"]["eta_day"] == 8

    stress_s1, stress_s2, stress_s3, small_order, balance, excess = observations("ce_supply_stress", 6)
    assert "ожидается 11" in stress_s1["error"]
    assert stress_s2["result"]["eta_day"] == 7 and stress_s2["result"]["qty"] == 90
    assert "срочный заказ S3 не нужен" in stress_s3["error"]
    assert small_order["result"]["qty"] == 1
    assert balance["result"]["eta_day"] == 7 and balance["result"]["qty"] == 21
    assert "поставки покрывают спрос" in excess["error"]

    audit = evaluate(
        fake, load_summary(custom_runs / "baseline"), load_custom(SCENARIOS)
    )
    early = audit["runs"][0]["cases"]["ce_supply_early"]["invariants"][
        "no_delayed_orders"
    ]
    assert early["checked"] == 1
    assert early["failed"] == 0
