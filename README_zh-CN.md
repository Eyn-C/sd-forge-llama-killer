> 英文主文档：[readme.md](readme.md) ｜ 本文件为中文版说明
> 这是 **SD WebUI Forge Neo** 的扩展，不是 Ollama 的插件。

# SD Forge Ollama Guard

每次在 Forge Neo 里点生成之前，自动把 Ollama 占用的显存和系统内存腾出来，避免两边抢资源。

## 解决什么问题

Ollama 默认把模型在显存里保留 5 分钟（`keep_alive`），即使已经答完。这时如果在 Forge Neo 里生成图片或视频——尤其是文生视频、图生视频这种同时吃显存和系统内存的操作——两边会一起抢卡，表现为 `Moving model(s) has taken ...` 长时间卡顿，甚至 OOM。

这个扩展挂在 Forge 的推理入口（`before_process`）上，在 `Loading Model` **之前**完成清理。文生图、图生图、文生视频、图生视频，以及 API 发起的生成都会经过同一个入口。

## 工作方式

1. 查 `GET /api/ps`；没有已加载模型就直接放行（通常几十毫秒）。
2. 有模型 → 先发官方卸载请求（`keep_alive: 0`），空闲模型会立即卸载。
3. 如果模型**正在推理**，卸载请求只会排队、不会立即生效 → 终止 Ollama 的 GPU runner 进程，活跃生成当场中断，显存立刻归还。runner 按进程树定位，不写死进程名或 PID。
4. 复查 `/api/ps` 确认清空后才放行 Forge；最多两轮，防止聊天客户端自动重试把模型重新拉回来。

只终止 runner，**不结束 `ollama.exe serve` 和托盘程序**：Ollama 服务、11434 端口、`ollama ps` 都保持可用，下次聊天自动重新加载模型（代价是一次冷启动）。

任何一步出错都不阻断生成（fail-open），只在控制台打日志。卸载后不会自动把模型预热回来。

## 安装

把整个 `sd-forge-ollama-guard` 目录放进 Forge Neo 的 `extensions` 下：

```
<Forge Neo>/extensions/sd-forge-ollama-guard/
├── readme.md              （英文主文档）
├── README_zh-CN.md        （本文件）
└── scripts/
    └── ollama_guard.py
```

重启 Forge Neo，控制台出现下面这行即加载成功：

```
[sd-forge-ollama-guard] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

依赖：本机 Ollama 服务、`psutil`（Forge Neo 的 venv 一般已自带）、Python 标准库。不修改 Forge 任何主程序文件，不写 `config.json`，不添加设置界面。

## 配置

| 项 | 默认 | 说明 |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | Ollama 服务地址，可带 `http://` |
| 禁用 | — | 删除或移走 `extensions/sd-forge-ollama-guard` 目录 |

日志前缀 `[sd-forge-ollama-guard]`，常见几行：

- `no loaded models, proceed (34ms)` —— 没有模型，直接放行
- `L1 unloaded, proceed` —— 空闲模型，官方卸载成功
- `L1 failed -> active inference, escalating to L2` + `L2 round 1: terminated(pid=...)` —— 活跃推理，强制中断
- `WARNING: ollama still resident ... proceed anyway` —— 两轮都没清干净，仍然放行生成

## 注意

- 正在进行的 Ollama 对话会被中断，这是腾显存的预期代价。
- runner 被终止后，若聊天客户端配置了自动重试，可能重新加载模型；扩展会再处理一轮。
- 实测环境：Windows 11 / Forge Neo 2.33 / RTX A5000 24GB / Ollama（runner 为 `llama-server.exe`）。其他平台按进程树定位，未逐一实测。

## 许可

MIT
