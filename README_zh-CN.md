# SD Forge Llama Killer

**SD WebUI Forge Neo** 的扩展。SD WebUI Forge 在每次推理生成之前，此扩展会把还占用显存和内存的本地大模型权重（Ollama、llama.cpp、Strata / PolyStrata）先卸掉，避免它们和 Forge 抢卡。

Ollama、llama.cpp、Strata 等 LLM 侧无需配置，只需 SD Forge 单方面操作即可。

English: [readme.md](readme.md)

## 安装

把 `sd-forge-llama-killer` 目录放进 Forge Neo 的 `extensions` 下，或者：

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

重启 Forge Neo 即可正常工作。控制台看到这行就是生效了：

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

如果显示 `psutil=NO`，说明进程探测是关的，往 Forge 的 venv 里 `pip install psutil` 就好（更新后已加入坏境依赖的检测和安装功能）。

## 使用

**无需专门或特别的操作，** 文生图、图生图、文生视频、图生视频每次推理之前都会先清理显存和内存（只针对LLM模型），再加载 Forge 的模型，一般在毫秒之间即可完成，最多等1~2秒。

默认只让大模型服务用自己官方的接口卸载：内存还回来，服务不退出，下次聊天自动重新加载。如果LLM正在工作的进程不肯释放权重，可在 SD Forge 设置中进行针对性选择：

## 设置

**设置 → Llama Killer → Local LLM models: kill the process when the official unload cannot free them?**

| 选项 | 适合什么情况 |
|---|---|
| `Ask every time`（默认） | LLM 不释放权重时，每次需手动决定。不自动杀进程。 |
| `Always force-kill` | 强行静默释放显存，正在跑的对话会被中断。 |
| `Never (official unload only)` | 绝不杀LLM进程，哪怕 Forge 因此变慢或OOM。 |

## 按钮

**文生图**和**图生图**页面右下角两个圆形手动按钮：

- **UAM** —— 卸载所有 SD 模型，等同于 *设置 → 其他操作 → 卸载所有模型*。
- **LLM** —— 立刻卸载本地大模型。绿色：内存已释放；红色：模型还在忙，浏览器会弹框问你要不要杀掉，取消就什么都不做。

## 常见问题

**生成前模型还在显存里？** 说明它正在跑，而你的设置是「每次询问」或「从不」。点 **LLM** 并确认。

**我的对话被打断了？** 发生了强杀，并源于你的手动确认，或者设置是「总是强杀」（LLM服务不会被中止，可重发对话激活权重加载）。

**完全没反应？** 看控制台有没有 `loaded (... psutil=yes)`。没有 `psutil` 就只能走官方接口卸载，探测不到进程。

## 许可

MIT
