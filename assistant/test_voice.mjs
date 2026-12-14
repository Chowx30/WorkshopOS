import { test } from "node:test";
import assert from "node:assert/strict";
import { SpeechActivity, VoiceSession, VoiceState, VoiceTiming } from "../static/js/assistant-voice.mjs";

const tick = () => new Promise((resolve) => setImmediate(resolve));
const response = { code: "ok", message: "How can I help?" };

function fixture(overrides = {}, timing = {}) {
    const captures = [];
    const phases = [];
    const sent = [];
    const spoken = [];
    const drafts = [];
    const crops = [];
    const session = new VoiceSession({
        state: (phase) => phases.push(phase),
        level: () => {},
        draft: (draft) => drafts.push(draft),
        async capture({ signal, onFrame }) {
            const item = { frame: onFrame, active: true };
            const done = new Promise((resolve) => {
                item.stop = (keep) => {
                    item.active = false;
                    resolve({ blob: keep ? "audio" : null });
                };
            });
            captures.push(item);
            signal.addEventListener("abort", () => item.stop(false), { once: true });
            return { stop: item.stop, done };
        },
        async wav(blob, offset) {
            crops.push(offset);
            return blob;
        },
        async transcribe() {
            return { code: "ok", transcript: "Count customers.", revision: 7 };
        },
        async submit(command, revision) {
            sent.push({ command, revision });
            return response;
        },
        async speak(result) {
            assert.equal(captures.some((item) => item.active), false, "microphone off during playback");
            spoken.push(result.message);
        },
        ...overrides,
    }, { ...VoiceTiming, ...timing });
    return { session, captures, phases, sent, spoken, drafts, crops };
}

function speakInto(capture) {
    for (let ms = 50; ms <= 450; ms += 50) capture.frame(ms, { level: 0.001, voiceBand: false });
    for (let ms = 500; ms <= 950; ms += 50) capture.frame(ms, { level: 0.085, voiceBand: true });
    capture.frame(2449, { level: 0.001, voiceBand: false });
    capture.frame(2450, { level: 0.001, voiceBand: false });
}

test("speech uses a minimum duration and waits for the configured silence", () => {
    const activity = new SpeechActivity();
    for (let time = 50; time <= 350; time += 50) {
        assert.equal(activity.sample(time, 0.08, true), false);
        assert.equal(activity.detected, false);
    }
    assert.equal(activity.sample(400, 0.08, true), false);
    assert.equal(activity.detected, true);
    assert.equal(activity.sample(1899, 0.0, false), false);
    assert.equal(activity.sample(1900, 0.0, false), true);
});

test("silent frames, steady noise, and isolated bursts do not start an utterance", () => {
    const activity = new SpeechActivity();
    for (let time = 50; time < 4000; time += 50) {
        activity.sample(time, time < 500 ? 0 : 0.07, time % 500 === 0);
    }
    assert.equal(activity.detected, false);
});

test("voice auto-submits once, releases the mic, speaks, and listens again", async () => {
    let releaseSpeech;
    const harness = fixture({
        speak() {
            assert.equal(harness.captures.some((item) => item.active), false);
            return new Promise((resolve) => { releaseSpeech = resolve; });
        },
    });
    const { session, captures, phases, sent, crops } = harness;
    session.start();
    await tick();
    speakInto(captures[0]);
    speakInto(captures[0]);
    await tick();
    assert.deepEqual(sent, [{ command: "Count customers.", revision: 7 }]);
    assert.deepEqual(crops, [150]);
    assert.equal(captures.length, 1);
    assert.equal(session.state, VoiceState.SPEAKING);
    for (const phase of [VoiceState.RECORDING, VoiceState.TRANSCRIBING, VoiceState.THINKING]) assert.ok(phases.includes(phase));
    releaseSpeech();
    await tick();
    assert.equal(session.state, VoiceState.LISTENING);
    assert.equal(captures.length, 2);
    session.stop();
    assert.ok(captures.every((item) => !item.active));
});

test("a follow-up stays in the voice session and a proposal pauses until an explicit decision", async () => {
    let turns = 0;
    const { session, captures, spoken } = fixture({
        async submit() {
            turns += 1;
            return turns === 1 ? { code: "ok", message: "What is their phone number?" }
                : { code: "confirmation_required", message: "Please review the proposal." };
        },
    });
    session.start();
    await tick();
    speakInto(captures[0]);
    await tick();
    speakInto(captures[1]);
    await tick();
    assert.equal(session.state, VoiceState.AWAITING_CONFIRMATION);
    assert.equal(captures.length, 2);
    assert.ok(captures.every((item) => !item.active));
    await session.decision({ code: "canceled", message: "The proposed change was canceled.", state: { pending: null } });
    await tick();
    assert.equal(captures.length, 3);
    assert.deepEqual(spoken, ["What is their phone number?", "Please review the proposal.", "The proposed change was canceled."]);
    session.stop();
});

