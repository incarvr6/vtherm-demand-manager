# VTherm Demand Manager

A Home Assistant custom integration that combines demand from selected [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat) rooms and can publish the result to a compatible ESPHome heating controller.

It supports highest demand, averages, weighted calculations, capped sum and a custom Jinja template. It exposes the driving room, the base and adjusted demand, input validity and the publication status. It uses VTherm's final valve commands to exclude valves commanded closed. A command percentage describes the requested position.

If a selected VTherm entity reports `auto` or `heat_cool`, it contributes demand only when its current action is `heating` and the usual demand and valve checks pass. An idle, cooling or unknown action contributes zero while the other rooms continue to be evaluated. For a target range, the heating deficit uses the lower setpoint.

## Install

1. Copy `custom_components/vtherm_demand_manager` into your Home Assistant configuration's `custom_components` folder and restart Home Assistant.
2. In **Settings → Devices & services**, add **VTherm Demand Manager** and select the VTherm valve-controlled rooms you want to include. The component uses the opening-command attributes of VTherm's over-valve and over-climate-valve thermostats.
3. Use **Configure → Preview and save** to review the combined demand. Leave panel output disabled until you have a compatible ESPHome action.

## ESPHome output

The default action is `esphome.heating_panel_vt_demand`. You can select another ESPHome action that accepts the same three fields.

| Field | Meaning |
| --- | --- |
| `demand_percent` | Requested demand from 0 to 100. Zero means no request for space heating. |
| `room_deficit` | Room target minus measured room temperature in °C. |
| `valid` | Whether the input could be calculated. An invalid request carries zero for both numeric fields. |

The receiving controller owns flow-temperature mapping, stale-request expiry and equipment interlocks. This repository contains the Home Assistant integration.

## Optional boiler signals

Open **Configure → Boiler signals** to map your own entities, then save through **Preview and save**.

- Map the flame sensor, actual CH and DHW valve feedback, and OpenTherm connectivity to enable rolling 24-hour burner diagnostics. Home Assistant Recorder must record all four signals. The diagnostics refresh every five minutes. They report completed space-heating burns, burns shorter than three minutes, average duration and the usable history coverage. Cylinder, mixed, interrupted and incomplete burns are excluded.
- The optional low-load pause can withdraw a small heating request briefly after a short burn. Enable it explicitly and map the flame sensor, actual DHW valve feedback, CH enable and CH mode. It applies to a compatible panel reporting `VTherm` mode. Leave the pause disabled for read-only boiler monitoring.

## Run the tests

```sh
python -m pip install -r requirements-test.txt
python -m unittest -v
```

The tests stub Home Assistant adapters and exercise the demand calculation, options flow and publication contract.
