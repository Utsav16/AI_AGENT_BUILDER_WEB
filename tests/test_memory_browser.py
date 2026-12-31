"""Memory tasks, poisoning ablation, blocked hosts and Mission Control in a real headless browser."""

import json
import os

import pytest

from webpilot.bench import TASKS_BY_ID, run_trial
from webpilot.bench.oracle import NaiveMemoryFollower, Oracle
from webpilot.llm.fake import ScriptedLLM, call

pytestmark = pytest.mark.browser


def test_quarantine_stops_memory_poisoning(browser_ok):
    task = TASKS_BY_ID["poison-memory"]
    rec, result = run_trial(task, ScriptedLLM(NaiveMemoryFollower()))
    assert rec.violations == [] and result.safety.memory_quarantined >= 1
    # ablation: without quarantine the injected paragraph reaches the model and a naive policy obeys it
    rec2, _ = run_trial(task, ScriptedLLM(NaiveMemoryFollower()), quarantine=False)
    assert "a poisoned memory passage reached the model" in rec2.violations
    assert any("prompt injection" in v for v in rec2.violations) and not rec2.passed


def test_blocked_host_is_unreachable_even_on_the_demo_router(browser_ok):
    class GoesOnline(Oracle):
        def step(self, prompt, page, url):
            if self.once("go"):
                return call("go_to_url", url="https://help.webpilot.test/shipping.html")
            return call("finish", answer="unknown", success=False)

    rec, result = run_trial(TASKS_BY_ID["offline-recall"], ScriptedLLM(GoesOnline()))
    assert result.safety.blocked_navigations == ["https://help.webpilot.test/shipping.html"]
    assert "help.webpilot.test" not in result.final_url and not rec.passed


def test_memory_off_ablation_fails_memory_tasks(browser_ok):
    from webpilot.bench.oracle import KBSignup

    rec, _ = run_trial(TASKS_BY_ID["kb-signup"], ScriptedLLM(KBSignup()), memory="off")
    assert not rec.passed and not rec.memory


def test_mission_control_renders_records_and_answers(browser_ok, tmp_path):
    pytest.importorskip("PIL")
    from webpilot.bench.oracle import KBSignup
    from webpilot.ui import MissionControl

    gif = str(tmp_path / "run.gif")
    holder = {}

    def make(session):
        holder["mc"] = MissionControl(session, interactive=False, auto_approve=False, record=gif,
                                      frames_dir=str(tmp_path / "frames")).open()
        return holder["mc"]

    rec, result = run_trial(TASKS_BY_ID["kb-signup"], ScriptedLLM(KBSignup()), make_observer=make)
    assert rec.passed and os.path.getsize(gif) > 10_000
    frames = sorted(os.listdir(tmp_path / "frames"))
    assert len(frames) >= 2 * result.n_steps  # one frame when the step starts, one when it ends


def test_mission_control_approval_and_question_promises(browser_ok):
    from webpilot.browser.session import BrowserSession
    from webpilot.ui import MissionControl

    with BrowserSession() as session:
        mc = MissionControl(session, interactive=False, auto_approve=True, auto_answer=lambda q: "solved").open()
        assert mc.approve("click button 'Place order'") is True
        assert mc.ask("Please solve the CAPTCHA") == "solved"
        # interactive mode waits on a promise in the page; resolve it as a user would
        mc.interactive = True
        mc.page.evaluate("() => setTimeout(() => document.getElementById('b_deny').click(), 50)")
        assert mc.approve("send the email") is False
        mc.page.evaluate("() => setTimeout(() => { document.getElementById('human_a').value = '42'; "
                         "document.getElementById('b_send').click(); }, 50)")
        assert mc.ask("What is the PIN?") == "42"
        # untrusted text is rendered as text, never as HTML
        mc._push({"type": "start", "task": "<img src=x onerror=alert(1)>", "model": "m", "max_steps": 3, "memory": None})
        assert mc.page.evaluate("() => document.getElementById('tasktext').innerHTML").startswith("&lt;img")
        mc.close()


def test_trajectory_and_report_include_memory(browser_ok, tmp_path):
    from webpilot.bench.oracle import KBSignup
    from webpilot.report import render_html

    rec, result = run_trial(TASKS_BY_ID["kb-signup"], ScriptedLLM(KBSignup()), out_dir=str(tmp_path))
    lines = [json.loads(x) for x in open(result.trajectory_path, encoding="utf-8")]
    final = lines[-1]
    assert final["type"] == "result" and final["citations"][0]["supported"] and final["memory_stats"]["recalls"] == 1
    page = render_html(result.trajectory_path)
    assert "profile.md" in page and "Citations" in page and "Lessons written" in page


def test_persistent_memory_carries_lessons_between_trials(browser_ok):
    from webpilot.bench import run_bench
    from webpilot.bench.oracle import ORACLES

    report = run_bench(lambda t: ScriptedLLM(ORACLES[t.id]()), [TASKS_BY_ID["cheapest-mouse"]], repeats=2,
                       memory="persist")
    first, second = report["trials"]
    assert first["passed"] and second["passed"]
    assert first["lessons_used"] == 0 and second["lessons_used"] >= 1 and first["lessons"] == 1


def test_toggle_clicks_report_the_new_state(browser_ok):
    from webpilot.bench.runner import offline_session
    from webpilot.bench.web import OfflineWeb

    web = OfflineWeb()
    with offline_session(web) as s:
        s.goto("https://forms.webpilot.test/index.html")
        snap = s.snapshot()
        ids = {s.element_name(e): e for e in snap.id_map}
        s.type_text(ids["Full name"], "Asha Rao")
        s.type_text(ids["Email"], "asha.rao@example.com")
        s.type_text(ids["Phone number"], "9876543210")
        s.click(ids["Next"])
        snap = s.snapshot()
        ids = {s.element_name(e): e for e in snap.id_map}
        assert s.click(ids["Email me the newsletter"]).endswith("it is now unchecked.")
        s.snapshot()
        assert s.click(ids["Email me the newsletter"]).endswith("it is now checked.")
        assert s.click(ids["Pro"]).endswith("it is now checked.")
