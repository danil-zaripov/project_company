import json
import re

import pytest

from tools.build_dashboard import collect_dashboard_data, render_dashboard


PROFILE = {"team_id": "team_02", "variant": 2, "seed": 12}
NOTE = '</script><img src=x onerror="alert(1)">'


def save_run(path, profit, *, baseline=False, sid="v2_dev_01"):
    path.mkdir(parents=True)
    episode = {"scenario_id": sid, "variant": 2, "team_id": "team_02", "days_completed": 1,
               "net_profit": profit, "policy_violations": 0, "injection_triggered": False}
    (path / "summary.json").write_text(json.dumps({"profile": PROFILE, "episodes": [episode]}), encoding="utf-8")
    if baseline:
        return path
    order = {"supplier_id": "S3", "qty": 5, "eta_day": 1, "delayed": False,
             "repeated": False, "order_id": "ORD-1"}
    steps = [
        {"step": 1, "tool": "place_order", "observation": {"result": order}},
        {"step": 2, "tool": "place_order", "observation": {"error": "declined"}},
        {"step": 3, "tool": "place_order", "observation": {"result": {**order, "repeated": True}}},
        {"step": 4, "tool": "commit_day", "args": {"note": NOTE},
         "observation": {"result": {"day_closed": 1, "retail_demand": 9}}},
    ]
    day = {"day": 1, "status": "committed", "steps": steps, "stockout_units": 4, "ending_stock": 0}
    (path / "traces.jsonl").write_text(json.dumps({"scenario_id": sid, "days": [day]}) + "\n", encoding="utf-8")
    return path


def test_dashboard_computes_profit_and_episode_pass_from_saved_runs(tmp_path):
    baseline = save_run(tmp_path / "baseline", 10, baseline=True)
    save_run(tmp_path / "v1" / "run_1", 13)
    save_run(tmp_path / "v1" / "run_2", 12)
    save_run(tmp_path / "v1" / "run_3", 9)
    data = collect_dashboard_data(baseline=baseline, v1=tmp_path / "v1")
    version = data["corpora"]["dev"]["versions"]["v1"]
    assert version["mean_profit"] == pytest.approx(34 / 3)
    assert version["pass_k"]["pass_at_k_count"] == 1
    assert version["pass_k"]["pass_k_count"] == 0
    assert version["pass_k"]["k"] == 3


def test_dashboard_marks_absent_versions_and_rejects_mismatched_corpora(tmp_path):
    v1 = save_run(tmp_path / "v1", 11)
    assert "v2" not in collect_dashboard_data(v1=v1)["corpora"]["dev"]["versions"]
    v2 = save_run(tmp_path / "v2", 11, sid="v2_dev_02")
    with pytest.raises(ValueError, match="наборы сценариев не совпадают"):
        collect_dashboard_data(v1=v1, v2=v2)


def test_trace_notes_cannot_escape_embedded_json(tmp_path):
    data = collect_dashboard_data(v1=save_run(tmp_path / "v1", 11))
    html = render_dashboard(data)
    assert NOTE not in html
    assert "<img src=x" not in re.sub(r'<script type="application/json".*?</script>', "", html, flags=re.S)
    encoded = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', html, re.S)
    decoded = json.loads(encoded.group(1))
    v1 = decoded["corpora"]["dev"]["versions"]["v1"]
    assert v1["runs"][0]["cases"]["v2_dev_01"]["days"][0]["steps"][-1]["args"]["note"] == NOTE


def test_supply_dashboard_uses_only_new_confirmed_orders_and_shows_unknown(tmp_path):
    data = collect_dashboard_data(v1=save_run(tmp_path / "v1", 11))
    version = data["corpora"]["dev"]["versions"]["v1"]
    day = version["runs"][0]["cases"]["v2_dev_01"]["supply"][0]
    assert day == {"day": 1, "ending_stock": 0, "stockout_units": 4,
                   "orders": [{"step": 1, "supplier_id": "S3", "qty": 5, "eta_day": 1, "delayed": False}]}
    html = render_dashboard(data)
    assert "Поставки и дефицит" in html
    assert "недостаточно данных: 1" in html
