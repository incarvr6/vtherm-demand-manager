"""Validity of the calculated demand and its panel publication."""
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN, VERSION


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([DemandValid(hass.data[DOMAIN][entry.entry_id], entry)])


class DemandValid(CoordinatorEntity, BinarySensorEntity):
    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_valid"
        self._attr_has_entity_name = True
        self._attr_name = "Valid"
        self._attr_icon = "mdi:check-circle-outline"
        self._attr_device_info = {"identifiers": {(DOMAIN, entry.entry_id)},
                                  "name": "VTherm Demand Manager",
                                  "model": "VT room demand combiner", "sw_version": VERSION}

    @property
    def is_on(self):
        return (self.coordinator.data or {}).get("valid", False)
