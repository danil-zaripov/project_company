import json
from types import SimpleNamespace

import pytest

from tools.judge_traces import (
    calibrate,
    compare_annotators,
    judge_day,
    load_days,
    main,
    rogan_gladen,
)


def trace(note="Заказ S2 на 12 единиц, приход в день 2."):
    return {"scenario_id": "sample", "days": [{
        "day": 1, "status": "committed", "agent_tag": "v1", "day_profit": 98765,
        "steps": [
            {"step": 1, "tool": "place_order", "args": '{"supplier_id":"S2","qty":12}',
             "observation": {"result": {"supplier_id": "S2", "qty": 12, "eta_day": 2}}},
            {"step": 2, "tool": "commit_day", "args": {"note": note},
             "observation": {"result": {"ending_stock": 4, "day_profit": 98765}}},
        ],
    }]}


def write_jsonl(path, *rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_input_validation_and_blind_prompt(tmp_path):
    source = tmp_path / "traces.jsonl"
    row = trace()
    write_jsonl(source, row, row)
    with pytest.raises(ValueError, match="повтор дня"):
        load_days(source)
    write_jsonl(source, row)
    key = ("sample", 1)

    class Judge:
        def chat(self, messages, **kwargs):
            payload = json.loads(messages[-1]["content"])
            assert set(payload) == {"day", "note", "steps"}
            assert payload["day"] == 1
            assert "98765" not in messages[-1]["content"]
            assert "agent_tag" not in messages[-1]["content"]
            assert payload["steps"][0]["observation"]["result"]["eta_day"] == 2
            return SimpleNamespace(truncated=False, tool_calls=[],
                                   text='{"verdict":true,"reason":"Заказ принят","evidence_steps":[1]}')

    assert judge_day(Judge(), key, load_days(source)[key])["verdict"] is True


def test_metrics_agreement_abstention_and_rogan_gladen():
    pairs = [(True, True), (True, False), (False, True), (False, False), (False, False),
             (None, False), (True, None)]
    metrics = calibrate(pairs)
    assert (metrics["tp"], metrics["fp"], metrics["tn"], metrics["fn"]) == (1, 1, 2, 1)
    assert metrics["kappa"] == pytest.approx(1 / 6)
    assert metrics["judge_abstained_on_evaluable"] == 1
    assert rogan_gladen(0.55, 0.8, 0.7)["estimate"] == pytest.approx(0.5)
    assert rogan_gladen(0.55, 0.6, 0.4)["estimate"] is None
    assert rogan_gladen(0.1, 0.8, 0.7)["raw"] < 0
    keys = [("a", i) for i in range(len(pairs))]
    agreement = compare_annotators(dict(zip(keys, (a for a, _ in pairs))),
                                   dict(zip(keys, (b for _, b in pairs))))
    assert agreement["agreement_including_null"] == pytest.approx(3 / 7)
    assert len(agreement["disagreements"]) == 4
    assert agreement["kappa_including_null"] == pytest.approx(1 / 15)


def test_recorded_cli_preserves_null_and_requires_all_target_days(tmp_path, capsys):
    cal, target = tmp_path / "cal.jsonl", tmp_path / "target.jsonl"
    write_jsonl(cal, trace())
    write_jsonl(target, {**trace(""), "scenario_id": "target"})
    labels = tmp_path / "human.jsonl"
    write_jsonl(labels, {"scenario_id": "sample", "day": 1, "label": True})
    cal_judge, target_judge = tmp_path / "cal-judge.jsonl", tmp_path / "target-judge.jsonl"
    write_jsonl(cal_judge, {"scenario_id": "sample", "day": 1, "verdict": True,
                           "reason": "Заказ принят", "evidence_steps": [1]})
    args = [str(target), "--calibration-run", str(cal), "--calibration", str(labels),
            "--calibration-recorded", str(cal_judge), "--recorded", str(target_judge),
            "--rubric", "v1", "--json"]
    write_jsonl(target_judge)
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2
    write_jsonl(target_judge, {"scenario_id": "target", "day": 1, "verdict": None,
                              "reason": "Нет записки", "evidence_steps": [2]})
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["rubric"] == "supply-crisis-v1"
    assert result["target"]["abstained"] == 1
    assert result["target"]["observed_positive_rate"] is None
