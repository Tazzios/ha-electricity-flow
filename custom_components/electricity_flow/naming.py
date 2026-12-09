"""Entity ids of the sensors, in the style of the original package (sensor.ef_...).

The totals keep the ids of the package and of the first versions, so their
history continues. The sensors of a solar set or battery get the same ids with
the name of the device after "ef_", for example sensor.ef_dak_oost_output_solar_home_kwh.
"""

from __future__ import annotations

from homeassistant.util import slugify

# Output key -> short name in the entity id
_SHORT = {
    "house": "house",
    "solar_to_home": "solar_home",
    "solar_to_battery": "solar_battery",
    "solar_to_grid": "solar_grid",
    "grid_to_home": "grid_home",
    "grid_to_battery": "grid_battery",
    "battery_to_home": "battery_home",
    "battery_to_grid": "battery_grid",
}


def _prefix(device_name: str | None) -> str:
    if device_name and (slug := slugify(device_name)):
        return f"ef_{slug}_"
    return "ef_"


def energy_entity_id(key: str, device_name: str | None = None) -> str:
    """Return the entity id of a flow (kWh per quarter) sensor."""
    return f"sensor.{_prefix(device_name)}output_{_SHORT.get(key, key)}_kwh"


def cost_entity_id(key: str, period: str, device_name: str | None = None) -> str:
    """Return the entity id of a day or month cost sensor (key "total": of a device)."""
    return f"sensor.{_prefix(device_name)}price_{_SHORT.get(key, key)}_{period}"


# Names that would give a device the entity id of a sensor of the House:
# the totals sensor.ef_price_house_day / _rest_day, and for a consumer also the
# kWh sensors (sensor.ef_output_house_kwh, sensor.ef_output_solar_home_kwh, ...)
_RESERVED_TOTAL = {"house", "rest"}
_RESERVED_CONSUMER = {*_RESERVED_TOTAL, "home", "battery", "grid", *_SHORT.values()}


def device_slug(device_name: str, reserved: set[str] = _RESERVED_TOTAL) -> str:
    """Return the part of the entity ids that names a device ("_2" when it clashes)."""
    slug = slugify(device_name) or "device"
    return f"{slug}_2" if slug in reserved else slug


def total_entity_id(period: str, device_name: str) -> str:
    """Return the entity id of the total of a device: sensor.ef_price_<name>_<period>."""
    return f"sensor.ef_price_{device_slug(device_name)}_{period}"


# Flow of a consumer -> the source part of its entity id (None: what it used)
_CONSUMER_SOURCE = {
    "solar_to_home": "solar",
    "battery_to_home": "battery",
    "grid_to_home": "grid",
}


def mode_cost_entity_id(mode: str, period: str, device_name: str) -> str:
    """Return the entity id of the cost of a mode of a heat pump.

    sensor.ef_price_<name>_<mode>_<period>, next to the total sensor.ef_price_<name>_<period>.
    """
    return f"sensor.ef_price_{device_slug(device_name)}_{mode}_{period}"


def device_energy_entity_id(
    key: str, period: str, device_name: str, *, consumer: bool = False
) -> str:
    """Return the entity id of the kWh of a day or month of a device.

    sensor.ef_kwh_<name>_<period> for what a consumer or heat pump used (key
    "total"), sensor.ef_kwh_<name>_<mode>_<period> for a mode of a heat pump,
    sensor.ef_kwh_<name>_<flow>_<period> for a flow, for example
    sensor.ef_kwh_marstek_battery_home_day, and for a consumer its share of a
    flow to home: sensor.ef_kwh_<name>_solar_day (also battery and grid).
    """
    if key == "total":
        part = ""
    elif consumer and key in _CONSUMER_SOURCE:
        part = f"_{_CONSUMER_SOURCE[key]}"
    else:
        part = f"_{_SHORT.get(key, key)}"
    return f"sensor.ef_kwh_{device_slug(device_name)}{part}_{period}"


def mode_entity_id(device_name: str) -> str:
    """Return the entity id of the mode of a heat pump: sensor.ef_<name>_mode."""
    return f"sensor.ef_{device_slug(device_name)}_mode"


def stock_price_entity_id(device_name: str) -> str:
    """Return the entity id of the price of the energy in a battery."""
    return f"sensor.ef_{device_slug(device_name)}_stock_price"


def mode_quarter_entity_id(mode: str, device_name: str) -> str:
    """Return the entity id of the kWh of a mode in the quarter (diagnostic)."""
    return f"sensor.ef_output_{device_slug(device_name, _RESERVED_CONSUMER)}_{mode}_kwh"


def consumer_energy_entity_id(key: str, device_name: str) -> str:
    """Return the entity id of a kWh sensor of a consumer.

    sensor.ef_output_<name>_kwh for what it used, sensor.ef_output_solar_<name>_kwh
    for its share of solar to home (also battery and grid).
    """
    source = _CONSUMER_SOURCE.get(key)
    part = f"{source}_" if source else ""
    return f"sensor.ef_output_{part}{device_slug(device_name, _RESERVED_CONSUMER)}_kwh"
