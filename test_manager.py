"""Isolated tests: pure calculation, draft UI and async publication contracts.

HA adapters are deliberately stubbed; these tests never connect to HA or actuate
equipment. Actual HA template rendering and live-state replay are checked separately.
"""
import asyncio
import importlib
import json
import math
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from enum import Enum
from unittest.mock import AsyncMock

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "custom_components"))


def module(name, **values):
    m = ModuleType(name)
    m.__dict__.update(values)
    sys.modules[name] = m
    return m


class Coordinator:
    def __init__(self, hass, logger, **kwargs):
        self.hass, self.kwargs, self.data = hass, kwargs, None
    async def async_refresh(self):
        self.data = await self._async_update_data()
    async def async_request_refresh(self):
        await self.async_refresh()
    async def async_shutdown(self):
        pass


class Selector:
    def __init__(self, config=None):
        self.config = config
    def __call__(self, value):
        return value


class Template:
    def __init__(self, source, hass=None):
        self.source = source
    def ensure_valid(self):
        from jinja2 import Environment
        Environment().parse(self.source)
    def async_render(self, variables, parse_result=True):
        from jinja2.nativetypes import NativeEnvironment
        return NativeEnvironment().from_string(self.source).render(**variables)


class Flow:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__()
    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}
    def async_show_menu(self, **kwargs):
        return {"type": "menu", **kwargs}
    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}
    @property
    def config_entry(self):
        return self._entry


module("homeassistant")
module("homeassistant.core", callback=lambda f: f)
class EntityCategory(Enum):
    DIAGNOSTIC = "diagnostic"
module("homeassistant.const", EntityCategory=EntityCategory)
module("homeassistant.components")
module("homeassistant.components.sensor", SensorEntity=type("SensorEntity", (), {}))
module("homeassistant.components.binary_sensor", BinarySensorEntity=type("BinarySensorEntity", (), {}))
module("homeassistant.helpers")
class CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator
module("homeassistant.helpers.update_coordinator", DataUpdateCoordinator=Coordinator, CoordinatorEntity=CoordinatorEntity)
module("homeassistant.helpers.debounce", Debouncer=lambda *a, **k: k)
module("homeassistant.helpers.template", Template=Template)
def track(hass, entities, fn):
    hass.events.append((entities, fn))
    return lambda: hass.events.remove((entities, fn))
module("homeassistant.helpers.event", async_track_state_change_event=track)
selector = module("homeassistant.helpers.selector")
for name in ("Entity", "Number", "Select", "Boolean", "Text", "Template"):
    setattr(selector, name+"Selector", Selector)
    setattr(selector, name+"SelectorConfig", lambda **kwargs: kwargs)
module("homeassistant.config_entries", ConfigFlow=Flow, OptionsFlow=Flow)
core = importlib.import_module("vtherm_demand_manager")
calc = importlib.import_module("vtherm_demand_manager.calculation")
flowmod = importlib.import_module("vtherm_demand_manager.config_flow")


def room(percent=50, mode="heat", ready=True, temp=20, target=21, **extra):
    if not any(key.startswith("vtherm_over_") for key in extra):
        extra["vtherm_over_climate_valve"] = {
            "underlying_valves": {"number.trv_opening": {"last_sent_opening_value": percent}}
        }
    return NS(state=mode, entity_id=extra.pop("entity_id", "climate.a"), attributes={
        "valve_open_percent": percent, "current_temperature": temp,
        "temperature": target, "is_ready": ready, **extra})


def config(**extra):
    return calc.settings({"rooms": ["climate.a", "climate.b"], **extra})


