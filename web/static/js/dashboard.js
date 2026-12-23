// ═══════════════════════════════════════════════════════
//  AURA-PI Dashboard v2 — chat / voice / devices / camera
// ═══════════════════════════════════════════════════════

const socket = io({ transports: ["websocket", "polling"] });
const $  = (id) => document.getElementById(id);
const $$ = (sel) => document.querySelectorAll(sel);

let state = {
  devices: {},
  rooms: [],
  byRoom: {},
  models: [],
  currentModel: "",
  streamMsg: null,
  streamText: "",
  livePreview: null,
  voice: {},             // last voice_status from the server
  voiceState: "idle",    // idle | listening | transcribing | thinking | speaking
  liveMsg: null,         // chat bubble showing what is being said
  liveLine: null,        // same, in the voice tab
};

// ─── TAB SWITCHING ──────────────────────────────────────
$$(".tab").forEach(t => {
  t.addEventListener("click", () => {
    $$(".tab").forEach(x => x.classList.remove("active"));
    $$(".view").forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    $("view-" + t.dataset.tab).classList.add("active");
    if (t.dataset.tab === "devices") renderDevices();
  });
});

// ─── SOCKET EVENTS ──────────────────────────────────────
socket.on("connect",    () => { log("connected", "success"); refreshStatus(); refreshDevices(); });
socket.on("disconnect", () => { log("disconnected", "error"); setPill("ollamaStatus", "⬤ OFFLINE", false); });

socket.on("status_update", (d) => {
  setPill("ollamaStatus", d.ollama ? "⬤ LLM ONLINE" : "⬤ LLM OFFLINE", d.ollama);
  state.currentModel = d.model || "";
  if (d.models) { state.models = d.models; renderModelSelect(); }
});

socket.on("thinking", (d) => {
  $("thinkingBar").classList.toggle("active", d.state);
  $("auraRing").classList.toggle("thinking", d.state);
  $("footerStatus").textContent = d.state ? "PROCESSING..." : "STANDING BY";
});

socket.on("token", (d) => {
  if (!state.streamMsg) {
    state.streamMsg = createMessage("AURA", "", "aura-msg");
    state.streamText = "";
  }
  state.streamText += d.token;
  state.streamMsg.querySelector(".msg-text").textContent = cleanStream(state.streamText);
  scrollChat();
});

socket.on("response_complete", (d) => {
  const text = d.spoken || d.text || "";

  // get or create the message element
  let msgEl = state.streamMsg;
  if (!msgEl) {
    // tokens were never received (non-streaming or lost) — create bubble now
    if (text) msgEl = createMessage("AURA", text, "aura-msg");
  } else {
    // streaming done — update the final clean text
    msgEl.querySelector(".msg-text").textContent = text || msgEl.querySelector(".msg-text").textContent;
  }

  // append action chips
  if (msgEl && d.actions && d.actions.length) {
    const tail = document.createElement("div");
    tail.style.marginTop = "6px";
    d.actions.forEach(a => {
      const chip = document.createElement("span");
      chip.className = "action-chip";
      chip.textContent = a.success ? (a.message || "✓ " + (a.device || "done")) : ("⚠ " + (a.error || "err"));
      tail.appendChild(chip);
    });
    msgEl.querySelector(".msg-text").appendChild(tail);
  }

  state.streamMsg = null;
  state.streamText = "";
  scrollChat();

  if (text && state.voiceState !== "idle") appendTranscript("vt-aura", "AURA: " + text);
  // The Pi speaks through the earbuds; the browser only steps in if it can't
  if (!serverSpeaks() && $("speakToggle").checked) browserSpeak(d.spoken);
});

socket.on("devices_update", (byRoom) => {
  state.byRoom = byRoom;
  flattenDevices();
  renderDevices();
});

socket.on("action_executed", (a) => {
  log(a.success ? (a.message || "action ok") : ("err: " + a.error), a.success ? "action" : "error");
});

socket.on("camera_frame", (d) => showCameraFrame(d.frame, d.caption));
socket.on("log", (d) => log(d.text));

