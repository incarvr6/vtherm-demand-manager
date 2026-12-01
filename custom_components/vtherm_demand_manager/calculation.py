"""Deterministic calculation. No HA imports, writes, cached demands or timers."""
from math import isfinite
from .const import BOILER_SIGNAL_DOMAINS, DEFAULTS, METHODS, PAUSE_SIGNALS


def number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a demand")
    result = float(value)
    if not isfinite(result):
        raise ValueError("Non-finite number")
    return result


def valve_opening(attributes):
    """Return the largest final opening command published for this room."""
    direct = attributes.get("vtherm_over_valve")
    regulated = attributes.get("vtherm_over_climate_valve")
    if isinstance(direct, dict) and isinstance(direct.get("underlying_valves"), (list, tuple)):
        valves = direct["underlying_valves"]
        command_field = "command_percent"
    elif isinstance(regulated, dict) and isinstance(regulated.get("underlying_valves"), dict):
        valves = regulated["underlying_valves"].values()
        command_field = "last_sent_opening_value"
    else:
        return None

    opening = None
    for valve in valves:
        if not isinstance(valve, dict):
            continue
        try:
            command = number(valve.get(command_field))
        except (TypeError, ValueError):
            continue
        if 0 <= command <= 100 and (opening is None or command > opening):
            opening = command
    return opening


def settings(data=None, options=None):
    result = {**DEFAULTS, **(data or {}), **(options or {})}
    result["rooms"] = list(dict.fromkeys(result["rooms"]))
    result["weights"] = dict(result.get("weights", {}))
    result["boiler_signals"] = dict(result.get("boiler_signals", {}))
    return result


def validate(config):
    """Validate persisted options as well as submitted form values."""
    if not config["rooms"] or any(not isinstance(e, str) or not e.startswith("climate.") for e in config["rooms"]):
        raise ValueError("Select VTherm rooms")
    if config["calculation"] not in METHODS:
        raise ValueError("Unknown calculation")
    if config["unavailable_policy"] not in ("stop_all", "ignore"):
        raise ValueError("Unknown unavailable-room policy")
    if config["deficit_mode"] not in ("driver", "largest"):
        raise ValueError("Unknown deficit selection")
    signals = config["boiler_signals"]
    for key, entity in signals.items():
        if key not in BOILER_SIGNAL_DOMAINS or not isinstance(entity, str) or not entity.startswith(
            BOILER_SIGNAL_DOMAINS[key] + "."
        ):
            raise ValueError("Select an entity of the indicated type for each boiler signal")
    if len(set(signals.values())) != len(signals):
        raise ValueError("Select a different entity for each boiler signal")
    if config["low_load_pause_enabled"] and not all(key in signals for key in PAUSE_SIGNALS):
        raise ValueError("The low-load pause needs flame, DHW valve feedback, CH enable and CH mode")
    for key, low, high in (("gain", 0, 3), ("offset", -100, 100),
                          ("minimum_output", 0, 100), ("maximum_output", 1, 100),
                          ("activation_threshold", 0, 100), ("heartbeat_seconds", 2, 30)):
        if not low <= number(config[key]) <= high:
            raise ValueError(f"Invalid {key}")
    if number(config["minimum_output"]) > number(config["maximum_output"]):
        raise ValueError("Minimum output exceeds maximum")
    for entity, weight in config["weights"].items():
        if not 0.01 <= number(weight) <= 10:
            raise ValueError(f"Invalid weight for {entity}")
    if not isinstance(config["custom_template"], str) or len(config["custom_template"]) > 4000:
        raise ValueError("Invalid custom template")
    if not isinstance(config["output_enabled"], bool):
        raise ValueError("Invalid output switch")
    if not isinstance(config["average_active_only"], bool):
        raise ValueError("Invalid average selection")
    service = config["panel_service"]
    # The output payload is the panel's VT-demand contract, not a generic service call.
    if not isinstance(service, str) or not service.startswith("esphome.") or service.count(".") != 1 or not service[8:]:
        raise ValueError("Select an ESPHome VT demand action")


