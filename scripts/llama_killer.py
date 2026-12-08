import json
import os
import time
import urllib.request
import urllib.error

import gradio as gr

import modules.scripts as scripts
from modules import sd_models

try:
    import psutil
except ImportError:
    psutil = None

TAG = "[sd-forge-llama-killer]"

L1_BUDGET = 2.5
L1_QUIET = 0.8
LLAMA_L1_QUIET = 12.0  # large-model graceful exit measured ~8-9s; keep margin
KILL_WAIT = 4.0
CONFIRM = 2.0
ROUNDS = 2

# Loopback must never go through HTTP(S)_PROXY / ALL_PROXY.
_OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _host():
    h = (os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434").strip()
    if not h.startswith("http://") and not h.startswith("https://"):
        h = "http://" + h
    return h.rstrip("/")


def _get(url, timeout):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with _OP.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _post(url, payload, timeout):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    with _OP.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ps(timeout=0.3):
    return _get(_host() + "/api/ps", timeout).get("models") or []


def _runners():
    """Locate Ollama GPU runners by process tree, never by hardcoded name."""
    if psutil is None:
        return []
    rows = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "ppid"]):
        try:
            rows.append((p, p.info))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    servers = set()
    for _, info in rows:
        try:
            name = (info["name"] or "").lower()
            cmd = " ".join(info["cmdline"] or []).lower()
            if name == "ollama.exe" and "serve" in cmd:
                servers.add(info["pid"])
        except Exception:
            continue

    targets = []
    for p, info in rows:
        try:
            name = (info["name"] or "").lower()
            cmd = " ".join(info["cmdline"] or []).lower()
            if name.startswith("conhost"):
                continue
            if servers:
                hit = info["ppid"] in servers and (
                    "--model" in cmd or "llama-server" in name or "runner" in name)
            else:
                hit = "--model" in cmd and (
                    "llama" in name or "runner" in name or "ollama" in cmd)
            if hit:
                targets.append(p)
        except Exception:
            continue
    return targets


def _kill(p):
    pid = p.pid
    try:
        p.terminate()
        try:
            p.wait(timeout=KILL_WAIT)
            return "terminated(pid=%d)" % pid
        except psutil.TimeoutExpired:
            p.kill()
            try:
                p.wait(timeout=1.0)
            except Exception:
                pass
            return "force-killed(pid=%d)" % pid
    except psutil.NoSuchProcess:
        return "already-gone(pid=%d)" % pid
    except psutil.AccessDenied:
        return "ACCESS-DENIED(pid=%d)" % pid
    except Exception as e:
        return "error(pid=%d,%r)" % (pid, e)


# ---------------- llama.cpp branch ----------------

def _argval(cmd, *keys):
    for k in keys:
        if k in cmd:
            j = cmd.index(k)
            if j + 1 < len(cmd):
                return cmd[j + 1]
    return None


def _llama_procs():
    """Classify llama.cpp servers by process tree: router / instance / standalone."""
    if psutil is None:
        return []
    rows = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "ppid", "exe"]):
        try:
            rows.append((p, p.info))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    ollama = set()
    for _, i in rows:
        try:
            if (i["name"] or "").lower() == "ollama.exe" and "serve" in " ".join(i["cmdline"] or []).lower():
                ollama.add(i["pid"])
        except Exception:
            continue

    servers = []
    for p, i in rows:
        try:
            name = (i["name"] or "").lower()
            cmd = i["cmdline"] or []
            c = " ".join(cmd).lower()
            if not name.startswith("llama") or name.startswith("conhost"):
                continue
            if i["ppid"] in ollama or "ollama" in (i["exe"] or "").lower():
                continue  # Ollama runners belong to the Ollama branch
            if "serve" not in c and "--model" not in c and "--port" not in c:
                continue
            servers.append({"p": p, "pid": i["pid"], "ppid": i["ppid"], "cmd": cmd,
                            "port": _argval(cmd, "--port") or "9931"})
        except Exception:
            continue

    routers = set()
    for s in servers:
        c = " ".join(s["cmd"]).lower()
        has_model = ("--model" in c or "-m" in s["cmd"] or "-hf" in s["cmd"] or "--hf-repo" in c)
        if "--models-dir" in c or "--models-preset" in c or not has_model:
            routers.add(s["pid"])
    for s in servers:
        if s["pid"] in routers:
            s["kind"] = "router"
        elif s["ppid"] in routers:
            s["kind"] = "instance"
        else:
            s["kind"] = "standalone"
    return servers


