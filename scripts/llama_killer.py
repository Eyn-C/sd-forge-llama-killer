import json
import os
import threading
import time
import urllib.request
import urllib.error

import gradio as gr

import modules.scripts as scripts
import modules.script_callbacks as script_callbacks
from modules import sd_models, shared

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


# ---------------- run state (what the page animates) ----------------
#
# A button click answers through the hidden status field. A generation cannot:
# the script's own component outputs only reach the page when the request ends,
# minutes later. So the guards publish what they are doing here, and the page
# reads it over HTTP while the generation runs (javascript/llama_unload_button.js).
#
#   phase "idle"    nothing running
#   phase "probe"   a generation started, looking for loaded models
#   phase "unload"  models found, the guards are freeing them
#   phase "done"    finished; `ok` says whether anything stayed resident
#
# `id` only grows, so the page can tell the run it just started from the last one.
# `count` is how many models this run had to free (names stay on the console: the
# route carries no auth of its own, so it publishes nothing worth hiding).

STATE_PATH = "/llama-killer/state"

_run = {"id": 0, "tab": "", "phase": "idle", "models": [], "ok": None}
_run_lock = threading.Lock()


def _run_begin(tab):
    with _run_lock:
        _run.update(id=_run["id"] + 1, tab=tab, phase="probe",
                    models=[], ok=None)


def _run_models(names):
    """Models this run has to unload; the first one makes it an unload."""
    names = [str(n) for n in names if n]
    if not names:
        return
    with _run_lock:
        _run["models"].extend(names)
        _run["phase"] = "unload"


def _run_end(ok):
    with _run_lock:
        _run["phase"] = "done"
        _run["ok"] = bool(ok)


def _run_state():
    with _run_lock:
        return {"id": _run["id"], "tab": _run["tab"], "phase": _run["phase"],
                "count": len(_run["models"]), "ok": _run["ok"]}


def _tab_of(p):
    """The page this generation came from, so only its own LLM button animates."""
    try:
        from modules.processing import StableDiffusionProcessingImg2Img
        return "img2img" if isinstance(p, StableDiffusionProcessingImg2Img) else "txt2img"
    except Exception:
        return ""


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


# ---------------- PolyStrata / Strata branch ----------------
#
# PolyStrata (the community engine behind Linger) and Strata (the upstream
# engine it forked) each split in two: a small HTTP host that owns the API and a
# `strata*.exe` engine child that actually holds the model in VRAM. The host can
# unload that engine between requests and starts it again on the next one, so the
# graceful path never has to end anything the user must restart by hand.

STRATA_L1_QUIET = 5.0   # a graceful unload is immediate; 5s covers a big pack-mapped model
STRATA_WAIT = 2.0       # /unload?wait=: let a turn that is about to end finish instead of killing it

# L2 is opt-in on purpose: the graceful unload keeps every process, while the
# kill cuts a running turn off. "ask" never kills on its own - the button asks
# in the browser first, which is where a real dialog is possible.
L2_KEY = "llama_killer_strata_l2"
L2_ASK = "Ask every time"
L2_ALWAYS = "Always force-kill"
L2_NEVER = "Never (official unload only)"
L2_MODES = (L2_ASK, L2_ALWAYS, L2_NEVER)

# settings saved by earlier builds used the Chinese labels
L2_LEGACY = {"每次询问": L2_ASK, "总是强杀": L2_ALWAYS, "从不": L2_NEVER}

# short words for the console, where the full labels would bury the message
L2_SHORT = {L2_ASK: "ask", L2_ALWAYS: "always", L2_NEVER: "never"}


def _register_settings():
    try:
        shared.opts.add_option(L2_KEY, shared.OptionInfo(
            L2_ASK,
            "Local LLM models: kill the process when the official unload cannot free them?",
            gr.Radio, {"choices": list(L2_MODES)},
            section=("sd_forge_llama_killer", "Llama Killer"),
        # .html() instead of .info(): .info() wraps the text in "( ... )" and the
        # three choices read better as a plain list under the question.
        ).html("<span class='info'><br>"
               "• Ask every time: never automatically kill associated processes, use the button on the page to confirm the action.<br>"
               "• Always force-kill: kill silently every time, no prompt.<br>"
               "• Never: official unload only, a model that stays loaded is left alone.</span>"))
    except Exception as exc:
        print(TAG + " could not register the L2 setting: %r" % (exc,))


def _strata_l2_mode():
    try:
        mode = getattr(shared.opts, L2_KEY, L2_ASK)
    except Exception:
        mode = L2_ASK
    return mode if mode in L2_MODES else L2_LEGACY.get(mode, L2_ASK)