// ─── CHAT INPUT ──────────────────────────────────────────
$("sendBtn").addEventListener("click", sendChat);
$("chatInput").addEventListener("keydown", e => { if (e.key === "Enter") sendChat(); });
$("dictBtn").addEventListener("click", () => micButton(false));
$$("[data-cmd]").forEach(b => b.addEventListener("click", () => {
  $("chatInput").value = b.dataset.cmd; sendChat();
}));
$("clearBtn").addEventListener("click", clearHistory);

function sendChat() {
  const input = $("chatInput");
  const text = input.value.trim();
  if (!text) return;
  createMessage("YOU", text, "user-msg");
  socket.emit("chat_message", { message: text, speak: $("speakToggle").checked });
  input.value = "";
}

function cleanStream(t) {
  // strip ACTION blocks (including multiline JSON)
  let out = t.replace(/ACTION:\s*\{[\s\S]*?\}/gi, "");
  // strip SPOKEN: prefix wherever it appears
  out = out.replace(/SPOKEN:\s*/gi, "");
  return out.trim();
}

function createMessage(label, text, cls) {
  const c = $("chatMessages");
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerHTML = `<span class="msg-label">${label}</span><div class="msg-text"></div>`;
  div.querySelector(".msg-text").textContent = text;
  c.appendChild(div);
  scrollChat();
  return div;
}
function scrollChat() { const c = $("chatMessages"); c.scrollTop = c.scrollHeight; }

// ─── VOICE ──────────────────────────────────────────────
// The microphone and speech recognition run on the Pi (offline, using the earbuds).
// The browser only sends button presses and shows what the Pi reports.
const VOICE_LABEL = {
  idle: "Ready", listening: "🎤 Listening… speak now", transcribing: "Understanding…",
  thinking: "Thinking…", speaking: "🔊 Speaking…",
};

function serverSpeaks() { return state.voice.tts && state.voice.tts !== "none"; }

function micButton(continuous) {
  if (state.voiceState === "listening") { socket.emit("voice_finish"); return; }
  if (state.voiceState === "transcribing" || state.voiceState === "thinking") return;
  setMicStatus("Opening microphone…", "live");
  socket.emit("voice_start", { continuous, speak: $("speakToggle").checked });
}

$("voiceStartBtn").addEventListener("click", () => micButton($("continuousToggle").checked));
$("voiceStopBtn").addEventListener("click", () => socket.emit("voice_cancel"));
$("micCancelBtn").addEventListener("click", () => socket.emit("voice_cancel"));
$("micSelect").addEventListener("change", e => socket.emit("voice_settings", { mic: e.target.value }));
$("micSelect").addEventListener("mousedown", () => socket.emit("voice_refresh"));
$("wakeToggle").addEventListener("change", e => socket.emit("voice_settings", { wake_enabled: e.target.checked }));

function setMicStatus(text, cls = "") {
  $("micStatus").textContent = text;
  $("micStatus").className = "mic-status " + cls;
}

function applyVoiceState(s) {
  state.voiceState = s;
  const busy = s !== "idle";
  $("dictBtn").classList.toggle("active", s === "listening");
  $("auraRing").classList.toggle("speaking", s === "speaking");
  $("ttsStatus").classList.toggle("online", s === "speaking");
  $("micCancelBtn").hidden = !busy;
  $("voiceStartBtn").disabled = busy;
  $("voiceStopBtn").disabled = !busy;
  if (s !== "listening") $("micMeter").style.width = "0";
  setVoiceOrb(busy ? s : "standby");
  if (busy) setMicStatus(VOICE_LABEL[s], "live");
  else {
    dropLive();
    const v = state.voice;
    if (v.error || v.warning) setMicStatus("⚠ " + (v.error || v.warning), "error");
    else setMicStatus(v.active_mic ? "Ready · " + v.active_mic : "No microphone found",
                      v.active_mic ? "" : "error");
  }
}

function setVoiceOrb(mode) {
  const orb = $("voiceOrb");
  orb.classList.remove("listening", "thinking", "speaking");
  $("voiceState").textContent = mode.toUpperCase();
  if (mode === "transcribing") mode = "thinking";
  if (mode !== "standby") orb.classList.add(mode);
}

function dropLive() {
  if (state.liveMsg) state.liveMsg.remove();
  if (state.liveLine) state.liveLine.remove();
  state.liveMsg = state.liveLine = null;
}

