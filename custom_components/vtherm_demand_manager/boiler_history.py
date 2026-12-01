"""Summarize recorded flame cycles using the panel's confirmed valve positions."""

from itertools import groupby
from statistics import mean


FLAME = "boiler_flame"
CH_VALVE = "boiler_ch_valve"
DHW_VALVE = "boiler_dhw_valve"
CONNECTED = "boiler_connected"
SOURCES = (FLAME, CH_VALVE, DHW_VALVE, CONNECTED)
SHORT_BURN_SECONDS = 180


def summarize(history, start, end):
    """Count only complete off → on → off cycles with confirmed CH throughout."""
    events = sorted(
        (max(start, at), entity_id, state)
        for entity_id in SOURCES
        for at, state in history.get(entity_id, ())
        if at <= end
    )
    states = {}
    durations = []
    began = None
    ch_only = False
    coverage_seconds = 0
    previous_at = start

    def covered():
        return states.get(CONNECTED) == "on" and all(
            states.get(entity_id) in ("on", "off")
            for entity_id in (FLAME, CH_VALVE, DHW_VALVE)
        )

    for at, changes in groupby(events, key=lambda event: event[0]):
        previous_flame = states.get(FLAME)
        previously_covered = covered()
        if previously_covered:
            coverage_seconds += (at - previous_at).total_seconds()
        previous_at = at
        for _, entity_id, state in changes:
            states[entity_id] = state

        if not covered():
            began = None
            continue

        if states[FLAME] == "off":
            if began is not None and ch_only:
                durations.append((at - began).total_seconds())
            began = None
        elif previously_covered and previous_flame == "off":
            began = at
            ch_only = states[CH_VALVE] == "on" and states[DHW_VALVE] == "off"
        elif began is not None:
            ch_only &= states[CH_VALVE] == "on" and states[DHW_VALVE] == "off"

    if covered():
        coverage_seconds += (end - previous_at).total_seconds()
    count = len(durations)
    return {
        "ch_burns_24h": count if coverage_seconds else None,
        "ch_short_burns_24h": sum(seconds < SHORT_BURN_SECONDS for seconds in durations)
        if coverage_seconds else None,
        "ch_mean_burn_minutes_24h": round(mean(durations) / 60, 1) if durations else None,
        "coverage_hours": round(coverage_seconds / 3600, 2),
    }
