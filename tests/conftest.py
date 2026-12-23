import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

ROOMS = [{"id": "living_room", "name": "Living Room"}, {"id": "bedroom", "name": "Bedroom"},
         {"id": "kitchen", "name": "Kitchen"}, {"id": "a", "name": "A"}]


def _dev(did, name, kind, room, pin, *aliases):
    return {"id": did, "name": name, "type": kind, "room": room, "gpio_pin": pin,
            "state": False, "intensity": 100, "dimmable": True, "aliases": list(aliases)}


@pytest.fixture
def gpio(tmp_path):
    """A controller on its own config file, so tests never touch the real one."""
    from hardware.gpio_controller import GPIOController
    cfg = {"rooms": ROOMS, "status_leds": {}, "devices": [
        _dev("living_room_light", "Living Room Light", "light", "living_room", 17, "main light"),
        _dev("bedroom_light", "Bedroom Light", "light", "bedroom", 27, "bed light"),
        _dev("kitchen_light", "Kitchen Light", "light", "kitchen", 19),
        _dev("ceiling_fan", "Ceiling Fan", "fan", "living_room", 6, "fan"),
        _dev("bedroom_fan", "Bedroom Fan", "fan", "bedroom", 13),
        _dev("vv", "vv", "light", "a", 26)]}
    path = tmp_path / "gpio.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return GPIOController(str(path))
