def test_on_off_toggle(gpio):
    assert gpio.set_device("living_room_light", True)["state"] is True
    assert gpio.set_device("living_room_light", False)["state"] is False
    assert gpio.toggle_device("bedroom_light")["state"] is True
    assert not gpio.set_device("nope", True)["success"]


def test_resolve_name(gpio):
    assert gpio.resolve_device_by_name("living room") == "living_room_light"
    assert "living_room_light" in gpio.get_all_states()