def _l2_short(mode):
    return L2_SHORT.get(mode, "ask")


def _strata_arg(cmd, flag):
    """The value of --flag / --flag=value in a command line, or None."""
    for j, tok in enumerate(cmd):
        if tok == flag and j + 1 < len(cmd):
            return cmd[j + 1]
        if tok.startswith(flag + "="):
            return tok[len(flag) + 1:]
    return None


def _strata_port(base):
    try:
        return int(base.rsplit(":", 1)[1].split("/")[0])
    except Exception:
        return None


def _strata_procs():
    """PolyStrata / Strata processes by process tree, never by a hardcoded port or PID.

    ({port: server_pid}, [(process, pid, ppid, name)]): the server owns the HTTP
    API, the engines are the strata*.exe children holding the model in VRAM. The
    CPU vision encoder is left out, and a one-process build (host and engine in a
    single exe) is seen as a server only, so L2 can never kill the API itself.
    """
    if psutil is None:
        return {}, []
    rows = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "ppid"]):
        try:
            rows.append((p, p.info))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    servers = {}
    engines = []
    for p, i in rows:
        try:
            name = (i["name"] or "").lower()
            cmd = i["cmdline"] or []
            c = " ".join(cmd).lower()
            if not name.startswith("strata") and "server.py" not in c:
                continue
            port = _strata_arg(cmd, "--port")
            if port and str(port).isdigit():
                servers[int(port)] = i["pid"]
                continue
            if name.startswith("strata") and "--serve" in c and "vision" not in name:
                engines.append((p, i["pid"], i["ppid"], name))
        except Exception:
            continue
    return servers, engines


def _strata_health(base, timeout=0.4):
    """The /health body of a PolyStrata / Strata server, or None when this is not one."""
    try:
        h = _get(base + "/health", timeout)
    except Exception:
        return None
    if not isinstance(h, dict):
        return None
    if str(h.get("service") or "").lower() in ("strata", "polystrata"):
        return h
    # other builds carry the same fields without the service tag; a llama.cpp
    # /health ({"status": "ok"}) and anything else stay unrecognised
    if "loaded" in h and ("max_context" in h or "model" in h):
        return h
    return None


def _strata_engines(port, servers, engines):
    """The live engine processes of the server listening on `port`."""
    pid = servers.get(port)
    out = []
    if pid is None:
        return out
    for p, epid, ppid, _name in engines:
        if ppid != pid:
            continue
        try:
            if p.is_running():
                out.append((p, epid))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return out


def _strata_resident(base, port, servers, engines):
    """True while the model still holds VRAM: /health says loaded, or its engine is alive
    (a loading or unloading engine has not given the card back yet either)."""
    h = _strata_health(base)
    if h is not None and h.get("loaded"):
        return True
    return bool(_strata_engines(port, servers, engines))


def _strata_scan():
    """(targets, servers, engines) for every PolyStrata / Strata server holding a model."""
    servers, engines = _strata_procs()

    # $STRATA_HOSTS first (a Docker or remote host has no local process), then
    # every port a local host was started with, then the default one.
    hosts = []
    for item in (os.environ.get("STRATA_HOSTS") or os.environ.get("STRATA_HOST") or "").split(","):
        item = item.strip()
        if not item:
            continue
        if not item.startswith(("http://", "https://")):
            item = "http://" + item
        hosts.append(item.rstrip("/"))
    for port in sorted(servers):
        url = "http://127.0.0.1:%d" % port
        if url not in hosts:
            hosts.append(url)
    if not hosts:
        hosts.append("http://127.0.0.1:8080")

    targets = []   # (base_url, port, model_name)
    for base in hosts:
        port = _strata_port(base)
        h = _strata_health(base)
        if h is None:
            continue
        if not (h.get("loaded") or _strata_engines(port, servers, engines)):
            continue
        targets.append((base, port, str(h.get("model") or "?")))
    return targets, servers, engines


def _strata_unload(base, model, wait=STRATA_WAIT):
    """The graceful path: POST /unload?wait= hands the card back and keeps every
    process, the host starts the engine again on the next request.
    Returns the host's status word ("unloaded" / "not loaded" / "busy" / ...) or None."""
    try:
        r = _post(base + "/unload?wait=%g" % wait, {}, wait + 1.0)
        status = str((r or {}).get("status") or "?")
        print(TAG + " strata: unload %s -> %s" % (model, json.dumps(r)[:120]))
        return status
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace").strip()[:120]
        except Exception:
            pass
        print(TAG + " strata: unload %s -> HTTP %d %s" % (model, e.code, body))
        return "busy" if e.code == 409 else None
    except Exception as e:
        print(TAG + " strata: unload %s failed: %r" % (model, e))
        return None


