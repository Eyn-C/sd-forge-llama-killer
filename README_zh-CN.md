# SD Forge Llama Killer

**SD WebUI Forge Neo** 的扩展。每次生成之前，把还在占显存和内存的本地大模型（Ollama、llama.cpp、Strata / PolyStrata）先卸掉，避免它们和 Forge 抢卡。

Ollama、llama.cpp、Strata 等 LLM 侧无相应配置，此为 SD Forge 单方面操作。

English: [readme.md](readme.md)

## 安装

把 `sd-forge-llama-killer` 目录放进 Forge Neo 的 `extensions` 下，或者：

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

重启 Forge Neo，装好了。控制台看到这行就是生效了：

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

如果显示 `psutil=NO`，进程探测是关的，往 Forge 的 venv 里 `pip install psutil` 就好。

## 使用

**什么都不用做。** 文生图、图生图、文生视频、图生视频每次生成前都会先清理，再加载 Forge 的模型，最多等一两秒。

默认只让大模型服务用自己官方的接口卸载：内存还回来，服务不退出，下次聊天自动重新加载。如果它正忙着生成、不肯放手，就看下面这个设置。

## 设置

**设置 → Llama Killer → Local LLM models: kill the process when the official unload cannot free them?**

| 选项 | 适合什么情况 |
|---|---|
| `Ask every time`（默认） | 想每次自己决定。不会自动杀，点 **LLM** 按钮才会问你。 |
| `Always force-kill` | 就是要显存，别问。正在跑的对话会被中断。 |
| `Never (official unload only)` | 绝不杀进程，哪怕 Forge 因此变慢或失败。 |

## 按钮

**文生图**和**图生图**页面右下角两个圆钮：

- **UAM** —— 卸载所有 SD 模型，等同于 *设置 → 其他操作 → 卸载所有模型*。
- **LLM** —— 立刻卸载本地大模型。绿色：内存已释放；红色：模型还在忙，浏览器会弹框问你要不要杀掉，取消就什么都不做。

## 常见问题

**生成前模型还在显存里？** 说明它正在跑，而你的设置是「每次询问」或「从不」。点 **LLM** 并确认。

**我的对话被打断了？** 发生了强杀——你确认过，或者设置是「总是强杀」。服务没停，重发一次就行。

**完全没反应？** 看控制台有没有 `loaded (... psutil=yes)`。没有 `psutil` 就只能走官方接口卸载，探测不到进程。

## 许可

MIT
