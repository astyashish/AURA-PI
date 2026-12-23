"""Assistant — the one path every request takes, typed or spoken."""

import threading

from core.llm_engine import LLMError

VISION_PHRASES = ("what do you see", "look at", "describe what", "analyze image",
                  "what's in front", "camera view")


class Assistant:
    def __init__(self, llm, router, gpio, vision=None, camera=None):
        self.llm = llm
        self.router = router
        self.gpio = gpio
        self.vision = vision
        self.camera = camera
        self._lock = threading.Lock()   # one request at a time: shared history

    def handle(self, text, on_token=None, cancelled=None):
        """Returns {"text", "spoken", "actions", "frame"?}."""
        with self._lock:
            result = self.router.handle_user_text(text)
            if result:
                return {"text": result["spoken"], "spoken": result["spoken"],
                        "actions": result["actions_taken"]}

            if (self.camera and self.camera.enabled
                    and any(p in text.lower() for p in VISION_PHRASES)):
                desc = self.vision.describe_scene(text).get("description") or "Camera unavailable."
                return {"text": desc, "spoken": desc, "actions": [],
                        "frame": self.camera.get_preview_frame()}

            self.llm.update_device_context(self.gpio.get_devices_by_room())
            full = ""
            try:
                for token in self.llm.stream(text):
                    if cancelled and cancelled():
                        return {"text": "", "spoken": "", "actions": []}
                    full += token
                    if on_token:
                        on_token(token)
            except LLMError as e:
                print(f"[LLM] {e}")
                return {"text": str(e), "spoken": str(e), "actions": [], "error": True}

            parsed = self.router.parse_and_execute(full)
            return {"text": parsed["spoken"], "spoken": parsed["spoken"],
                    "actions": parsed["actions_taken"]}
