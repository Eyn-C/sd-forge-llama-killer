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
 *   Generate -> the run state the guards publish (scripts/llama_killer.py)
 *        models were resident -> the same flip and spinner, held until the run
 *                                ends, then the same green/red flash
 *        nothing was resident -> two swells and settles, uam-pulse in style.css
 *
 * The status field is a hidden component polled every 200 ms: a value update on
 * a component parked off-screen produces no DOM mutation we could watch. A
 * generation writes no component at all (its outputs only arrive when the
 * request ends), which is why the LLM button reads the run state over HTTP.
 */
(function () {
    "use strict";

    var BTN_CLASS = "llama-unload-btn";
    var STRATA_CLASS = "llama-strata-btn";
    var FORCE_CLASS = "llama-force-btn";
    var LOADING = "uam-loading";
    var OK = "uam-ok";
    var ERR = "uam-err";
    var PULSE = "uam-pulse";
    var POLL_MS = 200;
    var MAX_WAIT_MS = 60000;
    var MAX_WAIT_NO_STATUS_MS = 8000;
    var FLASH_MS = 1200;
    var ID_RE = /^(.*)_llama_(?:unload|strata)_btn$/;
    var GEN_RE = /^(txt2img|img2img)_generate$/;
    var STATE_URL = "llama-killer/state";
    var PULSE_MS = 1100;                // style.css: uam-pulse runs 2 x 500 ms
    var RUN_START_POLL_MS = 300;        // looking for the run a click started
    var RUN_POLL_MS = 120;              // that run is in flight, its phase matters
    var RUN_WAIT_MS = 600000;           // a generation can sit in the queue for long
    var MIN_FLIP_MS = 650;              // a flip too short to notice is held this long
    var STATE_FAILS = 3;                // no run state endpoint -> paint nothing
    var FOLLOWING = {};                 // tab -> a follow is already looking for its run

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

    /*
     * Read the run state the guards publish. Any failure (older build without
     * the route, an authenticated server, a reload in flight) reads as null and
     * the follow gives up; nothing else on the page depends on it.
     */
    function readState(done) {
        if (!window.fetch) {
            done(null);
            return;
        }
        window.fetch(STATE_URL, {cache: "no-store", credentials: "same-origin"})
            .then(function (response) {
                return response.ok ? response.json() : null;
            })
            .then(function (state) {
                done(state && typeof state.id === "number" ? state : null);
            })
            .catch(function () {
                done(null);
            });
    }

    function pulse(btn) {
        // The class has to stay for both swells, and a second run in a row must
        // restart them rather than be cut short by the first run's removal.
        if (btn.llmPulseTimer) {
            window.clearTimeout(btn.llmPulseTimer);
        }
        btn.classList.remove(PULSE);
        void btn.offsetWidth;
        btn.classList.add(PULSE);
        btn.llmPulseTimer = window.setTimeout(function () {
            btn.llmPulseTimer = 0;
            btn.classList.remove(PULSE);
        }, PULSE_MS);
    }

    /*
     * Paint what a Generate click leads to.
     *
     * The guards run inside before_process, so the front end has nothing to
     * watch: it reads the run state instead. The run is identified by the
     * counter the guards keep - the click remembers the value it sees, and the
     * first run with a larger one is the run it started. A queued generation
     * starts later, so this keeps looking for it, and a run of the other page
     * is skipped rather than painted.
     *
     *   nothing to unload -> two swells and settles
     *   models unloaded   -> flip and spin like a click, then the flash
     */
    function followRun(tab) {
        var btn = buttonById(tab + "_llama_strata_btn");
        if (!btn) {
            return;
        }
        // A click on the button owns it: that flow has its own spinner and flash.
        // A flip of ours (llmFollowed) is not an owner, the follow that set it has
        // ended. One follow per page: a second click waits for the first.
        if ((btn.classList.contains(LOADING) && !btn.llmFollowed) || FOLLOWING[tab]) {
            return;
        }
        FOLLOWING[tab] = true;

        var started = Date.now();
        var base = null;                // run counter at click time
        var flipAt = 0;                 // when the flip started, 0 = not flipping
        var fails = 0;
        var busy = false;
        var deadline = started + RUN_WAIT_MS;

        function stop() {
            FOLLOWING[tab] = false;
        }

        function wait() {
            if (Date.now() >= deadline) {
                stop();                 // the run never came (interrupted, or queued out)
                return;
            }
            // A generation can sit in the queue for minutes: look less often then.
            var delay = Date.now() - started > 60000 ? 1000 : RUN_START_POLL_MS;
            window.setTimeout(step, delay);
        }

        function flip() {
            // The flip owns the button from here: a swell still running from the
            // run before is stopped rather than mixed with the turn.
            if (btn.llmPulseTimer) {
                window.clearTimeout(btn.llmPulseTimer);
                btn.llmPulseTimer = 0;
            }
            btn.classList.remove(PULSE);
            btn.llmFollowed = true;
            btn.classList.add(LOADING);
            flipAt = Date.now();
        }

        /* Drop a flip or flash left by the run before: two generations in a row
         * each paint their own. A swell still running is left to finish - a new
         * run that swells restarts it, one that flips stops it in flip(). */
        function reset() {
            if (btn.llmTimer) {
                window.clearTimeout(btn.llmTimer);
                btn.llmTimer = 0;
            }
            btn.classList.remove(LOADING);
            btn.llmFollowed = false;
            flipAt = 0;
        }

        function unflip(state) {
            var rest = Math.max(0, MIN_FLIP_MS - (Date.now() - flipAt));
            flipAt = 0;
            btn.llmTimer = window.setTimeout(function () {
                btn.llmTimer = 0;
                btn.classList.remove(LOADING);
                btn.llmFollowed = false;
                flash(btn, state.ok ? OK : ERR);
            }, rest);
        }

        reset();

        function step() {
            if (busy) {
                return;
            }
            busy = true;
            readState(function (state) {
                busy = false;

                if (!state) {
                    fails += 1;
                    if (fails < STATE_FAILS) {
                        window.setTimeout(step, RUN_START_POLL_MS);
                    } else {
                        stop();
                    }
                    return;
                }
                fails = 0;

                // The button was clicked while this run was on its way: that flow
                // owns the spinner and the flash now.
                if (btn.classList.contains(LOADING) && !btn.llmFollowed) {
                    stop();
                    return;
                }

                if (base === null) {
                    // A run already in flight is the one this click started: the
                    // page won the race against the request it sent.
                    base = (state.phase === "probe" || state.phase === "unload")
                        ? state.id - 1
                        : state.id;
                }

                if (state.id <= base) {
                    wait();
                    return;
                }
                if (state.tab && state.tab !== tab) {
                    base = state.id;        // a run of the other page: not ours to paint
                    wait();
                    return;
                }

                if (state.phase !== "done") {
                    // Models may still be found by a later guard, so the flip only
                    // starts once the run says it has something to unload.
                    if (state.count > 0 && !flipAt) {
                        flip();
                    }
                    window.setTimeout(step, RUN_POLL_MS);
                    return;
                }

                stop();
                if (state.count > 0) {
                    if (!flipAt) {
                        flip();             // finished before the first poll: show it
                    }
                    unflip(state);
                    return;
                }
                pulse(btn);
            });
        }

        step();
    }

    /* Generate, whether clicked, reached by Ctrl+Enter (which clicks the button)
     * or repeated by generate-forever. */
    document.addEventListener(
        "click",
        function (event) {
            var hit = event.target && event.target.closest
                ? event.target.closest("#txt2img_generate, #img2img_generate")
                : null;
            var m = hit ? GEN_RE.exec(hit.id || "") : null;
            if (m) {
                followRun(m[1]);
            }
        },
        true
    );
})();
