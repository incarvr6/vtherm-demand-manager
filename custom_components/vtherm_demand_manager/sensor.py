"""Demand values plus transparent calculation diagnostics."""
import logging
from datetime import datetime, timedelta, timezone

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .boiler_history import SOURCES, summarize
from .const import DOMAIN, VERSION


_LOGGER = logging.getLogger(__name__)
BOILER_FIELDS = (
    ("ch_burns_24h", "CH completed burns (24 h)", None),
    ("ch_short_burns_24h", "CH burns under 3 min (24 h)", None),
    ("ch_mean_burn_minutes_24h", "CH mean burn duration (24 h)", "min"),
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([DemandSensor(coordinator, entry, f) for f in
                       ("percent", "deficit", "driver", "reason", "base_percent", "output_status")])
    signals = coordinator.settings["boiler_signals"]
    if "recorder" not in hass.config.components or not all(key in signals for key in SOURCES):
        return

    boiler = BoilerHistoryCoordinator(
        hass, entry, {key: signals[key] for key in SOURCES},
    )
    async_add_entities([BoilerHistorySensor(boiler, entry, *field) for field in BOILER_FIELDS])
    entry.async_create_background_task(hass, boiler.async_refresh(), "VTherm boiler history")


class DemandSensor(CoordinatorEntity, SensorEntity):
    def __init__(self, coordinator, entry, field):
        super().__init__(coordinator)
        self.field = field
        self._attr_unique_id = f"{entry.entry_id}_{field}"
        self._attr_has_entity_name = True
        self._attr_name = field.replace('_', ' ').title()
        self._attr_icon = "mdi:thermostat"
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)},
                                  "name": "VTherm Demand Manager",
                                  "model": "VT room demand combiner", "sw_version": VERSION}
        if field in ("percent", "base_percent"):
            self._attr_native_unit_of_measurement = "%"
        elif field == "deficit":
            self._attr_native_unit_of_measurement = "°C"
        if field in ("base_percent", "output_status"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get(self.field)

    @property
    def extra_state_attributes(self):
        if self.field == "percent":
            data = self.coordinator.data or {}
            return {k: data.get(k) for k in ("rooms", "selected_rooms", "excluded_rooms",
                                            "base_percent", "calculation", "output_enabled", "output_status")}
        return None


class BoilerHistoryCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, sources):
        self._sources = sources
        super().__init__(
            hass, _LOGGER, name="VTherm boiler diagnostics", config_entry=entry,
            update_interval=timedelta(minutes=5),
        )

    async def _async_update_data(self):
        from homeassistant.components.recorder.history import get_significant_states
        from homeassistant.helpers.recorder import get_instance

        # Allow the recorder to commit its most recent states before reading.
        end = datetime.now(timezone.utc) - timedelta(seconds=15)
        start = end - timedelta(hours=24)

        def read_history():
            rows = get_significant_states(
                self.hass, start, end, entity_ids=list(self._sources.values()),
                significant_changes_only=False, no_attributes=True,
            )
            return summarize({
                key: [(row.last_updated, row.state) for row in rows.get(entity_id, [])]
                for key, entity_id in self._sources.items()
            }, start, end)

        return await get_instance(self.hass).async_add_executor_job(read_history)


class BoilerHistorySensor(DemandSensor):
    def __init__(self, coordinator, entry, field, name, unit):
        super().__init__(coordinator, entry, field)
        self._attr_name = name
        self._attr_icon = "mdi:fire"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_native_unit_of_measurement = unit

    @property
    def extra_state_attributes(self):
        return {"history_coverage_hours": (self.coordinator.data or {}).get("coverage_hours")}
