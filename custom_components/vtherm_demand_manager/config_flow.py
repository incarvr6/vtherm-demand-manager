"""Draft, preview and explicitly save room selection and calculation settings."""
import json
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector
from homeassistant.helpers.template import Template
from .const import BOILER_SIGNAL_DOMAINS, DOMAIN
from .calculation import settings, validate
from . import preview


def room_schema(hass, draft):
    # Preserve unavailable/renamed selections in the picker; never silently trim.
    available = [s.entity_id for s in hass.states.async_all("climate")
                 if "valve_open_percent" in s.attributes]
    entities = sorted(set(available) | set(draft["rooms"]))
    return vol.Schema({vol.Required("rooms", default=draft["rooms"]): selector.EntitySelector(
        selector.EntitySelectorConfig(domain="climate", multiple=True, include_entities=entities))})


def choice(options):
    return selector.SelectSelector(selector.SelectSelectorConfig(options=options, mode="dropdown"))


def numeric(low, high, step=1):
    return selector.NumberSelector(selector.NumberSelectorConfig(min=low, max=high, step=step, mode="box"))


class DemandManagerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            config = settings(user_input)
            try:
                validate(config)
            except (ValueError, TypeError) as error:
                errors["base"] = "invalid_settings"
            else:
                await self.async_set_unique_id("main")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="VTherm Demand Manager", data=config)
        defaults = settings(user_input)
        schema = room_schema(self.hass, defaults).extend({
            vol.Required("output_enabled", default=defaults["output_enabled"]): selector.BooleanSelector(),
            vol.Required("panel_service", default=defaults["panel_service"]): selector.TextSelector(),
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry):
        return DemandManagerOptionsFlow()


class DemandManagerOptionsFlow(config_entries.OptionsFlow):
    def __init__(self):
        self._draft = None
        self._original = None
        self._weight_fields = {}

    def _ensure_draft(self):
        if self._draft is None:
            self._original = settings(self.config_entry.data, self.config_entry.options)
            self._draft = settings(self._original)

    async def async_step_init(self, user_input=None):
        self._ensure_draft()
        return self.async_show_menu(step_id="init", menu_options=[
            "rooms", "calculation", "weights", "output", "boiler_signals", "preview"])

    async def _accept(self, step, schema, user_input, process=None):
        errors = {}
        description = {}
        if user_input is not None:
            candidate = settings(self._draft)
            if process:
                process(candidate, user_input)
            else:
                candidate.update(user_input)
            try:
                validate(candidate)
                if candidate["calculation"] == "custom":
                    Template(candidate["custom_template"], self.hass).ensure_valid()
            except Exception as error:
                errors["base"] = "invalid_settings"
                description["error"] = str(error)
            else:
                self._draft = candidate
                return await self.async_step_init()
        return self.async_show_form(step_id=step, data_schema=schema, errors=errors,
                                    description_placeholders={"error": description.get("error", "")})

    async def async_step_rooms(self, user_input=None):
        self._ensure_draft()
        return await self._accept("rooms", room_schema(self.hass, self._draft), user_input)

    async def async_step_calculation(self, user_input=None):
        self._ensure_draft()
        d = self._draft
        schema = vol.Schema({
            vol.Required("calculation", default=d["calculation"]): choice([
                {"value": "highest", "label": "Highest room demand (default)"},
                {"value": "average", "label": "Average room demand"},
                {"value": "weighted_average", "label": "Weighted average"},
                {"value": "weighted_highest", "label": "Highest weighted demand"},
                {"value": "sum", "label": "Sum of room demands (capped at 100%)"},
                {"value": "custom", "label": "Custom template"},
            ]),
            vol.Required("average_active_only", default=d["average_active_only"]): selector.BooleanSelector(),
            vol.Required("unavailable_policy", default=d["unavailable_policy"]): choice([
                {"value": "stop_all", "label": "Pause output if any selected room is invalid (default)"},
                {"value": "ignore", "label": "Use healthy rooms and report excluded rooms"},
            ]),
            vol.Required("deficit_mode", default=d["deficit_mode"]): choice([
                {"value": "driver", "label": "Deficit of the room driving demand (default)"},
                {"value": "largest", "label": "Largest deficit among rooms requesting heat"},
            ]),
            vol.Required("custom_template", default=d["custom_template"]): selector.TemplateSelector(),
        })
        return await self._accept("calculation", schema, user_input)

    async def async_step_weights(self, user_input=None):
        self._ensure_draft()
        self._weight_fields = {}
        fields = {}
        for entity in self._draft["rooms"]:
            state = self.hass.states.get(entity)
            name = state.attributes.get("friendly_name", entity) if state else entity
            label = name + " weight"
            if label in self._weight_fields:
                label += " (" + entity + ")"
            self._weight_fields[label] = entity
            fields[vol.Required(label, default=self._draft["weights"].get(entity, 1.0))] = numeric(0.01, 10, 0.01)

        def process(candidate, submitted):
            candidate["weights"] = {**candidate["weights"], **{
                entity: submitted[label] for label, entity in self._weight_fields.items()}}
        return await self._accept("weights", vol.Schema(fields), user_input, process)

    async def async_step_output(self, user_input=None):
        self._ensure_draft()
        d = self._draft
        fields = {
            vol.Required("output_enabled", default=d["output_enabled"]): selector.BooleanSelector(),
            vol.Required("panel_service", default=d["panel_service"]): selector.TextSelector(),
        }
        for key, low, high, step in (("gain", 0, 3, .05), ("offset", -100, 100, 1),
                                    ("minimum_output", 0, 100, 1), ("maximum_output", 1, 100, 1),
                                    ("activation_threshold", 0, 100, 1), ("heartbeat_seconds", 2, 30, 1)):
            fields[vol.Required(key, default=d[key])] = numeric(low, high, step)
        return await self._accept("output", vol.Schema(fields), user_input)

    async def async_step_boiler_signals(self, user_input=None):
        self._ensure_draft()
        current = self._draft["boiler_signals"]
        fields = {vol.Required("low_load_pause_enabled", default=self._draft["low_load_pause_enabled"]):
                  selector.BooleanSelector()}
        for key, domain in BOILER_SIGNAL_DOMAINS.items():
            suggested = {"suggested_value": current[key]} if key in current else {}
            fields[vol.Optional(key, description=suggested)] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain=domain)
            )

        def process(candidate, submitted):
            candidate["low_load_pause_enabled"] = submitted["low_load_pause_enabled"]
            candidate["boiler_signals"] = {
                key: submitted[key] for key in BOILER_SIGNAL_DOMAINS if submitted.get(key)
            }

        return await self._accept("boiler_signals", vol.Schema(fields), user_input, process)

    async def async_step_preview(self, user_input=None):
        self._ensure_draft()
        removed = sorted(set(self._original["rooms"]) - set(self._draft["rooms"]))
        added = sorted(set(self._draft["rooms"]) - set(self._original["rooms"]))
        result = preview(self.hass, self._draft)
        errors = {}
        if user_input is not None:
            if not result["valid"]:
                errors["base"] = "preview_invalid"
            elif removed and not user_input.get("confirm_removed", False):
                errors["base"] = "confirm_removal"
            elif user_input.get("save", False):
                # Refuse to overwrite a newer save from another browser/session.
                current = settings(self.config_entry.data, self.config_entry.options)
                if current != self._original:
                    errors["base"] = "settings_changed"
                else:
                    return self.async_create_entry(title="", data=self._draft)
        fields = {}
        if removed:
            fields[vol.Required("confirm_removed", default=False)] = selector.BooleanSelector()
        fields[vol.Required("save", default=False)] = selector.BooleanSelector()
        lines = [f"{r.get('name', r['entity'])}: {r['percent']:g}% × weight {r['weight']:g}"
                 + (" — " + r['reason'] if not r['usable'] else "") for r in result["rooms"]]
        return self.async_show_form(step_id="preview", data_schema=vol.Schema(fields), errors=errors,
            description_placeholders={
                "rooms": "\n".join(lines), "calculation": self._draft["calculation"],
                "base": f"{result['base_percent']:g}", "output": f"{result['percent']:g}",
                "driver": str(result['driver'] or "None"), "reason": result['reason'],
                "added": ", ".join(added) or "None", "removed": ", ".join(removed) or "None",
                "mode": "Enabled" if self._draft['output_enabled'] else "Preview only",
                "tuning": f"gain {self._draft['gain']}, offset {self._draft['offset']}, limits {self._draft['minimum_output']}–{self._draft['maximum_output']}%",
            })
