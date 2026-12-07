from tjc_hmi.actions import controls, default_action, explicit_action, step_value
from tjc_hmi.model import Entity, Item, Page, dashboard_number, parse_dashboard
from tjc_hmi.render import render


def test_dashboard_selection_and_natural_sort_keys():
    assert [dashboard_number(s) for s in ("TJC1", "TJC10", "tjc2", "TJC0", "TJC1 test")] == [
        1,
        10,
        2,
        None,
        None,
    ]
    assert dashboard_number("WALL2", "WALL") == 2


def test_nested_sections_views_and_custom_cards_reported():
    config = {
        "views": [
            {
                "path": "home",
                "sections": [
                    {
                        "cards": [
                            {
                                "type": "grid",
                                "cards": [
                                    {"type": "tile", "entity": "light.room"},
                                    {
                                        "type": "entities",
                                        "entities": [
                                            "sensor.temp",
                                            {"entity": "switch.desk", "name": "Desk"},
                                            {"type": "divider"},
                                        ],
                                    },
                                    {
                                        "type": "custom:mushroom-light-card",
                                        "entity": "light.hidden",
                                    },
                                ],
                            }
                        ]
                    }
                ],
            },
            {"title": "Extra", "cards": [{"type": "thermostat", "entity": "climate.house"}]},
        ]
    }
    pages, warnings = parse_dashboard("tjc-1", "TJC1", config)
    assert pages[0].key == "tjc-1/home"
    assert [i.entity_id for i in pages[0].items] == ["light.room", "sensor.temp", "switch.desk"]
    assert pages[1].title == "TJC1 / Extra"
    assert pages[1].items[0].kind == "thermostat"
    assert any("custom:" in w for w in warnings)


def test_visibility_and_malformed_entities_are_not_exposed():
    pages, warnings = parse_dashboard(
        "tjc-1",
        "TJC1",
        {
            "views": [
                {
                    "cards": [
                        {"type": "conditional", "card": {"type": "tile", "entity": "light.secret"}},
                        {"type": "tile", "entity": "light.hidden", "visibility": []},
                        {
                            "type": "entities",
                            "entities": [
                                "bad entity",
                                {"entity": "switch.hidden", "visibility": []},
                            ],
                        },
                    ]
                }
            ]
        },
    )
    assert not pages[0].items
    assert len(warnings) == 4


def test_sensor_tiles_resolve_composed_names_without_displaying_configuration():
    entities = {
        "sensor.room_temperature": Entity(
            "sensor.room_temperature", "22.7", {"friendly_name": "Room temp"}
        ),
        "sensor.room_humidity": Entity(
            "sensor.room_humidity", "52", {"friendly_name": "Room humidity"}
        ),
    }
    pages, warnings = parse_dashboard(
        "console",
        "Console",
        {
            "views": [
                {
                    "cards": [
                        {
                            "type": "entities",
                            "entities": [
                                {"entity": "sensor.room_temperature", "name": [{"type": "entity"}]},
                                {"entity": "sensor.room_humidity", "name": {"type": "entity"}},
                                {
                                    "entity": "sensor.room_temperature",
                                    "name": [
                                        {"type": "area"},
                                        {"type": "text", "text": "Hall"},
                                        {"type": "entity"},
                                    ],
                                },
                                {"entity": "sensor.room_humidity", "name": [{"type": "device"}]},
                                {"entity": "sensor.room_temperature", "name": "Office"},
                            ],
                        }
                    ]
                }
            ]
        },
    )
    assert not warnings
    screen = render(pages, entities)
    for index, label in enumerate(
        ("Room temp", "Room humidity", "Hall Room temp", "Room humidity", "Office")
    ):
        assert any(command.endswith(f'"{label}"') for command in screen.blocks[f"item{index}-base"])


