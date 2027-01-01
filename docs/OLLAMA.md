# Running WebPilot on a local Qwen3 (Ollama)

Local mode needs no API key, sends no data off your machine and costs $0.00. Everything below was
measured on an ordinary laptop: an Intel Core Ultra 5 235U (12 cores, 15 W class), 32 GB RAM, **no GPU**.

## Setup

```bash
# 1. Install Ollama from https://ollama.com/download and start it (it listens on 127.0.0.1:11434)
ollama serve
# 2. Pull the models and smoke-test tool calling with WebPilot's real tool list
webpilot setup-ollama
# 3. Check everything
webpilot doctor
```

`setup-ollama` pulls:
- **`qwen3:4b-instruct-2507-q4_K_M`**, the agent. 2.5 GB.
- **`qwen3-embedding:0.6b`**, the memory embedder. 639 MB.

`--model auto`, the default, then picks the local Qwen3. If Ollama is not running, it falls back to Claude when credentials are present.

## Pick the instruct model, not `qwen3:4b`

Ollama's plain `qwen3:4b` tag now points to **Qwen3-4B-Thinking-2507** (`general.finetune: Thinking`). That model reasons before *every* answer, even with `think: false`. On this laptop, a single "click the Refund policy link" step produced 306–1,297 reasoning tokens and took 50–180 s.

**Qwen3-4B-Instruct-2507** answers the same step with a 31-token tool call in about 4 s once the prompt is cached. WebPilot's defaults and `--model auto` therefore prefer the instruct model.

`--think` turns reasoning on. Use it with a hybrid model (`qwen3:8b`, `qwen3:14b`) or a thinking variant; the reasoning appears in Mission Control's Reasoning panel.

## Why the native API

The adapter (`llm/ollama.py`, standard library only) calls `/api/chat` and `/api/embed` directly, not the OpenAI-compatible endpoint, because it needs:
- **`options.num_ctx`.** Ollama's default context is 4,096 tokens here. The agent's system prompt plus 14 tool schemas is about 2,500 tokens before the page.
  - WebPilot asks for 12,288 tokens by default.
  - Ollama silently drops the *start* of a prompt that does not fit, which is the system prompt and tools. So the adapter estimates each prompt's size and raises `num_ctx` first.
- **`think`**, sent as a boolean, with the reasoning returned in its own `thinking` field.
- **`keep_alive: 30m`**, so the model stays loaded between steps.
- **`prompt_eval_count` and `prompt_eval_cached_count`**, for honest token and cache numbers in Mission Control.

## Speed, and the prompt cache

| Measured on CPU (qwen3:4b-instruct-2507, Q4_K_M) | Value |
|---|---|
| Prompt processing, cold | 29–34 tokens/s |
| Prompt processing, cached prefix | effectively instant (4,044 of 4,045 tokens reused) |
| Generation | 3–8 tokens/s; slower as the context grows |
| One agent step on the demo sites | 30–50 s; the first step of a run takes about 100–140 s |
| Embedding a query (qwen3-embedding:0.6b) | 0.05–0.13 s |

Prompt processing is the bottleneck, so the prompt is built for llama.cpp's prefix cache:

**What never changes during a run comes first:** the system prompt, the tools, the task and the secret names.

**Memory comes next, and rarely changes:**
- Retrieved passages are shown in a stable order (by id).
- Lessons change only when the site changes.

**Then the append-only progress log:**
- One line per step.
- A `recall` step is summarised as refs, not as text.

**What changes every step goes last:** the last result, notices and the page.

In the benchmark runs, 84–93% of each step's prompt tokens came from the cache on the longer tasks (75% on a short one). Mission Control shows the hit rate live.

## When memory is tight

The benchmark ran next to a browser with many open tabs, and Windows came close to its commit limit. These settings kept the run stable:

```bash
OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_MAX_LOADED_MODELS=2 ollama serve
webpilot bench --num-ctx 8192 …
```

- **`OLLAMA_KV_CACHE_TYPE=q8_0`** halves the KV cache, and the quality loss is negligible. It needs flash attention, which is on by default on CPU in recent versions.
- **`--num-ctx 8192`** is enough for the demo sites. The adapter still raises it for a prompt that would not fit.
- **Keep only what you use loaded.** Two 4B models plus the embedder took 9 GB here, and the system slowed down. Unload a model with `curl http://127.0.0.1:11434/api/generate -d '{"model":"<name>","keep_alive":0}'`.

## Other tips

- **A GPU helps a lot.** Even a small one makes prompt processing 10–50× faster. On a capable machine, `qwen3:8b` or `qwen3:14b` with `--think` makes stronger decisions.
- **Smaller pages are faster.** The snapshot is already compact, about 1–3k characters on typical pages. `--vision` makes no difference with a text-only model.
- **Ollama listens on 127.0.0.1 by default.** Keep it that way: setting `OLLAMA_HOST=0.0.0.0` would expose the model server to your network.
