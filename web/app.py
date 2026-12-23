"""Flask + SocketIO web server — Aura dashboard and realtime hub."""

import json
import os
import sys
from pathlib import Path

from flask import Flask, render_template, request, jsonify, Response
from flask_socketio import SocketIO, emit

# allow imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.assistant import Assistant
from core.llm_engine import LLMEngine
from core.command_router import CommandRouter
from core.vision_engine import VisionEngine
from hardware.gpio_controller import GPIOController
from hardware.camera_handler import CameraHandler


app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "aura-dev-secret")
# Same-origin only: other websites must not be able to use the mic or the devices
socketio = SocketIO(app, async_mode="threading")

# core instances
llm = LLMEngine(host=os.getenv("OLLAMA_HOST", "http://localhost:11434"))
gpio = GPIOController()
router = CommandRouter(gpio)
camera = CameraHandler()
vision = VisionEngine(camera, llm)
assistant = Assistant(llm, router, gpio, vision, camera)
voice = None        # VoiceAgent, set by init_voice()

camera.start()

# Any device change (UI, chat, or voice) is pushed to the dashboard immediately
_orig_save_config = gpio._save_config


def _save_and_broadcast():
    _orig_save_config()
    try:
        socketio.emit("devices_update", gpio.get_devices_by_room())
    except Exception:
        pass


gpio._save_config = _save_and_broadcast


# helper to keep LLM aware of current state
def _refresh_llm_context():
    llm.update_device_context(gpio.get_devices_by_room())


_refresh_llm_context()


# ═══ HTTP routes ════════════════════════════════════════════════════════════
@app.route("/favicon.ico")
def favicon():
    # Inline SVG favicon — no external file needed
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<circle cx="50" cy="50" r="45" fill="#000d18" stroke="#00d4ff" stroke-width="4"/>'
        '<text y=".85em" x="22" font-size="60" fill="#00d4ff" font-family="monospace">J</text>'
        '</svg>'
    )
    return Response(svg, mimetype="image/svg+xml")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def api_status():
    return jsonify({
        "ollama": llm.is_available(),
        "models": llm.list_models(),
        "current_model": llm.default_model,
        "camera": camera.enabled,
        "voice": voice.status() if voice else None,
        "real_gpio": gpio.gpio_info()["real_gpio"],
    })


# ── devices ────────────────────────────────────────────────────────────────
@app.route("/api/devices")
def api_devices():
    return jsonify({
        "by_room": gpio.get_devices_by_room(),
        "flat": gpio.get_all_states(),
        "rooms": gpio.rooms,
    })


@app.route("/api/devices/add", methods=["POST"])
def api_device_add():
    result = gpio.add_device(request.json or {})
    if result["success"]:
        _refresh_llm_context()
        socketio.emit("devices_update", gpio.get_devices_by_room())
    return jsonify(result)


@app.route("/api/devices/<device_id>", methods=["DELETE"])
def api_device_delete(device_id):
    result = gpio.remove_device(device_id)
    if result["success"]:
        _refresh_llm_context()
        socketio.emit("devices_update", gpio.get_devices_by_room())
    return jsonify(result)


@app.route("/api/devices/<device_id>", methods=["PATCH"])
def api_device_update(device_id):
    result = gpio.update_device(device_id, request.json or {})
    if result["success"]:
        _refresh_llm_context()
        socketio.emit("devices_update", gpio.get_devices_by_room())
    return jsonify(result)


@app.route("/api/devices/<device_id>/toggle", methods=["POST"])
def api_device_toggle(device_id):
    result = gpio.toggle_device(device_id)
    socketio.emit("devices_update", gpio.get_devices_by_room())
    return jsonify(result)


@app.route("/api/devices/<device_id>/set", methods=["POST"])
def api_device_set(device_id):
    data = request.json or {}
    if "intensity" in data:
        result = gpio.set_intensity(device_id, data["intensity"])
    else:
        result = gpio.set_device(device_id, bool(data.get("state", False)))
    socketio.emit("devices_update", gpio.get_devices_by_room())
    return jsonify(result)


@app.route("/api/gpio/polarity", methods=["GET", "POST"])
def api_gpio_polarity():
    """GET: current polarity. POST {"active_low": true|false}: set it live (no body = flip)."""
    if request.method == "POST":
        data = request.json or {}
        if "active_low" in data:
            result = gpio.set_active_low(bool(data["active_low"]))
        else:
            result = gpio.set_active_low(not gpio.active_low)
        socketio.emit("devices_update", gpio.get_devices_by_room())
        return jsonify(result)
    return jsonify({"active_low": gpio.active_low})


# ── rooms ──────────────────────────────────────────────────────────────────
@app.route("/api/rooms", methods=["GET", "POST"])
def api_rooms():
    if request.method == "POST":
        result = gpio.add_room(request.json or {})
        if result["success"]:
            _refresh_llm_context()
            socketio.emit("devices_update", gpio.get_devices_by_room())
        return jsonify(result)
    return jsonify({"rooms": gpio.rooms})


@app.route("/api/rooms/<room_id>", methods=["DELETE"])
def api_room_delete(room_id):
    result = gpio.remove_room(room_id)
    if result["success"]:
        socketio.emit("devices_update", gpio.get_devices_by_room())
    return jsonify(result)


