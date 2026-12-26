"""Dependency check and installer for sd-forge-llama-killer.

Forge runs this file once on every startup, for every enabled extension
(modules/launch_utils.py -> run_extensions_installers). Three rules follow:

  - silent and fast when everything is in place: one import, no subprocess,
  - a missing piece is installed into the webui venv without asking,
  - a bare run never exits non-zero: psutil is optional (without it the L2
    force-kill is off and the rest keeps working), so a failed install must
    not stop Forge from starting.

    python install.py            check, install what is missing
    python install.py --check    report only, install nothing;
                                 exit 1 when a required dependency is missing

The target interpreter is the webui venv found next to this checkout, not the
python that started this file, so a manual run from another shell cannot
install into the wrong environment.
"""

import os
import shlex
import subprocess
import sys

TAG = "[sd-forge-llama-killer]"

# psutil is the only third-party import of scripts/llama_killer.py. The floor
# only has to cover what is used there: process_iter with attrs, and the
# NoSuchProcess / AccessDenied / ZombieProcess / TimeoutExpired exceptions.
MIN_PSUTIL = (5, 6)

FILES = (
    os.path.join("scripts", "llama_killer.py"),
    os.path.join("javascript", "llama_unload_button.js"),
    "style.css",
)

# pip rarely needs arguments here. A mirror or a proxy goes in this variable:
#   set LLAMA_KILLER_PIP_ARGS=--proxy http://127.0.0.1:1008
#   set LLAMA_KILLER_PIP_ARGS=-i https://pypi.tuna.tsinghua.edu.cn/simple
PIP_ARGS_ENV = "LLAMA_KILLER_PIP_ARGS"

# Run in the target interpreter, never imported into this one.
GET_VERSION = "import {0} as m, sys; sys.stdout.write(str(getattr(m, '__version__', 'unknown')))"


def plugin_dir():
    return os.path.dirname(os.path.abspath(__file__))


def forge_root():
    """The webui checkout holding this plugin, or None for a loose copy."""
    root = os.path.dirname(os.path.dirname(plugin_dir()))
    if os.path.isfile(os.path.join(root, "webui.py")):
        return root
    return None


def forge_python():
    """The interpreter that runs Forge; the current one when none is found."""
    root = forge_root()
    if root:
        for parts in (("venv", "Scripts", "python.exe"), ("venv", "bin", "python")):
            path = os.path.join(root, *parts)
            if os.path.isfile(path):
                return path
    return sys.executable


def same_file(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def version_in(python, module):
    """(version, None) or (None, reason) for a module in `python`."""
    try:
        done = subprocess.run(
            [python, "-c", GET_VERSION.format(module)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    except Exception as exc:
        return None, repr(exc)
    out = (done.stdout or b"").decode("utf-8", "replace").strip()
    if done.returncode == 0 and out:
        return out, None
    err = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    return None, (err[-1] if err else "exit %d" % done.returncode)


def version_tuple(text):
    parts = []
    for chunk in str(text).split(".")[:3]:
        digits = ""
        for ch in chunk:
            if not ch.isdigit():
                break
            digits += ch
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def psutil_state(python):
    """(version, problem); problem is None when psutil is usable."""
    if same_file(python, sys.executable):
        # The interpreter Forge started: import in place, no subprocess needed.
        try:
            import psutil
        except Exception as exc:
            return None, str(exc) or exc.__class__.__name__
        version = str(getattr(psutil, "__version__", "unknown"))
    else:
        version, problem = version_in(python, "psutil")
        if version is None:
            return None, problem

    if version_tuple(version) < MIN_PSUTIL:
        return version, "older than %d.%d" % MIN_PSUTIL
    return version, None


def install(python, requirement, upgrade):
    """pip install into `python`. `upgrade` only for a present-but-old package,
    so a missing one is added at whatever the index offers without touching a
    version the webui itself pinned."""
    args = [python, "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
    if upgrade:
        args.append("--upgrade")
    args.append(requirement)
    extra = os.environ.get(PIP_ARGS_ENV, "").strip()
    if extra:
        args.extend(shlex.split(extra))

    print("%s installing %s into %s" % (TAG, requirement, python))
    try:
        done = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    except Exception as exc:
        print("%s pip failed: %r" % (TAG, exc))
        return False

    if done.returncode == 0:
        return True
    lines = (done.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-6:]
    print("%s pip failed (exit %d):\n%s" % (TAG, done.returncode, "\n".join(lines)))
    return False


def ensure_psutil(python):
    version, problem = psutil_state(python)
    if problem is None:
        return True

    print("%s psutil %s (%s)" % (TAG, "missing" if version is None else version, problem))
    if not install(python, "psutil>=%d.%d" % MIN_PSUTIL, upgrade=version is not None):
        print("%s L2 force-kill stays disabled until psutil is installed" % TAG)
        print("%s no network? set %s=--proxy http://127.0.0.1:8080 "
              "or %s=-i https://pypi.tuna.tsinghua.edu.cn/simple" % (TAG, PIP_ARGS_ENV, PIP_ARGS_ENV))
        return False

    version, problem = psutil_state(python)
    if problem is None:
        print("%s psutil %s ready" % (TAG, version))
        return True
    print("%s psutil still unusable after install (%s)" % (TAG, problem or version))
    return False


def line(label, value):
    print("  %-10s %s" % (label, value))


def check(python):
    """Print the report; True when nothing required is missing."""
    print("%s dependency check" % TAG)
    line("plugin", plugin_dir())
    line("forge", forge_root() or "not inside a webui checkout")
    line("python", python if same_file(python, sys.executable)
         else "%s (target; this run uses %s)" % (python, sys.executable))

    problems = []

    version, problem = psutil_state(python)
    if problem is None:
        line("psutil", "%s  ok (>= %d.%d)" % (version, MIN_PSUTIL[0], MIN_PSUTIL[1]))
    else:
        problems.append("psutil")
        line("psutil", "%s  %s" % (version or "missing", problem))

    version, problem = version_in(python, "gradio")
    if version is None:
        line("gradio", "not importable (%s)" % (problem or "?"))
    elif version_tuple(version)[0] >= 5:
        line("gradio", "%s  WARNING: built against Gradio 4.x" % version)
    else:
        line("gradio", "%s  ok (built against 4.x)" % version)

    missing = [name for name in FILES if not os.path.isfile(os.path.join(plugin_dir(), name))]
    if missing:
        problems.extend(missing)
        line("files", "missing: %s" % ", ".join(missing))
    else:
        line("files", "ok (%d/%d)" % (len(FILES), len(FILES)))

    line("RESULT", "OK" if not problems else "MISSING " + ", ".join(problems))
    return not problems


def main(argv):
    python = forge_python()
    if "--check" in argv:
        return 0 if check(python) else 1
    ensure_psutil(python)
    return 0


if __name__ == "__main__":
    code = 0
    try:
        code = main(sys.argv[1:])
    except Exception as exc:
        # A dependency check must never stop Forge from starting.
        print("%s dependency check failed: %r" % (TAG, exc))
        code = 0
    sys.exit(code)
