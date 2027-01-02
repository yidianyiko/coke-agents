import json
import os
import sys

import pytest

from evals import run_eval as runner


@pytest.mark.parametrize("option", ["--k", "--jobs"])
def test_positive_options(monkeypatch, option):
    monkeypatch.setattr(sys, "argv", ["run_eval", option, "0"])
    monkeypatch.setattr(runner, "CASES_PATH", None)
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2


def test_selection(monkeypatch, tmp_path):
    path = tmp_path / "cases.json"
    monkeypatch.setattr(runner, "CASES_PATH", path)
    cases = [{"id": "a"}, {"id": "b", "tags": ["x"]}]
    path.write_text(json.dumps(cases))
    assert runner._select_cases("core", None, "a, b") == cases
    with pytest.raises(ValueError, match="a"):
        runner._select_cases("core", "x", "a,b")
    path.write_text(json.dumps(cases * 2))
    with pytest.raises(ValueError, match="Duplicate"):
        runner._select_cases("core", None, "b")


def test_report():
    cases = [{"id": "a"}]
    rows = [{"id": "a", "trial": 1, "passed": True, "latency_s": 1}]
    partial = runner._report(cases, rows, 2)
    assert not partial["complete"] and not partial["passed_cases"]
    rows.append(dict(rows[0], trial=2))
    report = runner._report(cases, rows, 2)
    assert report["complete"] and report["passed_cases"] == 1
    with pytest.raises(ValueError):
        runner._compare_reports(report, dict(report, fingerprint="other"))
    with pytest.raises(ValueError):
        runner._compare_reports(report, partial)


def _fake_trial(case, trial):
    if trial == 2:
        raise RuntimeError("simulated")
    return dict(id=case["id"], trial=trial, passed=True, latency_s=1, pid=os.getpid())


def test_offline_pool(monkeypatch, tmp_path):
    path = tmp_path / "cases.json"
    path.write_text('[{"id":"a"}]')
    monkeypatch.setattr(runner, "CASES_PATH", path)
    monkeypatch.setattr(runner, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(runner, "_worker", _fake_trial)
    monkeypatch.setattr(sys, "argv", ["run_eval"])
    snapshots = []
    replace = runner.Path.replace

    def record_checkpoint(source, target):
        result = replace(source, target)
        if target.parent == runner.REPORTS_DIR:
            snapshots.append(json.loads(target.read_text()))
        return result

    monkeypatch.setattr(runner.Path, "replace", record_checkpoint)
    assert runner.main() == 1
    assert [len(r["results"]) for r in snapshots] == [0, 1, 2]
    assert [r["complete"] for r in snapshots] == [False, False, True]
    report = json.loads(next(runner.REPORTS_DIR.glob("*.json")).read_text())
    assert report["jobs"] == 4 and report["k"] == 2
    assert report["complete"] and report["error_count"] == 1
    assert report["results"][0]["pid"] != os.getpid()
    assert "RuntimeError" in report["results"][1]["error"]


def test_error_only_comparison(capsys):
    cases = [{"id": "a"}]
    report = runner._report(
        cases, [dict(id="a", trial=1, passed=False, error="offline")], 1
    )
    report["fingerprint"] = runner._fingerprint(cases, 1)
    runner._compare_reports(report, report)
    assert "N/A" in capsys.readouterr().out
    assert report["fingerprint"] != runner._fingerprint(cases, 2)
    assert report["fingerprint"] != runner._fingerprint(
        [dict(id="a", turns=["new"])], 1
    )
