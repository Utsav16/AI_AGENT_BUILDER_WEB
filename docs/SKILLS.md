# Skills: compiled muscle memory

On a laptop CPU a model step costs 30–50 seconds. Most of that time goes on decisions the agent has made before. So every successful run is compiled into a **skill**: a recipe the agent can replay without asking the model at each step.

## Compiling

`skills/skill.py: compile_skill()` works from the successful run's trajectory.

**It keeps the actions that changed something:** click, type, select, scroll, keys, navigation, and secrets by name. It drops `read_page`, `recall`, `remember`, `wait` and `finish`.

**Each step is written against element roles and names,** never the per-step numbers, and records the URL path where it happened.

**Parameters come from the task text:**
- A typed value that appears in the task becomes `{p1}`, for example the search term "wireless mouse".
- A link whose name contains a phrase from the task becomes a *pick* step: "click the first link containing `{p1}`". This is the product chosen from the results.

The template is the task with those values replaced: *"Add the cheapest {p1} that is in stock to the cart, then tell me its name and price."*

**Typed data that isn't in the task, such as your name or address from your notes, is never stored.** That step becomes a *delegated* step that the model fills in, with a hint from the skill.

Skills are saved in the memory database with counters for uses, successes and failures. A skill that fails three times, more often than it succeeds, is retired. A new success of the same template replaces its recipe.

## Replaying

`skills/policy.py: SkillPolicy` wraps any model adapter.

**Matching.** On the first step it matches the task against the templates for the current site. The match is a regex built from the template, case-insensitive, with flexible whitespace, and it fills in the parameters.

**Each later step:**
- If the page's URL path matches the step's and the element is on the page (exact name, else a fuzzy match of at least 0.88), it returns that action **without calling the model**. The action is marked `source: "skill"` in the trajectory.
- If a replayed step failed, or the page doesn't match, it **hands over**. The model is told, in a note, how far the skill got and why it stopped, and drives from there.
- Delegated steps and the final answer always go to the model, with a short hint.

**Safety.** The policy only *proposes* tool calls, so everything downstream is unchanged. The approval gate, the data-flow firewall, CAPTCHA handling, loop detection and the limits apply to a replayed step exactly as to the model's own.

## Measured

**The setup.** The experiment is `scripts/experiments/skill_curve.py`, with `qwen3:4b-instruct-2507` running on a laptop CPU (Intel Core Ultra 5 235U, no GPU). It runs three shopping tasks in a row on the offline shop, sharing one memory, and each task's deterministic checker reads the cart:
- Task 1 learns the skill.
- Tasks 2 and 3 run with skills on.
- Tasks 2 and 3 run again with skills off.

**Results:**

| Task | Skills on | Skills off |
|---|---|---|
| 1. Cheapest wireless mouse | 13 model calls, 910 s, pass; compiled *"Add the cheapest {p1} that is in stock to the cart, then tell me its name and price."* (5 steps) | the same run |
| 2. Cheapest water bottle | 1 model call, 5 replayed, 69 s, pass | 8 model calls, 524 s, pass |
| 3. Cheapest wireless keyboard | 1 model call, 5 replayed, 68 s, pass | 6 model calls, 482 s, pass |

**In total.** Tasks 2 and 3 needed 2 model calls in 137 s with skills, against 14 model calls in 1,006 s without: 7.3× faster. Both arms passed every task.

**How it was run:**
- **One code version.** Both arms of tasks 2 and 3 ran on the same code, one trial each.
- **One learning run.** Task 1 ran once, and its trajectory seeded the skill for the skills-on arm (`--seed-trajectory`). It counts as task 1 in both columns, because until it finishes no skill exists, with skills on or off.
- **Not a held-out score.** Reaching this took the development fixes listed in [BENCHMARK.md](BENCHMARK.md#how-real-failures-shaped-the-agent), so treat these as development numbers.

The project page draws these as Fig. 3 and 4.

## Commands

```bash
webpilot skills list
webpilot skills show 1       # the steps, parameters and counters
webpilot skills forget 1     # or --all
```

Pass `--no-skills` to the benchmark's experiment script to compare, or turn skills off in the Deck's Setup view.