def _strata_kill(targets, servers, engines):
    """L2: end only the engine processes that hold the weights, never the host.
    Returns one word per process for the log."""
    host_pids = set(servers.values())
    out = []
    for base, port, model in targets:
        procs = _strata_engines(port, servers, engines)
        if not procs and len(targets) == 1:
            # the tree was not readable (a wrapped launcher): the only engine is ours
            procs = [(p, pid) for p, pid, _ppid, _n in engines if pid not in host_pids]
        if not procs:
            out.append("no-process(%s)" % model)
            continue
        for p, pid in procs:
            if pid in host_pids:              # a one-process build: never the API itself
                out.append("skip-host(pid=%d)" % pid)
                continue
            out.append(_kill(p))
    return out


def _strata_release(targets, servers, engines):
    """One graceful round; returns the targets still holding VRAM."""
    for base, port, model in targets:
        _strata_unload(base, model)
    return [t for t in targets if _strata_resident(t[0], t[1], servers, engines)]


def _strata_ui(force):
    """The LLM button: unload first; `force` (only after the browser asked) adds L2."""
    _unload_calls[0] += 1
    n = _unload_calls[0]
    left = []
    try:
        targets, servers, engines = _strata_scan()
        left = _strata_release(targets, servers, engines)
        if left and force:
            print(TAG + " strata: kill confirmed in the browser -> L2: %s" % ", ".join(_strata_kill(left, servers, engines)))
            end = time.monotonic() + CONFIRM
            while time.monotonic() < end:
                left = [t for t in left if _strata_resident(t[0], t[1], servers, engines)]
                if not left:
                    break
                time.sleep(0.2)
        ok = not left
    except Exception as exc:
        ok = False
        print(TAG + " strata: button failed: %r" % (exc,))

    try:
        if ok:
            gr.Info("Local LLM models released their VRAM")
        elif not force:
            gr.Warning("A model is still loaded (a turn is running) - confirm the kill to take the VRAM back")
        else:
            gr.Warning("The model is still resident, see console")
    except Exception:
        pass

    if ok:
        return gr.update(value="%d:ok" % n)
    if left:
        return gr.update(value="%d:left:%s" % (n, ",".join(m for _, _, m in left)))
    return gr.update(value="%d:err" % n)


def _app_started(demo, app):
    """Publish the run state; the page polls it while a generation runs. Read
    only, one small JSON object, no query and no side effect."""
    try:
        @app.get(STATE_PATH)
        def _state_route():
            return _run_state()
    except Exception as exc:
        print(TAG + " could not publish %s: %r" % (STATE_PATH, exc))


_register_settings()
script_callbacks.on_app_started(_app_started)


