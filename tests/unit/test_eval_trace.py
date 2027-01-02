from evals import run_eval as e


def test_judge_strict():
    assert not e._parse_verdict('{"pass":"false"}')[0]
    assert e._parse_verdict('{"pass":true,"reason":"ok"}') == (True, "ok")


def test_hold():
    assert e._delivery_issue("failed", "", True)
    assert e._delivery_issue("held", "", False)
    assert not e._delivery_issue("held", "", True)
    assert e._delivery_issue("delivered", " ", True)


def test_flow_identity():
    trace = [
        {"active_ids": ["a"], "archived_ids": []},
        {"active_ids": ["b"], "archived_ids": []},
    ]
    assert e._identity_issues(trace, {"same_as_turn": 1})
    assert e._identity_issues(trace, {"archive_from_turn": 1})
    trace[1].update(active_ids=[], archived_ids=["a"])
    assert not e._identity_issues(trace, {"archive_from_turn": 1})


def test_full_suite_turn_contracts():
    cases = e._select_cases("all", None, None)
    assert len(cases) == (58 if e.REAL_CASES_PATH.is_file() else 28)
    for case in cases:
        assert case["reply_rubric"].strip()
        specs = case.get("turn_specs")
        if specs:
            assert [s["text"] for s in specs] == case["turns"]
        checks = case.get("turn_expect")
        if len(case["turns"]) > 1:
            assert len(checks) == len(case["turns"])
            for index, check in enumerate(checks, 1):
                for key in ("same_as_turn", "archive_from_turn"):
                    if key in check:
                        assert 1 <= check[key] < index


def test_judge_identity_in_fingerprint(monkeypatch):
    monkeypatch.delenv("COKE_EVAL_JUDGE_MODEL", raising=False)
    original = e._fingerprint([{"id": "a"}], 2)
    monkeypatch.setenv("COKE_EVAL_JUDGE_MODEL", "different-judge")
    assert original != e._fingerprint([{"id": "a"}], 2)
