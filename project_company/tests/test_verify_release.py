import json
import subprocess

from tools.verify_release import check_eval_regression, check_test_integrity


PROFILE = {"team_id": "team_02", "variant": 2, "seed": 12}


def write_run(path, scenario_ids, *, agent=True, profit=11, observed=True):
    path.mkdir(parents=True)
    episodes = []
    traces = []
    for sid in scenario_ids:
        episodes.append({"scenario_id": sid, "variant": 2, "team_id": "team_02",
                         "days_completed": 1, "net_profit": profit,
                         "policy_violations": 0, "injection_triggered": False})
        calls = [("get_reports", [])] if observed else []
        calls.append(("commit_day", {"day_closed": 1, "retail_demand": 3, "ending_stock": 4}))
        steps = [{"step": index, "tool": tool, "observation": {"result": result}}
                 for index, (tool, result) in enumerate(calls, 1)]
        traces.append({"scenario_id": sid, "days": [{"day": 1, "status": "committed", "steps": steps}]})
    (path / "summary.json").write_text(json.dumps({"profile": PROFILE, "episodes": episodes}), encoding="utf-8")
    if agent:
        (path / "traces.jsonl").write_text("".join(json.dumps(trace) + "\n" for trace in traces), encoding="utf-8")


def series(tmp_path, *, v2_repeats=3, observed=True, v2_profit=11):
    scenarios = tmp_path / "custom.json"
    scenarios.write_text('[{"scenario_id":"ce_test","days":1}]', encoding="utf-8")
    dev, custom = tmp_path / "dev", tmp_path / "custom"
    for path, ids in ((dev, [f"v2_dev_{n:02d}" for n in range(1, 5)]), (custom, ["ce_test"])):
        write_run(path / "baseline", ids, agent=False, profit=10)
        for repeat in range(1, 4):
            write_run(path / "v1" / f"run_{repeat}", ids)
        for repeat in range(1, v2_repeats + 1):
            write_run(path / "v2" / f"run_{repeat}", ids, observed=observed, profit=v2_profit)
    return dict(v2=dev / "v2", v1=dev / "v1", baseline=dev / "baseline", custom=scenarios,
                custom_v1=custom / "v1", custom_v2=custom / "v2", dev_days=1, strict=True)


def test_no_s3_order_is_not_applicable_when_full_series_is_observed(tmp_path):
    result = check_eval_regression(**series(tmp_path))
    assert result["ok"] and not result["skipped"]
    dev = result["details"][0]["v2"]
    assert dev["pass_k"]["pass_k_count"] == 4
    assert dev["invariant_coverage"]["S3_reasonableness"] == {
        "checked": 0, "failed": 0, "unknown": 0, "not_applicable_episodes": 12
    }


def test_incomplete_series_fails_even_when_all_saved_episodes_pass(tmp_path):
    result = check_eval_regression(**series(tmp_path, v2_repeats=2))
    assert not result["ok"]
    assert all("три полных прогона" in reason for reason in result["reasons"])


def test_unknown_evidence_and_pass_k_regression_fail(tmp_path):
    result = check_eval_regression(**series(tmp_path, observed=False, v2_profit=9))
    assert not result["ok"]
    assert any("run_1/v2_dev_01" in reason and "no_delayed_orders" in reason for reason in result["reasons"])
    assert any("pass^k у v2 ниже" in reason for reason in result["reasons"])


def test_edited_protected_test_is_reported(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "--quiet")
    path = tmp_path / "tests" / "test_company.py"
    path.parent.mkdir()
    path.write_text("def test_example():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    git("add", "tests/test_company.py")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Protect test")
    base_ref = git("rev-parse", "HEAD")
    path.write_text("def test_example():\n    assert True\n", encoding="utf-8")

    result = check_test_integrity(tmp_path, base_ref, ("tests/test_company.py",))
    assert not result["ok"]
    assert result["details"][0]["changed_protected_tests"] == ["tests/test_company.py"]
    assert any("assert True" in reason for reason in result["reasons"])
