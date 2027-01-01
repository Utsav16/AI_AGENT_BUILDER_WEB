# Changelog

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
