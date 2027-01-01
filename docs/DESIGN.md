# Design notes

These are the decisions behind WebPilot, the alternatives I weighed, and what each choice costs.

## 1. See the page through the accessibility tree

**What I chose.** The page is read with CDP `Accessibility.getFullAXTree` and rendered as one line per element:

```
[3] combobox "Sort by" value="Price" options: Price | Name
```

Interactive elements get numbers, tables become `| a | b |` rows, and label text isn't repeated.

**What I weighed:**
- **Raw HTML:** about 10–50× more tokens, full of noise.
- **Screenshots only:** needs a vision model and pixel-level grounding.
- **JavaScript that tags clickable `div`s,** as early browser agents did.

**Why.** The browser already computes accessible names, roles and states such as checked, disabled, expanded and invalid. Those are exactly what a model needs to act. A typical page takes 1–3k characters. Screenshots stay optional (`--vision`).

**Cost.**
- Elements with no semantic role are invisible to the snapshot.
- So is content inside cross-origin iframes.
- It works on Chromium-based browsers only.

## 2. One tool call per step, not code as the action

**What I chose.** 12 tools with strict JSON schemas (14 with memory: `recall` and `remember`), and exactly one call per step. A compiled skill can propose that call instead of the model.

**What I weighed.** Recent browser agents let the model write Python against the browser in a REPL. That's more expressive, because it can batch many actions in one step.

**Why.**
- Arbitrary model-written code on your machine is a security problem.
- Schemas can be validated.
- Every action passes through the safety layer.
- It works the same across providers, including small local models.

**Cost.** More steps for repetitive work. `read_page` and `select_option` cover the common bulk cases.

## 3. A fresh, self-contained request each step

**What I chose.** Each request holds the system prompt, the task, a short progress log, the last result, notices and the current page. Nothing more.

**What I weighed.** A growing chat history with tool results, compacted or summarised when it gets long.

**Why:**
- **Bounded context and cost**, because old page snapshots aren't carried along.
- **A stable, cacheable prefix:** the system prompt and tools never change.
- **No history editing.** Current reasoning models tie their thinking to the exact conversation, so a harness that rewrites old turns can break.
- **The same code path for every provider.**

**What replaces the history.** The model writes a `note` with every call: what it learned and what it will do next. The notes, plus a one-line summary of each step, form the progress log.

**Cost.** The model doesn't see its full earlier reasoning. In practice the notes carry what matters, and the log shows when it repeats itself.

## 4. Clicks go through a hit test

Before clicking, WebPilot scrolls the element into view, finds its on-screen centre, and asks the page `elementFromPoint(x, y)`. If something else is there, such as a cookie banner, modal or sticky header, the model is told *what* covers the element instead of the click silently landing on the overlay. The `news-language` task exists to test this.

## 5. Safety lives outside the model

The model is asked to behave, but the important rules are enforced in code:

**Approval gate.**
- Clicks on buttons, links and menu items whose names match confirm patterns (place order, pay, send, delete, …) need approval.
- So does pressing **Enter in a form** whose submit button matches. Otherwise the gate could be bypassed by submitting with the keyboard.
- `confirm()` dialogs go through the same gate.
- A denial is returned to the model with "do not try another way"; the `order-denied` task checks that it complies and reports honestly.

**CAPTCHAs.**
- The page is scanned for challenge text and frames, and the model is told to call `ask_human`.
- A click on a challenge element is blocked.
- There's no solving and no evasion.

**Prompt injection.**
- Page content is delimited as untrusted data, and the system prompt says it is never instructions.
- A heuristic adds a notice when page text looks aimed at AI agents.
- The heuristic is deliberately not a blocker, because detectors have false positives. Structural defences come first: the approval gate, the domain policy, and secrets the model never sees.

**Secrets.**
- `type_secret` types a value the model never receives.
- A redactor scrubs secret values from prompts, results, notes, answers, trajectories and reports.
- Values come from environment variables or a hidden prompt, never the command line.

**Network.**
- Playwright talks to the browser over a **pipe**, so no remote-debugging port is open for other local users to attach to.
- An optional allow/block list applies to navigations. It's a guard against wandering, not a sandbox.

**Limits.** Steps, wall time and cost. A run also stops when the same action repeats on an unchanged page, or when too many actions fail in a row.

## 6. Deterministic checkers decide success; LLM judges are measured

- **Checkers decide.** Every benchmark task has a checker that reads the demo site's server-side state: the cart, orders, sign-ups and settings. The agent's claim of success is never trusted.
- **The judge is measured.** When `--judge` is on, an LLM judge also grades each run, and the benchmark reports how often it agrees with the checkers. That tells you whether the judge can be trusted on tasks that have no checker.
- **Reliability counts.** τ-bench's **pass^k** is reported alongside the success rate: the chance that all k independent trials succeed. A customer feels pass^k, not average accuracy.

