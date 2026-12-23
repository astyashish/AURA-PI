import pytest

from core.command_router import CommandRouter, normalize


def on(gpio):
    return {k for k, d in gpio.devices.items() if d["state"]}


@pytest.mark.parametrize("text,expected", [
    ("Turn on the bedroom light.", {"bedroom_light"}),          # not the bedroom fan
    ("turn the bedroom light on please", {"bedroom_light"}),
    ("Hey Aura, can you switch on the ceiling fan?", {"ceiling_fan"}),
    ("turn on the bedroom light and the kitchen light", {"bedroom_light", "kitchen_light"}),
    ("turn on the bedroom", {"bedroom_light", "bedroom_fan"}),
    ("turn on the bedroom lights", {"bedroom_light"}),
    ("turn on all fans", {"ceiling_fan", "bedroom_fan"}),
    ("dim the kitchen light to forty five percent", {"kitchen_light"}),
    ("toggle vv", {"vv"}),
    ("turn on room a", {"vv"}),
])
def test_commands(gpio, text, expected):
    assert CommandRouter(gpio).handle_user_text(text) is not None
    assert on(gpio) == expected


def test_everything_and_mixed(gpio):
    r = CommandRouter(gpio)
    r.handle_user_text("turn on everything")
    assert on(gpio) == set(gpio.devices)
    r.handle_user_text("turn off all lights")
    assert on(gpio) == {"ceiling_fan", "bedroom_fan"}
    r.handle_user_text("turn on the kitchen light and turn off the ceiling fan")
    assert on(gpio) == {"kitchen_light", "bedroom_fan"}


@pytest.mark.parametrize("text", [
    "don't turn on the bedroom light",
    "what happens if I turn on the bedroom light",
    "tell me a joke about the kitchen light",
    "turn on a movie", "stop", "why is the sky blue", "turn it off",
    "turn on the bedroom light when I get home",
])
def test_not_plain_commands_go_to_the_llm(gpio, text):
    assert CommandRouter(gpio).handle_user_text(text) is None
    assert on(gpio) == set()


def test_questions(gpio):
    r = CommandRouter(gpio)
    assert "Which one?" in r.handle_user_text("turn on the light")["spoken"]
    assert r.handle_user_text("Is the kitchen light on?")["spoken"].startswith("No")
    assert r.handle_user_text("What time is it?")["spoken"].startswith("It's")
    assert r.handle_user_text("what's the time in Tokyo") is None
    r.handle_user_text("turn on the kitchen light")
    assert "Kitchen Light" in r.handle_user_text("which devices are on")["spoken"]
    assert on(gpio) == {"kitchen_light"}


def test_level_zero_is_off(gpio):
    r = CommandRouter(gpio)
    r.handle_user_text("kitchen light 80%")
    assert gpio.devices["kitchen_light"]["intensity"] == 80
    r.handle_user_text("set kitchen light to zero percent")
    assert on(gpio) == set()


def test_normalize():
    assert normalize("Set to twenty-five per cent!") == "set to 25 %"
    assert normalize("one hundred percent") == "100 %"


@pytest.mark.parametrize("said, device, on", [
    ("Turn on the bedroom like.", "bedroom_light", True),
    ("turn of the feeling fan", "ceiling_fan", False),
])
def test_misheard_command_words(gpio, said, device, on):
    result = CommandRouter(gpio).handle_user_text(said)
    assert [(a["device_id"], a["state"]) for a in result["actions_taken"]] == [(device, on)]


@pytest.mark.parametrize("said", ["I like the bedroom", "turn on the dining room light",
                                  "what is the life of a fan"])
def test_similar_words_do_not_switch_anything(gpio, said):
    result = CommandRouter(gpio).handle_user_text(said)
    assert result is None or not result["actions_taken"]