def _router_loaded(base, timeout=1.0):
    """[(model_id, instance_port_or_None)] for loaded/loading models."""
    out = []
    for m in _get(base + "/models", timeout).get("data") or []:
        st = m.get("status") or {}
        if st.get("value") in ("loaded", "loading"):
            out.append((str(m.get("id") or ""), _argval(st.get("args") or [], "--port")))
    return out


def _standalone_state(base):
    """'loaded' / 'loading' / 'sleeping' / 'gone' for a single-model server."""
    try:
        props = _get(base + "/props", 0.5)
    except urllib.error.HTTPError:
        props = {}
    except Exception:
        return "gone"
    if props.get("sleeping") or props.get("is_sleeping"):
        return "sleeping"
    try:
        _get(base + "/health", 0.5)
        return "loaded"
    except urllib.error.HTTPError as e:
        return "loading" if e.code == 503 else "gone"
    except Exception:
        return "gone"


def _child_busy(port):
    """True if the model instance is actively processing a request."""
    try:
        slots = _get("http://127.0.0.1:%s/slots" % port, 0.4)
        return any(bool(s.get("is_processing")) for s in slots)
    except Exception:
        return False


_unload_calls = [0]


def _unload_sd_models():
    """Unload every SD model, exactly like the Settings > Actions button does."""
    _unload_calls[0] += 1
    ok = True
    try:
        sd_models.unload_model_weights()
    except Exception as exc:
        ok = False
        print(TAG + " unload failed: %r" % (exc,))

    try:
        if ok:
            gr.Info("All models unloaded from RAM and VRAM")
        else:
            gr.Warning("Failed to unload models, see console")
    except Exception:
        # gr.Info / gr.Warning need the queue; never let a toast break the unload
        pass

    # The counter makes every click produce a fresh value, so the front-end can
    # reliably detect "the server has finished" and flip the button back.
    return gr.update(value="%d:%s" % (_unload_calls[0], "ok" if ok else "err"))


