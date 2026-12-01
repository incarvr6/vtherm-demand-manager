"""Combine VTherm room requests and publish the existing ESPHome contract."""
import asyncio
import logging
from datetime import timedelta
from time import monotonic
from homeassistant.core import callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.template import Template
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from .const import DOMAIN, PAUSE_SIGNALS
from .calculation import calculate, settings

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["sensor", "binary_sensor"]
LOW_LOAD_DEMAND = 20.0
LOW_LOAD_OPENING = 30.0
COMFORT_OVERRIDE = 0.5
PAUSE_SECONDS = 600


class LowLoadPause:
    """Give a small space-heating load time to build after a short burn."""

    def __init__(self):
        self.last_flame = None
        self.burn_started = None
        self.flame_off_at = None
        self.resume_at = 0

    def apply(self, now, result, *, flame, enabled, dhw, mode):
        if mode != "VTherm" or dhw != "off" or flame not in ("on", "off") or enabled not in ("on", "off"):
            self.last_flame = self.burn_started = self.flame_off_at = None
            self.resume_at = 0
            return

        active = [room for room in result["rooms"] if room["percent"] > 0]
        low_load = (
            result["valid"]
            and 0 < result["percent"] <= LOW_LOAD_DEMAND
            and sum(room.get("valve_opening_command") or 0 for room in active) <= LOW_LOAD_OPENING
            and all(room["deficit"] < COMFORT_OVERRIDE for room in active)
        )
        if not low_load:
            self.resume_at = 0

        if flame == "on":
            if enabled != "on":
                self.burn_started = None
            elif self.last_flame == "off" and (self.flame_off_at is None or now - self.flame_off_at >= 3):
                self.burn_started = now
            self.flame_off_at = None
            self.resume_at = 0
        elif self.burn_started is not None:
            if enabled != "on":
                self.burn_started = self.flame_off_at = None
            else:
                if self.flame_off_at is None:
                    self.flame_off_at = now
                if now - self.flame_off_at >= 3:
                    if low_load and 15 <= self.flame_off_at - self.burn_started < 120:
                        self.resume_at = self.flame_off_at + PAUSE_SECONDS
                    self.burn_started = self.flame_off_at = None
        self.last_flame = flame

        if low_load and now < self.resume_at:
            result.update(
                percent=0.0,
                deficit=0.0,
                driver=None,
                reason="Low-load pause after short burner cycle",
            )


def preview(hass, config):
    """Evaluate the real calculation without publishing a panel command."""
    def render(source, variables):
        return Template(source, hass).async_render(variables, parse_result=True)
    return calculate({e: hass.states.get(e) for e in config["rooms"]}, config, render)


class DemandCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        self.entry = entry
        self.settings = settings(entry.data, entry.options)
        self._closed = False
        self._send_lock = asyncio.Lock()
        self._unsub_rooms = None
        signals = self.settings["boiler_signals"]
        self._pause_signals = tuple(signals[key] for key in PAUSE_SIGNALS) if all(
            key in signals for key in PAUSE_SIGNALS
        ) else ()
        self._low_load_pause = LowLoadPause() if self._pause_signals and self.settings["low_load_pause_enabled"] else None
        super().__init__(
            hass, _LOGGER, name="VTherm Demand Manager", config_entry=entry,
            update_interval=timedelta(seconds=float(self.settings["heartbeat_seconds"])),
            request_refresh_debouncer=Debouncer(hass, _LOGGER, cooldown=0.1, immediate=True),
        )

    def start_listening(self):
        observed = list(self.settings["rooms"])
        if self._low_load_pause is not None:
            observed.extend(self._pause_signals)
        self._unsub_rooms = async_track_state_change_event(
            self.hass, observed, self._room_changed
        )

    @callback
    def _room_changed(self, event):
        if not self._closed:
            self.hass.async_create_task(self.async_request_refresh())

    async def _send(self, result):
        service = self.settings["panel_service"]
        domain, name = service.split(".", 1)
        if not self.hass.services.has_service(domain, name):
            raise ValueError(f"Panel action unavailable: {service}")
        async with asyncio.timeout(10):
            await self.hass.services.async_call(domain, name, {
                "demand_percent": result["percent"] if result["valid"] else 0.0,
                "room_deficit": result["deficit"] if result["valid"] else 0.0,
                "valid": result["valid"],
            }, blocking=True)

    async def _async_update_data(self):
        async with self._send_lock:
            result = preview(self.hass, self.settings)
            result["output_status"] = "disabled"
            if self.settings["output_enabled"] and not self._closed:
                if self._low_load_pause is not None:
                    flame, enabled, dhw, mode = (
                        state.state if (state := self.hass.states.get(entity)) is not None else None
                        for entity in self._pause_signals
                    )
                    self._low_load_pause.apply(
                        monotonic(), result, flame=flame, enabled=enabled, dhw=dhw, mode=mode
                    )
                try:
                    await self._send(result)
                    result["output_status"] = "sent"
                except Exception as error:
                    _LOGGER.warning("VT demand output failed: %s", error)
                    result.update(valid=False, percent=0.0, deficit=0.0, driver=None,
                                  reason=f"Panel action failed: {error}", output_status="failed")
            return result

    async def disable_output(self):
        """Withdraw the previous request when output is explicitly disabled."""
        async with self._send_lock:
            await self._send({"valid": False, "percent": 0.0, "deficit": 0.0})

    async def async_shutdown(self):
        self._closed = True
        if self._unsub_rooms is not None:
            self._unsub_rooms()
            self._unsub_rooms = None
        await super().async_shutdown()
        # Finish any in-flight old publish before its replacement can start.
        async with self._send_lock:
            pass


async def async_setup_entry(hass, entry):
    coordinator = DemandCoordinator(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await coordinator.async_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_listening()
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    return True


async def _options_updated(hass, entry):
    old = hass.data[DOMAIN][entry.entry_id]
    new = settings(entry.data, entry.options)
    if old.settings["output_enabled"] and not new["output_enabled"]:
        old.settings["output_enabled"] = False
        try:
            await old.disable_output()
        except Exception as error:
            _LOGGER.error("Could not withdraw VT demand while disabling output: %s", error)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await coordinator.async_shutdown()
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok
