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

The experiment is `scripts/experiments/skill_curve.py`. It runs three shopping tasks in a row on the offline shop, sharing one memory, once with skills and once without. The model is real, `qwen3:4b-instruct-2507` on a laptop CPU.

The results are in the README and on the project page (Fig. 3 and 4).

## Commands

```bash
webpilot skills list
webpilot skills show 1       # the steps, parameters and counters
webpilot skills forget 1     # or --all
```

Pass `--no-skills` to the benchmark's experiment script to compare, or turn skills off in the Deck's Setup view.