class Script(scripts.Script):
    # Without this an alwayson script gets wrapped in a visible Group, which
    # would draw an empty bordered box around our floating button.
    create_group = False

    def __init__(self):
        super().__init__()
        print(TAG + " loaded (host=%s, psutil=%s)" % (_host(), "yes" if psutil else "NO"))

    def title(self):
        return "SD Forge Llama Killer"

    def show(self, is_img2img):
        return scripts.AlwaysVisible

    def ui(self, is_img2img):
        tab = "img2img" if is_img2img else "txt2img"

        # A real Gradio button, so it inherits the Forge tooltip channel
        # (webui_tooltip -> element.title, see javascript/hints.js) and needs no
        # custom tooltip markup of its own.
        unload = gr.Button(
            value="UAM",
            elem_id=tab + "_llama_unload_btn",
            elem_classes=["llama-unload-btn"],
            tooltip="Unload All Models",
        )

        # Completion signal. It stays a real (visible) component so its value is
        # always written into the DOM; style.css parks it off-screen instead of
        # using visible=False, which would keep the value out of the page.
        status = gr.Textbox(
            value="0:init",
            elem_id=tab + "_llama_unload_status",
            interactive=False,
        )

        unload.click(
            fn=_unload_sd_models,
            inputs=None,
            outputs=[status],
            show_progress="hidden",
        )

        return [unload, status]

    @staticmethod
    def _wait_clear(window, names):
        end = time.monotonic() + window
        while time.monotonic() < end:
            try:
                left = _ps()
                if not left:
                    return True
                if not any((m.get("name") or m.get("model")) in names for m in left):
                    return True
            except Exception:
                pass
            time.sleep(0.2)
        return False

    def _ollama_guard(self):
        t0 = time.monotonic()
        try:
            models = _ps()
        except urllib.error.URLError:
            return
        except Exception as e:
            print(TAG + " /api/ps failed (non-fatal): %r" % (e,))
            return

        if not models:
            print(TAG + " no loaded models, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
            return

        names = [str(m.get("name") or m.get("model") or "") for m in models]
        names = [n for n in names if n]
        total = sum(int(m.get("size") or 0) for m in models)
        vram = sum(int(m.get("size_vram") or 0) for m in models)
        print(TAG + " found %d: %s | %.2fGiB total / %.2fGiB VRAM -> L1" % (
            len(models), ", ".join(names), total / (1 << 30), vram / (1 << 30)))

        # L1: official empty unload request. Idle -> instant; active -> queued.
        # Never wait on a queued request; a hard timeout is fine because L2 follows.
        budget_end = time.monotonic() + L1_BUDGET
        for n in names:
            left = budget_end - time.monotonic()
            if left <= 0:
                break
            try:
                _post(_host() + "/api/generate", {"model": n, "keep_alive": 0, "stream": False}, min(1.5, left))
            except Exception:
                pass

        if self._wait_clear(L1_QUIET, names):
            print(TAG + " L1 unloaded, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
            return

        print(TAG + " L1 failed -> active inference, escalating to L2")

        for rnd in range(1, ROUNDS + 1):
            runners = _runners()
            if runners:
                results = [_kill(r) for r in runners]
                print(TAG + " L2 round %d: %s" % (rnd, ", ".join(results)))
            else:
                print(TAG + " L2 round %d: no runner matched (psutil=%s)" % (rnd, "yes" if psutil else "NO"))
            if self._wait_clear(CONFIRM, names):
                print(TAG + " all models gone, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                return
            print(TAG + " L2 round %d: still loaded (client may have retried)" % rnd)

        print(TAG + " WARNING: ollama still resident after %d rounds, proceed anyway (fail-open, %.0fms)" % (
            ROUNDS, (time.monotonic() - t0) * 1000))

    def _llama_guard(self):
        t0 = time.monotonic()
        procs = _llama_procs()
        if not procs:
            return
        routers = [s for s in procs if s["kind"] == "router"]
        stands = [s for s in procs if s["kind"] == "standalone"]

        targets = []   # (base_url, model_id, instance_port)
        for r in routers:
            base = "http://127.0.0.1:%s" % r["port"]
            try:
                for mid, port in _router_loaded(base):
                    targets.append((base, mid, port))
            except Exception as e:
                print(TAG + " llama: /models failed (non-fatal): %r" % (e,))
        for s in stands:
            base = "http://127.0.0.1:%s" % s["port"]
            state = _standalone_state(base)
            if state in ("loaded", "loading"):
                targets.append((base, None, s["port"]))

        if not targets:
            print(TAG + " llama: no loaded models, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
            return

        desc = ", ".join(mid or ("standalone:" + port) for _, mid, port in targets)
        print(TAG + " llama: found %d: %s -> L1" % (len(targets), desc))

        # L1: router official unload. Standalone servers have no unload API -> L2 only.
        budget_end = time.monotonic() + L1_BUDGET
        for base, mid, port in targets:
            if mid is None:
                continue
            left = budget_end - time.monotonic()
            if left <= 0:
                break
            try:
                resp = _post(base + "/models/unload", {"model": mid}, min(1.5, left))
                print(TAG + " llama: L1 unload %s -> %s" % (mid, json.dumps(resp)[:120]))
            except Exception as e:
                print(TAG + " llama: L1 unload %s failed: %r" % (mid, e))

        def _left():
            out = []
            for base, mid, port in targets:
                try:
                    if mid is None:
                        if _standalone_state(base) in ("loaded", "loading"):
                            out.append((base, mid, port))
                    else:
                        cur = dict(_router_loaded(base))
                        if mid in cur:
                            out.append((base, mid, cur[mid] or port))
                except Exception:
                    pass
            return out

        end = time.monotonic() + LLAMA_L1_QUIET
        remaining = targets
        active = False
        while time.monotonic() < end:
            remaining = _left()
            if not remaining:
                print(TAG + " llama: L1 unloaded, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                return
            if any(_child_busy(port) for _, _, port in remaining if port):
                active = True
                break
            time.sleep(0.2)

        print(TAG + " llama: L1 %s -> escalating to L2" % (
            "failed (active inference)" if active else "timeout (unload not applied)"))

        for rnd in range(1, ROUNDS + 1):
            remaining = _left() or remaining
            if not remaining:
                print(TAG + " llama: all models gone, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                return
            procs = _llama_procs()
            by_port = {s["port"]: s for s in procs if s["kind"] in ("instance", "standalone")}
            results = []
            for base, mid, port in remaining:
                s = by_port.get(port)
                if s is None:
                    results.append("no-process(port=%s)" % port)
                    continue
                results.append(_kill(s["p"]))
            print(TAG + " llama: L2 round %d: %s" % (rnd, ", ".join(results)))
            end = time.monotonic() + CONFIRM
            while time.monotonic() < end:
                remaining = _left()
                if not remaining:
                    print(TAG + " llama: all models gone, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                    return
                time.sleep(0.2)
            print(TAG + " llama: L2 round %d: still loaded (client may have retried)" % rnd)

        print(TAG + " WARNING: llama.cpp still resident after %d rounds, proceed anyway (fail-open, %.0fms)" % (
            ROUNDS, (time.monotonic() - t0) * 1000))

    def before_process(self, p, *args):
        self._ollama_guard()
        self._llama_guard()