# ── camera ─────────────────────────────────────────────────────────────────
@app.route("/api/camera/capture", methods=["POST"])
def api_camera_capture():
    result = camera.capture_frame()
    return jsonify(result)


@app.route("/api/camera/preview")
def api_camera_preview():
    frame = camera.get_preview_frame()
    if frame:
        return jsonify({"success": True, "frame": frame})
    return jsonify({"success": False})


@app.route("/api/camera/analyze", methods=["POST"])
def api_camera_analyze():
    prompt = (request.json or {}).get("prompt", "Describe what you see.")
    result = vision.describe_scene(prompt)
    return jsonify(result)


# ── models ─────────────────────────────────────────────────────────────────
@app.route("/api/models")
def api_models():
    return jsonify({"models": llm.list_models(), "current": llm.default_model})


@app.route("/api/model/set", methods=["POST"])
def api_model_set():
    model = (request.json or {}).get("model")
    if model:
        llm.set_model(model)
        return jsonify({"success": True, "model": model})
    return jsonify({"success": False})


@app.route("/api/clear_history", methods=["POST"])
def api_clear():
    llm.clear_history()
    return jsonify({"success": True})


# ── voice ──────────────────────────────────────────────────────────────────
CONFIG_PATH = Path("config/aura_config.json")


def init_voice(config):
    """Start the microphone, speech recognition and speech output on this machine."""
    global voice
    from core.conversation_agent import VoiceAgent
    from core.voice_input import VoiceInput
    from core.voice_output import VoiceOutput

    stt = VoiceInput(config)
    names = ", ".join(d["name"] for d in gpio.devices.values())
    stt.hint = f"Aura, turn on the light. Devices: {names}."
    voice = VoiceAgent(stt, VoiceOutput(), assistant, gpio, config, emit=socketio.emit)
    voice.start()
    return voice


def _save_voice_setting(key, value):
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cfg.setdefault("voice", {})[key] = value
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_PATH)


@app.route("/api/voice/status")
def api_voice_status():
    return jsonify(voice.status() if voice else {"enabled": False, "state": "off"})


@socketio.on("voice_start")
def on_voice_start(data=None):
    if not voice:
        emit("voice_error", {"message": "Voice is switched off in config/aura_config.json."})
        return
    data = data or {}
    voice.listen_now(continuous=bool(data.get("continuous")), speak=bool(data.get("speak", True)))


@socketio.on("voice_finish")
def on_voice_finish(_=None):
    if voice:
        voice.finish()


@socketio.on("voice_cancel")
def on_voice_cancel(_=None):
    if voice:
        voice.cancel()


@socketio.on("voice_refresh")
def on_voice_refresh(_=None):
    if voice:
        emit("voice_status", voice.status())


@socketio.on("voice_settings")
def on_voice_settings(data):
    if not voice:
        return
    if "mic" in data:
        voice.set_mic(str(data["mic"]))
        _save_voice_setting("mic", voice.mic)
    if "wake_enabled" in data:
        voice.set_wake_enabled(data["wake_enabled"])
        _save_voice_setting("wake_word_enabled", voice.wake_enabled)


# ── chat (HTTP) ────────────────────────────────────────────────────────────
@app.route("/api/chat", methods=["POST"])
def api_chat():
    msg = ((request.json or {}).get("message") or "").strip()
    if not msg:
        return jsonify({"success": False, "error": "empty"})
    result = assistant.handle(msg)
    return jsonify({"success": not result.get("error"), "spoken": result["spoken"],
                    "actions": result["actions"]})


# ═══ Socket.IO ══════════════════════════════════════════════════════════════
@socketio.on("connect")
def on_connect():
    _refresh_llm_context()
    emit("connected", {"status": "Aura online"})
    emit("devices_update", gpio.get_devices_by_room())
    if voice:
        emit("voice_status", voice.status())
    emit("status_update", {
        "ollama": llm.is_available(),
        "model": llm.default_model,
        "models": llm.list_models(),
    })


@socketio.on("chat_message")
def on_chat(data):
    msg = (data.get("message") or "").strip()
    if not msg:
        return
    emit("thinking", {"state": True})
    result = assistant.handle(msg, on_token=lambda t: emit("token", {"token": t}))
    if result.get("frame"):
        emit("camera_frame", {"frame": result["frame"], "caption": result["text"][:100]})
    for a in result["actions"]:
        emit("action_executed", a)
    emit("response_complete", {
        "text": result["text"], "spoken": result["spoken"], "actions": result["actions"]})
    emit("thinking", {"state": False})
    if data.get("speak") and voice:
        voice.tts.speak(result["spoken"], blocking=False)


@socketio.on("device_toggle")
def on_device_toggle(data):
    result = gpio.toggle_device(data.get("device_id"))
    emit("devices_update", gpio.get_devices_by_room(), broadcast=True)
    emit("action_executed", result)


def run_server(host="0.0.0.0", port=5000):
    socketio.run(app, host=host, port=port, debug=False, allow_unsafe_werkzeug=True)


if __name__ == "__main__":
    run_server()
