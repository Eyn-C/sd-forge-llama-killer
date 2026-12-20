/*
 * Front-end feedback for the floating buttons.
 *
 * The buttons themselves are native Gradio buttons, so clicking one runs the
 * server side handler. This script only paints the feedback and, for the LLM
 * button, asks before a force kill:
 *
 *   UAM  click -> button flips around (3D turn, see style.css)
 *        server answers -> status field changes -> flip back, flash green/red
 *
 *   LLM  click -> graceful unload through the engine's own API
 *        answer ":ok"            -> flash green
 *        answer ":left:<models>" -> window.confirm(); on OK it clicks the parked
 *                                   force button, whose answer flashes the same
 *                                   button green or red
 *
 * The status field is a hidden component polled every 200 ms: a value update on
 * a component parked off-screen produces no DOM mutation we could watch.
 */
(function () {
    "use strict";

    var BTN_CLASS = "llama-unload-btn";
    var STRATA_CLASS = "llama-strata-btn";
    var FORCE_CLASS = "llama-force-btn";
    var LOADING = "uam-loading";
    var OK = "uam-ok";
    var ERR = "uam-err";
    var POLL_MS = 200;
    var MAX_WAIT_MS = 60000;
    var MAX_WAIT_NO_STATUS_MS = 8000;
    var FLASH_MS = 1200;
    var ID_RE = /^(.*)_llama_(?:unload|strata)_btn$/;
    var ASK = "Local LLM models are still in VRAM / RAM (a turn is probably running).\n" +
        "Force-kill the process that holds them?\n\n" +
        "Only the process holding the weights ends: the host, its port and the reload on the\n" +
        "next request stay. A chat in flight is cut off.\n\n" +
        "本地 LLM 模型仍在显存 / 内存中。确认后只结束持有权重的进程，宿主进程与端口保留，\n" +
        "下次请求会自动回载；正在进行的一轮对话会中断。";

    function app() {
        return typeof gradioApp === "function" ? gradioApp() : document;
    }

    function statusValue(tab) {
        var root = app().getElementById(tab + "_llama_unload_status");
        if (!root) {
            return null;
        }
        var field = root.querySelector("textarea, input");
        if (field) {
            return field.value;
        }
        return (root.textContent || "").trim();
    }

    function buttonById(id) {
        var root = app().getElementById(id);
        if (!root) {
            return null;
        }
        return root.querySelector("button") || root;
    }

    /* The native <button> that actually gets painted, wherever the markers sit. */
    function visual(el) {
        if (!el) {
            return null;
        }
        if (el.tagName === "BUTTON") {
            return el;
        }
        return el.querySelector("button") || el;
    }

    /* Tab prefix of a button: from its own id, else from an enclosing marked node. */
    function tabOf(el) {
        var m = ID_RE.exec((el && el.id) || "");
        if (m && m[1]) {
            return m[1];
        }
        var node = el ? el.parentElement : null;
        while (node) {
            m = ID_RE.exec(node.id || "");
            if (m && m[1]) {
                return m[1];
            }
            node = node.parentElement;
        }
        return null;
    }

    function flash(btn, cls) {
        btn.classList.add(cls);
        window.setTimeout(function () {
            btn.classList.remove(cls);
        }, FLASH_MS);
    }

    function paint(btn) {
        return function (value) {
            if (/:ok$/.test(value)) {
                flash(btn, OK);
            } else {
                flash(btn, ERR);
            }
        };
    }

    /* Poll the status field until it holds a value other than `base`. */
    function watch(btn, tab, base, done) {
        var started = Date.now();
        var limit = base === null ? MAX_WAIT_NO_STATUS_MS : MAX_WAIT_MS;

        var timer = window.setInterval(function () {
            var now = statusValue(tab);
            var changed = now !== null && now !== base;
            var expired = Date.now() - started > limit;

            if (!changed && !expired) {
                return;
            }

            window.clearInterval(timer);
            btn.classList.remove(LOADING);
            done(changed ? now : "");
        }, POLL_MS);
    }

    document.addEventListener(
        "click",
        function (event) {
            var hit = event.target && event.target.closest
                ? event.target.closest("." + BTN_CLASS)
                : null;
            var btn = visual(hit);
            if (!btn || btn.classList.contains(LOADING)) {
                return;
            }
            if (btn.classList.contains(FORCE_CLASS) || (hit && hit.classList.contains(FORCE_CLASS))) {
                return;                     // only this script clicks the parked one
            }

            var tab = tabOf(hit) || tabOf(btn);
            if (!tab) {
                return;
            }

            // Read the baseline before the request leaves, so any later value is
            // a genuine server answer for this very click.
            var base = statusValue(tab);

            btn.classList.remove(OK, ERR);
            btn.classList.add(LOADING);

            var isStrata = (hit && hit.classList.contains(STRATA_CLASS)) ||
                btn.classList.contains(STRATA_CLASS);

            if (!isStrata) {
                watch(btn, tab, base, paint(btn));
                return;
            }

            watch(btn, tab, base, function (value) {
                if (/:ok$/.test(value)) {
                    flash(btn, OK);
                    return;
                }
                if (/:left:/.test(value) && window.confirm(ASK)) {
                    var force = buttonById(tab + "_llama_force_btn");
                    if (!force) {
                        force = app().querySelector(
                            '[id^="' + tab + '_"][id$="_llama_force_btn"] button'
                        );
                    }
                    if (force) {
                        btn.classList.add(LOADING);
                        var after = statusValue(tab);
                        force.click();
                        watch(btn, tab, after, paint(btn));
                        return;
                    }
                }
                flash(btn, ERR);
            });
        },
        true
    );
})();
