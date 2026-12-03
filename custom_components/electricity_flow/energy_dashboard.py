"""Take the grid, solar and battery over from the Home Assistant energy dashboard.

The energy dashboard settings (Settings → Dashboards → Energy) list the meters of the
grid, the solar sets and the batteries. They are kWh meters, just like ours, so the
config flow can use them to pre-fill a device form. This is a one-time copy: the
values are suggestions in the form, they do not follow later changes of the dashboard.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_BATTERY_CHARGE_SENSORS,
    CONF_BATTERY_DISCHARGE_SENSORS,
    CONF_GRID_EXPORT_SENSOR,
    CONF_GRID_IMPORT_SENSOR,
    CONF_SOLAR_SENSORS,
    price_option,
    price_template_option,
)
from .cost import price_factor
from .engine import UNIT_TO_KWH
from .units import KIND_BATTERY, KIND_GRID, KIND_SOLAR


async def _async_sources(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return the energy sources of the dashboard (empty if there are none)."""
    try:
        from homeassistant.components.energy.data import async_get_manager

        manager = await async_get_manager(hass)
    except Exception:
        return []
    prefs: dict[str, Any] = dict(manager.data or {})
    sources: list[Any] = prefs.get("energy_sources") or []
    return [source for source in sources if isinstance(source, dict)]


def _meter(hass: HomeAssistant, entity_id: Any) -> str | None:
    """Return the entity if it is an energy meter that exists now."""
    if not isinstance(entity_id, str) or not entity_id:
        return None
    state = hass.states.get(entity_id)
    if state is None or state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) not in UNIT_TO_KWH:
        return None
    return entity_id


def _price(
    hass: HomeAssistant, outputs: tuple[str, ...], entity_id: Any, number: Any
) -> dict[str, Any]:
    """The price of the dashboard (an entity, or else a fixed number) for these flows."""
    result: dict[str, Any] = {}
    state = hass.states.get(entity_id) if isinstance(entity_id, str) and entity_id else None
    if state is not None and price_factor(state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)):
        for output in outputs:
            result[price_option(output)] = entity_id
    elif isinstance(number, (int, float)) and not isinstance(number, bool):
        for output in outputs:
            result[price_template_option(output)] = str(number)
    return result


def _grid(source: dict[str, Any]) -> list[dict[str, Any]]:
    """Grid connections of one source (the new format has one, the old one a list)."""
    if "flow_from" in source or "flow_to" in source:
        imports = source.get("flow_from") or []
        exports = source.get("flow_to") or []
        return [
            {
                "from": imports[0].get("stat_energy_from") if imports else None,
                "price_from": imports[0] if imports else {},
                "to": exports[0].get("stat_energy_to") if exports else None,
                "price_to": exports[0] if exports else {},
            }
        ]
    return [
        {
            "from": source.get("stat_energy_from"),
            "price_from": source,
            "to": source.get("stat_energy_to"),
            "price_to": {
                "entity_energy_price": source.get("entity_energy_price_export"),
                "number_energy_price": source.get("number_energy_price_export"),
            },
        }
    ]


async def async_dashboard_defaults(
    hass: HomeAssistant, kind: str, in_use: set[str]
) -> dict[str, Any]:
    """Return the fields of a grid, solar or battery form from the energy dashboard.

    Meters that other devices already use (in_use) are skipped, so a second solar
    set gets the second solar source of the dashboard. The prices of the grid are
    taken along: the import price for the grid, the return price for solar and battery.
    Returns an empty dict if the dashboard has nothing for this kind.
    """
    sources = await _async_sources(hass)
    grids = [g for s in sources if s.get("type") == "grid" for g in _grid(s)]

    if kind == KIND_GRID:
        for grid in grids:
            import_meter = _meter(hass, grid["from"])
            export_meter = _meter(hass, grid["to"])
            if import_meter and export_meter and not {import_meter, export_meter} & in_use:
                return {
                    CONF_GRID_IMPORT_SENSOR: import_meter,
                    CONF_GRID_EXPORT_SENSOR: export_meter,
                    **_price(
                        hass,
                        ("grid_to_home", "grid_to_battery"),
                        grid["price_from"].get("entity_energy_price"),
                        grid["price_from"].get("number_energy_price"),
                    ),
                }
        return {}

    # The price for energy that goes back to the grid, from the first grid with one
    back = next(
        (
            price
            for grid in grids
            if (
                price := _price(
                    hass,
                    ("solar_to_grid",) if kind == KIND_SOLAR else ("battery_to_grid",),
                    grid["price_to"].get("entity_energy_price"),
                    grid["price_to"].get("number_energy_price"),
                )
            )
        ),
        {},
    )

    if kind == KIND_SOLAR:
        for source in sources:
            meter = _meter(hass, source.get("stat_energy_from"))
            if source.get("type") == "solar" and meter and meter not in in_use:
                return {CONF_SOLAR_SENSORS: meter, **back}
        return {}

    if kind == KIND_BATTERY:
        for source in sources:
            discharge = _meter(hass, source.get("stat_energy_from"))
            charge = _meter(hass, source.get("stat_energy_to"))
            if (
                source.get("type") == "battery"
                and discharge
                and charge
                and not {discharge, charge} & in_use
            ):
                return {
                    CONF_BATTERY_CHARGE_SENSORS: charge,
                    CONF_BATTERY_DISCHARGE_SENSORS: discharge,
                    **back,
                }
    return {}


