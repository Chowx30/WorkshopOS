export const VoiceState = Object.freeze({
    IDLE: "IDLE",
    LISTENING: "LISTENING",
    RECORDING: "RECORDING",
    TRANSCRIBING: "TRANSCRIBING",
    THINKING: "THINKING",
    SPEAKING: "SPEAKING",
    AWAITING_CONFIRMATION: "AWAITING_CONFIRMATION",
    PAUSED: "PAUSED",
    ERROR: "ERROR",
    STOPPED: "STOPPED",
});

export const conversationalReply = (code) => (
    ["ok", "confirmation_required", "context_required", "ambiguous", "not_found", "selection_required", "billing_price_required"].includes(code)
);
const RECOVERABLE = new Set([
    "request_limit", "tool_limit", "tool_loop", "network_error", "timeout", "api_error",
    "conversation_busy", "stale_turn", "rate_limited", "web_rate_limited", "web_daily_limit",
]);

export const VoiceTiming = Object.freeze({
    endSilenceMs: 1500,
    minSpeechMs: 400,
    maxRecordingMs: 30000,
    idleMs: 30000,
    maxSessionMs: 300000,
    leadMs: 300,
    sampleMs: 50,
});

export class SpeechActivity {
    constructor(timing = VoiceTiming) {
        this.timing = timing;
        this.noiseFloor = 0.004;
        this.lastFrame = 0;
        this.lastVoice = null;
        this.firstVoice = null;
        this.voicedMs = 0;
        this.detected = false;
    }

    sample(elapsed, level, voiceBand) {
        const delta = Math.min(elapsed - this.lastFrame, this.timing.sampleMs * 2);
        this.lastFrame = elapsed;
        const loudEnough = level >= Math.max(0.012, this.noiseFloor * (this.detected ? 2 : 2.7));
        if (voiceBand && loudEnough) {
            if (!this.detected && (this.lastVoice === null || elapsed - this.lastVoice > 220)) {
                this.firstVoice = elapsed - delta;
                this.voicedMs = 0;
            }
            this.lastVoice = elapsed;
            this.voicedMs += delta;
            this.detected ||= this.voicedMs >= this.timing.minSpeechMs;
        } else if (!this.detected) {
            this.noiseFloor = Math.min(0.09, Math.max(0.002, this.noiseFloor * 0.93 + level * 0.07));
        }
        return this.detected && elapsed - this.lastVoice >= this.timing.endSilenceMs;
    }
}

function audioLevel(analyser, samples, spectrum, sampleRate) {
    analyser.getFloatTimeDomainData(samples);
    let squareSum = 0;
    for (const value of samples) squareSum += value * value;
    const level = Math.sqrt(squareSum / samples.length);
    if (level < 0.01) return { level, voiceBand: false };

    analyser.getFloatFrequencyData(spectrum);
    const binHz = sampleRate / analyser.fftSize;
    let total = 0;
    let band = 0;
    let peak = 0;
    for (let i = 1; i < spectrum.length; i += 1) {
        const power = 10 ** (spectrum[i] / 10);
        total += power;
        if (i * binHz >= 125 && i * binHz <= 4000) {
            band += power;
            peak = Math.max(peak, power);
        }
    }
    // Broad speech-band energy helps reject hum, steady tones, and wideband noise.
    return { level, voiceBand: band > total * 0.55 && peak < band * 0.6 };
}

const AudioGraph = globalThis.AudioContext || globalThis.webkitAudioContext;
const Decoder = globalThis.OfflineAudioContext || globalThis.webkitOfflineAudioContext;
const Recorder = globalThis.MediaRecorder;
const format = Recorder?.isTypeSupported && ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"]
    .find((type) => Recorder.isTypeSupported(type));

export const canRecord = Boolean(globalThis.navigator?.mediaDevices?.getUserMedia && Decoder && format);
export const canDetectSpeech = canRecord && Boolean(AudioGraph);

function stopTracks(stream) {
    for (const track of stream?.getTracks() || []) track.stop();
}

