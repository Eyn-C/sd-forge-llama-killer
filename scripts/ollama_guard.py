import json
import os
import time
import urllib.request
import urllib.error

import modules.scripts as scripts

try:
    import psutil
except ImportError:
    psutil = None

TAG = "[sd-forge-ollama-guard]"

L1_BUDGET = 2.5
L1_QUIET = 0.8
KILL_WAIT = 2.0
CONFIRM = 2.0
ROUNDS = 2


def _host():
    h = (os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434").strip()
    if not h.startswith("http://") and not h.startswith("https://"):
        h = "http://" + h
    return h.rstrip("/")


def _get(path, timeout):
    req = urllib.request.Request(_host() + path, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _post(path, payload, timeout):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        _host() + path, data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ps(timeout=0.3):
    return _get("/api/ps", timeout).get("models") or []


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


class Script(scripts.Script):
    def __init__(self):
        super().__init__()
        print(TAG + " loaded (host=%s, psutil=%s)" % (_host(), "yes" if psutil else "NO"))

    def title(self):
        return "SD Forge Ollama Guard"

    def show(self, is_img2img):
        return scripts.AlwaysVisible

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

    def before_process(self, p, *args):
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
                _post("/api/generate", {"model": n, "keep_alive": 0, "stream": False}, min(1.5, left))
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