class Script(scripts.Script):
    # Without this an alwayson script gets wrapped in a visible Group, which
    # would draw an empty bordered box around our floating button.
    create_group = False

    def __init__(self):
        super().__init__()
        print(TAG + " loaded (host=%s, psutil=%s)" % (
            _host(), psutil.__version__ if psutil else "NO, L2 force-kill off - see install.py"))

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

        # Local LLM models (Strata / PolyStrata today). The visible button only
        # unloads through the engine's own API; javascript/llama_unload_button.js
        # asks in the browser and clicks the parked force button below, so the
        # kill is never silent.
        strata = gr.Button(
            value="LLM",
            elem_id=tab + "_llama_strata_btn",
            elem_classes=["llama-unload-btn", "llama-strata-btn"],
            tooltip="Unload local LLM models - official API first, asks before killing",
        )
        force = gr.Button(
            value="LLM!",
            elem_id=tab + "_llama_force_btn",
            elem_classes=["llama-force-btn"],
            tooltip="Force-kill the process that holds the model",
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

        strata.click(
            fn=lambda: _strata_ui(False),
            inputs=None,
            outputs=[status],
            show_progress="hidden",
        )

        force.click(
            fn=lambda: _strata_ui(True),
            inputs=None,
            outputs=[status],
            show_progress="hidden",
        )

        return [unload, strata, force, status]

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
            return True
        except Exception as e:
            print(TAG + " /api/ps failed (non-fatal): %r" % (e,))
            return True

        if not models:
            print(TAG + " no loaded models, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
            return True

        names = [str(m.get("name") or m.get("model") or "") for m in models]
        names = [n for n in names if n]
        _run_models(names)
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
            return True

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
                return True
            print(TAG + " L2 round %d: still loaded (client may have retried)" % rnd)

        print(TAG + " WARNING: ollama still resident after %d rounds, proceed anyway (fail-open, %.0fms)" % (
            ROUNDS, (time.monotonic() - t0) * 1000))
        return False

    def _llama_guard(self):
        t0 = time.monotonic()
        procs = _llama_procs()
        if not procs:
            return True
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
            return True

        desc = ", ".join(mid or ("standalone:" + port) for _, mid, port in targets)
        print(TAG + " llama: found %d: %s -> L1" % (len(targets), desc))
        _run_models([mid or ("standalone:" + port) for _, mid, port in targets])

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
                return True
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
                return True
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
                    return True
                time.sleep(0.2)
            print(TAG + " llama: L2 round %d: still loaded (client may have retried)" % rnd)

        print(TAG + " WARNING: llama.cpp still resident after %d rounds, proceed anyway (fail-open, %.0fms)" % (
            ROUNDS, (time.monotonic() - t0) * 1000))
        return False

    def _strata_guard(self):
        """Unload the weights and keep every process. L2 only runs when the
        setting says so; the browser-confirmed USM button has its own path.
        True means nothing is known to be left resident."""
        t0 = time.monotonic()
        try:
            targets, servers, engines = _strata_scan()
            if not targets:
                print(TAG + " strata: no loaded models, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                return True

            print(TAG + " strata: found %d: %s -> L1" % (
                len(targets), ", ".join("%s@%s" % (m, p) for _, p, m in targets)))
            _run_models([m for _, _, m in targets])

            busy = set()
            for rnd in range(1, ROUNDS + 1):
                pending = [t for t in targets
                           if t[0] not in busy and _strata_resident(t[0], t[1], servers, engines)]
                if not pending:
                    break
                for base, port, model in pending:
                    if _strata_unload(base, model) == "busy":
                        busy.add(base)

                # a busy model will not unload before its turn ends: skip the wait
                waiting = [t for t in pending if t[0] not in busy]
                if not waiting:
                    break
                end = time.monotonic() + (STRATA_L1_QUIET if rnd == 1 else CONFIRM)
                while time.monotonic() < end:
                    if not [t for t in waiting if _strata_resident(t[0], t[1], servers, engines)]:
                        break
                    time.sleep(0.2)

            left = [t for t in targets if _strata_resident(t[0], t[1], servers, engines)]
            if not left:
                print(TAG + " strata: unloaded, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                return True

            mode = _strata_l2_mode()
            names = ", ".join(m for _, _, m in left)
            if mode != L2_ALWAYS:
                print(TAG + " strata: %d still loaded (%s); kill policy = %s, left running (%.0fms)" % (
                    len(left), names, _l2_short(mode), (time.monotonic() - t0) * 1000))
                return False

            # L2: the weights only leave when the engine holding them goes, so an
            # engine the host will not unload (a running turn) is ended. The host,
            # its API port and the reload on the next request stay.
            print(TAG + " strata: L1 did not clear %s -> L2" % names)
            for rnd in range(1, ROUNDS + 1):
                if not left:
                    print(TAG + " strata: all models gone, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                    return True
                servers, engines = _strata_procs()
                print(TAG + " strata: L2 round %d: %s" % (rnd, ", ".join(_strata_kill(left, servers, engines))))
                end = time.monotonic() + CONFIRM
                while time.monotonic() < end:
                    left = [t for t in left if _strata_resident(t[0], t[1], servers, engines)]
                    if not left:
                        print(TAG + " strata: all models gone, proceed (%.0fms)" % ((time.monotonic() - t0) * 1000))
                        return True
                    time.sleep(0.2)
                print(TAG + " strata: L2 round %d: still loaded (client may have retried)" % rnd)

            print(TAG + " WARNING: strata still resident after %d rounds, proceed anyway (fail-open, %.0fms)" % (
                ROUNDS, (time.monotonic() - t0) * 1000))
            return False
        except Exception as e:
            # a probe must never be the reason a generation fails
            print(TAG + " strata: skipped (non-fatal): %r" % (e,))
            return True

    def before_process(self, p, *args):
        # The page follows this run through _run_state(); `ok` is what turns the
        # LLM button green or red once it is over. A guard that raises keeps its
        # old behaviour (the exception still reaches the caller), but the run is
        # closed either way so the button never spins forever - and it closes as
        # not-ok, red, the same answer a click gets when it ends in ":err".
        ok = False
        _run_begin(_tab_of(p))
        try:
            ok = self._ollama_guard()
            ok = self._llama_guard() and ok
            ok = self._strata_guard() and ok
        finally:
            _run_end(ok)
