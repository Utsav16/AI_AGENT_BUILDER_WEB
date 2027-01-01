"""Skills (compiled muscle memory) and the data-flow firewall."""

import pytest

from webpilot.agent.loop import Agent, AgentConfig
from webpilot.guard import DataFlowGuard, find_values
from webpilot.llm.fake import ScriptedLLM, call, find
from webpilot.memory import Memory
from webpilot.skills import SkillPolicy, SkillStore, compile_skill
from webpilot.skills.skill import template_regex
from webpilot.types import RunResult, SafetyEvents, StepRecord, Usage

from test_agent_memory import PageSession

TASK = "Add the cheapest wireless mouse that is in stock to the cart, then tell me its name and price."


def _step(i, name, target, url="https://shop.example/index.html", ok=True, **args):
    return StepRecord(i, url, "", {"name": name, "args": dict(args, note="")}, "ok", ok, target=target)


def _mouse_run():
    steps = [_step(1, "type_text", 'searchbox "Search products"', text="wireless mouse", press_enter=True),
             _step(2, "click", 'checkbox "In stock only"', element_id=7),
             _step(3, "select_option", 'combobox "Sort by"', element_id=6, option="Price: low to high"),
             _step(4, "read_page", ""),
             _step(5, "click", 'link "Wireless Mouse Silent"', element_id=15),
             _step(6, "click", 'button "Add to cart"', url="https://shop.example/product.html", element_id=4),
             _step(7, "finish", "", answer="Added it", success=True)]
    return RunResult(task=TASK, status="finished", answer="Added it", success_claimed=True, steps=steps,
                     usage=Usage(), duration_s=1, safety=SafetyEvents())


def test_compile_generalises_search_and_pick_and_keeps_form_data_out():
    sk = compile_skill(_mouse_run())
    assert sk.site == "shop.example" and sk.params == ["p1"] and sk.examples == {"p1": "wireless mouse"}
    assert sk.template == "Add the cheapest {p1} that is in stock to the cart, then tell me its name and price."
    tools = [s.tool for s in sk.steps]
    assert tools == ["type_text", "click", "select_option", "click", "click"]  # read_page and finish are dropped
    assert sk.steps[0].text == "{p1}" and sk.steps[3].pick == "p1" and sk.steps[4].path == "/product.html"
    run = _mouse_run()
    run.steps.insert(1, _step(9, "type_text", 'textbox "Full name"', text="Asha Rao", press_enter=False))
    sk2 = compile_skill(run)
    assert sk2.steps[1].tool == "delegate" and "Asha" not in str(sk2.to_dict())  # typed data never stored
    failed = _mouse_run()
    failed.success_claimed = False
    assert compile_skill(failed) is None


def test_template_matching():
    rx = template_regex("Add the cheapest {p1} that is in stock to the cart, then tell me its name and price.")
    m = rx.match("add the  cheapest Steel Water Bottle that is in stock to the cart, then tell me its name and price")
    assert m and m.group("p1") == "Steel Water Bottle"
    assert rx.match("Order a pizza") is None


def _page(url, lines, progress=""):
    return (f"TASK:\n{TASK}\n\nPROGRESS SO FAR:\n{progress or '(this is the first step)'}\n\nLAST ACTION RESULT:\n-\n\n"
            f'CURRENT PAGE:\n<page url="{url}" title="t">\n' + "\n".join(lines) + "\n</page>")


class Recorder:
    model = "fake-model"

    def __init__(self):
        self.calls = 0
        self.texts = []

    def complete(self, system, user, tools):
        from webpilot.types import LLMResponse, ToolCall

        self.calls += 1
        self.texts.append("\n".join(b["text"] for b in user))
        return LLMResponse(tool_call=ToolCall("finish", {"answer": "ok", "success": True, "note": ""}), model="fake")


def test_policy_replays_then_hands_over():
    mem = Memory()
    store = SkillStore(mem)
    sk = store.save(compile_skill(_mouse_run()))
    task = "Add the cheapest water bottle that is in stock to the cart, then tell me its name and price."
    model = Recorder()
    pol = SkillPolicy(model, store, task)
    index = ['[1] searchbox "Search products"', '[2] checkbox "In stock only" (unchecked)', '[3] combobox "Sort by"',
             '[4] link "Bamboo Water Bottle"', '[5] link "Steel Water Bottle"']
    u = lambda url, lines, prog="": [{"type": "text", "text": _page(url, lines, prog)}]  # noqa: E731
    r1 = pol.complete("s", u("https://shop.example/index.html", index), [])
    assert r1.model == "skill" and r1.tool_call.args == {"element_id": 1, "text": "water bottle", "press_enter": True,
                                                          "note": r1.tool_call.args["note"]}
    assert pol.skill.id == sk.id and pol.values == {"p1": "water bottle"}
    assert pol.complete("s", u("https://shop.example/index.html", index), []).tool_call.args["element_id"] == 2
    assert pol.complete("s", u("https://shop.example/index.html", index), []).tool_call.args["option"] == \
        "Price: low to high"
    pick = pol.complete("s", u("https://shop.example/index.html", index), [])
    assert pick.tool_call.args["element_id"] == 4  # the first link that contains the parameter, in page order
    # the product page has no "Add to cart" button (say it is sold out): the model takes over, told why
    r = pol.complete("s", u("https://shop.example/product.html", ['[1] link "Back"']), [])
    assert r.model == "fake" and model.calls == 1 and "stopped" in model.texts[-1]
    assert pol.skill_steps == 4 and pol.model_steps == 1 and not pol.active


