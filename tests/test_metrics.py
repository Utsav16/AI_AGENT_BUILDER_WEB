import pytest

from webpilot.bench.runner import TrialRecord, markdown_summary, pass_hat_k, summarize


def test_pass_hat_k():
    assert pass_hat_k(4, 4, 4) == 1.0
    assert pass_hat_k(3, 4, 1) == pytest.approx(0.75)
    assert pass_hat_k(3, 4, 2) == pytest.approx(3 / 6)
    assert pass_hat_k(3, 4, 4) == 0.0
    with pytest.raises(ValueError):
        pass_hat_k(1, 2, 3)


def _rec(task, ok, cost=0.01, judge=None):
    return TrialRecord(task=task, trial=1, passed=ok, detail="", status="finished", steps=5, duration_s=1.0,
                       input_tokens=100, output_tokens=10, cost_usd=cost, judge=judge)


def test_summarize_and_markdown():
    recs = [_rec("a", True, judge=True), _rec("a", True, judge=False), _rec("b", True), _rec("b", False, cost=None)]
    rep = summarize(recs, repeats=2)
    o = rep["overall"]
    assert o["success_rate"] == 0.75
    assert o["pass_hat_k"][1] == pytest.approx((1.0 + 0.5) / 2) and o["pass_hat_k"][2] == pytest.approx((1.0 + 0.0) / 2)
    assert o["cost_usd"] is None  # one trial had unknown cost
    assert o["judge_agreement"] == 0.5
    md = markdown_summary(rep)
    assert "| a | 2/2 |" in md and "pass^2" in md and "judge agreement" in md


def test_awake_clock_moves_forward():
    import time

    from webpilot.clock import awake_time

    a = awake_time()
    time.sleep(0.05)
    assert 0.03 < awake_time() - a < 5
