# SD Forge Llama Killer

An extension for **SD WebUI Forge Neo**. Before every generation it unloads the local LLM models (Ollama, llama.cpp, Strata / PolyStrata) that are still holding VRAM and system RAM, so they stop fighting with Forge for the GPU.

No corresponding configuration is required on LLMs (e.g., Ollama, llama.cpp, Strata); this is a unilateral operation performed by SD Forge.

中文说明：[README_zh-CN.md](README_zh-CN.md)

## Install

Put the `sd-forge-llama-killer` folder into Forge Neo's `extensions` directory, or:

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

Restart Forge Neo. Done. If the console shows

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

it is working. `psutil=NO` means process detection is off — `pip install psutil` into Forge's venv to get it back.

## Use

**Nothing to do.** Every txt2img / img2img / txt2video / img2video generation cleans up first, then loads Forge's model. Cleanup takes a second or two at most.

By default it asks each LLM service to unload through its own official API: the memory comes back, the service keeps running, and your next chat reloads the model. If a service is busy generating it will not let go, and then the setting below decides what happens.

## Settings

**Settings → Llama Killer → Local LLM models: kill the process when the official unload cannot free them?**

| Option | Use it when |
|---|---|
| `Ask every time` (default) | You want to decide case by case. Nothing is killed automatically; the **LLM** button asks you. |
| `Always force-kill` | You always want the VRAM, no questions asked. A running chat will be cut off. |
| `Never (official unload only)` | You never want a process killed, even if it means Forge waits or fails. |

## Buttons

Two round buttons at the bottom-right of **txt2img** and **img2img**:

- **UAM** — unload all SD models, same as *Settings → Actions → Unload All Models*.
- **LLM** — unload the local LLM models right now. Green flash: memory is free. Red flash: a model is still busy; a browser dialog asks whether to kill it. Cancel and nothing happens.

## FAQ

**The model is still loaded after a generation started.** It was busy generating, and your setting is `Ask every time` or `Never`. Click **LLM**, confirm, and it goes.

**My chat got interrupted.** A kill happened — either you confirmed it or the setting is `Always force-kill`. The service is still running; just send the message again.

**Nothing happens at all.** Check the console for `loaded (... psutil=yes)`. Without `psutil` only the API-based unload works, not process detection.

## License

MIT
