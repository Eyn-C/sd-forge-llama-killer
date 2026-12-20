# SD Forge Llama Killer

> An extension for **SD WebUI Forge Neo** — not a plugin for Ollama or llama.cpp, and nothing to configure inside them.
> 中文说明：[README_zh-CN.md](README_zh-CN.md)

Frees the VRAM and system RAM held by local LLM servers **before** every Forge Neo generation, so they never fight over the GPU.

Covers:

- **Ollama** — including the `llama-server.exe` runners it spawns
- **llama.cpp** — standalone `llama-server`, and routers such as LlamaApp
- **Strata / PolyStrata** — the newer local MoE engines

## Why

A resident LLM keeps several GB of VRAM and RAM. Start a generation in Forge while it is still loaded — text-to-video and image-to-video especially, they are hungry for both — and the two compete: long `Moving model(s) has taken ...` stalls, system lag, or an outright OOM.

The extension hooks Forge's inference entry point, so cleanup finishes **before** `Loading Model`. txt2img, img2img, txt2video, img2video and API-driven generations all pass through the same hook.

## What it does

1. Detects every loaded local LLM model (process tree + each engine's own status API, no hardcoded ports).
2. **Asks each engine to unload through its own official API first.** The weights leave VRAM/RAM, the process stays alive, and the next chat reloads them. This costs a second and interrupts nothing.
3. If an engine will not release — usually because a turn is still generating — the model is either left alone or the one process holding the weights is ended, depending on the **kill policy** below. The host process, its port and the automatic reload always survive.
4. Then, and only then, Forge loads its own model.

Cleanup never blocks a generation: any failure is logged and forgiven.

## Kill policy

One setting, under **Settings → Llama Killer**:
*Local LLM models: kill the process when the official unload cannot free them?*

| Option | Behaviour |
|---|---|
| `Ask every time` (default) | Never kills on its own. Use the **LLM** button on the page and confirm in the browser. |
| `Always force-kill` | Kills silently as soon as the official unload cannot free the models. Fastest, but a chat in flight is cut off. |
| `Never (official unload only)` | Official unload only. A model that stays loaded is left alone. |

## Floating buttons

Two round buttons at the bottom-right corner of **txt2img** and **img2img**:

- **UAM** — unload all SD models from RAM and VRAM, same as **Settings → Actions → Unload All Models**.
- **LLM** — unload the local LLM models. Green flash: the VRAM is free. Red flash: a model is still there (a turn is running), and you get a browser confirm — only if you accept does the process holding the weights end. Cancelling does nothing.

Nothing is ever killed silently by a click: the button unloads, the confirm decides.

## Install

Drop the `sd-forge-llama-killer` directory into Forge Neo's `extensions` folder, or:

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

Restart Forge Neo. You should see:

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

`psutil=NO` means the process detection is unavailable — install it into Forge's venv. The official unload APIs still work.

## Configuration

| Item | Default | Note |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | Ollama base URL |
| `STRATA_HOSTS` | auto-detected | Strata / PolyStrata base URLs, comma separated; only needed for Docker or a remote host |
| llama.cpp servers | auto-detected | ports come from the process command lines |
| Kill policy | `Ask every time` | see above |

## Notes

- A chat that is generating when a kill happens is interrupted. Nothing else is: the service, its port and the next auto-reload stay.
- A chat client with auto-retry may reload the model right after a kill; the extension handles one more round, then gives up and lets Forge proceed.

## License

MIT