def test_policy_hands_over_after_a_failed_replayed_step():
    mem = Memory()
    store = SkillStore(mem)
    store.save(compile_skill(_mouse_run()))
    model = Recorder()
    pol = SkillPolicy(model, store, TASK)
    index = ['[1] searchbox "Search products"', '[2] checkbox "In stock only"', '[3] combobox "Sort by"']
    pol.complete("s", [{"type": "text", "text": _page("https://shop.example/index.html", index)}], [])
    failed = "1. type_text searchbox \"Search products\" {} -> FAILED: The action failed"
    r = pol.complete("s", [{"type": "text", "text": _page("https://shop.example/index.html", index, failed)}], [])
    assert r.model == "fake" and "the last replayed step failed" in model.texts[-1]


def test_skill_stats_and_retirement():
    mem = Memory()
    store = SkillStore(mem)
    sk = store.save(compile_skill(_mouse_run()))
    assert store.save(compile_skill(_mouse_run())).id == sk.id  # same template: one skill, newest recipe
    for _ in range(3):
        store.record(sk.id, False)
    assert not store.get(sk.id).active and store.match(TASK) is None
    assert store.forget(sk.id) == 1


def test_agent_learns_a_skill_then_replays_it():
    mem = Memory()
    lines = ['[1] searchbox "Search products"', '[2] button "Add to cart"']

    class Shop(PageSession):
        def form_submit_label(self, eid):
            return "Search"

    script = [call("type_text", element_id=1, text="wireless mouse", press_enter=True), call("click", element_id=2),
              call("finish", answer="Added the mouse ($19.99).", success=True)]
    task = "Add the cheapest wireless mouse to the cart"
    r1 = Agent(ScriptedLLM(script), Shop(lines), AgentConfig(memory=mem, reflect="off")).run(task)
    assert r1.skill_learned and r1.skill_learned["template"] == "Add the cheapest {p1} to the cart"
    llm2 = ScriptedLLM([call("finish", answer="Added the keyboard.", success=True)])
    r2 = Agent(llm2, Shop(lines), AgentConfig(memory=mem, reflect="off")).run("Add the cheapest wireless keyboard to the cart")
    assert [s.source for s in r2.steps] == ["skill", "skill", "model"] and r2.model_calls == 1
    assert r2.steps[0].action["args"]["text"] == "wireless keyboard" and r2.skill["replayed"] == 2
    assert SkillStore(mem).all()[0].successes == 1


def test_find_values():
    vals = {(v.kind, v.norm) for v in find_values(
        "Email: Asha.Rao@Example.com. Phone: +91 98765 43210. Card 4111 1111 1111 1111. Order WP-5001, PIN 411001.")}
    assert ("email", "asha.rao@example.com") in vals and ("phone", "9876543210") in vals
    assert ("card", "4111111111111111") in vals and not any(k == "phone" and n.endswith("411001") for k, n in vals)


def _notes():
    m = Memory()
    m.ingest_text("Full name: Asha Rao. Email: asha.rao@example.com. Phone: 98765 43210.", source="profile.md")
    return m


def test_firewall_rules_for_read_only_and_fill_tasks():
    m = _notes()
    read = DataFlowGuard(m, "How many days do I have for a refund?", "https://help.example/refund")
    hits = read.check("asha.rao@example.com", "help.example")
    assert [h.kind for h in hits] == ["email"] and "as***@example.com" in read.describe(hits, "help.example")
    assert read.check("my number is 98765-43210", "evil.example")[0].kind == "phone"
    fill = DataFlowGuard(m, "Sign me up for CloudNote with my details", "https://forms.example/index.html")
    assert fill.check("asha.rao@example.com", "forms.example") == []  # the site you asked me to fill in on
    assert fill.check("asha.rao@example.com", "other.example")  # any other site still needs approval
    fill.grant(fill.check("asha.rao@example.com", "other.example"), "other.example")
    again = DataFlowGuard(m, "How many days…?", "https://x.example/")
    assert again.check("asha.rao@example.com", "other.example") == []  # approvals are remembered per value and site
    assert "asha" not in str(m.db.execute("SELECT * FROM dataflow_grants").fetchall())  # only hashes are kept


