import { asWav, canDetectSpeech, canRecord, conversationalReply, microphoneError, openCapture, VoiceSession, VoiceState, VoiceTiming }
    from "./assistant-voice.mjs";

(() => {
    const root = document.querySelector("[data-assistant]");
    if (!root) return;

    const find = (name) => root.querySelector(`[data-${name}]`);
    const panel = root.querySelector("#wo-ai-panel");
    const launch = find("launch");
    const feed = find("feed");
    const input = find("command");
    const status = find("status");
    const mic = find("mic");
    const voice = find("voice");
    const token = find("form").elements.csrfmiddlewaretoken.value;
    const synthesis = window.speechSynthesis;
    const canSpeak = Boolean(synthesis && window.SpeechSynthesisUtterance);

    let state = null;
    let busy = false;
    let lockedOut = false;
    let manual = null;
    let speechFinished = null;
    let speechPreference = root.hasAttribute("data-speech-configured") ? voice.checked : undefined;
    let authExpiresAt = Infinity;

    function setStatus(message) {
        status.textContent = message;
    }

    function controls() {
        const waiting = busy || !state || lockedOut;
        const pending = Boolean(state?.pending);
        const active = Boolean(session.current);
        const paused = session.state === VoiceState.PAUSED;
        const recording = manual?.phase === "recording";
        mic.disabled = !canRecord || waiting || pending || active || Boolean(manual && !recording);
        mic.setAttribute("aria-pressed", String(recording));
        find("mic-label").textContent = recording ? "Stop recording" : "Record for review";
        find("discard").hidden = !manual;
        find("start-voice").hidden = active;
        find("start-voice").disabled = !canDetectSpeech || waiting || Boolean(manual);
        find("end-voice").hidden = !active;
        find("resume-voice").hidden = !paused;
        find("resume-voice").disabled = waiting;
        find("text-mode").hidden = !active;
        find("form").hidden = active && !paused;
        find("mode-name").textContent = active ? "Voice mode" : root.dataset.defaultMode === "voice" ? "Voice ready" : "Text mode";
        find("send").disabled = waiting || pending || Boolean(manual) || (active && !paused);
        find("reset").disabled = waiting || Boolean(manual) || active;
        find("confirm").disabled = waiting;
        find("cancel").disabled = waiting;
        voice.disabled = !canSpeak;
        find("stop-speech").disabled = !canSpeak;
    }

    const labels = {
        id: "Record ID", quantity: "Available quantity", reorder_level: "Reorder level",
        before: "Current values", changes: "Proposed values", after: "Proposed values",
        fields: "Proposed values", unit_price: "Unit price", status_label: "Status",
    };
    const operations = {
        create_quotation_draft: "Create quotation draft", add_quotation_line: "Add quotation line",
        set_quotation_discount: "Change quotation discount", send_quotation: "Send quotation",
        revise_quotation: "Create quotation revision", convert_quotation_to_draft: "Reconcile invoice draft",
        mark_notifications_read: "Mark notifications as read",
        register_vehicle: "Register vehicle", update_vehicle: "Update vehicle",
        accept_booking: "Accept booking", reject_booking: "Reject booking", cancel_booking: "Cancel booking",
        convert_booking: "Convert booking to a Job Card", create_technician: "Create technician",
        update_technician: "Update technician", set_technician_status: "Change technician status",
        assign_technician: "Change technician assignment", set_estimated_completion: "Change estimated completion",
        publish_customer_update: "Publish in-app customer update", set_job_parts: "Review the parts change",
        set_part_billing_price: "Change customer billing price", create_invoice_draft: "Create invoice draft",
        add_invoice_charge: "Add a draft charge", correct_invoice_charge: "Correct a draft charge",
        set_invoice_discount: "Change invoice discount", issue_invoice: "Issue invoice",
        record_invoice_payment: "Record payment received",

        create_customer: "Register customer", update_customer: "Update customer",
        create_job_card: "Create job card", update_job_card: "Update job card", update_job_status: "Change job status",
        create_inventory_item: "Add inventory item", update_inventory_item: "Update inventory item",
        adjust_inventory_stock: "Adjust inventory stock",
    };

    function fieldList(values) {
        const list = document.createElement("dl");
        list.className = "wo-ai-fields";
        for (const [key, value] of Object.entries(values)) {
            if (key === "detail_url") continue;
            const name = document.createElement("dt");
            name.textContent = labels[key] || key.replaceAll("_", " ").replace(/^./, (char) => char.toUpperCase());
            const detail = document.createElement("dd");
            if (Array.isArray(value)) {
                for (const item of value) {
                    detail.append(item && typeof item === "object" ? fieldList(item) : document.createTextNode(String(item)));
                }
            } else if (value && typeof value === "object") {
                detail.append(fieldList(value));
            } else {
                detail.textContent = value == null || value === "" ? "None" : typeof value === "boolean" ? (value ? "Yes" : "No") : String(value);
            }
            list.append(name, detail);
        }
        return list;
    }

    function render(next) {
        if (state && next.revision < state.revision) return;
        state = next;
        feed.replaceChildren();
        for (const message of state.messages) {
            const bubble = document.createElement("article");
            bubble.className = "wo-ai-bubble";
            bubble.dataset.role = message.role;
            bubble.setAttribute("aria-label", message.role === "user" ? "You" : "WorkshopOS AI");
            const text = document.createElement("p");
            text.textContent = message.text;
            bubble.append(text);
            for (const section of message.sections || []) {
                const results = document.createElement("div");
                results.className = "wo-ai-results";
                if (section.label) {
                    const title = document.createElement("p");
                    title.textContent = section.label;
                    results.append(title);
                }
                for (const row of section.rows) {
                    const card = document.createElement("div");
                    card.className = "wo-ai-record";
                    card.append(fieldList(row));
                    if (typeof row.detail_url === "string" && /^\/(?:customers|vehicles|job-cards|inventory|workshops|invoices|quotations|notifications)\//.test(row.detail_url)) {
                        const link = document.createElement("a");
                        link.href = row.detail_url;
                        link.textContent = "Open record";
                        card.append(link);
                    }
                    results.append(card);
                }
                if (section.has_more) results.append(document.createTextNode("More records match this search."));
                bubble.append(results);
            }
            feed.append(bubble);
        }
        if (!feed.firstChild) {
            const intro = document.createElement("p");
            intro.className = "wo-ai-bubble";
            intro.textContent = "Ask about appointments, repair progress, parts, invoices, or today’s workshop summary.";
            feed.append(intro);
        }
        const latest = feed.lastElementChild;
        feed.scrollTop += latest.getBoundingClientRect().top - feed.getBoundingClientRect().top;
        const review = find("review");
        review.hidden = !state.pending;
        find("preview").replaceChildren();
        if (state.pending) {
            const expires = new Date(state.pending.expires_at);
            find("operation").textContent = operations[state.pending.action] || "";
            find("expiration").textContent = `Expires ${expires.toLocaleTimeString([], { timeStyle: "short" })}`;
            find("preview").append(fieldList(state.pending.preview));
        }
        controls();
    }

    function stopSpeaking() {
        speechFinished?.();
        if (canSpeak) synthesis.cancel();
    }

    function speak(text, signal) {
        if (!voice.checked || !canSpeak || panel.hidden || signal?.aborted || manual) return;
        const localVoice = synthesis.getVoices().find((item) => item.localService && /^en(-|_|$)/i.test(item.lang));
        if (!localVoice) {
            setStatus("No local English voice is available. Replies will stay on screen.");
            return;
        }
        if (!text || /^\s*[{[]/.test(text)) return;
        const sentences = text.replace(/```[\s\S]*?```/g, "")
            .replace(/<[^>]*>/g, "")
            .replace(/!?\[([^\]]+)\]\([^)]+\)/g, "$1")
            .replace(/^\s*(?:[-+]|\d+\.)\s+/gm, "")
            .replace(/\b(?:record|item|customer|workshop|job(?: card)?)\s+IDs?\s*[:#]?\s*\d+/gi, "the displayed record")
            .replace(/\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b/gi, "")
            .replace(/[*_`#>|]/g, "").replace(/\s+/g, " ").trim()
            .split(/(?<=[.!?])\s+/).slice(0, 2).join(" ");
        const summary = sentences.length > 280 ? sentences.slice(0, 280).replace(/\s+\S*$/, "") : sentences;
        if (!summary) return;

        stopSpeaking();
        return new Promise((resolve) => {
            const utterance = new SpeechSynthesisUtterance(summary);
            utterance.voice = localVoice;
            utterance.lang = localVoice.lang;
            function finish() {
                if (speechFinished !== finish) return;
                speechFinished = null;
                clearTimeout(watchdog);
                signal?.removeEventListener("abort", stopSpeaking);
                utterance.onend = null;
                utterance.onerror = null;
                resolve();
            }
            const watchdog = setTimeout(stopSpeaking, Math.min(25000, Math.max(6000, summary.length * 85)));
            speechFinished = finish;
            signal?.addEventListener("abort", stopSpeaking, { once: true });
            utterance.onend = finish;
            utterance.onerror = (event) => {
                if (!["canceled", "interrupted"].includes(event.error)) setStatus("Speech playback is unavailable.");
                finish();
            };
            try {
                synthesis.speak(utterance);
            } catch {
                setStatus("Speech playback is unavailable.");
                finish();
            }
        });
    }

    async function post(action, data, { audio = false, signal } = {}) {
        const response = await fetch(root.dataset[action], {
            method: "POST",
            mode: "same-origin",
            credentials: "same-origin",
            cache: "no-store",
            signal,
            headers: { "Content-Type": audio ? "audio/wav" : "application/json", "X-CSRFToken": token },
            body: audio ? data : JSON.stringify(data),
        });
        if (!response.headers.get("Content-Type")?.includes("application/json")) {
            throw new Error("Ask AI returned an unexpected response. Reload the page and try again.");
        }
        const result = await response.json();
        signal?.throwIfAborted();
        if (response.status === 401 || ["ai_not_enabled", "scope_changed", "csrf_failed", "forbidden"].includes(result.code)) {
            forgetSession(result.message);
            return result;
        }
        if (result.session_expires_at) authExpiresAt = Date.parse(result.session_expires_at);
        if (result.state) render(result.state);
        const displayed = result.state?.messages.at(-1);
        setStatus(displayed?.role === "assistant" && displayed.text === result.message ? "" : result.message);
        return result;
    }

    function forgetSession(message) {
        lockedOut = true;
        state = null;
        input.value = "";
        feed.replaceChildren();
        find("review").hidden = true;
        find("preview").replaceChildren();
        session.stop(message, VoiceState.ERROR);
        discardManual();
        stopSpeaking();
        setStatus(message);
        controls();
    }

    async function perform(message, task) {
        if (busy || lockedOut) return;
        busy = true;
        controls();
        setStatus(message);
        try {
            await task();
        } catch (error) {
            setStatus(error instanceof TypeError ? "Cannot reach Ask AI. Check your connection and try again." : error.message);
        } finally {
            busy = false;
            controls();
        }
    }

    async function sync() {
        if (!session.current) await perform("Loading conversation…", () => post("chat", { sync: true }));
    }

    const phases = {
        [VoiceState.LISTENING]: "Listening…",
        [VoiceState.RECORDING]: "Recording…",
        [VoiceState.TRANSCRIBING]: "Transcribing…",
        [VoiceState.THINKING]: "Thinking…",
        [VoiceState.SPEAKING]: "Speaking…",
        [VoiceState.AWAITING_CONFIRMATION]: "Awaiting confirmation",
    };
    const pendingSpeech = {
        create_customer: "The customer registration is ready to review.",
        update_customer: "The customer changes are ready to review.",
        create_job_card: "The new job card is ready to review.",
        update_job_card: "The job card changes are ready to review.",
        update_job_status: "The job status change is ready to review.",
        create_inventory_item: "The new inventory item is ready to review.",
        update_inventory_item: "The inventory changes are ready to review.",
        adjust_inventory_stock: "The stock adjustment is ready to review.",
    };
    const session = new VoiceSession({
        capture: openCapture,
        wav: asWav,
        transcribe: (wav, signal) => post("transcribe", wav, { audio: true, signal }),
        async submit(transcript, revision, signal) {
            const interim = document.createElement("p");
            interim.className = "wo-ai-bubble";
            interim.dataset.role = "user";
            interim.textContent = transcript;
            feed.append(interim);
            feed.scrollTop = feed.scrollHeight;
            try {
                return await post("chat", { command: transcript, revision }, { signal });
            } finally {
                interim.remove();
            }
        },
        speak(result, signal) {
            if (result.code === "confirmation_required") {
                const overview = pendingSpeech[result.state?.pending?.action] || "The change is ready to review.";
                return speak(overview + " Please confirm on screen.", signal);
            }
            return speak(result.speech || result.message, signal);
        },
        draft(transcript) {
            input.value = transcript;
        },
        level(level) {
            find("wave").style.setProperty("--wo-ai-level", Math.min(1, level * 9));
        },
        state(value, detail) {
            const phase = find("phase");
            if (detail && detail === status.textContent) setStatus("");
            const result = state?.messages.at(-1);
            phase.textContent = value === VoiceState.PAUSED && result?.text === detail
                ? "Voice paused. Resume listening or edit your command."
                : detail || phases[value] || "";
            find("voice-indicator").dataset.voiceState = value.toLowerCase();
            find("voice-indicator").hidden = !phase.textContent;
            const heard = value === VoiceState.RECORDING || (value === VoiceState.LISTENING && !detail);
            find("wave").hidden = !heard;
            if (!heard) find("wave").style.removeProperty("--wo-ai-level");
            voice.checked = speechPreference ?? Boolean(session.current);
            controls();
        },
    });

    function discardManual() {
        if (!manual) return;
        const recording = manual;
        manual = null;
        recording.controller.abort();
        recording.capture?.stop(false);
        controls();
    }

    async function recordForReview() {
        if (manual?.phase === "recording") {
            manual.phase = "transcribing";
            manual.capture.stop();
            controls();
            return;
        }
        if (manual || busy || lockedOut || session.current || state?.pending) return;
        stopSpeaking();
        const recording = { controller: new AbortController(), phase: "opening" };
        manual = recording;
        const signal = recording.controller.signal;
        let deadline;
        let clock;
        setStatus("Waiting for microphone permission…");
        controls();
        try {
            recording.capture = await openCapture({ signal });
            if (manual !== recording) return;
            recording.phase = "recording";
            setStatus("Recording 0:00 / 0:30");
            controls();
            const started = performance.now();
            deadline = setTimeout(() => recording.capture.stop(), VoiceTiming.maxRecordingMs);
            clock = setInterval(() => {
                const seconds = Math.min(30, Math.floor((performance.now() - started) / 1000));
                setStatus(`Recording 0:${String(seconds).padStart(2, "0")} / 0:30`);
            }, 250);
            const result = await recording.capture.done;
            clearInterval(clock);
            clearTimeout(deadline);
            if (manual !== recording) return;
            if (result.error || !result.blob) {
                setStatus(result.error || "No recording was captured.");
                return;
            }
            recording.phase = "transcribing";
            controls();
            setStatus("Transcribing recording…");
            const wav = await asWav(result.blob);
            signal.throwIfAborted();
            const response = await post("transcribe", wav, { audio: true, signal });
            if (response.code === "ok") {
                input.value = response.transcript;
                setStatus("Review or edit the transcript, then send it.");
                input.focus();
            }
        } catch (error) {
            if (manual === recording) {
                setStatus(recording.phase === "opening" ? microphoneError(error)
                    : "Could not process the recording. Try again or use text.");
            }
        } finally {
            clearTimeout(deadline);
            clearInterval(clock);
            if (manual === recording) {
                manual = null;
                controls();
            }
        }
    }

    function endCapture() {
        session.stop();
        discardManual();
        stopSpeaking();
    }

    function close() {
        panel.hidden = true;
        launch.hidden = false;
        launch.setAttribute("aria-expanded", "false");
        endCapture();
        launch.focus();
    }

    launch.addEventListener("click", async () => {
        launch.setAttribute("aria-expanded", "true");
        launch.hidden = true;
        panel.hidden = false;
        input.focus();
        await sync();
        const voiceStart = find("start-voice");
        if (root.dataset.defaultMode === "voice" && document.activeElement === input && !voiceStart.disabled) {
            voiceStart.focus();
        }
        if (!canDetectSpeech && !status.textContent) {
            setStatus(canRecord ? "Automatic listening is unavailable. You can record for review or type."
                : "Recording is unavailable in this browser. You can type instead.");
        }
    });
    find("close").addEventListener("click", close);
    panel.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
    find("start-voice").addEventListener("click", () => {
        stopSpeaking();
        setStatus("");
        session.start({ pending: Boolean(state.pending), expiresIn: authExpiresAt - Date.now() });
        if (session.current) find("end-voice").focus();
    });
    find("resume-voice").addEventListener("click", () => {
        setStatus("");
        session.resume();
        find("end-voice").focus();
    });
    for (const action of ["end-voice", "text-mode"]) {
        find(action).addEventListener("click", () => {
            endCapture();
            setStatus("");
            input.focus();
        });
    }
    input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
            event.preventDefault();
            if (!find("send").disabled) find("form").requestSubmit();
        }
    });
    mic.addEventListener("click", recordForReview);
    find("discard").addEventListener("click", () => {
        discardManual();
        setStatus("Recording discarded.");
    });
    voice.addEventListener("change", () => {
        speechPreference = voice.checked;
        if (!voice.checked) stopSpeaking();
    });
    find("stop-speech").addEventListener("click", stopSpeaking);
    find("form").addEventListener("submit", (event) => {
        event.preventDefault();
        const command = input.value.trim();
        if (!command || find("send").disabled) return;
        stopSpeaking();
        perform("Processing your command…", async () => {
            const result = await post("chat", { command });
            if (conversationalReply(result.code)) {
                input.value = "";
                if (session.current) void session.editedReply(result);
                else void speak(result.speech || result.message);
            }
        });
    });
    for (const action of ["confirm", "cancel", "reset"]) {
        find(action).addEventListener("click", () => {
            stopSpeaking();
            perform("Updating conversation…", async () => {
                const result = await post(action, { revision: state.revision });
                if (action === "reset" && result.code === "ok") input.value = "";
                if (session.current) void session.decision(result);
                else if (["ok", "canceled"].includes(result.code) && action !== "reset") void speak(result.speech || result.message);
            });
        });
    }
    const sessionEvents = typeof BroadcastChannel === "function" ? new BroadcastChannel("workshopos-session") : null;
    document.addEventListener("submit", (event) => {
        if (event.target.action && new URL(event.target.action).pathname === root.dataset.logout) {
            sessionEvents?.postMessage("logout");
            endCapture();
        }
    });
    sessionEvents?.addEventListener("message", ({ data }) => {
        if (data === "logout") forgetSession("Signed out. Sign in again to use Ask AI.");
    });
    window.addEventListener("pagehide", endCapture);
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) endCapture();
        else if (!panel.hidden) void sync();
    });
    controls();
})();
