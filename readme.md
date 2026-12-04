# SD Forge Ollama Guard

> An extension for **SD WebUI Forge Neo** — this is *not* an Ollama plugin.
> 中文说明：[README_zh-CN.md](README_zh-CN.md)

Frees the VRAM and system RAM held by Ollama **before** every Forge Neo generation, so the two never fight over the GPU.

## The problem

Ollama keeps a model resident for 5 minutes after the last request (`keep_alive`). Start an image or video generation in Forge Neo while that model is still loaded — especially text-to-video / image-to-video, which are hungry for both VRAM and system RAM — and the two processes compete for memory. Typical symptoms: long `Moving model(s) has taken ...` stalls, severe system lag, or an OOM.

This extension hooks Forge's inference entry point (`before_process`), so cleanup finishes **before** `Loading Model`. txt2img, img2img, txt2video, img2video and API-driven generations all pass through the same hook.

## How it works

1. `GET /api/ps`. No loaded model → proceed immediately (tens of milliseconds).
2. Loaded model → send the official unload request (`keep_alive: 0`). An idle model is released instantly.
3. If the model is **actively generating**, Ollama only queues the unload instead of applying it → terminate the Ollama GPU runner. The in-flight generation is cancelled and VRAM is returned immediately. Runners are located by process tree, never by a hardcoded exe name or PID.
4. Re-check `/api/ps` until the list is empty, then let Forge load. Up to two rounds, to catch chat clients that auto-retry and reload the model.

Only the runner is terminated. **`ollama.exe serve` and the tray app are left running**: the service, port 11434 and `ollama ps` stay available. The next chat simply reloads the model (one cold start).

Every failure path is fail-open: it logs a warning and never blocks generation. Models are not pre-warmed back afterwards.

## Install

Drop the `sd-forge-ollama-guard` directory into Forge Neo's `extensions` folder:

```
<Forge Neo>/extensions/sd-forge-ollama-guard/
├── readme.md
├── README_zh-CN.md          (Chinese translation)
└── scripts/
    └── ollama_guard.py
```

Restart Forge Neo. You should see:

```
[sd-forge-ollama-guard] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

Requirements: a local Ollama service, `psutil` (already present in most Forge Neo venvs), Python stdlib. No Forge core files are modified, no `config.json` is written, no settings UI is added.

## Configuration

| Item | Default | Note |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | Ollama base URL; `http://` prefix optional |
| Disable | — | remove or rename the `extensions/sd-forge-ollama-guard` directory |

Console lines, all prefixed `[sd-forge-ollama-guard]`:

- `no loaded models, proceed (34ms)` — nothing to do
- `L1 unloaded, proceed` — idle model released via the official API
- `L1 failed -> active inference, escalating to L2` + `L2 round 1: terminated(pid=...)` — active generation force-cancelled
- `WARNING: ollama still resident ... proceed anyway` — two rounds failed; generation still proceeds

## Notes

- An in-progress Ollama chat is interrupted. That is the intended trade-off for reclaiming VRAM.
- After the runner is killed, a chat client with auto-retry may reload the model; the extension handles one more round.
- Tested on Windows 11 / Forge Neo 2.33 / RTX A5000 24GB / Ollama (runner: `llama-server.exe`). Other platforms use process-tree detection but have not been individually verified.

## License

MIT
