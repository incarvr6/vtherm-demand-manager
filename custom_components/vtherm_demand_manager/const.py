"""Configuration shared by the UI and the demand calculation."""
DOMAIN = "vtherm_demand_manager"
VERSION = "0.2.4"
CONF_ROOMS = "rooms"
CONF_OUTPUT = "output_enabled"
CONF_SERVICE = "panel_service"
DEFAULT_SERVICE = "esphome.heating_panel_vt_demand"
BOILER_SIGNAL_DOMAINS = {
    "boiler_flame": "binary_sensor",
    "boiler_ch_valve": "binary_sensor",
    "boiler_dhw_valve": "binary_sensor",
    "boiler_connected": "binary_sensor",
    "boiler_heat_enabled": "binary_sensor",
    "boiler_ch_mode": "select",
}
PAUSE_SIGNALS = ("boiler_flame", "boiler_heat_enabled", "boiler_dhw_valve", "boiler_ch_mode")
METHODS = ("highest", "average", "weighted_average", "weighted_highest", "sum", "custom")
DEFAULTS = {
    CONF_ROOMS: [], CONF_OUTPUT: False, CONF_SERVICE: DEFAULT_SERVICE,
    "calculation": "highest", "weights": {}, "gain": 1.0, "offset": 0.0,
    "minimum_output": 0.0, "maximum_output": 100.0, "activation_threshold": 0.0,
    "average_active_only": False, "unavailable_policy": "stop_all",
    "deficit_mode": "driver", "heartbeat_seconds": 15,
    "custom_template": "{{ highest }}",
    "boiler_signals": {},
    "low_load_pause_enabled": False,
}
