> 英文主文档：[readme.md](readme.md) ｜ 本文件为中文版说明
> 这是 **SD WebUI Forge Neo** 的扩展，不是 Ollama 或 llama.cpp 的插件，也不需要在那两边做任何配置。

# SD Forge Llama Killer

每次在 Forge Neo 里点生成之前，自动把 Ollama（包括它自己拉起的 `llama-server.exe` runner）**和**独立运行的 llama.cpp 服务（`llama-server`、Hugging Face LlamaApp）占用的显存和系统内存腾出来，避免互相抢资源。

## 解决什么问题

Ollama 默认把模型在显存里保留 5 分钟（`keep_alive`），即使已经答完。llama.cpp 则会一直驻留模型和 KV 缓存，直到显式卸载或空闲休眠（`--sleep-idle-seconds`）。这时如果在 Forge Neo 里生成图片或视频——尤其是文生视频、图生视频这种同时吃显存和系统内存的操作——几个进程会一起抢卡，表现为 `Moving model(s) has taken ...` 长时间卡顿，甚至 OOM。

这个扩展挂在 Forge 的推理入口（`before_process`）上，在 `Loading Model` **之前**完成清理。文生图、图生图、文生视频、图生视频，以及 API 发起的生成都会经过同一个入口。

## 工作方式 —— Ollama 分支

1. 查 `GET /api/ps`；没有已加载模型就直接放行（通常几十毫秒）。
2. 有模型 → 先发官方卸载请求（`keep_alive: 0`），空闲模型会立即卸载。
3. 如果模型**正在推理**，卸载请求只会排队、不会立即生效 → 终止 Ollama 的 GPU runner（即 Ollama 为每个模型拉起的 `llama-server.exe` 进程），活跃生成当场中断，显存立刻归还。runner 按进程树定位，不写死进程名或 PID。
4. 复查 `/api/ps` 确认清空后才放行 Forge；最多两轮，防止聊天客户端自动重试把模型重新拉回来。

只终止 runner，**不结束 `ollama.exe serve` 和托盘程序**：Ollama 服务、11434 端口、`ollama ps` 都保持可用，下次聊天自动重新加载模型（代价是一次冷启动）。

## 工作方式 —— llama.cpp 分支

**探测方式**：用 psutil 扫进程树，找 `llama.exe` / `llama-server.exe` 服务进程，从命令行解析 `--port`，不写死端口或 PID。Ollama 名下的 runner 会被排除（归 Ollama 分支管）。每个服务进程分为三类：

- **router（路由）**——带 `--models-dir` / `--models-preset` 启动、或没带模型参数（LlamaApp 拉起的就是这种）。它只管理模型、自己不碰 GPU → 始终保留。
- **instance（模型实例）**——路由的子进程，真正把模型加载进显存 → L2 的击杀目标。
- **standalone（独立服务）**——没有路由父进程的单模型 `llama-server -m ...` → 加载状态下直接终止（见下）。

**路由模式（LlamaApp）：**

1. 查路由的 `GET /models`，只把 `loaded` / `loading` 的模型当目标。`sleeping` 视为已释放——llama.cpp 的空闲休眠本来就会卸载模型和 KV 缓存（依据上游文档）——`unloaded` 忽略。
2. **L1**：对每个目标发 `POST /models/unload` 官方卸载。注意路由在模型忙碌时也会接受请求，所以“接受”不等于“卸载成功”。
3. 最长复查 12 秒。等待期间用实例的 `GET /slots` 区分**正在推理**（`is_processing`）和**卸载收尾中**：正在推理 → 立即升级 L2；空闲但仍 loaded → 继续等，因为大模型加大 KV 缓存优雅退出实测要 8~10 秒。
4. **L2**：只终止**实例子进程**（先给 4 秒优雅退出，超时再强杀）。路由和 LlamaApp GUI 保持运行，下次聊天自动重新加载模型。最多两轮，防客户端自动重试。