export async function openCapture({ signal, onFrame, sampleMs = VoiceTiming.sampleMs }) {
    signal.throwIfAborted();
    const graph = onFrame ? new AudioGraph() : null;
    let stream;
    let source;
    let clock;
    let recorder;
    let completed = false;
    let discard = false;
    let settle;
    const chunks = [];
    const done = new Promise((resolve) => { settle = resolve; });

    function release() {
        clearInterval(clock);
        signal.removeEventListener("abort", abort);
        source?.disconnect();
        source = null;
        stopTracks(stream);
        if (graph && graph.state !== "closed") void graph.close().catch(() => {});
    }

    function complete(error) {
        if (completed) return;
        completed = true;
        release();
        const blob = !discard && !error && chunks.length ? new Blob(chunks, { type: recorder.mimeType }) : null;
        chunks.length = 0;
        settle({ blob, error });
    }

    function stop(keep = true) {
        discard ||= !keep;
        if (recorder && recorder.state !== "inactive") recorder.stop();
        release();
        if (discard) complete();
    }

    function abort() {
        stop(false);
    }

    signal.addEventListener("abort", abort, { once: true });
    try {
        if (graph) {
            // Start unlocking the audio context during the user's gesture.
            await graph.resume();
            signal.throwIfAborted();
        }
        stream = await navigator.mediaDevices.getUserMedia({
            audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: false },
            video: false,
        });
        signal.throwIfAborted();
        recorder = new Recorder(stream, { mimeType: format });
        recorder.ondataavailable = ({ data }) => { if (!discard && data.size) chunks.push(data); };
        recorder.onstop = () => complete();
        recorder.onerror = () => complete("Recording failed. Try again or use manual recording.");
        for (const track of stream.getAudioTracks()) {
            track.addEventListener("ended", () => complete("The microphone disconnected. Try again."), { once: true });
        }
        recorder.start();
        if (graph) {
            source = graph.createMediaStreamSource(stream);
            const analyser = graph.createAnalyser();
            analyser.fftSize = 1024;
            analyser.smoothingTimeConstant = 0.2;
            source.connect(analyser);
            const samples = new Float32Array(analyser.fftSize);
            const spectrum = new Float32Array(analyser.frequencyBinCount);
            const started = performance.now();
            clock = setInterval(() => onFrame(performance.now() - started, audioLevel(
                analyser, samples, spectrum, graph.sampleRate,
            )), sampleMs);
        }
        return { stop, done };
    } catch (error) {
        stop(false);
        throw error;
    }
}

