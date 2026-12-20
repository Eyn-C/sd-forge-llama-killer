> 英文主文档：[readme.md](readme.md) ｜ 本文件为中文版说明
> 这是 **SD WebUI Forge Neo** 的扩展，不是 Ollama 或 llama.cpp 的插件，也不需要在那两边做任何配置。

# SD Forge Llama Killer

在 Forge Neo 每次生成之前，把本地大模型服务占用的显存和系统内存腾出来，避免和生图抢卡。

覆盖三类目标：

- **Ollama**——包括它自己拉起的 `llama-server.exe` runner
- **llama.cpp**——独立运行的 `llama-server`，以及 LlamaApp 这类路由
- **Strata / PolyStrata**——较新的本地 MoE 推理引擎

## 解决什么问题

加载中的大模型会一直占着几 GB 显存和内存。这时在 Forge 里生成——尤其是文生视频、图生视频这种同时吃显存和内存的操作——两边就会互抢：`Moving model(s) has taken ...` 长时间卡顿、系统卡死，甚至 OOM。

扩展挂在 Forge 的推理入口上，在 `Loading Model` **之前**完成清理。文生图、图生图、文生视频、图生视频以及 API 发起的生成都走同一个入口。

## 做了什么

1. 识别当前所有已加载的本地大模型（扫进程树 + 各引擎自己的状态接口，端口不写死）。
2. **优先让引擎用自己官方的接口卸载模型权重**：显存和内存归还，进程本身不动，下次对话自动重新加载。这一步通常一两秒，且不打断任何东西。
3. 如果引擎不肯放——多半是这一轮还在生成——则按下面的**强杀策略**决定：放着不动，或者只结束那个持有权重的进程。宿主进程、端口、自动回载一律保留。
4. 收尾之后才轮到 Forge 加载自己的模型。

清理本身永远不会阻断生成：出任何问题都只记日志，然后照常生成。

## 强杀策略

设置页 **Llama Killer** 分区里的一项：
*Local LLM models: kill the process when the official unload cannot free them?*

| 选项 | 行为 |
|---|---|
| `Ask every time`（默认） | 自动流程永不强杀。要杀就点页面上的 **LLM** 按钮，在浏览器里确认。 |
| `Always force-kill` | 官方卸载腾不出空间就静默强杀。最快，但会中断正在进行的那轮对话。 |
| `Never (official unload only)` | 只走官方卸载，卸不掉就放着。 |

## 浮动按钮

**文生图**和**图生图**页面右下角两个圆形按钮：

- **UAM**——卸载 Forge 自己加载的所有 SD 模型，等同于 **设置 → 其他操作 → 卸载所有模型**。
- **LLM**——卸载本地大模型。绿色闪一下：显存已释放；红色闪一下：模型还在（多半这轮正在推理），此时弹浏览器确认框，确认后才结束持有权重的进程，取消则什么都不做。

点一下按钮不会悄悄杀进程：按钮只负责卸载，杀不杀由弹窗决定。

## 安装

把 `sd-forge-llama-killer` 目录放进 Forge Neo 的 `extensions` 下，或者：

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

重启 Forge Neo，控制台出现下面这行即加载成功：

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

如果显示 `psutil=NO`，说明进程探测不可用，往 Forge 的 venv 里装一下 `psutil`；官方卸载接口仍然可用。

## 配置

| 项 | 默认 | 说明 |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | Ollama 地址 |
| `STRATA_HOSTS` | 自动探测 | Strata / PolyStrata 地址，逗号分隔；只有 Docker 或远程部署时才需要 |
| llama.cpp 服务 | 自动探测 | 端口从进程命令行解析 |
| 强杀策略 | `Ask every time` | 见上文 |

## 注意

- 被强杀的那一刻，正在生成的对话会中断；除此之外什么都不受影响：服务、端口、下次自动回载都还在。
- 聊天客户端如果配了自动重试，可能在杀掉之后立刻把模型拉回来；扩展会再处理一轮，然后放弃并放行 Forge。

## 许可

MIT
