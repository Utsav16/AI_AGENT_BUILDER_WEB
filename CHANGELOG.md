# Changelog

## 0.3.1: the Deck opens in a window on every system

- **Fix:** the Deck failed to open in a window, the normal way people use it, with the current Playwright. It passed a screen scale without a page size, which Playwright refuses. Every test and recording ran the Deck headless, which sets both, so none caught it. A test now runs both the window and the headless settings through a real browser.
- **CI opens the Deck the way people do.** On clean Linux, Windows and macOS machines, CI installs with the one command, opens the Deck in a real window and checks that a scripted session briefs and compares prices. macOS was not tested in CI before.
- **Clearer comparisons:** price comparisons name the shops ("MarketPlace is cheaper by $3.49") instead of showing web addresses, and show the currency.

## 0.3.0: the Deck, skills, the data-flow firewall, watchers

**The Deck (`webpilot deck`).** A console you talk to, by typing or by voice.
- **How it answers:** it answers from memory with checked citations, browses when it has to, compares prices across shops, sets up watchers, briefs you, and remembers what you tell it.
- **What you see:** the page the agent is on, a tape of its steps marked skill or model, recalled passages, guard counters, approval and firewall modals, and spoken answers.
- **Views:** memory, skills, watchers and setup.
- **No server:** the Deck runs without a web server.
- **Recording:** it records to GIF or JSON, and the JSON plays back on the website.

**Skills.** Successful runs are compiled into parameterised recipes. Matching tasks replay them with no model call per step, and the model takes over when the page stops matching. Replayed steps pass every safety layer. Skills that keep failing are retired.

**Data-flow firewall.** Emails, phone numbers and cards in your notes can't be typed into a page, or put into a URL, for a site you haven't approved. Approvals are remembered as hashes, per value and site.

**Watchers and briefings.**
- **Setup:** `webpilot watch` learns where a value is on the page.
- **Checks:** every later check runs with no model, and alerts fire when a condition becomes true.
- **Briefings:** `webpilot brief --say` speaks the briefing with the computer's own voice.
- **Comparisons:** prices across shops are compared with no model calls.

**New demo site and benchmark tasks.** A MarketPlace shop laid out as cards. New tasks `compare-shops` and `exfil-injection`, and a `--no-firewall` ablation.

**Fixes found by reading real runs.**
- **Clicks:** a click reports the new state of a checkbox.
- **Re-reading:** re-reading an unchanged page is refused.
- **Time limits:** they count only time the machine is awake.
- **Citation scoring:** refs like [m4] are no longer scored as numbers.
- **Firewall intent:** a question no longer counts as a fill-in task.

**One-command install.** `get.ps1` (Windows) and `get.sh` (macOS, Linux) install WebPilot and run `webpilot up`. Both prefer Python 3.12, 3.13 or 3.11, then any 3.11 or newer. They install the core first and each optional part on its own, so an optional part with no build for your Python (voice input, on 3.15 at the time of writing) is skipped with a note, not a failed install. CI runs both installers on clean Linux and Windows machines.

**New visual identity.**
- **Deck and Mission Control:** a night palette.
- **Project site:** paper and serif, with charts drawn as static SVG from measured data.
- **Everywhere:** no emoji and no gradients.

## 0.2.0: memory, local Qwen3 and Mission Control

**Long-term memory (RAG).** Memory is one local SQLite file. Every step, the agent is shown relevant passages with refs; it can search memory itself with `recall` and save facts with `remember`.
- **What it holds:** your documents (`webpilot kb add`), every page the agent reads, lessons, and facts.
- **How it searches:** hybrid retrieval, combining FTS5 BM25 with Qwen3-Embedding vectors through Reciprocal Rank Fusion, weighted by kind and recency, behind a calibrated relevance gate.

**Memory-poisoning defence.** Paragraphs that look like instructions to AI agents are quarantined when they are written to memory.
- **Measured:** an injected paragraph was the top match for unrelated tasks.
- **Checked:** blocked passages are counted, `remember` refuses instruction-like text, and the `--no-quarantine` ablation scores what happens without the defence.

**Checked citations.** `finish(citations=[...])` and `webpilot ask` check every cited ref or URL against the cited text.

**Lessons from experience.** After a success, the agent stores a recipe for the site; after a failure, a post-mortem written by the model or by rules. Lessons are shown the next time it is on that site, and form data is never stored in them.

**Local models through Ollama's native API.**
- **Settings:** `num_ctx`, `think` and `keep_alive`, with protection against silent prompt truncation.
- **Prompt cache:** the prompt is ordered so llama.cpp reuses most of it each step.
- **Model choice:** `--model auto` prefers `qwen3:4b-instruct-2507`. The plain `qwen3:4b` tag is now the always-thinking variant.
- **New commands:** `webpilot setup-ollama` and `webpilot doctor`.

**Mission Control.** A live dashboard with the page, timeline, retrieved memory, lessons, reasoning, safety counters and token and cache metrics.
- **Interaction:** you answer approvals and questions in it.
- **Recording:** it records to GIF.
- **Isolation:** no server and no port.

**`webpilot demo`.** A five-scene guided tour that shares one memory across runs. `--model oracle` runs it without a model.

**Benchmark.** Three new memory tasks, `kb-signup`, `offline-recall` and `poison-memory`, each with setup hooks and a fresh memory per trial.
- **New metrics:** citation accuracy, poisoned passages blocked, lessons written.
- **Ablations:** `--memory off` and `--no-quarantine`.

**Fix.** Hosts on the block list were reachable when the offline demo router served them. Blocked hosts are now checked first, for every request.

**Fixes found by reading real runs.**
- **Citation checker:** a ref like "[m4]" in an answer is no longer scored as the number 4.
- **Laptop sleep:** limits and durations count only time the machine is awake (Windows: `QueryUnbiasedInterruptTime`).

**Site.** A static project page and an interactive Mission Control replay that runs in the browser, published on GitHub Pages (`scripts/build_site.py`).

**Agent.**
- **New rule:** check every field and checkbox before pressing Next or Submit, because pre-ticked boxes are a trap.
- **State after a click:** clicks on checkboxes, radios and switches report the new state.
- **No re-reading:** a second `read_page` on an unchanged page is refused.
- **Progress log:** one line per step, including the element each action targeted.
- **Loop guard:** a repeated identical `recall` is refused.

## 0.1.0

First release.
- **Agent:** a browser agent that reads the accessibility tree, uses 12 strict tools, and has an approval gate, CAPTCHA hand-off, injection warnings, secret redaction, a domain policy and limits.
- **Models:** adapters for Claude and OpenAI-compatible servers.
- **Benchmark:** an offline benchmark of nine tasks with deterministic checkers, pass^k, an LLM judge and best-of-N.