socket.on("voice_status", (v) => {
  state.voice = v;
  const sel = $("micSelect");
  // rebuild only when it changed, so an open dropdown is not disturbed
  const key = JSON.stringify([v.mics, v.mic]);
  if (sel.dataset.key !== key) {
    sel.dataset.key = key;
    sel.innerHTML = "";
    [{ id: "auto", label: "Automatic (earbuds first)" }, ...v.mics].forEach(m => {
      const o = document.createElement("option");
      o.value = m.id; o.textContent = m.label;
      sel.appendChild(o);
    });
    if (![...sel.options].some(o => o.value === v.mic)) {
      const o = document.createElement("option");
      o.value = v.mic; o.textContent = "(not connected)";
      sel.appendChild(o);
    }
    sel.value = v.mic;
  }
  $("wakeToggle").checked = v.wake_enabled;
  $("wakeLabel").textContent = `Wake word "${v.wake_word}"`;
  applyVoiceState(v.state);
});

socket.on("voice_state", (d) => applyVoiceState(d.state));
socket.on("voice_level", (d) => { $("micMeter").style.width = Math.round(d.level * 100) + "%"; });

socket.on("voice_partial", (d) => {
  if (!state.liveMsg) state.liveMsg = createMessage("YOU", "", "user-msg");
  if (!state.liveLine) state.liveLine = appendTranscript("vt-partial", "");
  state.liveMsg.querySelector(".msg-text").textContent = "🎤 " + d.text + "…";
  state.liveLine.textContent = "🎤 " + d.text;
  scrollChat();
});

socket.on("voice_final", (d) => {
  dropLive();
  createMessage("YOU", "🎤 " + d.text, "user-msg");
  appendTranscript("vt-user", "YOU: " + d.text);
});

socket.on("voice_nothing", () => log("I didn't hear anything", "error"));
socket.on("voice_error", (d) => {
  state.voice.error = d.message;
  setMicStatus("⚠ " + d.message, "error");
  log(d.message, "error");
});

function appendTranscript(cls, txt) {
  const c = $("voiceTranscript");
  const ph = c.querySelector(".vt-placeholder");
  if (ph) ph.remove();
  const line = document.createElement("div");
  line.className = cls;
  line.textContent = txt;
  c.appendChild(line);
  c.scrollTop = c.scrollHeight;
  return line;
}

function browserSpeak(text) {
  if (!text || !window.speechSynthesis) return;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(text));
}

// ─── DEVICES TAB ───────────────────────────────────────
function flattenDevices() {
  state.devices = {};
  Object.values(state.byRoom || {}).forEach(r => r.devices.forEach(d => { state.devices[d.id] = d; }));
}

async function refreshDevices() {
  const r = await fetch("/api/devices"); const d = await r.json();
  state.byRoom = d.by_room; state.rooms = d.rooms; flattenDevices();
  renderDevices(); populateRoomSelects();
}

function renderDevices() {
  const c = $("roomsContainer");
  c.innerHTML = "";
  const entries = Object.entries(state.byRoom || {});
  if (!entries.length) { c.innerHTML = '<div style="color:var(--text-dim);padding:20px">No rooms.</div>'; return; }
  entries.forEach(([rid, room]) => {
    if (!room.devices.length && rid === "_unassigned") return;
    const sec = document.createElement("div");
    sec.className = "room-section";
    sec.innerHTML = `
      <div class="room-header">
        <div><span class="room-icon">${room.info.icon || "🏠"}</span><span class="room-title">${room.info.name.toUpperCase()}</span></div>
        <div class="room-count">${room.devices.length} device${room.devices.length !== 1 ? "s" : ""}</div>
      </div>
      <div class="device-grid"></div>`;
    const grid = sec.querySelector(".device-grid");
    room.devices.forEach(d => grid.appendChild(deviceCard(d)));
    c.appendChild(sec);
  });
}

