"""LLM Engine — Ollama interface with dynamic device-aware system prompt."""

import json
import requests
from datetime import datetime
from typing import Generator


class LLMError(RuntimeError):
    """The local model could not answer. The message is safe to show and speak."""


# How long Ollama keeps the model in memory between questions
KEEP_ALIVE = "2h"

BASE_PROMPT = """You are AURA, a witty but precise local AI assistant running on a Raspberry Pi.
You can control smart-home devices, analyze camera images, and answer questions.

RESPONSE FORMAT (read carefully):
- If the user asks to control a device (turn on/off, dim, set brightness, room commands), you MUST reply in EXACTLY this format:

SPOKEN: <one short, natural confirmation sentence (≤ 15 words)>
ACTION: {"action": "<verb>", ...fields}

Valid actions:
  • Toggle / set:        {"action":"gpio_control","device":"<name>","state":true|false}
  • Dim / set %:         {"action":"set_intensity","device":"<name>","intensity":0-100}
  • Whole room:          {"action":"room_off","room":"<room name>"}   or  "room_on"
  • All devices:         {"action":"all_off"}   or   {"action":"all_on"}

You MAY emit multiple ACTION lines for multi-device commands.

- For ANY other request (questions, chitchat, vision, info) reply normally in plain prose — NO ACTION block. Keep it under 3 sentences unless asked for detail.
- Never mention pin numbers or technical internals to the user.
- Use the exact device names listed below when emitting ACTION blocks.
"""

VISION_SYSTEM_PROMPT = """You are AURA vision module. Describe the image clearly and concisely.
Mention: objects, people (count + actions), readable text, environment, notable details.
Stay under 5 short sentences. Do not invent things that aren't there."""


class LLMEngine:
    def __init__(self, host=None):
        import os
        
        config = {}
        try:
            config_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "aura_config.json")
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
        except Exception:
            pass
            
        models_cfg = config.get("models", {})
        
        self.host = host or config.get("ollama", {}).get("host", "http://localhost:11434")
        self.default_model = models_cfg.get("default", "qwen2.5:3b")
        self.vision_model = models_cfg.get("vision", "llava:7b")
        self.fast_model = models_cfg.get("fast", "qwen2.5:0.5b")
        self.conversation_history = []
        self.max_history = 20
        self._device_context = ""

    # ── connectivity ───────────────────────────────────────────
    def is_available(self) -> bool:
        try:
            return requests.get(f"{self.host}/api/tags", timeout=3).status_code == 200
        except Exception:
            return False

    def list_models(self) -> list:
        try:
            r = requests.get(f"{self.host}/api/tags", timeout=5)
            if r.status_code == 200:
                return [m["name"] for m in r.json().get("models", [])]
        except Exception:
            pass
        return []

    def set_model(self, name):
        self.default_model = name

    def update_device_context(self, devices_by_room):
        """Inject current device list into system prompt."""
        lines = ["", "CURRENT DEVICES:"]
        for room_id, room in devices_by_room.items():
            if not room["devices"]:
                continue
            lines.append(f"  {room['info']['name']}:")
            for d in room["devices"]:
                state = "ON" if d["state"] else "OFF"
                dim = f" ({d['intensity']}%)" if d.get("dimmable") else ""
                lines.append(f"    - {d['name']} [{d['type']}] — {state}{dim}")
        self._device_context = "\n".join(lines)

    def _system_prompt(self):
        now = datetime.now().strftime("%A, %d %B %Y, %I:%M %p")
        return f"{BASE_PROMPT}\nCurrent date and time: {now}\n{self._device_context}"

    # ── chat ──────────────────────────────────────────────────
    def _pick_model(self):
        """The configured model, or any installed one if it was never pulled."""
        installed = self.list_models()
        if not installed or self.default_model in installed:
            return self.default_model
        for name in (self.fast_model, *installed):
            if name in installed:
                print(f"[LLM] '{self.default_model}' is not installed — using '{name}'")
                self.default_model = name
                return name

    def warm_up(self):
        """Load the model into memory so the first question is not slow."""
        try:
            requests.post(f"{self.host}/api/generate", timeout=300,
                          json={"model": self._pick_model(), "keep_alive": KEEP_ALIVE})
        except requests.RequestException:
            pass

    def stream(self, user_message: str) -> Generator:
        """Yield the reply token by token. Raises LLMError."""
        history = self.conversation_history
        payload = {
            "model": self._pick_model(),
            "messages": [{"role": "system", "content": self._system_prompt()}, *history,
                         {"role": "user", "content": user_message}],
            "stream": True,
            "think": False,
            "keep_alive": KEEP_ALIVE,
            "options": {"temperature": 0.2, "num_predict": 300},
        }
        full = ""
        try:
            with requests.post(f"{self.host}/api/chat", json=payload, stream=True,
                               timeout=(5, 180)) as r:
                if r.status_code != 200:
                    raise LLMError(f"The language model returned an error: {r.text[:150]}")
                for line in r.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise LLMError(f"The language model returned an error: {data['error'][:150]}")
                    tok = data.get("message", {}).get("content", "")
                    if tok:
                        full += tok
                        yield tok
                    if data.get("done"):
                        break
        except requests.exceptions.ConnectionError:
            raise LLMError("I can't reach the local language model. Please start Ollama.") from None
        except requests.exceptions.Timeout:
            raise LLMError("The language model took too long to answer.") from None
        finally:
            if full:
                history += [{"role": "user", "content": user_message},
                            {"role": "assistant", "content": full}]
                del history[:-self.max_history]

    def chat(self, user_message: str) -> str:
        return "".join(self.stream(user_message))

    # ── vision ────────────────────────────────────────────────
    def analyze_image(self, image_base64: str, prompt: str = "Describe what you see.") -> str:
        payload = {
            "model": self.vision_model,
            "messages": [{"role": "user", "content": prompt, "images": [image_base64]}],
            "system": VISION_SYSTEM_PROMPT,
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 220},
        }
        try:
            r = requests.post(f"{self.host}/api/chat", json=payload, timeout=180)
            r.raise_for_status()
            return r.json()["message"]["content"]
        except Exception as e:
            return f"Vision analysis failed: {e}. (Pull the model: `ollama pull llava:7b`)"

    def quick_query(self, prompt: str) -> str:
        payload = {
            "model": self.fast_model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 100},
        }
        try:
            r = requests.post(f"{self.host}/api/generate", json=payload, timeout=30)
            r.raise_for_status()
            return r.json()["response"]
        except Exception:
            return ""

    def clear_history(self):
        self.conversation_history = []
