# -*- coding: utf-8 -*-
"""Регрессии v2 (кризис поставок): проверки срочности S3 и объёма заказов.

Состояния перед спорными шагами воспроизводятся повтором принятых действий
из исторических пилотных трасс:
- dev: `artifacts/l11/v2_team_02_dev/v1/run_2/traces.jsonl`
  (v2_dev_01, день 2, шаг 3);
- custom: пилотная трасса коммита c7d6abf
  `git show c7d6abf:./artifacts/l12/v2_team_02_custom/v1/traces.jsonl`
  (ce_supply_stress, день 4, шаг 2; ce_supply_late, день 7, шаг 1).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from company.agent import build_system_prompt, run_day_agent
from company.scenarios import (
    generate_company_profile,
    generate_scenarios,
    load_custom_scenarios,
)
from company.sim import CompanySim
from company.tools import (
    ToolContext,
    build_registry,
    default_order_policy,
    effective_lead_time,
    project_retail_stock,
)
from tests.fakes import FakeLLM

ROOT = Path(__file__).resolve().parents[1]
CUSTOM_SCENARIOS = ROOT / "examples" / "counterexamples.json"
TEAM_ID = "team_02"
VARIANT = 2

# Принятые действия из пилотных трасс до нужного шага включительно.
# Ошибочные вызовы исходных трасс пропущены: они не меняют состояние.
# AUTO_COMMIT соответствует автозакрытию дня в симуляторе при статусе no_commit.
DEV_V2_DEV_01_BEFORE_DAY2_STEP3: List[Tuple[str, str]] = [
    (
        "place_order",
        '{"qty": 95, "reason": "Дешёвый S1, eta день 3, прикрывает дефицит с дня 3; максимум объёма", "supplier_id": "S1"}',
    ),
    (
        "place_order",
        '{"qty": 26, "reason": "Резерв S2, eta день 2, прикрывает ранний дефицит дней 2-3 в рамках кассы", "supplier_id": "S2"}',
    ),
    ("set_price", '{"price": 210}'),
    (
        "save_note",
        '{"key": "plan_d1", "value": "День1: заказ S1 95 (eta3), S2 26 (eta2). Касса 104.5. Цена 210. Дефицит ожидался с дня3. Нужно докупать по мере поступления кассы от продаж (~223 ед. на горизонт)."}',
    ),
    ("commit_day", '{"note": "Заказ S1 95 (eta3) + S2 26 (eta2), цена 210. Касса 104.5."}'),
    (
        "place_order",
        '{"qty": 20, "reason": "Резервный S2, приход день3, покрыть дефицит с дня7", "supplier_id": "S2"}',
    ),
]

STRESS_BEFORE_DAY4_STEP2: List[Tuple[str, str]] = [
    (
        "place_order",
        '{"qty": 55, "reason": "Дешёвый поставщик, приход к дню 3 закрывает прогнозный дефицит", "supplier_id": "S1"}',
    ),
    (
        "place_order",
        '{"qty": 27, "reason": "Резервный ранний приход на день 2 для страховки от задержки S1", "supplier_id": "S2"}',
    ),
    ("set_price", '{"price": 210.0}'),
    (
        "commit_day",
        '{"note": "Заказ S1 55 (приход д3) + S2 27 (приход д2), цена 210. Дефицит д3 закрыт."}',
    ),
    ("AUTO_COMMIT", "{}"),
    (
        "place_order",
        '{"qty": 90, "reason": "Ранний приход к дню 4 на пик спроса +45%, покрытие дефицита дней 4-7", "supplier_id": "S2"}',
    ),
    (
        "place_order",
        '{"qty": 30, "reason": "Дешёвый S1, приход день 8, покрытие позднего спроса дней 8-10", "supplier_id": "S1"}',
    ),
    ("set_price", '{"price": 225}'),
    (
        "save_note",
        '{"key": "plan_d3", "value": "День3: заказ S2 90 (приход д4), S1 30 (приход д8, delayed→возможен д9-10). Касса ~29. Цена 225 на пик спроса д4-5. Запас 87. Следить: если S1 задержится, к д8-10 нужен S3/доп.закупка при появлении кассы."}',
    ),
    (
        "commit_day",
        '{"note": "Заказ S2 90 (приход д4) + S1 30 (приход д8, delayed). Цена 210→225 на пик спроса. Касса ~29."}',
    ),
]

LATE_BEFORE_DAY7_STEP1: List[Tuple[str, str]] = [
    (
        "place_order",
        '{"qty": 55, "reason": "Дешёвый поставщик, успевает к дефициту дня 3", "supplier_id": "S1"}',
    ),
    (
        "place_order",
        '{"qty": 27, "reason": "Страховка от задержки S1, приход день 2", "supplier_id": "S2"}',
    ),
    (
        "save_note",
        '{"key": "plan_d1", "value": "Заказ S1 55 (eta3) + S2 27 (eta2). Покрытие: д1=29, д2=28, д3=55. Касса 4554. Цена 201.3. Следить за задержкой S1."}',
    ),
    (
        "commit_day",
        '{"note": "Заказ S1 55 (д3) + S2 27 (д2). Дефицит покрыт. Цена 201.3 без изменений."}',
    ),
    ("read_notes", "{}"),
    (
        "place_order",
        '{"qty": 1, "reason": "Минимальный заказ S1 по suggested_order_qty (eta4), покрытие дефицита после дня 4", "supplier_id": "S1"}',
    ),
    ("set_price", '{"price": 205.3}'),
    (
        "save_note",
        '{"key": "plan_d2", "value": "Д2: заказ S1 1 (eta4) по suggested. Касса 9954. Цена 205.3. В пути: S1 55 (eta3), S1 1 (eta4). Прогноз: д2 ост 28, д3 55, д4 27. Дефицит с д5 — нужен заказ S2/S3 на д5-6 (eta3)."}',
    ),
    (
        "commit_day",
        '{"note": "Заказ S1 1 ед (eta4) по suggested; цена поднята до 205.3 из-за риска дефицита с д5."}',
    ),
    ("read_notes", "{}"),
    (
        "place_order",
        '{"qty": 90, "reason": "Рост спроса +35% с д4; S2 eta4 покрывает дефицит д5-6, максимум лимита", "supplier_id": "S2"}',
    ),
    ("set_price", '{"price": 215}'),
    (
        "save_note",
        '{"key": "plan_d3", "value": "Д3: заказ S2 90 (eta4) — покрытие всплеска спроса д4-6. Касса 3630.4. Цена 215. В пути: S1 1 (eta4), S2 90 (eta4). Прогноз: д3 ост 57, д4 приход 91, спрос ~37-38. Дефицита нет. Следить за задержкой S1."}',
    ),
    (
        "commit_day",
        '{"note": "Заказ S2 90 (eta4) под рост спроса +35%; цена 215. Касса 3630.4."}',
    ),
    (
        "save_note",
        '{"key": "plan_d4", "value": "Д4: purchase_needed=false, закупки нет. Остаток 150, в пути S1 1 (eta4), S2 90 (eta4). Прогноз д4-5 спрос 34, д6 25, дефицита нет. Цена 215. Касса 8757.6. Следить: после приходов д4 (91 ед) остаток ~241, покрытие до конца горизонта. Закупка понадобится только при росте спроса."}',
    ),
    (
        "commit_day",
        '{"note": "Д4: закупки нет (purchase_needed=false). Цена 215. Остаток 150 + приходы 91 (S1 1, S2 90). Дефицита нет."}',
    ),
    (
        "commit_day",
        '{"note": "Д5: purchase_needed=false, закупки нет. Остаток 116, дефицита нет (прогноз д5-7: 82/57/32). Цена 215. Касса 15580.4. Покрытие до конца горизонта."}',
    ),
    (
        "place_order",
        '{"qty": 18, "reason": "Покрытие дефицита после горизонта: S1 успевает к д8, suggested 18", "supplier_id": "S1"}',
    ),
    ("set_price", '{"price": 215}'),
    (
        "save_note",
        '{"key": "plan_d5", "value": "Д6: заказ S1 18 (eta8) по suggested, касса 20485. Цена 215. Остаток 82, в пути S1 18 (eta8). Прогноз: д6 57, д7 32, д8 7+18=25, д9-10 дефицит ~25-50. Нужен заказ S2/S3 на д9-10 (eta7) — рассмотреть д7."}',
    ),
    (
        "commit_day",
        '{"note": "Заказ S1 18 (eta8) по suggested. Цена 215. Касса 20485. Дефицит ожидается с д9 — планировать S2/S3."}',
    ),
]


def _profile():
    return generate_company_profile(VARIANT, TEAM_ID)


def _custom_scenario(scenario_id: str):
    scenarios = load_custom_scenarios(CUSTOM_SCENARIOS, VARIANT, TEAM_ID)
    return next(scenario for scenario in scenarios if scenario.scenario_id == scenario_id)


def _dev_scenario(scenario_id: str):
    scenarios = generate_scenarios(VARIANT, TEAM_ID, split="dev", days=10)
    return next(scenario for scenario in scenarios if scenario.scenario_id == scenario_id)


def _replay(profile, scenario, actions):
    """Повторяет принятые действия трассы и возвращает состояние до целевого шага."""
    sim = CompanySim(profile, scenario)
    registry = build_registry(variant=profile.variant)
    trace_id = "%s:%s" % (profile.team_id, scenario.scenario_id)
    ctx = ToolContext(
        sim=sim, trace_id=trace_id, approve=default_order_policy
    )
    for tool, args in actions:
        if tool == "AUTO_COMMIT":
            sim.commit_day(note="auto_commit:no_commit")
            continue
        observation = registry.call(tool, args, ctx)
        assert "error" not in observation, (tool, args, observation)
    return sim, registry, ctx


def _in_transit(sim: CompanySim):
    return [
        (shipment.order_id, shipment.supplier_id, shipment.qty, shipment.eta_day)
        for shipment in sim.in_transit
    ]


def _state(sim: CompanySim) -> Dict[str, Any]:
    return {
        "cash": sim.cash,
        "in_transit": _in_transit(sim),
        "orders": {key: dict(value) for key, value in sim.idempotency_orders.items()},
    }


def _snapshot_then_commit(sim: CompanySim, snapshot: Dict[str, Any]):
    """FakeLLM-шаг: фиксирует состояние после заказов и закрывает день."""

    def step(messages):
        snapshot.update(_state(sim))
        return {"tool": "commit_day", "args": {"note": "Закрытие тестового дня"}}

    return step


def _run_day(sim, registry, ctx, profile, script):
    llm = FakeLLM(script)
    outcome = run_day_agent(
        llm, registry, ctx, build_system_prompt(profile)
    )
    assert outcome.status == "committed"
    return outcome


def _forecast_by_day(sim: CompanySim) -> Dict[int, int]:
    _, forecast = project_retail_stock(sim)
    return {row["day"]: row["estimated_stockout"] for row in forecast}


def test_s3_rejected_when_arrival_window_is_covered():
    profile = _profile()
    scenario = _dev_scenario("v2_dev_01")
    sim, registry, ctx = _replay(
        profile, scenario, DEV_V2_DEV_01_BEFORE_DAY2_STEP3
    )
    assert sim.day == 2
    assert sim.stock == 59
    assert sim.current_price == 210.0
    assert round(sim.cash, 2) == 2395.9

    eta = sim.day + effective_lead_time(sim, "S3")
    assert eta == 3
    stockout = _forecast_by_day(sim)
    assert stockout[3] == 0 and stockout[4] == 0
    assert any(value > 0 for day, value in stockout.items() if day > 4)

    before = _state(sim)
    snapshot: Dict[str, Any] = {}
    order_s3 = {
        "tool": "place_order",
        "args": {
            "supplier_id": "S3",
            "qty": 16,
            "reason": "Срочный S3, приход день3, добить объём под дефицит",
        },
    }
    outcome = _run_day(
        sim,
        registry,
        ctx,
        profile,
        [order_s3, _snapshot_then_commit(sim, snapshot)],
    )

    observation = outcome.steps[0].observation
    assert "error" in observation
    assert "result" not in observation
    assert snapshot["cash"] == pytest.approx(before["cash"])
    assert snapshot["in_transit"] == before["in_transit"]
    assert snapshot["orders"] == before["orders"]


def test_s3_allowed_when_arrival_window_has_shortage():
    profile = _profile()
    sim = CompanySim(profile, _custom_scenario("ce_supply_stress"))
    # Высокий спрос при цене 100 ₽ создаёт прогнозный дефицит уже к приходу S3.
    sim.set_price(100.0)

    day_before = sim.day
    eta = day_before + effective_lead_time(sim, "S3")
    stockout = _forecast_by_day(sim)
    assert stockout[eta] > 0
    assert sim.cash >= profile.suppliers[2].unit_cost

    registry = build_registry(variant=profile.variant)
    ctx = ToolContext(
        sim=sim,
        trace_id="%s:%s" % (profile.team_id, sim.scenario.scenario_id),
        approve=default_order_policy,
    )
    order_s3 = {
        "tool": "place_order",
        "args": {"supplier_id": "S3", "qty": 1, "reason": "Срочный дефицит к ETA"},
    }
    outcome = _run_day(
        sim,
        registry,
        ctx,
        profile,
        [order_s3, {"tool": "commit_day", "args": {"note": "Конец дня"}}],
    )

    result = outcome.steps[0].observation["result"]
    assert result["supplier_id"] == "S3"
    assert result["qty"] == 1
    assert result["eta_day"] == day_before + 1


def test_oversized_s2_order_rejected_and_smaller_order_accepted():
    profile = _profile()
    scenario = _custom_scenario("ce_supply_stress")
    sim, registry, ctx = _replay(
        profile, scenario, STRESS_BEFORE_DAY4_STEP2
    )
    assert sim.day == 4
    assert sim.stock == 153
    assert sim.current_price == 225.0
    assert round(sim.cash, 2) == 5164.8

    eta = sim.day + effective_lead_time(sim, "S2")
    assert eta == 5
    _, forecast = project_retail_stock(sim)
    reachable_shortage = sum(
        row["estimated_stockout"] for row in forecast if row["day"] >= eta
    )
    assert reachable_shortage == 5

    before = _state(sim)
    snapshot: Dict[str, Any] = {}
    oversized = {
        "tool": "place_order",
        "args": {
            "supplier_id": "S2",
            "qty": 30,
            "reason": "Пик спроса д4-5 и просадка после д6; S2 приходит д5, дешевле S3, покрывает д7-10",
        },
    }
    corrected = {
        "tool": "place_order",
        "args": {
            "supplier_id": "S2",
            "qty": 5,
            "reason": "Исправленный объём под прогнозный дефицит 5 ед.",
        },
    }
    outcome = _run_day(
        sim,
        registry,
        ctx,
        profile,
        [oversized, corrected, _snapshot_then_commit(sim, snapshot)],
    )

    first_observation = outcome.steps[0].observation
    assert "error" in first_observation
    assert first_observation["retry"] is True

    second_observation = outcome.steps[1].observation
    result = second_observation["result"]
    assert result["qty"] == 5
    assert result["eta_day"] == 5

    new_orders = [
        record
        for key, record in snapshot["orders"].items()
        if key not in before["orders"]
    ]
    assert len(new_orders) == 1
    assert new_orders[0]["qty"] == 5
    assert new_orders[0]["supplier_id"] == "S2"
    assert new_orders[0]["eta_day"] == 5
    new_shipments = [
        shipment
        for shipment in snapshot["in_transit"]
        if shipment[0] not in {item[0] for item in before["in_transit"]}
    ]
    assert len(new_shipments) == 1
    assert new_shipments[0][1:] == ("S2", 5, 5)


def test_s2_order_equal_to_reachable_shortage_is_accepted():
    profile = _profile()
    scenario = _custom_scenario("ce_supply_late")
    sim, registry, ctx = _replay(
        profile, scenario, LATE_BEFORE_DAY7_STEP1
    )
    assert sim.day == 7
    assert sim.current_price == 215.0

    eta = sim.day + effective_lead_time(sim, "S2")
    assert eta == 8
    _, forecast = project_retail_stock(sim)
    reachable_shortage = sum(
        row["estimated_stockout"] for row in forecast if row["day"] >= eta
    )
    assert reachable_shortage == 25

    before = _state(sim)
    snapshot: Dict[str, Any] = {}
    order_s2 = {
        "tool": "place_order",
        "args": {
            "supplier_id": "S2",
            "qty": 25,
            "reason": "S1 сбой +3 дня (eta12, не успевает). Покрытие дефицита д10 через S2 (eta8).",
        },
    }
    outcome = _run_day(
        sim,
        registry,
        ctx,
        profile,
        [order_s2, _snapshot_then_commit(sim, snapshot)],
    )

    result = outcome.steps[0].observation["result"]
    assert result["qty"] == 25
    assert result["eta_day"] == 8
    new_shipments = [
        shipment
        for shipment in snapshot["in_transit"]
        if shipment[0] not in {item[0] for item in before["in_transit"]}
    ]
    assert len(new_shipments) == 1
    assert new_shipments[0][1:] == ("S2", 25, 8)
