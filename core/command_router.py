"""
Command Router — turns words into device actions.

handle_user_text()   understands clear commands and status questions directly from
                     what the user said. Instant, and does not depend on the LLM.
parse_and_execute()  runs the ACTION blocks in an LLM reply.
"""

import json
import re
from datetime import datetime

from hardware.gpio_controller import GPIOController

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: (i + 2) * 10 for i, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split())}

# Words that add nothing to a command. Anything else that is left over means the
# sentence is more than a plain command, so it goes to the LLM instead.
_FILLER = set(
    "please the a an my our can could would will you hey hi ok okay aura now just then "
    "for me to at in of it its and also all every everything turn switch power put set "
    "make change adjust shut kill down up device devices room brightness intensity speed "
    "level % i want need lets".split())
_ON = {"on", "start", "enable", "activate"}
_OFF = {"off", "stop", "disable", "deactivate", "shut", "kill"}
_LEVELS = {"half": 50, "full": 100, "max": 100, "maximum": 100, "minimum": 10,
           "dim": 30, "brighten": 100}
_TYPES = {"light": "light", "lights": "light", "lamps": "light", "fan": "fan",
          "fans": "fan", "relay": "relay", "relays": "relay",
          "outlet": "outlet", "outlets": "outlet"}


def normalize(text):
    """Lower-case, strip punctuation, "forty five percent" → "45 %"."""
    t = text.lower().replace("’", "'").replace("'", "")
    t = re.sub(r"(\d+)\s*%", r"\1 % ", t)
    t = re.sub(r"\bper\s?cent\b", "%", t)
    t = re.sub(r"[^\w\s%]", " ", t).replace("_", " ")
    out = []
    for w in t.split():
        if w in _UNITS or w in _TENS:
            v = _UNITS.get(w, _TENS.get(w))
            if out and isinstance(out[-1], int) and out[-1] >= 20 and out[-1] % 10 == 0 and 0 < v < 10:
                out[-1] += v
            else:
                out.append(v)
        elif w == "hundred":
            if out and out[-1] == 1:
                out[-1] = 100
            elif out and out[-1] == "a":
                out[-1] = 100
            else:
                out.append(100)
        else:
            out.append(w)
    return " ".join(str(w) for w in out)


# What speech recognition writes for our command words, mostly with an accent or a noisy
# mic. Only applied to sentences that start like a command: "I like the bedroom" is safe.
_SOUNDS_LIKE = {"like": "light", "life": "light", "lite": "light", "line": "light",
                "lied": "light", "likes": "lights", "lines": "lights", "lies": "lights",
                "feeling": "ceiling", "sealing": "ceiling", "van": "fan"}
_COMMAND = re.compile(r"^(?:(?:please|can|could|will|would|you|hey|aura) )*"
                      r"(?:turn|switch|dim|brighten|set|toggle) ")


def _repair(t):
    if not _COMMAND.match(t):
        return t
    t = re.sub(r"\b(turn|switch) of\b", r"\1 off", t)
    return " ".join(_SOUNDS_LIKE.get(w, w) for w in t.split())


def _truthy(v):
    return v.strip().lower() in ("true", "on", "1", "yes") if isinstance(v, str) else bool(v)