async def async_dashboard_devices(
    hass: HomeAssistant, in_use: set[str], with_grid: bool
) -> list[tuple[str, dict[str, Any]]]:
    """Return all devices the dashboard has that are not added yet: (kind, form fields).

    The grid (if with_grid), then every solar set and every battery, in the order of
    the dashboard. The fields are those of async_dashboard_defaults.
    """
    used = set(in_use)
    devices: list[tuple[str, dict[str, Any]]] = []
    for kind in (KIND_GRID, KIND_SOLAR, KIND_BATTERY):
        if kind == KIND_GRID and not with_grid:
            continue
        while fields := await async_dashboard_defaults(hass, kind, used):
            devices.append((kind, fields))
            for key in (
                CONF_GRID_IMPORT_SENSOR,
                CONF_GRID_EXPORT_SENSOR,
                CONF_SOLAR_SENSORS,
                CONF_BATTERY_CHARGE_SENSORS,
                CONF_BATTERY_DISCHARGE_SENSORS,
            ):
                if meter := fields.get(key):
                    used.add(meter)
            if kind == KIND_GRID:
                break
    return devices


# Roles of the meters: shown in the repair issue
_ROLE_NAMES = {
    CONF_GRID_IMPORT_SENSOR: "grid import",
    CONF_GRID_EXPORT_SENSOR: "grid export",
    CONF_SOLAR_SENSORS: "solar",
    CONF_BATTERY_CHARGE_SENSORS: "battery charge",
    CONF_BATTERY_DISCHARGE_SENSORS: "battery discharge",
}


def _dashboard_meters(sources: list[dict[str, Any]]) -> dict[str, set[str]]:
    """The meters of the dashboard per role (only the roles the dashboard has)."""
    roles: dict[str, set[str]] = {}

    def add(role: str, value: Any) -> None:
        if isinstance(value, str) and value:
            roles.setdefault(role, set()).add(value)

    for source in sources:
        kind = source.get("type")
        if kind == "grid":
            for grid in _grid(source):
                add(CONF_GRID_IMPORT_SENSOR, grid["from"])
                add(CONF_GRID_EXPORT_SENSOR, grid["to"])
            # The old format can have more than one meter per direction
            for flow in source.get("flow_from") or []:
                add(CONF_GRID_IMPORT_SENSOR, flow.get("stat_energy_from"))
            for flow in source.get("flow_to") or []:
                add(CONF_GRID_EXPORT_SENSOR, flow.get("stat_energy_to"))
        elif kind == "solar":
            add(CONF_SOLAR_SENSORS, source.get("stat_energy_from"))
        elif kind == "battery":
            add(CONF_BATTERY_DISCHARGE_SENSORS, source.get("stat_energy_from"))
            add(CONF_BATTERY_CHARGE_SENSORS, source.get("stat_energy_to"))
    return roles


def _own_meters(devices: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    """The meters of the grid, solar sets and batteries of the integration per role."""
    roles: dict[str, set[str]] = {}
    for data in devices:
        for key in _ROLE_NAMES:
            value = data.get(key)
            for meter in [value] if isinstance(value, str) else value or []:
                if meter:
                    roles.setdefault(key, set()).add(meter)
    return roles


def dashboard_differences(
    sources: list[dict[str, Any]], devices: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Describe where the kWh meters of the energy dashboard and the devices differ.

    Only meters are compared (not prices). Returns an empty list if the dashboard has
    no grid, solar or battery source, or when everything matches.
    """
    dashboard = _dashboard_meters(sources)
    if not dashboard:
        return []
    own = _own_meters(devices)
    lines: list[str] = []
    for role, name in _ROLE_NAMES.items():
        missing = sorted(dashboard.get(role, set()) - own.get(role, set()))
        extra = sorted(own.get(role, set()) - dashboard.get(role, set()))
        if missing:
            lines.append(f"{name}: only in the energy dashboard: {', '.join(missing)}")
        if extra:
            lines.append(f"{name}: only in Electricity Flow: {', '.join(extra)}")
    return lines


async def async_dashboard_differences(
    hass: HomeAssistant, devices: Sequence[Mapping[str, Any]]
) -> list[str]:
    """dashboard_differences() for the current energy dashboard."""
    return dashboard_differences(await _async_sources(hass), devices)


@callback
def async_listen_dashboard(hass: HomeAssistant, listener: Callable[[], Awaitable[None]]) -> Any:
    """Call listener when the energy dashboard changes; returns the unsubscribe function."""
    try:
        from homeassistant.components.energy.data import async_get_manager
    except Exception:
        return lambda: None
    state: dict[str, Any] = {"unsub": None, "stopped": False}

    async def _subscribe() -> None:
        try:
            manager = await async_get_manager(hass)
        except Exception:
            return
        if not state["stopped"]:
            state["unsub"] = manager.async_listen_updates(listener)

    hass.async_create_task(_subscribe())

    def _unsubscribe() -> None:
        state["stopped"] = True
        if state["unsub"]:
            state["unsub"]()

    return _unsubscribe


async def async_dashboard_consumers(hass: HomeAssistant, in_use: set[str]) -> list[tuple[str, str]]:
    """Return the individual devices of the dashboard: (energy meter, name).

    Only kWh meters that exist and that no other device uses; each meter once. The name
    is the name in the dashboard, or else the name of the entity.
    """
    try:
        from homeassistant.components.energy.data import async_get_manager

        manager = await async_get_manager(hass)
    except Exception:
        return []
    prefs: dict[str, Any] = dict(manager.data or {})
    found: list[tuple[str, str]] = []
    seen = set(in_use)
    for item in prefs.get("device_consumption") or []:
        if not isinstance(item, dict):
            continue
        meter = _meter(hass, item.get("stat_consumption"))
        if not meter or meter in seen:
            continue
        seen.add(meter)
        state = hass.states.get(meter)
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            name = state.name if state is not None and state.name else meter
        found.append((meter, name.strip()))
    return found