class LowLoadPauseTests(unittest.TestCase):
    def setUp(self):
        self.policy = core.LowLoadPause()

    def observe(self, seconds, flame, enabled="on", demand=15, deficit=-0.2, opening=22,
                dhw="off", mode="VTherm"):
        result = {
            "valid": True, "percent": demand, "deficit": deficit, "driver": "climate.a",
            "rooms": [{"percent": demand, "deficit": deficit, "valve_opening_command": opening}],
        }
        self.policy.apply(seconds, result, flame=flame, enabled=enabled, dhw=dhw, mode=mode)
        return result

    def short_burn(self):
        self.observe(0, "off")
        self.observe(10, "on")
        self.observe(80, "off")
        return self.observe(84, "off")

    def test_preserves_first_call_and_pauses_low_load_after_short_burn(self):
        self.assertEqual(self.observe(0, "off")["percent"], 15)
        self.assertEqual(self.short_burn()["percent"], 0)
        self.assertEqual(self.observe(650, "off", enabled="off")["percent"], 0)
        self.assertEqual(self.observe(680, "off", enabled="off")["percent"], 15)

    def test_comfort_demand_and_opening_cancel_the_pause(self):
        for changed in ({"deficit": 0.5}, {"demand": 21}, {"opening": 31}):
            with self.subTest(changed=changed):
                self.policy = core.LowLoadPause()
                self.assertEqual(self.short_burn()["percent"], 0)
                self.assertGreater(self.observe(100, "off", enabled="off", **changed)["percent"], 0)
                self.assertEqual(self.observe(101, "off", enabled="off")["percent"], 15)

    def test_no_pause_during_dhw_or_unknown_telemetry(self):
        for changed in ({"dhw": "on"}, {"enabled": "unavailable"}, {"mode": "Auto"}):
            with self.subTest(changed=changed):
                self.policy = core.LowLoadPause()
                self.assertEqual(self.short_burn()["percent"], 0)
                self.assertEqual(self.observe(100, "off", **changed)["percent"], 15)

    def test_no_pause_after_long_burn_or_disabled_heat(self):
        for enabled, stop in (("on", 130), ("off", 60)):
            with self.subTest(enabled=enabled, stop=stop):
                self.policy = core.LowLoadPause()
                self.observe(0, "off")
                self.observe(10, "on")
                self.observe(stop, "off", enabled=enabled)
                self.assertEqual(self.observe(stop + 5, "off", enabled=enabled)["percent"], 15)

    def test_flame_flicker_does_not_end_the_burn(self):
        self.observe(0, "off")
        self.observe(10, "on")
        self.observe(60, "off")
        self.observe(61, "on")
        self.observe(70, "off")
        self.assertEqual(self.observe(74, "off")["percent"], 0)