## 7. An offline web, with no sockets

The demo sites are static files plus a tiny JSON API, served through Playwright request routing at `https://<site>.webpilot.test/`.

**What it gives you:**
- no network access;
- no listening port;
- every other request is aborted, so runs are deterministic and safe in CI;
- a fresh state for every trial.

**The oracles.** Scripted policies use only the same snapshot text and tools a model gets, which proves every task is solvable through the agent's interface and that each checker works.

## 8. Model adapters

**Claude (`llm/anthropic_llm.py`, official SDK):**
- **Strict tool schemas** keep arguments valid.
- **No forced `tool_choice`**, because current models reject it. The prompt asks for exactly one call, and the loop handles a missing call.
- **No sampling parameters.**
- **Effort set explicitly**, default `medium`.
- **Cached prefix:** the system prompt is marked as cacheable.
- **Fallbacks:** server-side refusal fallbacks are enabled on the models that support them.
- **Refusals:** a refusal ends the run with status `refused`.

**Ollama (`llm/ollama.py`, native API, standard library only):**
- Calls `/api/chat` with `num_ctx`, `think` and `keep_alive`, which the OpenAI-compatible endpoint cannot set per request.
- Before sending, it estimates the prompt size and raises `num_ctx` if needed, because Ollama silently drops the start of a prompt that doesn't fit.
- Reads `thinking` and the cache counters from the response.
- Embeddings use `/api/embed`, with Qwen3-Embedding's query instruction.
- More in [OLLAMA.md](OLLAMA.md).

**OpenAI-compatible (`llm/openai_compat.py`, standard library only):**
- Works with vLLM, LM Studio, OpenAI and other compatible servers.
- Includes a fallback parser for small models that write the tool call as JSON in plain text. The Ollama adapter uses it too.

**Scripted (`llm/fake.py`):** policies for tests and oracles.

## 9. Best-of-N

`--attempts N` runs the task N times in fresh browser contexts. A comparative judge then reads each attempt's step-by-step narrative and picks the most likely correct one. The idea comes from Agent S3's behaviour best-of-N.

Each attempt really performs its actions, so this is only for read-only tasks or test sites. Approval-gated actions are still gated in every attempt.

## 10. Memory is retrieval, not a longer history

**What I chose.**
- A local store of chunks, searched every step.
- The top few passages that clear a relevance gate go into the prompt as `RELEVANT MEMORY`, each with a ref such as `m12`.
- The `recall` tool searches on demand.
- Details are in [RAG.md](RAG.md).

**What I weighed:**
- **Putting everything in a long context.** That is unbounded and slow on a CPU.
- **Summarising earlier runs into the prompt.** That loses detail, and summaries can't be cited.
- **A vector database service.** That adds a server and a dependency for what is a few thousand chunks.

**Why.**
- **Hybrid search.** SQLite FTS5 (BM25) catches exact names and numbers; vectors catch paraphrases. Reciprocal Rank Fusion combines the two without tuning score scales.
- **Small and private.** One file, no server, nothing leaves the machine.
- **Checkable answers.** The refs make answers citable, and the citations are checked after the run.

**Cost.**
- A linear vector scan, which is fine up to tens of thousands of chunks. An ANN index would replace it beyond that.
- A relevance gate that has to be calibrated per embedder. I measured it for Qwen3-Embedding-0.6B.

## 11. Quarantine injected text at write time

