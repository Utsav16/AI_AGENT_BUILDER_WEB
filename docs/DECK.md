# The Deck

```bash
webpilot deck                          # offline demo sites, local model (auto), voice on
webpilot deck --model oracle           # scripted decisions: no model needed
webpilot deck --real-web               # real websites (approvals and the firewall still apply)
webpilot deck --show-browser           # also show the agent's own browser window
```

The Deck is a console you talk to. Type a request, or press **MIC** and say it. WebPilot answers in the conversation, speaks the answer if **VOICE** is on, and shows its work on the right: the page it is on, a tape of its steps, and the passages it recalled from memory.

## What you can say

| You say | What happens | Model calls |
|---|---|---|
| "What do my notes say about newsletters?" | Answered from memory, with each citation checked against the cited text. It browses only if memory has no verified answer. | 0–1 |
| "Sign me up for CloudNote with the details in my notes" | Browses. Your details come from memory. The sign-up site may receive them because it's the site you asked to fill in. | one per step |
| "Add the cheapest water bottle on DemoShop to my cart" | If a skill fits, it replays it ("I've done this before: skill #1"); otherwise the model drives. | 1 with a skill |
| "Is the Laptop Stand cheaper on DemoShop or MarketPlace?" | Reads both shops and answers with both prices, stock and the difference. | 0 |
| "Tell me when the Laptop Stand drops below $25" | Sets up a watcher. The first check learns where the price sits on the page; every later check runs with no model. | 0–1 once, then 0 |
| "Brief me" | Sums up alerts, tasks, new skills and lessons since the last briefing. | 0 |
| "Remember that my locker code is 4417" | Saved as a fact with a ref. `remember` refuses text that looks like an instruction. | 0 |

**How a request is read.** The router reads the request with rules first, so a CPU never spends 30 seconds just working out what you meant.

**The views.**
- **Memory:** search shows BM25 and vector ranks; you can drop in files or paste notes.
- **Skills:** each recipe with its success rate.
- **Watch:** each watcher with a sparkline, plus its alerts.
- **Brief:** the latest briefing.
- **Setup:** voice, skills and firewall switches, and a button to revoke every sharing approval.

## Approvals and questions

Before anything irreversible (placing an order, paying, sending, deleting), the Deck asks **Approval needed**. When personal data from memory is about to go to a site you haven't approved, it asks **Share your details?** and shows what would be shared and where it came from (the data-flow firewall; see [SECURITY.md](SECURITY.md)). When the agent needs you, for example to solve a CAPTCHA, it asks in the conversation and waits.

## How it is built

- **One Playwright process.** It drives the Deck window and the agent's browser; the agent's browser is headless unless you pass `--show-browser`.
- **No server, no port.** The window calls Python through `page.expose_binding`.
  - Calls that only read or write the memory database (search, lists, notes, settings) are answered at once.
  - Anything that drives a browser is queued and run by the main loop, so Playwright stays single-threaded.
  - A stop button sets a flag that the agent checks before each step.
- **Voice.**
  - **Out:** the browser's own speech synthesis; voices marked *on this computer* work offline.
  - **In, privately:** install `pip install "webpilot[voice]"` and the **MIC (LOCAL)** button records 16 kHz audio in the browser and transcribes it on your computer with Whisper (`tiny.en` by default; set `WEBPILOT_WHISPER` to pick another size). Nothing is uploaded. A short command takes about 1.3 s on a laptop CPU once the model is loaded. A test speaks a command with the Windows voice, transcribes it and checks that it routes like the typed command.
  - **In, otherwise:** the browser's speech recognition, which on Edge and Chrome is an online service.
  - **Secure page.** The Deck is served from a routed `https://deck.webpilot.local/` address, because browsers offer the microphone only to secure pages. The route is answered in-process: no network, no port.
  - **Without the Deck:** `webpilot brief --say` speaks with the operating system's voice.
- **Keys:** `/` focuses the command line, `Ctrl+M` starts or stops the microphone, and `Esc` stops the current mission.
- **Greeting:** it greets you by time of day and tells you about alerts that fired while the Deck was closed.
- **Security.**
  - Everything from the web or the model is inserted as text, never HTML.
  - The page's Content-Security-Policy allows no network connections.
- **The demo memory.** On the demo sites the Deck uses its own file, `~/.webpilot/deck-demo.db`, seeded with the synthetic notes, so your real memory stays clean.

## Recording a session

```bash
webpilot deck --model oracle --headless --record deck.gif \
  --script "Add the cheapest wireless mouse on DemoShop to my cart;;Tell me when the Laptop Stand on DemoShop drops below \$25;;::next-day;;::next-day;;Brief me"
```

**Script format.** `--script` runs commands one after another:
- `::next-day` moves the demo market one simulated day forward, so prices change.
- `::wait 2000` pauses for two seconds.
- `::view memory` switches the view.

**Output.**
- `--record` writes a GIF.
- `--frames` keeps every frame as a PNG.
- `--events` saves the session as JSON, which `scripts/build_site.py --deck-events` turns into the website's replay.