class CalculationTests(unittest.TestCase):
    def test_closed_sonoff_keeps_raw_request_out_of_demand(self):
        closed = room(19, vtherm_over_climate_valve={
            "underlying_valves": {"number.trv_opening": {
                "percent_open": 19, "last_sent_opening_value": 0,
            }},
        })
        result = calc.calculate({"climate.a": closed, "climate.b": room(0)}, config())
        self.assertTrue(result["valid"])
        self.assertEqual((result["percent"], result["driver"]), (0, None))
        self.assertEqual(result["rooms"][0]["requested_percent"], 19)
        self.assertEqual(result["rooms"][0]["valve_opening_command"], 0)
        self.assertEqual(result["rooms"][0]["reason"], "Valves commanded closed")

    def test_shelly_uses_either_final_command_and_preserves_demand_scale(self):
        valves = [{"command_percent": 0, "last_sent_opening_value": 31}, {"command_percent": 0}]
        shelly = room(24, vtherm_over_valve={"underlying_valves": valves})
        states = {"climate.a": shelly, "climate.b": room(8)}
        result = calc.calculate(states, config())
        self.assertEqual((result["percent"], result["driver"]), (8, "climate.b"))
        valves[1]["command_percent"] = 2
        result = calc.calculate(states, config())
        self.assertEqual((result["percent"], result["driver"]), (24, "climate.a"))
        valves[1]["command_percent"] = 0
        self.assertEqual(calc.calculate(states, config(calculation="sum"))["percent"], 8)

    def test_missing_commands_do_not_contribute_or_block_other_rooms(self):
        missing = room(90, vtherm_over_climate_valve={"underlying_valves": {
            "number.a": {"last_sent_opening_value": "unavailable"},
            "number.b": {"last_sent_opening_value": True},
            "number.c": {"last_sent_opening_value": 101},
        }})
        result = calc.calculate({"climate.a": missing, "climate.b": room(8)}, config())
        self.assertTrue(result["valid"])
        self.assertEqual(result["percent"], 8)
        self.assertEqual(result["rooms"][0]["reason"], "Valve command unavailable")

    def test_existing_highest_semantics(self):
        r = calc.calculate({"climate.a": room(20), "climate.b": room(70)}, config())
        self.assertTrue(r["valid"])
        self.assertEqual((r["percent"], r["deficit"], r["driver"]), (70, 1, "climate.b"))

    def test_all_formulas_and_weights(self):
        states = {"climate.a": room(20), "climate.b": room(80)}
        expected = {"highest": 80, "average": 50, "weighted_average": 40,
                    "weighted_highest": 80, "sum": 100}
        for method, value in expected.items():
            with self.subTest(method=method):
                r = calc.calculate(states, config(calculation=method, weights={"climate.a": 2}))
                self.assertAlmostEqual(r["percent"], value)

    def test_weighted_and_sum_cap(self):
        s = {"climate.a": room(90), "climate.b": room(90)}
        for method in ("sum", "weighted_highest"):
            self.assertEqual(calc.calculate(s, config(calculation=method, weights={"climate.a": 10}))["percent"], 100)

    def test_average_denominator_explicit(self):
        s = {"climate.a": room(80), "climate.b": room(0, "off")}
        self.assertEqual(calc.calculate(s, config(calculation="average"))["percent"], 40)
        self.assertEqual(calc.calculate(s, config(calculation="average", average_active_only=True))["percent"], 80)

    def test_off_zero_never_manufactures_heat(self):
        for mode in ("off", "sleep", "heat"):
            s = {"climate.a": room(0, mode), "climate.b": room(0, mode)}
            c = config(calculation="custom", minimum_output=60, offset=100)
            r = calc.calculate(s, c, lambda *args: self.fail("Zero inputs must bypass template"))
            self.assertEqual(r["percent"], 0)
            self.assertTrue(r["valid"])

    def test_invalid_inputs_and_policy(self):
        variants = [None, room(mode="unavailable"), room(float("nan")), room(True),
                    room(101), room(ready=False), room(temp=None), room(temp=-100), room(mode="dry")]
        for invalid in variants:
            s = {"climate.a": room(70), "climate.b": invalid}
            with self.subTest(invalid=invalid):
                r = calc.calculate(s, config())
                self.assertFalse(r["valid"])
                self.assertEqual(r["percent"], 0)
                self.assertEqual(r["excluded_rooms"], ["climate.b"])
                r = calc.calculate(s, config(unavailable_policy="ignore"))
                self.assertTrue(r["valid"])
                self.assertEqual(r["percent"], 70)
                self.assertIn("Ignoring", r["reason"])
        self.assertFalse(calc.calculate({}, config(unavailable_policy="ignore"))["valid"])

    def test_automatic_mode_without_confirmed_heating_keeps_other_rooms_running(self):
        for mode in ("auto", "heat_cool"):
            for action in (None, "idle", "cooling", "off", "unknown"):
                with self.subTest(mode=mode, action=action):
                    states = {
                        "climate.a": room(35),
                        "climate.b": room(90, mode=mode, hvac_action=action),
                    }
                    result = calc.calculate(states, config())
                    self.assertTrue(result["valid"])
                    self.assertEqual(result["percent"], 35)
                    self.assertEqual(result["excluded_rooms"], [])
                    self.assertEqual(result["rooms"][1]["percent"], 0)

    def test_automatic_heating_keeps_valve_checks_and_uses_heating_setpoint(self):
        for mode in ("auto", "heat_cool"):
            with self.subTest(mode=mode):
                states = {
                    "climate.a": room(35),
                    "climate.b": room(65, mode=mode, hvac_action="heating", temp=20,
                                      target=None, target_temp_low=22, target_temp_high=26),
                }
                result = calc.calculate(states, config())
                self.assertTrue(result["valid"])
                self.assertEqual((result["percent"], result["deficit"]), (65, 2))
                states["climate.b"].attributes["vtherm_over_climate_valve"]["underlying_valves"][
                    "number.trv_opening"
                ]["last_sent_opening_value"] = 0
                self.assertEqual(calc.calculate(states, config())["percent"], 35)

        states["climate.b"] = room(65, mode="auto", hvac_action="heating", target=21)
        self.assertEqual(calc.calculate(states, config())["deficit"], 1)
        states["climate.b"] = room(65, mode="auto", hvac_action="heating", ready=False)
        self.assertFalse(calc.calculate(states, config())["valid"])

    def test_gain_floor_ceiling_and_threshold(self):
        s = {"climate.a": room(20), "climate.b": room(0)}
        self.assertEqual(calc.calculate(s, config(gain=2, offset=5))["percent"], 45)
        self.assertEqual(calc.calculate(s, config(minimum_output=30))["percent"], 30)
        self.assertEqual(calc.calculate(s, config(gain=3, maximum_output=40))["percent"], 40)
        self.assertEqual(calc.calculate(s, config(activation_threshold=20))["percent"], 0)
        self.assertEqual(calc.calculate(s, config(gain=0, minimum_output=50))["percent"], 0)
        self.assertEqual(calc.calculate(s, config(offset=-25))["percent"], 0)

    def test_custom_template_and_invalid_returns(self):
        s = {"climate.a": room(20), "climate.b": room(80)}
        r = calc.calculate(s, config(calculation="custom"), lambda src, ctx: ctx["average"])
        self.assertEqual(r["percent"], 50)
        for bad in (True, None, "oops", float("inf"), -1, 101):
            r = calc.calculate(s, config(calculation="custom"), lambda src, ctx: bad)
            self.assertFalse(r["valid"])
            self.assertEqual(r["percent"], 0)
        def broken(*args):
            raise ValueError("template broken")
        self.assertFalse(calc.calculate(s, config(calculation="custom"), broken)["valid"])

    def test_configuration_and_option_precedence(self):
        for bad in ({"rooms": []}, {"minimum_output": 90, "maximum_output": 50}, {"gain": True},
                    {"gain": math.nan}, {"weights": {"climate.a": 0}}, {"heartbeat_seconds": 90},
                    {"calculation": "wat"}, {"panel_service": "switch.turn_on"}):
            self.assertFalse(calc.calculate({}, config(**bad))["valid"])
        c = calc.settings({"rooms": ["climate.old"], "output_enabled": False},
                          {"rooms": ["climate.a", "climate.b"], "output_enabled": True})
        self.assertEqual(c["rooms"], ["climate.a", "climate.b"])
        self.assertTrue(c["output_enabled"])

    def test_new_room_not_silently_added_and_selected_missing_not_removed(self):
        c = config()
        r = calc.calculate({"climate.a": room(10), "climate.b": room(0), "climate.new": room(100)}, c)
        self.assertEqual(r["percent"], 10)
        self.assertEqual(r["selected_rooms"], c["rooms"])
        self.assertFalse(calc.calculate({"climate.a": room(10)}, c)["valid"])

    def test_deficit_driver_or_largest(self):
        s = {"climate.a": room(80, target=20.1), "climate.b": room(20, target=23)}
        self.assertAlmostEqual(calc.calculate(s, config())["deficit"], .1)
        self.assertEqual(calc.calculate(s, config(deficit_mode="largest"))["deficit"], 3)