export async function asWav(recording, offsetMs = 0) {
    const rate = 16000;
    const decoder = new Decoder(1, 1, rate);
    const audio = await decoder.decodeAudioData(await recording.arrayBuffer());
    const offset = Math.min(audio.length, Math.floor(offsetMs * rate / 1000));
    const frames = Math.min(audio.length - offset, rate * 30);
    const bytes = new ArrayBuffer(44 + frames * 2);
    const view = new DataView(bytes);
    const mark = (offset, text) => [...text].forEach((letter, index) => view.setUint8(offset + index, letter.charCodeAt(0)));
    mark(0, "RIFF");
    view.setUint32(4, bytes.byteLength - 8, true);
    mark(8, "WAVEfmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    mark(36, "data");
    view.setUint32(40, frames * 2, true);
    const channels = Array.from({ length: audio.numberOfChannels }, (_, index) => audio.getChannelData(index));
    for (let frame = 0; frame < frames; frame += 1) {
        let sample = 0;
        for (const channel of channels) sample += channel[offset + frame];
        const normalized = Math.max(-1, Math.min(1, sample / channels.length));
        view.setInt16(44 + frame * 2, normalized * 32767, true);
    }
    return new Blob([bytes], { type: "audio/wav" });
}

export function microphoneError(error) {
    if (["NotAllowedError", "SecurityError"].includes(error.name)) {
        return "Microphone permission was denied. You can type instead.";
    }
    return "Could not start the microphone. Try manual recording or type your command.";
}

export class VoiceSession {
    constructor(io, timing = VoiceTiming) {
        this.io = io;
        this.timing = timing;
        this.state = VoiceState.IDLE;
        this.current = null;
    }

    transition(state, detail = "") {
        this.state = state;
        this.io.state(state, detail);
    }

    start({ pending = false, expiresIn = Infinity } = {}) {
        if (this.current) return;
        if (expiresIn <= 0) {
            this.transition(VoiceState.ERROR, "Your sign-in expired. Sign in again to use Ask AI.");
            return;
        }
        const session = { controller: new AbortController(), capture: null };
        this.current = session;
        session.timeout = setTimeout(() => this.stop(
            expiresIn <= this.timing.maxSessionMs ? "Your sign-in expired. Sign in again to use Ask AI." : "Voice session ended after five minutes.",
        ), Math.min(expiresIn, this.timing.maxSessionMs));
        if (pending) this.transition(VoiceState.AWAITING_CONFIRMATION);
        else void this.listen(session);
    }

    stop(detail = "", state = VoiceState.STOPPED) {
        const session = this.current;
        if (!session) return;
        this.current = null;
        clearTimeout(session.timeout);
        session.controller.abort();
        session.capture?.stop(false);
        this.transition(state, detail);
    }

    pause(message) {
        this.transition(VoiceState.PAUSED, message);
    }

    resume() {
        if (this.current && this.state === VoiceState.PAUSED) void this.listen(this.current);
    }

    async editedReply(result) {
        if (this.current && this.state === VoiceState.PAUSED && conversationalReply(result.code)) {
            await this.reply(result, this.current);
        }
    }

    async listen(session) {
        if (this.current !== session) return;
        const signal = session.controller.signal;
        const activity = new SpeechActivity(this.timing);
        let capture;
        let deadline;
        let finishing = false;
        const finish = () => {
            if (finishing) return;
            finishing = true;
            capture.stop(activity.detected);
        };
        try {
            this.transition(VoiceState.LISTENING, "Opening microphone…");
            capture = await this.io.capture({
                signal,
                sampleMs: this.timing.sampleMs,
                onFrame: (elapsed, { level, voiceBand }) => {
                    if (finishing || this.current !== session) return;
                    this.io.level(level);
                    const ended = activity.sample(elapsed, level, voiceBand);
                    if (activity.detected && this.state === VoiceState.LISTENING) {
                        clearTimeout(deadline);
                        const remaining = Math.max(0, this.timing.maxRecordingMs - elapsed);
                        deadline = setTimeout(finish, remaining);
                        this.transition(VoiceState.RECORDING);
                    }
                    if (ended) finish();
                },
            });
            if (this.current !== session) {
                capture.stop(false);
                return;
            }
            session.capture = capture;
            this.transition(VoiceState.LISTENING);
            deadline = setTimeout(finish, Math.min(this.timing.idleMs, this.timing.maxRecordingMs));
            const result = await capture.done;
            clearTimeout(deadline);
            if (this.current !== session) return;
            session.capture = null;
            if (result.error) {
                this.stop(result.error, VoiceState.ERROR);
            } else if (activity.detected && result.blob) {
                await this.submitRecording(result.blob, Math.max(0, activity.firstVoice - this.timing.leadMs), session);
            } else {
                this.stop("No speech detected. Start voice mode again or record manually.");
            }
        } catch (error) {
            if (this.current === session) this.stop(microphoneError(error), VoiceState.ERROR);
        } finally {
            clearTimeout(deadline);
        }
    }

    async submitRecording(blob, offset, session) {
        const signal = session.controller.signal;
        let transcript = "";
        try {
            this.transition(VoiceState.TRANSCRIBING);
            const wav = await this.io.wav(blob, offset);
            if (this.current !== session) return;
            const result = await this.io.transcribe(wav, signal);
            if (this.current !== session) return;
            if (result.code === "confirmation_required") {
                await this.reply(result, session);
                return;
            }
            transcript = result.transcript?.trim() || "";
            if (result.code !== "ok" || !transcript) {
                if (RECOVERABLE.has(result.code)) this.pause(result.message);
                else this.stop(result.message || "No clear transcript. Try again or type your command.", VoiceState.ERROR);
                return;
            }
            this.transition(VoiceState.THINKING);
            const answer = await this.io.submit(transcript, result.revision, signal);
            if (this.current !== session) return;
            if (!conversationalReply(answer.code)) {
                this.io.draft(transcript);
                if (RECOVERABLE.has(answer.code)) this.pause(answer.message);
                else this.stop(answer.message, VoiceState.ERROR);
                return;
            }
            await this.reply(answer, session);
        } catch (error) {
            if (this.current !== session) return;
            if (transcript) this.io.draft(transcript);
            if (error instanceof TypeError) this.pause("Could not reach Ask AI. Resume Voice Mode or use text.");
            else this.stop("Could not process the recording. Try again or record manually.", VoiceState.ERROR);
        }
    }

    async reply(result, session) {
        const pending = result.code === "confirmation_required";
        this.transition(pending ? VoiceState.AWAITING_CONFIRMATION : VoiceState.SPEAKING);
        await this.io.speak(result, session.controller.signal);
        if (!pending && this.current === session) void this.listen(session);
    }

    async decision(result) {
        const session = this.current;
        if (!session || this.state !== VoiceState.AWAITING_CONFIRMATION) return;
        if (result.state?.pending) return;
        if (["ok", "canceled", "confirmation_expired", "confirmation_used", "stale_confirmation"].includes(result.code)) {
            await this.reply(result, session);
        } else {
            this.stop(result.message, VoiceState.ERROR);
        }
    }
}
