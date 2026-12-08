/*
 * Front-end feedback for the floating "Unload All Models" button.
 *
 * The button itself is a native Gradio button, so clicking it runs the server
 * side handler. This script only paints the feedback:
 *
 *   1. click            -> the button flips around (3D turn, see style.css)
 *   2. server answers   -> the hidden status field changes value
 *   3. status changed    -> the button flips back and flashes green or red
 *
 * The flip therefore reflects the real unloading time instead of a made-up
 * animation, and the hidden status field is polled because a value update on a
 * hidden component does not produce a DOM mutation we could observe.
 */
(function () {
    "use strict";

    var BTN_CLASS = "llama-unload-btn";
    var LOADING = "uam-loading";
    var OK = "uam-ok";
    var ERR = "uam-err";
    var POLL_MS = 200;
    var MAX_WAIT_MS = 60000;
    var MAX_WAIT_NO_STATUS_MS = 8000;
    var FLASH_MS = 1200;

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

    function flash(btn, cls) {
        btn.classList.add(cls);
        window.setTimeout(function () {
            btn.classList.remove(cls);
        }, FLASH_MS);
    }

    function watch(btn, tab, base) {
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

            if (changed && /:ok$/.test(now)) {
                flash(btn, OK);
            } else if (changed) {
                flash(btn, ERR);
            }
        }, POLL_MS);
    }

    document.addEventListener(
        "click",
        function (event) {
            var btn = event.target && event.target.closest
                ? event.target.closest("." + BTN_CLASS)
                : null;
            if (!btn || btn.classList.contains(LOADING)) {
                return;
            }

            var tab = (btn.id || "").replace("_llama_unload_btn", "");
            if (!tab || tab === btn.id) {
                return;
            }

            // Read the baseline before the request leaves, so any later value is
            // a genuine server answer for this very click.
            var base = statusValue(tab);

            btn.classList.remove(OK, ERR);
            btn.classList.add(LOADING);
            watch(btn, tab, base);
        },
        true
    );
})();