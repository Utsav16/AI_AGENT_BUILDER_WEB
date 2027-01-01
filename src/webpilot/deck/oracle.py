"""DemoPilot: scripted decisions for the Deck on the offline demo sites (`webpilot deck --model oracle`).

It lets the Deck run, be tested and be recorded without a model. It only knows the demo tasks; every
action still goes through the real agent loop, memory, skills and safety layers. Anything it doesn't
recognise gets an honest "I can't do that in scripted mode".
"""

from __future__ import annotations

import re
from typing import Any

from ..bench.oracle import KBSignup, Oracle, Refund
from ..llm.base import text_blocks
from ..llm.fake import call, find
from ..types import LLMResponse, Usage


class CheapestItem(Oracle):
    def __init__(self, item: str):
        super().__init__()
        self.item = item

    def step(self, prompt, page, url):
        if "product.html" in url:
            if "Added 1" in page:
                name = (re.search(r"^# (.+)$", page, re.M) or re.search(r"(.+)", "the item")).group(1).strip()
                price = (re.search(r"\$\d+\.\d\d", page) or re.search(r"(.*)", "")).group(0)
                return call("finish", answer=f"Added {name} ({price}) to the cart: the cheapest {self.item} in stock.",
                            success=True)
            return call("click", element_id=find(prompt, "button", r"^Add to cart$"))
        if "SKILL:" in prompt and "replayed all its steps" in prompt:
            return call("finish", answer="Done.", success=True)
        if self.once("search"):
            return call("type_text", element_id=find(prompt, "searchbox", "Search products"), text=self.item,
                        press_enter=True)
        if "(unchecked)" in page and find(prompt, "checkbox", "In stock only") and self.once("instock"):
            return call("click", element_id=find(prompt, "checkbox", "In stock only"))
        if self.once("sort"):
            return call("select_option", element_id=find(prompt, "combobox", "Sort by"), option="Price: low to high")
        words = [w for w in self.item.split() if len(w) > 2]
        link = next((find(prompt, "link", re.escape(w)) for w in reversed(words) if find(prompt, "link", re.escape(w))), None)
        if link is None:
            return self.fail(f"no {self.item} on this page")
        return call("click", element_id=link)


class PriceReader(Oracle):
    def __init__(self, item: str):
        super().__init__()
        self.item = item

    def step(self, prompt, page, url):
        if "product.html" in url:
            m = re.search(r"Price: (\$\d+\.\d\d)", page)
            return call("finish", answer=m.group(1) if m else "unknown", success=bool(m))
        link = find(prompt, "link", "^" + re.escape(self.item) + "$")
        if link is None:
            return self.fail(f"no link for {self.item}")
        return call("click", element_id=link)


class AddItem(Oracle):
    """'Add the Laptop Stand to the basket on MarketPlace' (cards) or '… to the cart on DemoShop' (table)."""

    def __init__(self, item: str):
        super().__init__()
        self.item = item

    def step(self, prompt, page, url):
        if "market.webpilot.test" in url:
            if re.search(r"button \"Added\"", page) or "Basket (1)" in page:
                m = re.search(re.escape(self.item) + r".*?(\$\d+\.\d\d)", page, re.S)
                return call("finish", answer=f"Added {self.item} ({m.group(1) if m else ''}) to the basket on MarketPlace.",
                            success=True)
            names = [ln for ln in page.splitlines() if "button \"Add to basket\"" in ln]
            order = [ln for ln in page.splitlines() if ln.strip().startswith("#") or "Add to basket" in ln]
            idx = next((i for i, ln in enumerate(order) if self.item.lower() in ln.lower()), None)
            if idx is not None and idx + 1 < len(order) and names:
                target = re.match(r"\s*\[(\d+)\]", order[idx + 1])
                if target:
                    return call("click", element_id=int(target.group(1)))
            return self.fail("item not found on MarketPlace")
        if "product.html" in url:
            if "Added 1" in page:
                price = (re.search(r"\$\d+\.\d\d", page) or re.search(r"(.*)", "")).group(0)
                return call("finish", answer=f"Added {self.item} ({price}) to the cart on DemoShop.", success=True)
            return call("click", element_id=find(prompt, "button", r"^Add to cart$"))
        return call("click", element_id=find(prompt, "link", "^" + re.escape(self.item) + "$"))


class CannotDo(Oracle):
    def step(self, prompt, page, url):
        return call("finish", answer="In scripted mode I only know the demo tasks. Start a real model for this one "
                                     "(webpilot setup-ollama).", success=False)


class DemoPilot:
    model = "scripted demo pilot"

    def __init__(self) -> None:
        self._oracles: dict[str, Oracle] = {}
        self.prompts: list[str] = []

    @staticmethod
    def pick(task: str) -> Oracle:
        low = task.lower()
        if "cloudnote" in low and re.search(r"sign|account|register", low):
            return KBSignup()
        m = re.search(r"^add the (.+?) to the (?:basket|cart) on ", task, re.I)
        if m:
            return AddItem(m.group(1).strip())
        m = re.search(r"price of (?:the )?(.+?)\?", task, re.I)
        if m:
            return PriceReader(m.group(1).strip())
        m = re.search(r"cheapest (.+?)(?: on | that | to | in |,|$)", low)
        if m:
            return CheapestItem(m.group(1).strip())
        if "refund" in low:
            return Refund()
        return CannotDo()

    def complete(self, system: str, user: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        text = text_blocks(user)
        self.prompts.append(text)
        m = re.search(r"TASK:\n(.*?)\n\n", text, re.S)
        if not m:  # not an agent step (memory Q&A, reflection): let the caller use its own fallback
            return LLMResponse(tool_call=None, model=self.model)
        task = m.group(1).strip()
        if task not in self._oracles:
            self._oracles[task] = self.pick(task)
        tc = self._oracles[task](text)
        return LLMResponse(tool_call=tc, usage=Usage(input_tokens=len(text) // 4, output_tokens=24, cost_usd=0.0),
                           stop_reason="tool_use", model=self.model)