function deviceCard(d) {
  const card = document.createElement("div");
  card.className = "device-card" + (d.state ? " on" : "");
  card.innerHTML = `
    <div class="dc-top">
      <div class="dc-icon">${d.icon || "🔌"}</div>
      <div class="dc-info">
        <div class="dc-name">${d.name.toUpperCase()}</div>
        <div class="dc-meta">${d.type.toUpperCase()} · GPIO ${d.gpio_pin}</div>
      </div>
      <div class="dc-toggle" title="Toggle"></div>
    </div>
    <div class="dc-slider">
      <input type="range" min="0" max="100" value="${d.intensity}" ${d.dimmable ? "" : "disabled"}>
      <span class="dc-pct">${d.intensity}%</span>
    </div>
    <div class="dc-actions">
      <button class="dc-btn" data-act="rename">Edit</button>
      <button class="dc-btn del" data-act="delete">Delete</button>
    </div>`;
  card.querySelector(".dc-toggle").addEventListener("click", () => {
    fetch(`/api/devices/${d.id}/toggle`, { method: "POST" });
  });
  const slider = card.querySelector("input[type=range]");
  const pct = card.querySelector(".dc-pct");
  slider.addEventListener("input", () => { pct.textContent = slider.value + "%"; });
  slider.addEventListener("change", () => {
    fetch(`/api/devices/${d.id}/set`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ intensity: parseInt(slider.value) }),
    });
  });
  card.querySelector("[data-act=delete]").addEventListener("click", async () => {
    if (!confirm(`Delete ${d.name}?`)) return;
    await fetch(`/api/devices/${d.id}`, { method: "DELETE" });
  });
  card.querySelector("[data-act=rename]").addEventListener("click", async () => {
    const newName = prompt("New name:", d.name);
    if (!newName) return;
    await fetch(`/api/devices/${d.id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: newName }),
    });
  });
  return card;
}

// ─── ADD DEVICE / ROOM ──────────────────────────────────
$("addDeviceBtn").addEventListener("click", () => { populateRoomSelects(); openModal("addDeviceModal"); });
$("addRoomBtn").addEventListener("click", () => openModal("addRoomModal"));
$$("[data-close]").forEach(b => b.addEventListener("click", e => closeModal(e.target.closest(".modal-backdrop").id)));
$$(".modal-backdrop").forEach(m => m.addEventListener("click", e => { if (e.target === m) closeModal(m.id); }));

$("ndSave").addEventListener("click", async () => {
  const payload = {
    name: $("ndName").value.trim(),
    type: $("ndType").value,
    room: $("ndRoom").value,
    icon: $("ndIcon").value.trim() || "💡",
    gpio_pin: parseInt($("ndPin").value),
    dimmable: $("ndDimmable").checked,
  };
  if (!payload.name) { alert("Name required"); return; }
  const r = await fetch("/api/devices/add", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await r.json();
  if (data.success) { closeModal("addDeviceModal"); $("ndName").value = ""; log("Added " + payload.name, "action"); }
  else alert("Error: " + data.error);
});

$("nrSave").addEventListener("click", async () => {
  const payload = { name: $("nrName").value.trim(), icon: $("nrIcon").value.trim() || "🏠" };
  if (!payload.name) { alert("Name required"); return; }
  const r = await fetch("/api/rooms", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await r.json();
  if (data.success) { closeModal("addRoomModal"); $("nrName").value = ""; refreshDevices(); }
  else alert("Error: " + data.error);
});

$("allOnBtn").addEventListener("click", () => socket.emit("chat_message", { message: "turn on everything" }));
$("allOffBtn").addEventListener("click", () => socket.emit("chat_message", { message: "turn off everything" }));

function populateRoomSelects() {
  const sel = $("ndRoom");
  sel.innerHTML = "";
  (state.rooms || []).forEach(r => {
    const o = document.createElement("option");
    o.value = r.id; o.textContent = `${r.icon || "🏠"} ${r.name}`;
    sel.appendChild(o);
  });
}

function openModal(id) { $(id).classList.add("open"); }
function closeModal(id) { $(id).classList.remove("open"); }

// ─── CAMERA TAB ────────────────────────────────────────
$("capBtn").addEventListener("click", async () => {
  log("📷 capturing...", "action");
  const r = await fetch("/api/camera/capture", { method: "POST" });
  const d = await r.json();
  if (d.success) {
    showCameraFrame(d.base64);
    $("camResultBody").textContent = "Analyzing image...";
    const ar = await fetch("/api/camera/analyze", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: "Describe what you see in detail." }),
    });
    const ad = await ar.json();
    $("camResultBody").textContent = ad.description || ("Error: " + (ad.error || "unknown"));
  } else {
    $("camResultBody").textContent = "Camera unavailable: " + (d.error || "unknown");
  }
});

$("livePrevBtn").addEventListener("click", () => {
  if (state.livePreview) {
    clearInterval(state.livePreview); state.livePreview = null;
    $("livePrevBtn").textContent = "▶ LIVE PREVIEW";
    return;
  }
  $("livePrevBtn").textContent = "⏹ STOP";
  state.livePreview = setInterval(async () => {
    const r = await fetch("/api/camera/preview"); const d = await r.json();
    if (d.success) showCameraFrame(d.frame);
  }, 350);
});

$("askImgBtn").addEventListener("click", async () => {
  const prompt = $("camPrompt").value.trim() || "What's in this image?";
  $("camResultBody").textContent = "Analyzing...";
  const r = await fetch("/api/camera/analyze", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt }),
  });
  const d = await r.json();
  $("camResultBody").textContent = d.description || ("Error: " + (d.error || "unknown"));
});

function showCameraFrame(base64, caption = null) {
  const canvas = $("cameraCanvas");
  const ctx = canvas.getContext("2d");
  const img = new Image();
  img.onload = () => {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    // letterbox
    const r = Math.min(canvas.width / img.width, canvas.height / img.height);
    const w = img.width * r, h = img.height * r;
    ctx.fillStyle = "#000"; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, (canvas.width - w) / 2, (canvas.height - h) / 2, w, h);
    if (caption) {
      ctx.fillStyle = "rgba(0,5,10,.78)"; ctx.fillRect(0, canvas.height - 38, canvas.width, 38);
      ctx.fillStyle = "#00d4ff"; ctx.font = "12px 'Share Tech Mono'";
      ctx.fillText(caption.substring(0, 90), 10, canvas.height - 16);
    }
  };
  img.src = "data:image/jpeg;base64," + base64;
  $("camOverlay").style.display = "none";
}

// ─── STATUS / MODEL SELECT ─────────────────────────────
async function refreshStatus() {
  try {
    const r = await fetch("/api/status"); const d = await r.json();
    setPill("ollamaStatus", d.ollama ? "⬤ LLM ONLINE" : "⬤ LLM OFFLINE", d.ollama);
    state.models = d.models || [];
    state.currentModel = d.current_model || "";
    renderModelSelect();
  } catch (e) { log("status err", "error"); }
}

function renderModelSelect() {
  const sel = $("modelSelect");
  sel.innerHTML = "";
  if (!state.models.length) {
    const o = document.createElement("option"); o.textContent = "NO MODELS"; sel.appendChild(o); return;
  }
  state.models.forEach(m => {
    const o = document.createElement("option"); o.value = m; o.textContent = m.toUpperCase();
    if (m === state.currentModel) o.selected = true;
    sel.appendChild(o);
  });
}
$("modelSelect").addEventListener("change", async e => {
  await fetch("/api/model/set", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model: e.target.value }) });
  log("model → " + e.target.value, "action");
});

async function clearHistory() {
  await fetch("/api/clear_history", { method: "POST" });
  $("chatMessages").innerHTML = "";
  createMessage("AURA", "Memory cleared. Ready for a fresh conversation.", "system-msg");
  log("memory cleared", "action");
}

// ─── UTIL ───────────────────────────────────────────────
function setPill(id, txt, online = null) {
  const el = $(id); if (!el) return;
  el.textContent = txt;
  if (online === true)  el.classList.add("online");
  if (online === false) el.classList.remove("online");
}
function log(text, type = "") {
  const strip = $("logStrip");
  const s = document.createElement("span");
  s.className = type;
  s.textContent = `[${new Date().toLocaleTimeString()}] ${text}`;
  strip.appendChild(s);
  // keep only the latest 8
  while (strip.children.length > 8) strip.removeChild(strip.firstChild);
}

// init
window.addEventListener("load", () => {
  log("dashboard online");
  refreshStatus();
});
