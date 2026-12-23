import json

import pytest

from core.assistant import Assistant
from core.command_router import CommandRouter
from core.llm_engine import LLMEngine, LLMError


def test_offline_llm_gives_a_speakable_error():
    llm = LLMEngine(host="http://127.0.0.1:9")
    with pytest.raises(LLMError, match="start Ollama"):
        llm.chat("hello")
    assert llm.conversation_history == []


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.asked = reply, []

    def update_device_context(self, _):
        pass

    def stream(self, text):
        self.asked.append(text)
        yield from self.reply


def test_llm_action_block_is_executed(gpio):
    reply = 'SPOKEN: Cosy it is.\nACTION: ' + json.dumps(
        {"action": "set_intensity", "device": "bedroom light", "intensity": 20})
    r = Assistant(FakeLLM(reply), CommandRouter(gpio), gpio).handle("make it cosy where I sleep")
    assert r["spoken"] == "Cosy it is."
    assert gpio.devices["bedroom_light"]["intensity"] == 20


def test_llm_talk_about_devices_changes_nothing(gpio):
    llm = FakeLLM("You can turn on the ceiling fan to cool down.")
    r = Assistant(llm, CommandRouter(gpio), gpio).handle("how do I cool down?")
    assert r["actions"] == [] and not gpio.devices["ceiling_fan"]["state"]


def test_failed_action_is_not_confirmed(gpio):
    r = CommandRouter(gpio).parse_and_execute(
        'SPOKEN: Heater on!\nACTION: {"action":"gpio_control","device":"zzz","state":true}')
    assert "couldn't" in r["spoken"]


def test_clear_commands_do_not_need_the_llm(gpio):
    llm = FakeLLM("")
    Assistant(llm, CommandRouter(gpio), gpio).handle("turn on the kitchen light")
    assert llm.asked == [] and gpio.devices["kitchen_light"]["state"]