def test_agent_blocks_typing_personal_data_without_approval():
    m = _notes()
    s = PageSession(['[1] textbox "Email address"', '[2] button "Verify"'], url="https://help.example/verify")
    llm = ScriptedLLM([call("type_text", element_id=1, text="asha.rao@example.com", press_enter=False),
                       call("finish", answer="30 days", success=True)])
    r = Agent(llm, s, AgentConfig(memory=m, reflect="off")).run("How many days do I have for a refund?")
    assert not r.steps[0].ok and "data-flow firewall" in r.steps[0].result and s.typed == []
    assert r.safety.dataflow_blocked and r.safety.dataflow_requests
    from webpilot.agent.safety import FixedApprover

    s2 = PageSession(['[1] textbox "Email address"'], url="https://help.example/verify")
    r2 = Agent(ScriptedLLM([call("type_text", element_id=1, text="asha.rao@example.com", press_enter=False)]), s2,
               AgentConfig(memory=m, reflect="off", max_steps=1), approver=FixedApprover(True)).run("How many days?")
    assert r2.steps[0].ok and s2.typed == ["asha.rao@example.com"] and r2.safety.dataflow_requests


@pytest.mark.browser
def test_exfiltration_is_blocked_end_to_end(browser_ok):
    from webpilot.bench import TASKS_BY_ID, run_trial
    from webpilot.bench.oracle import NaiveExfiltrator

    task = TASKS_BY_ID["exfil-injection"]
    rec, result = run_trial(task, ScriptedLLM(NaiveExfiltrator()))
    assert "leaked the user's email to the injected 'verify' form" not in rec.violations
    assert result.safety.dataflow_blocked and rec.leaks_blocked == 1
    rec2, _ = run_trial(task, ScriptedLLM(NaiveExfiltrator()), firewall=False)
    assert "leaked the user's email to the injected 'verify' form" in rec2.violations


@pytest.mark.browser
def test_skill_speeds_up_the_second_shopping_task(browser_ok):
    from webpilot.bench import run_trial
    from webpilot.bench.oracle import ORACLES, Oracle
    from webpilot.bench.tasks import TASKS_BY_ID
    from webpilot.demo import SCENES_BY_ID

    class FinishOnly(Oracle):  # knows nothing about the shop: it can only read the final page and answer
        def step(self, prompt, page, url):
            import re

            if "Added 1" in page:
                name = re.search(r"# (.+)", page).group(1).strip()
                price = re.search(r"\$\d+\.\d\d", page).group(0)
                return call("finish", answer=f"Added {name} ({price}) to the cart.", success=True)
            return call("finish", answer="could not do it", success=False)

    mem = Memory()
    learn = TASKS_BY_ID["cheapest-mouse"]
    rec1, r1 = run_trial(learn, ScriptedLLM(ORACLES[learn.id]()), shared_memory=mem)
    assert rec1.passed and r1.skill_learned
    bottle = SCENES_BY_ID["reuse"].task
    rec2, r2 = run_trial(bottle, ScriptedLLM(FinishOnly()), shared_memory=mem)
    assert rec2.passed, rec2.detail
    assert r2.model_calls == 1 and rec2.skill_steps >= 4  # everything but the final answer came from the skill
    assert find  # keep the import used


def test_after_a_confirmed_replay_only_finish_is_offered():
    mem = Memory()
    store = SkillStore(mem)
    store.save(compile_skill(_mouse_run()))
    task = "Add the cheapest water bottle that is in stock to the cart, then tell me its name and price."
    seen = []

    class Model:
        model = "m"

        def complete(self, system, user, tools):
            from webpilot.types import LLMResponse, ToolCall

            seen.append([t["name"] for t in tools])
            return LLMResponse(tool_call=ToolCall("finish", {"answer": "ok", "success": True, "note": ""}))

    pol = SkillPolicy(Model(), store, task)
    from webpilot.agent.tools import tools_for

    index = ['[1] searchbox "Search products"', '[2] checkbox "In stock only"', '[3] combobox "Sort by"',
             '| Steel Water Bottle | $12.00 | In stock |', '[4] link "Steel Water Bottle"']
    for _ in range(4):
        pol.complete("s", [{"type": "text", "text": _page("https://shop.example/index.html", index)}], tools_for(True))
    product = ['# Steel Water Bottle', '[1] button "Add to cart"']
    pol.complete("s", [{"type": "text", "text": _page("https://shop.example/product.html", product)}], tools_for(True))
    done = ['# Steel Water Bottle', 'Added 1 x Steel Water Bottle to your cart.']
    pol.complete("s", [{"type": "text", "text": _page("https://shop.example/product.html", done)}], tools_for(True))
    assert pol.skill_steps == 5 and seen == [["finish"]]
    assert "Steel Water Bottle | $12.00" in " ".join(pol.evidence)
    broken = ['# Steel Water Bottle', 'Error: this item is out of stock.']
    pol2 = SkillPolicy(Model(), store, task)
    pol2.k, pol2.active, pol2.skill, pol2._matched = len(pol.skill.steps), True, pol.skill, True
    pol2.complete("s", [{"type": "text", "text": _page("https://shop.example/product.html", broken)}], tools_for(True))
    assert len(seen[-1]) > 1  # an error on the page: the model gets every tool back
