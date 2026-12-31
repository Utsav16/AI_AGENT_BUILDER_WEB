# Mission Control

```bash
webpilot run "…" --live                 # watch the run and answer approvals in the dashboard
webpilot demo --live                    # the guided tour, live
webpilot run "…" --record run.gif       # record the dashboard as an animated GIF (needs Pillow)
webpilot demo --record media/           # one GIF per demo scene
```

## Panels

| Panel | Shows |
|---|---|
| **Header** | model, embedder, step count, elapsed time, run status |
| **Live browser** | a screenshot of the agent's page at each step, and its URL |
| **Timeline** | every action with its target element, arguments, result (✓ or ✗) and model latency; memory tools are violet |
| **Memory** | the passages retrieved for this step, with ref, kind, source and fused score, plus results of the agent's own `recall`. A red banner counts poisoned passages that were withheld |
| **Lessons** | recipes and post-mortems from earlier runs on the current site |
| **Reasoning** | the model's `note` and, when it thinks (`--think`), its reasoning, with tokens per second |
| **KPI bar** | tokens in and out, the prompt-cache hit rate, cost ($0.00 locally), distinct memory passages used, approvals, injections seen, poison blocked, blocked navigations |
| **Final card** | the answer, each citation marked verified or not with the quoted passage, and the lessons it learned |

## How it works: no server, no port

Mission Control is a page in a **separate browser context** of the same browser the agent uses:
- WebPilot fills it with `page.set_content` and updates it with `page.evaluate`.
- The agent's context never sees it, and the agent's network rules don't touch it.
- The agent calls four observer hooks: `on_start`, `on_observe`, `on_step` and `on_finish`.

**Approvals and questions.** The dashboard also implements the `Approver` and `Human` interfaces:
- An approval request opens a modal, backed by a JavaScript promise.
- `page.evaluate` waits on that promise until you click **Allow** or **Deny**, or type an answer.
- When recording without a person, the modal is shown and answered automatically.

**Security.**
- The page's Content-Security-Policy allows only inline code and `data:` images: `default-src 'none'`.
- Every value from the web or the model is inserted with `textContent`, never as HTML. A test checks that a page title such as `<img onerror=…>` renders as text.

## Recording

With `--record`, each update also saves a PNG frame. When the run ends, the frames become an animated GIF:
- **Library:** Pillow, with an adaptive palette, resized to 1100 px wide.
- **Timing:** a step frame holds for about 1 s; the final card holds for 4.5 s.

For still images, `MissionControl(..., frames_dir="frames/")` keeps every frame.