def calculate(states, config, render_template=None):
    """Combine selected VT demands; reject invalid values before any adjustment.

    `states` maps entity IDs to HA State-like objects. Custom templates are
    evaluated by HA's sandbox through the callback, after input validation.
    A template, floor or offset cannot turn all-zero/Off input into heat.
    """
    result = {"valid": False, "percent": 0.0, "base_percent": 0.0,
              "deficit": 0.0, "driver": None, "reason": "Invalid settings",
              "rooms": [], "excluded_rooms": [], "calculation": config.get("calculation"),
              "selected_rooms": list(config.get("rooms", [])), "output_enabled": config.get("output_enabled", False)}
    try:
        validate(config)
    except (ValueError, TypeError, KeyError) as error:
        result["reason"] = str(error)
        return result
    for entity in config["rooms"]:
        state = states.get(entity)
        reason = None
        row = {"entity": entity, "percent": 0.0, "deficit": 0.0,
               "weight": number(config["weights"].get(entity, 1)), "usable": False}
        if state is None or state.state in ("unknown", "unavailable"):
            reason = "Unavailable"
        else:
            a = state.attributes
            mode = state.state.lower()
            automatic = mode in ("auto", "heat_cool")
            row.update(name=a.get("friendly_name", entity), state=state.state)
            if mode in ("off", "sleep"):
                row["usable"] = True
            elif automatic and a.get("hvac_action") != "heating":
                row.update(usable=True, reason="Automatic mode has no confirmed heating action")
            elif mode != "heat" and not automatic:
                reason = "Unsupported mode"
            else:
                try:
                    pct = number(a.get("valve_open_percent"))
                    temp = number(a.get("current_temperature"))
                    target_value = a.get("target_temp_low") if automatic else None
                    target = number(a.get("temperature") if target_value is None else target_value)
                    if not 0 <= pct <= 100 or not -50 <= target-temp <= 50 or a.get("is_ready") is not True:
                        raise ValueError("VTherm not ready or invalid percentage")
                    opening = valve_opening(a)
                    row.update(
                        requested_percent=pct, valve_opening_command=opening,
                        deficit=target-temp, temperature=temp, target=target, usable=True,
                    )
                    if opening is not None and opening > 0:
                        row["percent"] = pct
                    elif pct > 0:
                        row["reason"] = "Valve command unavailable" if opening is None else "Valves commanded closed"
                except (ValueError, TypeError):
                    reason = "Missing/invalid VT demand"
        if reason:
            row["reason"] = reason
            result["excluded_rooms"].append(entity)
        result["rooms"].append(row)
    invalid = result["excluded_rooms"]
    if invalid and config["unavailable_policy"] == "stop_all":
        result["reason"] = "Invalid room data: " + ", ".join(invalid)
        return result
    usable = [r for r in result["rooms"] if r["usable"]]
    if not usable:
        result["reason"] = "No usable room data"
        return result
    active = [r for r in usable if r["percent"] > 0]
    result.update(valid=True, reason="OK" if not invalid else "Ignoring unavailable rooms: " + ", ".join(invalid))
    if not active:
        return result
    averaged = active if config["average_active_only"] else usable
    highest = max(usable, key=lambda r: r["percent"])
    weighted_driver = max(usable, key=lambda r: r["percent"] * r["weight"])
    formulas = {
        "highest": highest["percent"],
        "average": sum(r["percent"] for r in averaged)/len(averaged),
        "weighted_average": sum(r["percent"]*r["weight"] for r in averaged)/sum(r["weight"] for r in averaged),
        "weighted_highest": weighted_driver["percent"]*weighted_driver["weight"],
        "sum": sum(r["percent"] for r in usable),
    }
    method = config["calculation"]
    driver = weighted_driver if method in ("weighted_average", "weighted_highest") else highest
    if method == "custom":
        if render_template is None:
            result.update(valid=False, reason="Custom template renderer unavailable")
            return result
        try:
            base = number(render_template(config["custom_template"], {
                **formulas, "total": formulas["sum"], "rooms": usable,
                "active_rooms": active, "room_count": len(usable), "active_count": len(active),
            }))
            if not 0 <= base <= 100:
                raise ValueError("Template must return 0–100")
        except Exception as error:
            result.update(valid=False, reason=f"Invalid custom calculation: {error}")
            return result
    else:
        base = min(100.0, formulas[method])
    result["base_percent"] = base
    if base <= number(config["activation_threshold"]):
        result["reason"] = "Below activation threshold"
        return result
    adjusted = max(0.0, min(100.0, base*number(config["gain"])+number(config["offset"])))
    if adjusted > 0:
        adjusted = max(number(config["minimum_output"]), min(number(config["maximum_output"]), adjusted))
    if adjusted > 0:
        deficit = max(r["deficit"] for r in active) if config["deficit_mode"] == "largest" else driver["deficit"]
        result.update(percent=round(adjusted, 3), deficit=deficit, driver=driver["entity"])
    return result
