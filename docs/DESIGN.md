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

**What I chose.** 12 tools with strict JSON schemas, and exactly one call per step.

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

**OpenAI-compatible (`llm/openai_compat.py`, standard library only):**
- Works with Ollama, vLLM, LM Studio and OpenAI.
- Includes a fallback parser for small models that write the tool call as JSON in plain text.

**Scripted (`llm/fake.py`):** policies for tests and oracles.

## 9. Best-of-N

`--attempts N` runs the task N times in fresh browser contexts. A comparative judge then reads each attempt's step-by-step narrative and picks the most likely correct one. The idea comes from Agent S3's behaviour best-of-N.

Each attempt really performs its actions, so this is only for read-only tasks or test sites. Approval-gated actions are still gated in every attempt.

## What I'd do next

1. Run the benchmark across models and effort levels and publish the pass^k and cost table.
2. Add harder tasks: multi-tab work, date pickers, file upload, and longer-horizon flows.
3. Add a small evaluation of the injection heuristic: its false-positive rate on ordinary help pages.
4. Support cross-origin iframes by walking each frame's accessibility tree.