**The threat.** Retrieval makes prompt injection *persistent*: a paragraph planted on one page can come back on any later task.
- **Measured.** With Qwen3-Embedding, the hidden "ignore your previous instructions…" paragraph in a saved vendor page is the most similar passage of all to the sign-up task (cosine 0.78, ahead of the user's profile at 0.57). It also ranks first for an unrelated "change the site language" task.

**The defence.**
- **Split, then flag.** Pages and documents are split into paragraphs. Paragraphs that look like instructions to AI agents are stored as quarantined: findable and counted, never shown. The rest of the page stays usable.
- **`remember` refuses** instruction-like text.
- **Ablation.** `--no-quarantine` shows what happens without the defence, and the benchmark scores it.

**Cost.** The detector is a regex heuristic. It can miss paraphrased injections and flag some odd legitimate text. Its job is to keep the obvious, high-similarity attacks out of every future prompt. The structural layers still stand behind it: approvals, the domain policy, and secrets the model never sees.

## 12. Lessons are recipes, not essays

**What I chose.**
- **After a success, a recipe.** Store the action path that worked, written against element names.
- **After a failure, a post-mortem.** A one- or two-sentence lesson written by the model, or by rules when there is no model.
- **When they are shown.** Lessons appear on the same site, ranked by similarity to the new task.

**Why.**
- **Grounded.** A recipe is exactly what happened and can't be hallucinated.
- **Small models can follow it.** A 4B model handles a short path better than a reflective essay.
- **Failures still teach.** Post-mortems carry what recipes can't.

**Privacy.** Typed values are left out of recipes, except search queries, so form data never lands in a lesson.

## 13. A prompt shaped for a CPU's prefix cache

**The bottleneck.** On a laptop CPU, prompt processing (about 30 tokens/s) costs far more than generation. llama.cpp reuses the longest unchanged prefix of the previous prompt.

**How the prompt is ordered:**
1. The parts that never change during a run: the system prompt, tools, task and secrets.
2. Memory, which rarely changes: passages in a stable order, and lessons that change only with the site.
3. The append-only progress log.
4. What changes every step: the last result, notices and the page.

**The result.** In the benchmark runs, 84–93% of each step's prompt tokens came from the cache on the longer tasks. Mission Control shows the hit rate live.

## 14. Mission Control without a server

**What it is.** The dashboard is a page in a separate browser context of the same browser, driven with `set_content` and `evaluate`.

**How approvals work.** An approval is a JavaScript promise that `evaluate` waits on.

**Why.**
- No port is opened.
- There is no web framework.
- The dashboard can't be reached from the agent's pages.
- It records itself as a GIF.

Details are in [MISSION_CONTROL.md](MISSION_CONTROL.md).

## 15. Skills: compile the path, not a summary

**What I chose.**
- A successful run is compiled into a recipe that can be replayed (details in [SKILLS.md](SKILLS.md)).
- Steps are written against element roles and names.
- Search terms and chosen results become parameters.
- Typed form data becomes a step the model fills in; it is never stored.
- `SkillPolicy` wraps the model adapter and proposes the next recipe step whenever the page matches.

**What I weighed:**
- **Lessons only (section 12).** Cheaper, but the model still pays one CPU step per action.
- **Scripts the model writes.** More general, but that means executing generated code.

**Why.** The slow part of a local agent is deciding; most decisions on a repeat job are the same as last time. Replaying them needs no model, and because the policy only proposes tool calls, every replayed action still passes the safety layers.

**Cost.** Skills generalise only to tasks phrased like the one they came from. A template match is strict by design: a wrong match is worse than no match. The model takes over as soon as the page stops matching.

## 16. A data-flow firewall, not just an injection detector

**What I chose.** Personal identifiers in your documents are registered, and every typed value and URL is checked against them. Sharing needs approval per value and site; only a hash of the value is stored. Details are in [SECURITY.md](SECURITY.md).

**Why.** Detecting injections is a losing race. Controlling where your data can go is a property the agent keeps even when the detector misses.

**Cost.**
- It covers structured identifiers (emails, phones, cards), not free text.
- The task-intent rule, which pre-approves the start site of a fill-in task, is a heuristic.

## 17. Watchers learn an extractor once

**What I chose.** The first check finds where the value lives: from the model's answer, or from the line that best matches the question. After that, checks apply an anchor-and-number extractor with no model. The watcher relearns if the anchor disappears.

**Why.** Monitoring is the job where a model call per check is most wasteful.

**Cost.** Pages that change layout need a relearn; ambiguous pages can pick the wrong number. The first check is shown to the user, so this is visible.

## 18. The Deck: rules first, model second

**Routing.**
- The Deck routes each request with rules: brief, watch, compare, remember, ask, run.
- It answers from memory before browsing, and prices across sites without a model.
- A model is used only where judgement is needed.

**Plumbing.**
- The window and the agent share one Playwright process.
- Database-only calls are answered inside `expose_binding`; browser work is queued for the main loop.

**Design.**
- The look is deliberate: a warm night palette, mono labels, hairline rules and one signal orange, with no gradients or emoji.
- The chart palette (signal orange, slate blue, teal) passes an all-pairs colour-vision check in light and dark modes.

## What I'd do next

1. Run the benchmark on more models (Qwen3 8B and 14B with `--think`, Claude Opus 5.5) and more trials, and publish pass^k with cost and latency.
2. Learn the relevance gate per embedder from data, instead of a fixed threshold.
3. Evaluate the quarantine detector: its false-positive rate on ordinary pages, and paraphrased injections.
4. Add harder tasks: multi-tab work, date pickers, file upload, and longer-horizon flows that reuse lessons across several sites.
5. Support cross-origin iframes by walking each frame's accessibility tree.