class States(dict):
    def async_all(self, domain):
        return list(self.values())


def hass_and_entry():
    calls = []
    async def send(domain, action, data, blocking):
        calls.append(dict(data))
    states = States({"climate.a": room(20, friendly_name="A VT"),
                     "climate.b": room(80, friendly_name="B VT", entity_id="climate.b")})
    hass = NS(states=states, events=[], data={},
              services=NS(has_service=lambda *a: True, async_call=send),
              async_create_task=asyncio.create_task)
    entry = NS(data={"rooms": ["climate.old"]}, options=config(output_enabled=True), entry_id="test")
    return hass, entry, calls


class RuntimeAndFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_entity_categories_and_unique_ids(self):
        sensors = importlib.import_module("vtherm_demand_manager.sensor")
        valid = importlib.import_module("vtherm_demand_manager.binary_sensor")
        hass, entry, calls = hass_and_entry()
        coordinator = core.DemandCoordinator(hass, entry)
        await coordinator.async_refresh()
        for field in ("base_percent", "output_status"):
            entity = sensors.DemandSensor(coordinator, entry, field)
            self.assertIsInstance(entity._attr_entity_category, EntityCategory)
            self.assertEqual(entity._attr_unique_id, f"test_{field}")
            self.assertIsNotNone(entity.native_value)
        self.assertEqual(valid.DemandValid(coordinator, entry)._attr_unique_id, "test_valid")
    async def test_event_driven_update_and_shutdown(self):
        hass, entry, calls = hass_and_entry()
        c = core.DemandCoordinator(hass, entry)
        await c.async_refresh()
        self.assertEqual(calls[-1]["demand_percent"], 80)
        self.assertEqual(c.kwargs["request_refresh_debouncer"]["cooldown"], .1)
        c.start_listening()
        hass.states["climate.b"] = room(0, "off")
        hass.events[0][1](None)
        await asyncio.sleep(.01)
        self.assertEqual(calls[-1]["demand_percent"], 20)
        hass.states["climate.a"] = room(19, vtherm_over_climate_valve={
            "underlying_valves": {"number.trv_opening": {"last_sent_opening_value": 0}},
        })
        hass.events[0][1](None)
        await asyncio.sleep(.01)
        self.assertEqual(calls[-1], {"valid": True, "demand_percent": 0, "room_deficit": 0})
        await c.async_shutdown()
        count = len(calls)
        await c.async_refresh()
        self.assertEqual(len(calls), count)
        self.assertEqual(hass.events, [])

    async def test_preview_never_publishes(self):
        hass, entry, calls = hass_and_entry()
        r = core.preview(hass, config(calculation="custom", custom_template="{{ average }}"))
        self.assertEqual(r["percent"], 50)
        self.assertEqual(calls, [])

    async def test_failed_action_not_reported_as_good(self):
        hass, entry, calls = hass_and_entry()
        hass.services.async_call = AsyncMock(side_effect=TimeoutError("offline"))
        c = core.DemandCoordinator(hass, entry)
        await c.async_refresh()
        self.assertFalse(c.data["valid"])
        self.assertEqual(c.data["percent"], 0)
        self.assertEqual(c.data["output_status"], "failed")

    async def test_invalid_input_withdraws_and_disabled_does_not_send(self):
        hass, entry, calls = hass_and_entry()
        hass.states.pop("climate.b")
        c = core.DemandCoordinator(hass, entry)
        await c.async_refresh()
        self.assertEqual(calls[-1], {"valid": False, "demand_percent": 0, "room_deficit": 0})
        c.settings["output_enabled"] = False
        await c.async_refresh()
        self.assertEqual(len(calls), 1)

    async def test_inflight_old_send_finishes_before_shutdown_returns(self):
        hass, entry, calls = hass_and_entry()
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow(*args, **kwargs):
            entered.set()
            await release.wait()
        hass.services.async_call = slow
        c = core.DemandCoordinator(hass, entry)
        update = asyncio.create_task(c.async_refresh())
        await entered.wait()
        shutdown = asyncio.create_task(c.async_shutdown())
        await asyncio.sleep(0)
        self.assertFalse(shutdown.done())
        release.set()
        await asyncio.gather(update, shutdown)

    async def test_room_save_preserves_newer_options_and_requires_removal_confirmation(self):
        hass, entry, calls = hass_and_entry()
        flow = flowmod.DemandManagerOptionsFlow()
        flow.hass, flow._entry = hass, entry
        await flow.async_step_init()
        self.assertEqual(flow._draft["rooms"], ["climate.a", "climate.b"])
        await flow.async_step_rooms({"rooms": ["climate.a"]})
        self.assertEqual(entry.options["rooms"], ["climate.a", "climate.b"])
        r = await flow.async_step_preview({"save": True, "confirm_removed": False})
        self.assertIn("confirm_removal", r["errors"].values())
        r = await flow.async_step_preview({"save": True, "confirm_removed": True})
        self.assertEqual(r["type"], "create_entry")
        self.assertEqual(r["data"]["rooms"], ["climate.a"])
        self.assertEqual(calls, [])

    async def test_cancel_and_concurrent_settings_save(self):
        hass, entry, calls = hass_and_entry()
        flow = flowmod.DemandManagerOptionsFlow()
        flow.hass, flow._entry = hass, entry
        await flow.async_step_init()
        await flow.async_step_output({"gain": 2})
        self.assertEqual(entry.options["gain"], 1)
        entry.options = {**entry.options, "offset": 10}
        r = await flow.async_step_preview({"save": True})
        self.assertIn("settings_changed", r["errors"].values())

    async def test_all_forms_and_preview(self):
        hass, entry, calls = hass_and_entry()
        f = flowmod.DemandManagerOptionsFlow()
        f.hass, f._entry = hass, entry
        for step in ("init", "rooms", "calculation", "weights", "output", "boiler_signals", "preview"):
            r = await getattr(f, "async_step_"+step)()
            self.assertIn(r["type"], ("menu", "form"))
        self.assertEqual(calls, [])

    async def test_boiler_mappings_are_optional_and_pause_requires_explicit_enable(self):
        hass, entry, calls = hass_and_entry()
        flow = flowmod.DemandManagerOptionsFlow()
        flow.hass, flow._entry = hass, entry
        partial = {"low_load_pause_enabled": True, "boiler_flame": "binary_sensor.flame"}
        rejected = await flow.async_step_boiler_signals(partial)
        self.assertEqual(rejected["errors"]["base"], "invalid_settings")
        complete = {
            **partial, "low_load_pause_enabled": False, "boiler_heat_enabled": "binary_sensor.enabled",
            "boiler_dhw_valve": "binary_sensor.dhw", "boiler_ch_mode": "select.ch_mode",
        }
        await flow.async_step_boiler_signals(complete)
        self.assertIsNone(core.DemandCoordinator(hass, NS(data={}, options=flow._draft))._low_load_pause)
        await flow.async_step_boiler_signals({**complete, "low_load_pause_enabled": True})
        self.assertIsNotNone(core.DemandCoordinator(hass, NS(data={}, options=flow._draft))._low_load_pause)
        await flow.async_step_boiler_signals({"low_load_pause_enabled": False})
        self.assertEqual(flow._draft["boiler_signals"], {})
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