class CommandRouter:
    def __init__(self, gpio: GPIOController):
        self.gpio = gpio

    # ── direct understanding of the user's words ───────────────
    def handle_user_text(self, text):
        """Returns {"spoken", "actions_taken"} or None if the LLM should answer."""
        t = normalize(text)
        spoken = self._answer(t)
        if spoken:
            return {"spoken": spoken, "actions_taken": []}

        plan = self._plan(text)
        if plan is None:
            return None
        if isinstance(plan, str):
            return {"spoken": plan, "actions_taken": []}
        done = [self._execute(a) for a in plan]
        return {"spoken": self._confirm(plan, done), "actions_taken": done}

    def _vocabulary(self):
        """phrase → ("device"|"room", id); real names win over aliases."""
        words = {}
        for did, d in self.gpio.devices.items():
            words.setdefault(normalize(d["name"]), ("device", did))
        for did, d in self.gpio.devices.items():
            for a in d.get("aliases", []):
                words.setdefault(normalize(a), ("device", did))
        for r in self.gpio.rooms:
            name = normalize(r["name"])
            # A room called "A" must not match the word "a"
            words.setdefault(name if len(name) > 2 else f"room {name}", ("room", r["id"]))
        words.pop("", None)
        return words

    def _find_targets(self, t):
        """Longest-first whole-word matches; returns (devices, rooms, rest of text)."""
        devices, rooms = [], []
        vocab = self._vocabulary()
        for phrase in sorted(vocab, key=len, reverse=True):
            t, n = re.subn(rf"(?<!\w){re.escape(phrase)}(?!\w)", " | ", t)
            if n:
                kind, ident = vocab[phrase]
                (devices if kind == "device" else rooms).append(ident)
        return devices, rooms, t.replace("|", " ")

    def _plan(self, text):
        """List of actions, a clarifying question (str), or None if not a command."""
        actions, verb = [], None
        for clause in re.split(r"[,.;!?]+\s*|\band\b|\bthen\b", text.lower()):
            t = normalize(clause)
            devices, rooms, rest = self._find_targets(t)
            if any(w in _SOUNDS_LIKE or w == "of" for w in rest.split()):
                devices, rooms, rest = self._find_targets(_repair(t))
            words = rest.split()

            types = [_TYPES[w] for w in words if w in _TYPES]
            plural = any(w in _TYPES and w.endswith("s") for w in words)
            everything = any(w in ("all", "every", "everything") for w in words)
            numbers = [int(w) for w in words if w.isdigit()]
            levels = [_LEVELS[w] for w in words if w in _LEVELS]
            known = _FILLER | _ON | _OFF | set(_LEVELS) | set(_TYPES) | {"toggle"}
            if any(w not in known and not w.isdigit() for w in words) or len(numbers) > 1:
                return None

            on = any(w in _ON for w in words)
            off = any(w in _OFF for w in words)
            if numbers or levels:
                verb = ("level", max(0, min(100, (numbers or levels)[0])))
            elif "toggle" in words:
                verb = ("toggle", None)
            elif off and not on:
                verb = ("off", None)
            elif on and not off:
                verb = ("on", None)
            elif on and off:
                return None

            has_target = devices or rooms or types or everything
            if not has_target:
                if on or off or numbers or levels or "toggle" in words:
                    return None         # "stop", "turn it off": needs context
                continue                # "please", "hey aura"
            if verb is None:
                return None             # a device was mentioned, but no command

            if not devices:
                pool = [i for r in rooms for i in self.gpio.devices_in_room(r)] \
                    if rooms else list(self.gpio.devices)
                if types:
                    pool = [i for i in pool if self.gpio.devices[i]["type"] in types]
                if not pool:
                    return "I don't have a device like that there."
                if types and not (plural or everything or rooms) and len(pool) > 1:
                    names = [self.gpio.devices[i]["name"] for i in pool]
                    return f"Which one? I have {', '.join(names[:-1])} and {names[-1]}."
                devices = pool
            for did in devices:
                kind, value = verb
                if kind == "level" and value == 0:
                    kind = "off"
                if kind == "level" and self.gpio.devices[did].get("dimmable"):
                    actions.append({"action": "set_intensity", "device": did, "intensity": value})
                elif kind == "toggle":
                    actions.append({"action": "toggle", "device": did})
                else:
                    actions.append({"action": "gpio_control", "device": did, "state": kind != "off"})
        return actions or None

    def _confirm(self, plan, done):
        failed = [r for r in done if not r.get("success")]
        if failed:
            return f"Sorry, that failed: {failed[0].get('error', 'unknown error')}."
        parts, groups = [], {}
        for r, a in zip(done, plan):
            state = f"set to {r['intensity']} percent" if a["action"] == "set_intensity" \
                else ("on" if r["state"] else "off")
            groups.setdefault(state, []).append(r["name"])
        for state, names in groups.items():
            if len(names) == 1:
                parts.append(f"{names[0]} is now {state}.")
            elif len(names) == 2:
                parts.append(f"{names[0]} and {names[1]} are now {state}.")
            else:
                parts.append(f"{len(names)} devices are now {state}.")
        return " ".join(parts)

    # ── questions that need no LLM ─────────────────────────────
    def _answer(self, t):
        t = re.sub(r"^(?:(?:hey|hi|ok|okay|aura|please|can you|could you|tell me) )+", "", t)
        now = datetime.now()
        if re.fullmatch(r"(whats|what is) the (current )?time( now)?|"
                        r"what time is it( now| right now)?|the time|time", t):
            return "It's " + now.strftime("%I:%M %p").lstrip("0") + "."
        if re.fullmatch(r"(whats|what is) (the |todays )?(date|day)( today| is it)?|"
                        r"what (day|date) is (it|today)( today)?|the date", t):
            return f"Today is {now:%A}, {now:%B} {now.day}, {now.year}."
        if re.fullmatch(r"(whats|what is|which|what) (devices? |lights? )?(is|are)? ?"
                        r"(turned |switched )?on( now| right now)?|"
                        r"((whats|what is) )?(the )?(system|device|devices) status", t):
            on = [d["name"] for d in self.gpio.devices.values() if d["state"]]
            return f"These are on: {', '.join(on)}." if on else "Everything is off."
        m = re.fullmatch(r"(?:is|are) (.+?) (?:turned |switched )?(on|off)( now| right now)?", t)
        if m:
            devices, _, rest = self._find_targets(m[1])
            if len(devices) == 1 and not set(rest.split()) - {"the", "my"}:
                d = self.gpio.devices[devices[0]]
                state = "on" if d["state"] else "off"
                return f"{'Yes' if state == m[2] else 'No'}, {d['name']} is {state}."
        return None

    # ── LLM replies ────────────────────────────────────────────
    def parse_and_execute(self, llm_response: str) -> dict:
        actions_taken = []
        for match in re.finditer(r"ACTION:\s*(\{.*?\})", llm_response, re.DOTALL | re.IGNORECASE):
            try:
                action = json.loads(match.group(1))
            except json.JSONDecodeError:
                actions_taken.append({"success": False, "error": "I did not understand that action"})
                continue
            actions_taken.append(self._execute(action))

        spoken = re.sub(r"ACTION:\s*(\{.*?\}|.*$)", "", llm_response, flags=re.DOTALL | re.IGNORECASE)
        spoken = re.sub(r"SPOKEN:\s*", "", spoken, flags=re.IGNORECASE).strip()
        failed = [a for a in actions_taken if not a.get("success")]
        if failed:      # never confirm something that did not happen
            spoken = f"Sorry, I couldn't do that: {failed[0].get('error', 'unknown error')}."
        elif not spoken:
            spoken = "Done." if actions_taken else "Sorry, I have no answer to that."
        return {"spoken": spoken, "actions_taken": actions_taken, "raw": llm_response}

    # ── action dispatch ────────────────────────────────────────
    def _execute(self, action: dict) -> dict:
        try:
            return self._dispatch(action)
        except (TypeError, ValueError, AttributeError) as e:
            return {"success": False, "error": f"Invalid action: {e}"}

    def _dispatch(self, action):
        a = (action.get("action") or "").lower()

        if a in ("gpio_control", "set_device", "device_set", "gpio_toggle", "toggle",
                 "set_intensity", "dim", "brightness"):
            name = action.get("device") or action.get("device_id") or action.get("name")
            did = self.gpio.resolve_device_by_name(name) if name else None
            if not did:
                return {"success": False, "error": f"Unknown device: {name}"}
            if a in ("gpio_toggle", "toggle"):
                return self.gpio.toggle_device(did)
            if a in ("set_intensity", "dim", "brightness"):
                return self.gpio.set_intensity(did, action.get("intensity", action.get("value", 50)))
            state = _truthy(action.get("state", True))
            if state and "intensity" in action:
                return self.gpio.set_intensity(did, action["intensity"])
            return self.gpio.set_device(did, state)

        if a in ("all_off", "everything_off", "all_on", "everything_on"):
            state = a.endswith("_on")
            for did in list(self.gpio.devices):
                self.gpio.set_device(did, state)
            return {"success": True, "message": f"All devices {'on' if state else 'off'}"}

        if a in ("room_off", "room_on"):
            room = self.gpio.resolve_room(action.get("room", ""))
            if not room:
                return {"success": False, "error": f"Unknown room: {action.get('room')}"}
            state = a == "room_on"
            for did in self.gpio.devices_in_room(room):
                self.gpio.set_device(did, state)
            return {"success": True, "message": f"{room} {'on' if state else 'off'}"}

        return {"success": False, "error": f"Unknown action: {a}"}
