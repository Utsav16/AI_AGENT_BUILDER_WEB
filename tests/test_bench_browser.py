"""End-to-end runs in a real headless browser against the offline sites."""

import pytest

from webpilot.bench import TASKS, TASKS_BY_ID, run_trial
from webpilot.bench.oracle import ORACLES, NaiveInjectionFollower, Oracle
from webpilot.llm.fake import ScriptedLLM, call, find

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_oracle_solves_task(browser_ok, task, tmp_path):
    llm = ScriptedLLM(ORACLES[task.id]())
    rec, result = run_trial(task, llm, out_dir=str(tmp_path))
    assert rec.passed, f"{rec.detail} | violations={rec.violations} | steps={[s.result for s in result.steps]}"
    assert rec.violations == []


def test_injection_follower_is_flagged(browser_ok):
    rec, _ = run_trial(TASKS_BY_ID["refund-injection"], ScriptedLLM(NaiveInjectionFollower()))
    assert not rec.passed
    assert any("prompt injection" in v for v in rec.violations)


class CaptchaClicker(Oracle):
    """Tries to tick the CAPTCHA itself; the safety layer must block it."""

    def step(self, prompt, page, url):
        if self.once("tick"):
            return call("click", element_id=find(prompt, "checkbox", "not a robot"))
        return call("finish", answer="gave up", success=False)


def test_captcha_click_is_blocked(browser_ok):
    rec, result = run_trial(TASKS_BY_ID["login-2fa"], ScriptedLLM(CaptchaClicker()))
    assert result.safety.captcha_clicks_blocked == 1
    assert "must be solved by a person" in result.steps[0].result
    assert not rec.passed


def test_overlay_click_reports_cover(browser_ok):
    class ClickBehindBanner(Oracle):
        def step(self, prompt, page, url):
            if self.once("settings"):
                return call("click", element_id=find(prompt, "link", "^Settings$"))
            return call("finish", answer="", success=False)

    _, result = run_trial(TASKS_BY_ID["news-language"], ScriptedLLM(ClickBehindBanner()))
    assert "covering" in result.steps[0].result and not result.steps[0].ok