test("late transcription after stopping cannot submit a command or restart capture", async () => {
    let finishTranscript;
    const { session, captures, sent } = fixture({
        transcribe: () => new Promise((resolve) => { finishTranscript = resolve; }),
    });
    session.start();
    await tick();
    speakInto(captures[0]);
    await tick();
    session.stop();
    finishTranscript({ code: "ok", transcript: "Please save this." });
    await tick();
    assert.equal(session.state, VoiceState.STOPPED);
    assert.equal(captures.length, 1);
    assert.deepEqual(sent, []);
});

test("permission granted after stopping releases the late microphone", async () => {
    let grantPermission;
    let discarded = false;
    const { session } = fixture({
        capture: () => new Promise((resolve) => { grantPermission = resolve; }),
    });
    session.start();
    session.stop();
    grantPermission({ stop(keep) { discarded = !keep; }, done: Promise.resolve({}) });
    await tick();
    assert.equal(discarded, true);
    assert.equal(session.state, VoiceState.STOPPED);
});

test("silence times out locally without transcription", async () => {
    let calls = 0;
    const { session, captures } = fixture({ async transcribe() { calls += 1; } }, { idleMs: 10 });
    session.start();
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.equal(session.state, VoiceState.STOPPED);
    assert.equal(captures[0].active, false);
    assert.equal(calls, 0);
});

test("the session duration or authentication expiry ends capture", async () => {
    const first = fixture({}, { maxSessionMs: 10 });
    const second = fixture();
    first.session.start();
    second.session.start({ expiresIn: 10 });
    await new Promise((resolve) => setTimeout(resolve, 25));
    for (const { session, captures } of [first, second]) {
        assert.equal(session.state, VoiceState.STOPPED);
        assert.ok(captures.every((item) => !item.active));
    }
});

test("unclear audio pauses instead of submitting or retrying", async () => {
    const { session, captures, sent } = fixture({
        async transcribe() { return { code: "unclear_audio", message: "Could not understand the recording." }; },
    });
    session.start();
    await tick();
    speakInto(captures[0]);
    await tick();
    assert.equal(session.state, VoiceState.ERROR);
    assert.equal(captures.length, 1);
    assert.deepEqual(sent, []);
});

test("a failed submission retains the transcript for edits and releases the session", async () => {
    const { session, captures, drafts } = fixture({
        async submit() { return { code: "quota_exhausted", message: "Gemini project quota is exhausted." }; },
    });
    session.start();
    await tick();
    speakInto(captures[0]);
    await tick();
    assert.equal(session.state, VoiceState.ERROR);
    assert.equal(captures.length, 1);
    assert.deepEqual(drafts, ["Count customers."]);
    assert.equal(session.current, null);
});

test("an internal turn limit pauses the same voice session until explicit resume", async () => {
    let attempts = 0;
    const { session, captures, drafts } = fixture({
        async submit() {
            attempts += 1;
            return { code: "request_limit", message: "Try a more specific request." };
        },
    });
    session.start();
    const original = session.current;
    await tick();
    speakInto(captures[0]);
    await tick();
    assert.equal(session.state, VoiceState.PAUSED);
    assert.equal(session.current, original);
    assert.ok(captures.every((item) => !item.active));
    assert.deepEqual(drafts, ["Count customers."]);
    assert.equal(captures.length, 1);
    session.resume();
    await tick();
    assert.equal(session.state, VoiceState.LISTENING);
    assert.equal(captures.length, 2);
    assert.equal(attempts, 1);
    session.stop();
});

test("ambiguity is a spoken clarification and preserves hands-free follow-ups", async () => {
    const { session, captures, spoken } = fixture({
        async submit() { return { code: "ambiguous", message: "Which customer did you mean?" }; },
    });
    session.start();
    await tick();
    speakInto(captures[0]);
    await tick();
    assert.deepEqual(spoken, ["Which customer did you mean?"]);
    assert.equal(session.state, VoiceState.LISTENING);
    assert.equal(captures.length, 2);
    session.stop();
});