**独立服务**没有卸载 API：处于 loaded / loading（非 sleeping）时直接终止服务进程本身。服务会停止、需要手动重启——这是腾显存的预期代价。

两个分支每次生成都会跑，先 Ollama 后 llama.cpp；互不影响，任何一边没东西可清理也只花几毫秒。

所有回环 HTTP 都绕过 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`：设了代理又没有 `NO_PROXY` 时，本机探测会全部超时。

任何一步出错都不阻断生成（fail-open），只在控制台打日志。卸载后不会自动把模型预热回来。

## 安装

把整个 `sd-forge-llama-killer` 目录放进 Forge Neo 的 `extensions` 下：

```
<Forge Neo>/extensions/sd-forge-llama-killer/
├── readme.md              （英文主文档）
├── README_zh-CN.md        （本文件）
└── scripts/
    └── llama_killer.py
```

也可以直接克隆进 `extensions`：

```
git clone https://github.com/Eyn-C/sd-forge-llama-killer.git
```

重启 Forge Neo，控制台出现下面这行即加载成功：

```
[sd-forge-llama-killer] loaded (host=http://127.0.0.1:11434, psutil=yes)
```

## 配置

| 项 | 默认 | 说明 |
|---|---|---|
| `OLLAMA_HOST` | `127.0.0.1:11434` | Ollama 服务地址，可带 `http://` |
| llama.cpp 服务 | 自动探测 | 端口从进程命令行解析，无需配置 |
| 禁用 | — | 删除或移走 `extensions/sd-forge-llama-killer` 目录 |

日志前缀 `[sd-forge-llama-killer]`。

Ollama 分支常见几行：

- `no loaded models, proceed (34ms)` —— 没有模型，直接放行
- `L1 unloaded, proceed` —— 空闲模型，官方卸载成功
- `L1 failed -> active inference, escalating to L2` + `L2 round 1: terminated(pid=...)` —— 活跃推理，强制中断
- `WARNING: ollama still resident ... proceed anyway` —— 两轮都没清干净，仍然放行生成

llama.cpp 分支（带 `llama:` 标识）：

- `llama: no loaded models, proceed` —— 没有加载中的模型，直接放行
- `llama: L1 unload <模型> -> {"success": true}` + `llama: L1 unloaded, proceed` —— 空闲模型经路由官方 API 卸载；中间几秒等待是模型优雅退出，不是卡死
- `llama: L1 failed (active inference) -> escalating to L2` + `llama: L2 round 1: terminated(pid=...)` / `force-killed(pid=...)` —— 实例正在推理，强制中断
- `llama: L1 timeout (unload not applied) -> escalating to L2` —— 卸载被接受但超过窗口仍未清空
- `WARNING: llama.cpp still resident ... proceed anyway` —— 两轮都没清干净，仍然放行生成

## 注意

- 走到 L2 时，正在进行的 Ollama 或 llama.cpp 对话会被中断，这是腾显存的预期代价。
- 进程被终止后，若聊天客户端配置了自动重试，可能重新加载模型；扩展会再处理一轮。
- 大模型的空闲卸载不是瞬时的：RTX A5000 上 35B Q4_K_M 加 64K f16 KV 缓存实测约 7~10 秒。这是不杀进程、优雅释放 20 多 GB 显存的固有成本。
- llama.cpp 服务只在监听回环、且开放标准 HTTP 接口（`/models`、`/props`、`/health`、`/slots`）时才能被找到。绑在别的网卡上、或加了鉴权的服务，这个扩展看不到。
- 实测环境：Windows 11 / RTX A5000 24GB：Ollama（runner 为 `llama-server.exe`，Forge Neo 2.33）；llama.cpp build 12970 经 Hugging Face LlamaApp 0.16 路由模式（空闲官方卸载、活跃推理 L2 击杀、显存释放均已验证）。独立单模型服务与其他平台沿用同一套进程树探测，未逐一实测。

## 许可

MIT