def test_temperature_tiles_badges_and_detail_draw_degree_and_unit():
    entity = Entity("sensor.room_temp", "22.7", {"unit_of_measurement": "°C"})
    item = Item(entity.entity_id)
    pages = [Page("console/main", "Console", (item,), badges=(item,))]
    entities = {entity.entity_id: entity}
    before = render(pages, entities)
    detail = render(pages, entities, detail=entity.entity_id)
    for commands in (
        before.blocks["item0-value"],
        before.blocks["badge0-value"],
        detail.blocks["detail-value"],
    ):
        assert commands[0].startswith("fill ")
        assert commands[1].endswith('"22.7"')
        assert commands[2].startswith("cir ")
        assert commands[3].endswith('"C"')

    entity.state, entity.attributes["unit_of_measurement"] = "-12.3", "°F"
    after = render(pages, entities)
    assert (
        after.changed_commands(before) == after.blocks["badge0-value"] + after.blocks["item0-value"]
    )
    assert after.blocks["badge0-value"][1].endswith('"-12.3"')
    assert after.blocks["badge0-value"][-1].endswith('"F"')

    entity.state = "unknown"
    unknown = render(pages, entities)
    assert unknown.blocks["item0-value"][0].endswith('"unknown"')
    assert len(unknown.blocks["item0-value"]) == 1


def test_actions_use_exact_domains_targets_and_limits():
    assert default_action(Entity("scene.evening", "scening")).service == "turn_on"
    assert default_action(Entity("input_button.doorbell", "2020")).service == "press"
    number = Entity("input_number.level", "9.9", {"min": 0, "max": 10, "step": 0.2})
    assert step_value(number, None, 1) == 10
    assert step_value(Entity("number.n", "nan"), None, 1) is None
    thermostat = Entity(
        "climate.room",
        "heat",
        {"temperature": 22, "target_temp_step": 0.5, "supported_features": 1},
    )
    assert controls(thermostat)[0].data == {"temperature": 21.5}
    assert not controls(
        Entity("climate.room", "heat", {"target_temp_low": 18, "supported_features": 2})
    )
    assert not controls(Entity("cover.door", "closed", {"supported_features": 0}))
    assert [
        a.service for a in controls(Entity("cover.door", "closed", {"supported_features": 11}))
    ] == ["open_cover", "stop_cover", "close_cover"]


def test_stateless_entities_can_be_used_before_first_activation():
    for domain in ("scene", "button", "input_button"):
        entity = Entity(f"{domain}.new", "unknown")
        assert entity.available and entity.value == "Ready"
        page = Page("tjc-1/home", "TJC1", (Item(entity.entity_id),))
        screen = render([page], {entity.entity_id: entity})
        assert screen.regions[0].action.service in {"turn_on", "press"}
        entity.state = "unavailable"
        assert not entity.available
    assert not Entity("sensor.new", "unknown").available


def test_explicit_service_and_confirmation():
    action = explicit_action(
        Item(
            "script.evening",
            tap_action={
                "action": "perform-action",
                "perform_action": "script.turn_on",
                "confirmation": {"text": "Evening?"},
            },
        )
    )
    assert action.domain == "script" and action.service == "turn_on"
    assert action.target == {"entity_id": "script.evening"}
    assert action.confirmation == "Evening?"
    assert explicit_action(Item("light.a", tap_action={"action": "none"})).service == ""


def test_malformed_actions_and_features_do_not_break_rendering():
    pages, warnings = parse_dashboard(
        "tjc-1",
        "TJC1",
        {
            "views": [
                {
                    "cards": [
                        {"type": "tile", "entity": "light.a", "tap_action": "invalid"},
                        {"type": "tile", "entity": "light.b", "tap_action": {"action": []}},
                    ]
                }
            ]
        },
    )
    assert len(pages[0].items) == 1 and warnings
    screen = render(pages, {"light.b": Entity("light.b", "on")})
    assert not screen.regions[0].action.service
    assert not controls(Entity("cover.test", "closed", {"supported_features": "broken"}))


def test_detail_controls_preserve_configured_confirmation():
    entity = Entity("script.goodnight", "off")
    item = Item(
        entity.entity_id,
        tap_action={
            "action": "perform-action",
            "perform_action": "script.turn_on",
            "confirmation": {"text": "Good night?"},
        },
    )
    screen = render(
        [Page("tjc-1/home", "TJC1", (item,))], {entity.entity_id: entity}, detail=entity.entity_id
    )
    action = next(r.action for r in screen.regions if r.event == "action")
    assert action.service == "turn_on" and action.confirmation == "Good night?"


