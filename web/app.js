import { PipecatClient, SmallWebRTCTransport, WavMediaManager } from "./vendor/pipecat-client.js";

const $ = (id) => document.getElementById(id);
const STATES = {
  idle: ["Ready when you are", "Find a quiet spot. Headphones help."],
  connecting: ["Connecting", "Allow the microphone if your browser asks."],
  listening: ["Listening", "Take your time. Short pauses are fine."],
  thinking: ["Thinking", ""],
  speaking: ["Speaking", "Start talking to interrupt."],
  done: ["Interview over", "Your transcript is only on this page. Download it to keep it."],
};

let client = null;
let connected = false;
let interview = null; // { role, level, type, startedAt }
let lines = []; // { who, segments: Map(id -> { text, spoken }), item }

// --- View -------------------------------------------------------------------

function setView(view) {
  document.body.dataset.view = view;
}

function setState(state) {
  document.body.dataset.state = state;
  const [title, hint] = STATES[state];
  $("state").textContent = title;
  $("hint").textContent = client && !client.isMicEnabled && state !== "connecting"
    ? "You are muted."
    : hint;
}

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

// --- Transcript -------------------------------------------------------------

const lineText = (line) =>
  [...line.segments.values()].map((s) => s.text.trim()).filter(Boolean).join(" ");

function render(line) {
  const box = $("transcript");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  if (!line.item) {
    line.item = document.createElement("li");
    line.item.className = line.who.toLowerCase();
    line.item.append(document.createElement("strong"), document.createElement("p"));
    line.item.firstChild.textContent = line.who;
    box.append(line.item);
  }
  line.item.lastChild.textContent = lineText(line);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

function say(who, id, segment) {
  // A segment that is already on the page keeps its place.
  let line = lines.find((l) => l.who === who && l.segments.has(id)) ?? lines.at(-1);
  if (line?.who !== who || (line.closed && !line.segments.has(id))) {
    line = { who, segments: new Map(), closed: false };
    lines.push(line);
  }
  line.segments.set(id, segment);
  render(line);
}

function closeInterviewerLine() {
  const line = lines.findLast((l) => l.who === "Interviewer");
  if (line) line.closed = true;
}

/** After an interruption, mark the sentence that was cut and drop those never said. */
function dropUnspoken() {
  const line = lines.findLast((l) => l.who === "Interviewer");
  if (!line || line.closed) return;
  const segments = [...line.segments];
  // The first unfinished sentence was cut off part way. The later ones were not started.
  const cut = segments.findIndex(([, s]) => !s.spoken);
  if (cut < 0) return;
  segments[cut][1].text += " [interrupted]";
  segments.slice(cut + 1).forEach(([id]) => line.segments.delete(id));
  render(line);
}

function transcriptFile() {
  const { role, level, type, startedAt } = interview;
  const head = [
    "Mock interview transcript",
    `Role: ${role}`,
    `Experience level: ${level}`,
    `Interview type: ${type}`,
    `Date: ${startedAt.toLocaleString()}`,
  ].join("\r\n");
  const body = lines.filter(lineText).map((l) => `${l.who}: ${lineText(l)}`).join("\r\n\r\n");
  return `${head}\r\n\r\n${body}\r\n`;
}

// --- Call -------------------------------------------------------------------

const callbacks = {
  onTrackStarted(track, participant) {
    if (participant?.local || track.kind !== "audio") return;
    $("voice").srcObject = new MediaStream([track]);
  },

  onUserStartedSpeaking: () => setState("listening"),
  onBotLlmStarted: () => setState("thinking"),
  onBotStartedSpeaking: () => setState("speaking"),
  onBotStoppedSpeaking() {
    if (document.body.dataset.state === "speaking") setState("listening");
  },
  onBotInterrupted() {
    dropUnspoken();
    closeInterviewerLine();
    setState("listening");
  },

  onUserInput({ text, final, input_type }) {
    if (!final || input_type !== "transcription") return;
    closeInterviewerLine();
    say("You", crypto.randomUUID(), { text });
  },
  onBotOutput({ text, segment_id, spoken_status }) {
    say("Interviewer", segment_id, { text, spoken: spoken_status === "completed" });
  },

  onError(message) {
    console.error("Server error", message);
    showError("The interviewer couldn't reply. Check the server console, then say something to try again.");
  },
  // Also covers the server ending the call after the goodbye. A call that never
  // connected is reported by start() instead.
  onDisconnected() {
    if (connected) finish();
  },
};

async function start(event) {
  event.preventDefault();
  const form = new FormData($("setup"));
  const details = {
    role: form.get("role").trim(),
    level: form.get("level"),
    type: form.get("type"),
  };
  if (!details.role) {
    showError("Enter the role you are interviewing for.");
    return $("role").focus();
  }

  showError("");
  $("start").disabled = true;
  lines = [];
  $("transcript").replaceChildren();
  setState("connecting");

  let current = null;
  try {
    const status = await fetch("/api/status").then((r) => r.json()).catch(() => ({
      problem: "Can't reach the interview server. Check that it is running.",
    }));
    if (status.problem) throw new Error(status.problem);
    if (!navigator.mediaDevices) {
      throw new Error("The browser blocks the microphone on this address. Open the page at http://localhost or over HTTPS.");
    }

    current = client = new PipecatClient({
      transport: new SmallWebRTCTransport({
        mediaManager: new WavMediaManager(),
        iceServers: status.iceServers,
      }),
      enableMic: true,
      enableCam: false,
      callbacks,
    });
    await client.initDevices();
    if (!client.isMicEnabled) {
      throw new Error("No microphone access. Allow it in the browser's site settings, check that a microphone is connected, then start again.");
    }

    connected = false;
    interview = { ...details, startedAt: new Date() };
    $("mute").setAttribute("aria-pressed", "false");
    $("mute").textContent = "Mute";
    setView("call");
    await client.connect({
      webrtcRequestParams: { endpoint: "/api/offer", requestData: details },
    });
    connected = true;
  } catch (error) {
    if (current && client !== current) return; // Ended while it was connecting.
    client = null;
    current?.disconnect().catch(() => {});
    setView("setup");
    setState("idle");
    console.error(error);
    showError(error.message || "The call couldn't connect. Check the server console.");
  } finally {
    $("start").disabled = false;
  }
}

function finish() {
  if (!client) return;
  client = null;
  $("voice").srcObject = null;
  dropUnspoken();
  showError("");
  setView("done");
  setState("done");
}

function toggleMute() {
  const mute = client.isMicEnabled;
  client.enableMic(!mute);
  $("mute").setAttribute("aria-pressed", mute);
  $("mute").textContent = mute ? "Unmute" : "Mute";
  setState(document.body.dataset.state);
}

function download() {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([transcriptFile()], { type: "text/plain;charset=utf-8" }));
  const stamp = interview.startedAt.toISOString().slice(0, 10);
  const role = interview.role.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "-").replace(/^-+|-+$/g, "");
  link.download = `interview-${role || "transcript"}-${stamp}.txt`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

$("setup").addEventListener("submit", start);
$("mute").addEventListener("click", toggleMute);
$("end").addEventListener("click", () => {
  const ending = client;
  finish();
  ending?.disconnect().catch(() => {});
});
$("download").addEventListener("click", download);
$("again").addEventListener("click", () => {
  setView("setup");
  setState("idle");
  $("role").focus();
});
setState("idle");
