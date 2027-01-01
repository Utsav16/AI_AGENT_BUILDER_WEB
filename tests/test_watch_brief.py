"""Watchers, briefings and the mission log."""

import pytest

from webpilot.memory import Memory
from webpilot.watch import WatchStore, check, extract, learn_extractor, name_for, parse_condition

PRODUCT = "DemoShop\nProducts\nCart (0)\nLaptop Stand\nPrice: $29.99\nCategory: Accessories\nRating: 4.8 out of 5"


def test_conditions():
    assert parse_condition("below $25").op == "<" and parse_condition("below $25").value == 25
    assert parse_condition("under 1,000").value == 1000 and parse_condition("at most 20").op == "<="
    assert parse_condition("above 100").op == ">" and parse_condition("when it drops").op == "drops"
    assert parse_condition("back in stock").op == "contains" and parse_condition("").op == "changes"
    c = parse_condition("below 25")
    assert c.holds(24.99, 27.49) and not c.holds(25.0, None)
    assert parse_condition("drops").holds(1.0, 2.0) and not parse_condition("drops").holds(2.0, 1.0)


def test_learn_and_extract_without_a_model():
    ex = learn_extractor(PRODUCT, "What is the price of the Laptop Stand?")
    assert ex == {"kind": "number", "anchor": "Price"}
    assert extract(PRODUCT.replace("29.99", "24.50"), ex) == (24.50, "$24.50")
    table = "Product Price Availability\nBlue Notebook\t$4.50\tIn stock\nLaptop Stand\t$29.99\tIn stock"
    ex2 = learn_extractor(table, "What is the price of the Laptop Stand?")
    assert ex2["anchor"] == "Laptop Stand" and extract(table, ex2)[0] == 29.99
    assert extract("a page without it", ex) is None
    assert name_for("What is the price of the Laptop Stand?") == "Laptop Stand price"


def test_check_alerts_once_when_the_condition_becomes_true():
    mem = Memory()
    store = WatchStore(mem)
    w = store.add("stand", "https://shop.example/p11", "What is the price of the Laptop Stand?", "below 25")
    prices = iter(["29.99", "24.99", "23.00", "26.00", "22.00"])
    fetch = lambda url: (PRODUCT.replace("29.99", next(prices)), url)  # noqa: E731
    fired = [check(store.get(w.id), store, fetch).fired for _ in range(5)]
    assert fired == [False, True, False, False, True]  # 23.00 is still below: no repeat alert
    assert len(store.alerts()) == 2 and store.get(w.id).model_checks == 0 and store.get(w.id).checks == 5


def test_check_relearns_with_the_model_when_the_page_changes():
    mem = Memory()
    store = WatchStore(mem)
    w = store.add("stand", "https://shop.example/p11", "What is the price of the Laptop Stand?", "changes",
                  extractor={"kind": "number", "anchor": "Price"})
    redesigned = "Laptop Stand\nNow only 27.00 USD"
    learner = lambda w: ("27.00", redesigned, w.url)  # noqa: E731
    r = check(store.get(w.id), store, lambda url: (redesigned, url), learner)
    assert r.used_model and r.value == 27.0 and store.get(w.id).extractor["anchor"] == "Now only"


def test_briefing_and_missions():
    from webpilot.brief import briefing
    from webpilot.missions import MissionLog

    mem = Memory()
    store = WatchStore(mem)
    w = store.add("stand", "u", "q", "below 25")
    store.add_alert(w, 24.99, 27.49, "Laptop Stand price: $24.99 (was $27.49) - below 25")
    MissionLog(mem).record("Add the cheapest mouse", answer="Added Wireless Mouse Silent ($19.99).", status="finished")
    b = briefing(mem)
    assert "1 alert" in b["text"] and "$24.99" in b["text"] and "1 task run, 1 finished" in b["text"]
    again = briefing(mem)["text"]  # the first briefing marked everything as seen
    assert "No alerts" in again and "task" not in again


@pytest.mark.browser
def test_watch_demo_command(browser_ok, capsys):
    from webpilot.cli import main

    assert main(["watch", "demo"]) == 0
    out = capsys.readouterr().out
    assert "day 2: ALERT Laptop Stand price: $24.99" in out and "day 1: Laptop Stand price: $27.49" in out
    assert "model)" in out and out.count("no model") == 5
