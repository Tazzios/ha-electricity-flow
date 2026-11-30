"""The modes of a heat pump (cooling, heating, other, stand-by) and of a device.

The mode comes from one or more entities: climate entities (their hvac_action
when they have one, otherwise their hvac mode) or a sensor/select whose state
is the mode ("cool", "Koelen", "heat", "Verwarmen", "off", "Standby", ...).
With several entities on one meter (a multi split) cooling wins, then heating,
then other; it is stand-by only when all of them are off.

The engine remembers when the mode changed, so the energy of every minute can
be divided over the modes by the seconds in each mode.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.util import slugify

from .const import (
    CONSUMPTION_KEY,
    MODE_COOLING,
    MODE_HEATING,
    MODE_OTHER,
    MODE_STANDBY,
    OUTPUT_KEYS,
    REST_KEY,
    TOTAL_KEY,
)

# States of a mode sensor (compared case-insensitive, without spaces)
_STATE_MODES: dict[str, str] = {
    **dict.fromkeys(("cool", "cooling", "koelen"), MODE_COOLING),
    **dict.fromkeys(("heat", "heating", "verwarmen", "defrosting"), MODE_HEATING),
    **dict.fromkeys(("off", "standby", "stand-by", "stand_by", "idle", "uit"), MODE_STANDBY),
}
# hvac_action of a climate entity that tells the mode by itself
_ACTION_MODES: dict[str, str] = {
    "cooling": MODE_COOLING,
    "heating": MODE_HEATING,
    "defrosting": MODE_HEATING,
    "preheating": MODE_HEATING,
    "off": MODE_STANDBY,
    "drying": MODE_OTHER,
    "fan": MODE_OTHER,
}
# hvac mode (the state of a climate entity)
_HVAC_MODES: dict[str, str] = {
    "cool": MODE_COOLING,
    "heat": MODE_HEATING,
    "off": MODE_STANDBY,
}

UNUSABLE_STATES = ("unavailable", "unknown")

# Order of the modes when several entities tell a different one
_PRIORITY = (MODE_COOLING, MODE_HEATING, MODE_OTHER)

# States of a device mode sensor that are the built-in modes
_DEVICE_STATES = {
    "other": MODE_OTHER,
    "overig": MODE_OTHER,
    "standby": MODE_STANDBY,
    "stand-by": MODE_STANDBY,
}
# Keys a mode of a device can not have: they name other sensors of the device
_RESERVED_KEYS = {
    *OUTPUT_KEYS,
    CONSUMPTION_KEY,
    REST_KEY,
    TOTAL_KEY,
    MODE_OTHER,
    MODE_STANDBY,
    "mode",
    "house",
    "home",
    "solar",
    "battery",
    "grid",
    "solar_home",
    "battery_home",
    "grid_home",
}


def device_mode(state: str | None) -> tuple[str, str] | None:
    """Return (key, name) of the mode a state of a device mode sensor tells.

    Every state is its own mode, named after the state. Capitals and spaces
    around it do not matter. None when the state tells nothing.
    """
    if state is None or state in UNUSABLE_STATES or not (name := state.strip()):
        return None
    folded = name.casefold()
    if folded in _DEVICE_STATES:
        return _DEVICE_STATES[folded], name
    key = slugify(folded) or "mode"
    return (f"{key}_2" if key in _RESERVED_KEYS else key), name


def entity_mode(entity_id: str, state: str | None, hvac_action: object = None) -> str | None:
    """Return the mode one entity tells, or None when it is unavailable.

    For a climate entity: its hvac_action when it has one ("idle" tells
    nothing, then the hvac mode counts), otherwise its hvac mode: cool, heat,
    off; any other (fan_only, dry, auto, heat_cool) is "other". For another
    entity its state: see _STATE_MODES, any other state is "other".
    """
    if state is None or state in UNUSABLE_STATES:
        return None
    if entity_id.split(".", 1)[0] == "climate":
        if isinstance(hvac_action, str) and hvac_action in _ACTION_MODES:
            return _ACTION_MODES[hvac_action]
        return _HVAC_MODES.get(state, MODE_OTHER)
    return _STATE_MODES.get(state.strip().casefold(), MODE_OTHER)


def combined_mode(modes: Iterable[str | None]) -> str:
    """Return the mode of the heat pump from the modes of its entities.

    Cooling wins, then heating, then other (an unknown mode counts as
    other); stand-by only when every entity is stand-by.
    """
    seen = {MODE_OTHER if mode is None else mode for mode in modes}
    for mode in _PRIORITY:
        if mode in seen:
            return mode
    return MODE_STANDBY if seen else MODE_OTHER


@dataclass(slots=True)
class ModeTimeline:
    """The modes of a heat pump over time: (moment it started, mode)."""

    changes: list[tuple[datetime, str]] = field(default_factory=list)

    @property
    def current(self) -> str:
        """Return the mode now (other when nothing is known yet)."""
        return self.changes[-1][1] if self.changes else MODE_OTHER

    def set(self, moment: datetime, mode: str) -> bool:
        """Register the mode from moment on; return whether it changed."""
        if self.changes and self.changes[-1][1] == mode:
            return False
        if self.changes and moment < self.changes[-1][0]:
            moment = self.changes[-1][0]
        if self.changes and self.changes[-1][0] == moment:
            self.changes[-1] = (moment, mode)
        else:
            self.changes.append((moment, mode))
        return True

    def prune(self, before: datetime) -> None:
        """Forget the changes before moment, except the mode at that moment."""
        index = 0
        while index + 1 < len(self.changes) and self.changes[index + 1][0] <= before:
            index += 1
        del self.changes[:index]

    def mode_at(self, moment: datetime) -> str:
        """Return the mode at moment (the first known mode before any change)."""
        mode = self.changes[0][1] if self.changes else MODE_OTHER
        for start, changed in self.changes:
            if start > moment:
                break
            mode = changed
        return mode

    def fractions(self, start: datetime, end: datetime) -> dict[str, float]:
        """Return the part of the time from start to end in every mode."""
        total = (end - start).total_seconds()
        if total <= 0:
            return {self.mode_at(start): 1.0}
        seconds: dict[str, float] = {}
        mode = self.mode_at(start)
        moment = start
        for changed_at, changed in self.changes:
            if changed_at <= start:
                continue
            if changed_at >= end:
                break
            seconds[mode] = seconds.get(mode, 0.0) + (changed_at - moment).total_seconds()
            mode, moment = changed, changed_at
        seconds[mode] = seconds.get(mode, 0.0) + (end - moment).total_seconds()
        return {key: value / total for key, value in seconds.items() if value > 0}