def test_thermostat_dial_on_dashboard_and_in_detail():
    entity = Entity(
        "climate.room",
        "heat",
        {
            "temperature": 70,
            "current_temperature": 71.5,
            "min_temp": 60,
            "max_temp": 70,
            "target_temp_step": 1,
            "hvac_action": "idle",
            "supported_features": 1,
        },
    )
    item = Item(entity.entity_id, name="Heating", kind="thermostat")
    pages = [Page("home/main", "Home", (item, Item("sensor.room")))]
    entities = {entity.entity_id: entity}
    for detail, key in [(None, "item0"), (entity.entity_id, "detail")]:
        screen = render(pages, entities, detail=detail, temperature_unit="°F")
        assert screen.blocks[f"{key}-arc"]
        assert any(command.endswith('"Idle"') for command in screen.blocks[f"{key}-status"])
        for label in ('"71.5"', '"F"'):
            assert any(command.endswith(label) for command in screen.blocks[f"{key}-room"])
        actions = [region.action for region in screen.regions if region.event == "action"]
        assert [(action.label, action.data) for action in actions] == [("-", {"temperature": 69})]
        assert {region.event for region in screen.regions} >= {"back" if detail else "sheet"}

    before = render(pages, entities)
    entity.state = "unavailable"
    after = render(pages, entities)
    delta = after.changed_commands(before)
    assert any(command.endswith('"Unavailable"') for command in delta)
    assert not any(region.event == "action" for region in after.regions)


def test_setpoint_repaints_only_changed_arc_pixels_and_target_readout():
    entity = Entity(
        "climate.room",
        "heat",
        {"temperature": 22, "current_temperature": 22.5, "supported_features": 1},
    )
    pages = [Page("home/main", "Home", (Item(entity.entity_id, kind="thermostat"),))]
    entities = {entity.entity_id: entity}
    for detail, key in [(None, "item0"), (entity.entity_id, "detail")]:
        entity.attributes["temperature"] = 22
        before = render(pages, entities, detail=detail, temperature_unit="°C")
        for step, target in enumerate((22.5, 22, 9.5, 10, 22)):
            entity.attributes["temperature"] = target
            after = render(pages, entities, detail=detail, temperature_unit="°C")
            delta = after.changed_commands(before)
            readout = after.blocks[f"{key}-target"]
            assert delta[-len(readout) :] == readout

            old, new = before.thermostat_arc, after.thermostat_arc
            painted = [row.copy() for row in old.rows]
            for command in delta[: -len(readout)]:
                op, parameters = command.split(" ", 1)
                x, y, width, height, color = map(int, parameters.split(","))
                assert op == "fill" and height == 1
                col, row = x - new.x, y - new.y
                assert all(pixel != color for pixel in painted[row][col : col + width])
                painted[row][col : col + width] = [color] * width
            assert painted == new.rows
            if step < 2:
                assert len(delta) < 70
            before = after


def test_thermostat_range_and_idle_dashboard_show_readings_without_controls():
    entity = Entity("climate.room", "heat_cool", {"target_temp_low": 18, "target_temp_high": 25})
    pages = [Page("home/main", "Home", (Item(entity.entity_id, kind="thermostat"),))]
    screen = render(pages, {entity.entity_id: entity})
    assert any(command.endswith('"18-25"') for command in screen.commands)
    assert not screen.regions
    entity.attributes.update(temperature=22, supported_features=1)
    assert not render(pages, {entity.entity_id: entity}, idle_dashboard=True).regions


def test_pagination_bounds_and_unavailable_hit_regions():
    pages, _ = parse_dashboard(
        "tjc-1",
        "TJC1",
        {
            "views": [
                {"cards": [{"type": "entities", "entities": [f"switch.s{i}" for i in range(9)]}]}
            ]
        },
    )
    entities = {f"switch.s{i}": Entity(f"switch.s{i}", "off") for i in range(8)}
    screen = render(pages, entities, sheet=1)
    ids = {r.entity_id for r in screen.regions if r.entity_id}
    assert ids == {"switch.s6", "switch.s7"}
    assert all(
        0 <= r.x < 480 and 0 <= r.y < 272 and r.x + r.w <= 480 and r.y + r.h <= 272
        for r in screen.regions
    )
    assert all(len(c.encode("ascii")) <= 240 for c in screen.commands)
