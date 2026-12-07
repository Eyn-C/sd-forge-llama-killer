# SD Forge Llama Killer

> An extension for **SD WebUI Forge Neo** — not a plugin for Ollama or llama.cpp, and nothing to configure inside them.
> 中文说明：[README_zh-CN.md](README_zh-CN.md)

Automatically Frees up the VRAM and system RAM held by Ollama (including the `llama-server.exe` runners it spawns) **and** by standalone llama.cpp servers (`llama-server`, Hugging Face LlamaApp) **before** every Forge Neo generation, so they never fight over the GPU.

## The problem

Ollama keeps a model resident for 5 minutes after the last request (`keep_alive`). llama.cpp keeps the model and its KV cache resident until an explicit unload or idle-sleep (`--sleep-idle-seconds`). Start an image or video generation in Forge Neo while a model is still loaded — especially text-to-video / image-to-video, which are hungry for both VRAM and system RAM — and the processes compete for memory. Typical symptoms: long `Moving model(s) has taken ...` stalls, severe system lag, or an OOM.

This extension hooks Forge's inference entry point (`before_process`), so cleanup finishes **before** `Loading Model`. txt2img, img2img, txt2video, img2video and API-driven generations all pass through the same hook.

## How it works — Ollama branch

1. `GET /api/ps`. No loaded model → proceed immediately (tens of milliseconds).
2. Loaded model → send the official unload request (`keep_alive: 0`). An idle model is released instantly.
3. If the model is **actively generating**, Ollama only queues the unload instead of applying it → terminate the Ollama GPU runner (the `llama-server.exe` process Ollama spawns per model). The in-flight generation is cancelled and VRAM is returned immediately. Runners are located by process tree, never by a hardcoded exe name or PID.
4. Re-check `/api/ps` until the list is empty, then let Forge load. Up to two rounds, to catch chat clients that auto-retry and reload the model.

Only the runner is terminated. **`ollama.exe serve` and the tray app are left running**: the service, port 11434 and `ollama ps` stay available. The next chat simply reloads the model (one cold start).

## How it works — llama.cpp branch

**Detection.** psutil scans the process tree for `llama.exe` / `llama-server.exe` servers and parses `--port` from their command lines — no hardcoded ports or PIDs. Ollama's own runners are excluded (they belong to the Ollama branch). Each server is classified as:

- **router** — started with `--models-dir` / `--models-preset`, or with no model argument (this is what LlamaApp launches). It manages models but never touches the GPU itself → always kept running.
- **instance** — a router child process actually holding a model in VRAM → the L2 kill target.
- **standalone** — a single-model `llama-server -m ...` with no router parent → terminated while loaded (see below).

**Router mode (LlamaApp):**

1. `GET /models` on the router. Only `loaded` / `loading` models are targets. `sleeping` counts as released — llama.cpp idle-sleep already unloads the model and KV cache (per upstream docs) — and `unloaded` is ignored.
2. **L1**: `POST /models/unload` per target, the official unload. The router accepts the request even while the model is busy, so acceptance alone is not success.
3. Re-check for up to 12 s. During the wait, `GET /slots` on the instance distinguishes **active inference** (`is_processing`) from a **graceful unload in progress**: active → escalate to L2 immediately; idle but still loaded → keep waiting, because a large model with a big KV cache can take ~8–10 s to exit gracefully.
4. **L2**: terminate the **instance child process** only (4 s graceful wait, then force-kill). The router and the LlamaApp GUI stay running; the next chat reloads the model automatically. Up to two rounds against auto-retrying clients.

**Standalone servers** have no unload API: if loaded or loading (not sleeping), the server process itself is terminated. The service stops and must be restarted manually — the deliberate trade-off for reclaiming VRAM.

Both branches run on every generation, Ollama first, then llama.cpp; each is independent and either one finding nothing costs only a few milliseconds.

All loopback HTTP bypasses `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`: a proxy set without `NO_PROXY` would otherwise make every local probe time out.

Every failure path is fail-open: it logs a warning and never blocks generation. Models are not pre-warmed back afterwards.

## Install

Drop the `sd-forge-llama-killer` directory into Forge Neo's `extensions` folder:

```
<Forge Neo>/extensions/sd-forge-llama-killer/
├── readme.md
├── README_zh-CN.md          (Chinese translation)
└── scripts/
    └── llama_killer.py
```

Or clone it straight in:

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

Restart Forge Neo. You should see:

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

## Configuration

| Item | Default | Note |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | Ollama base URL; `http://` prefix optional |
| llama.cpp servers | auto-detected | ports parsed from process command lines; nothing to configure |
| Disable | — | remove or rename the `extensions/sd-forge-llama-killer` directory |

Console lines, all prefixed `[sd-forge-llama-killer]`.

Ollama branch:

- `no loaded models, proceed (34ms)` — nothing to do
- `L1 unloaded, proceed` — idle model released via the official API
- `L1 failed -> active inference, escalating to L2` + `L2 round 1: terminated(pid=...)` — active generation force-cancelled
- `WARNING: ollama still resident ... proceed anyway` — two rounds failed; generation still proceeds

llama.cpp branch (lines carry a `llama:` marker):

- `llama: no loaded models, proceed` — nothing to do
- `llama: L1 unload <model> -> {"success": true}` + `llama: L1 unloaded, proceed` — idle model released via the official router API; the several-second wait is the model's graceful exit, not a stall
- `llama: L1 failed (active inference) -> escalating to L2` + `llama: L2 round 1: terminated(pid=...)` / `force-killed(pid=...)` — busy instance force-cancelled
- `llama: L1 timeout (unload not applied) -> escalating to L2` — unload accepted but the model stayed loaded past the window
- `WARNING: llama.cpp still resident ... proceed anyway` — two rounds failed; generation still proceeds

## Notes

- An in-progress Ollama or llama.cpp chat is interrupted when L2 fires. That is the intended trade-off for reclaiming VRAM.
- After a kill, a chat client with auto-retry may reload the model; the extension handles one more round.
- Idle unload of a large llama.cpp model is not instant: measured ~7–10 s for a 35B Q4_K_M model with a 64K f16 KV cache on an RTX A5000. That is the cost of freeing 20+ GB of VRAM gracefully, without killing anything.
- llama.cpp servers are only found when they listen on loopback and expose the standard HTTP API (`/models`, `/props`, `/health`, `/slots`). A server bound to another interface or sitting behind auth is invisible to this extension.
- Tested on Windows 11 / RTX A5000 24GB: Ollama (runner: `llama-server.exe`, Forge Neo 2.33); llama.cpp build 12970 via Hugging Face LlamaApp 0.16 in router mode (idle official unload, active-inference L2 kill and VRAM release all verified). Standalone single-model servers and other platforms use the same process-tree detection but have not been individually verified.

## License

MIT
