"""Test the calculation per minute and the spreading of meter readings."""

from datetime import datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.electricity_flow.calculation import spread_energy
from custom_components.electricity_flow.const import DOMAIN

from .helpers import make_entry

KWH = {"unit_of_measurement": "kWh"}
PRICE = {"unit_of_measurement": "EUR/kWh"}
CONFIG = {
    "grid_import_sensor": "sensor.p1_import",
    "grid_export_sensor": "sensor.p1_export",
    "solar_sensors": ["sensor.solar"],
    "price_grid_to_home": "sensor.price",
    "price_solar_to_grid": "sensor.feed_in",
}
START = datetime(2026, 11, 21, 14, 0, 0)


def _val(hass: HomeAssistant, entity_id: str) -> float:
    return float(hass.states.get(entity_id).state)


async def _at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    """Move to a number of seconds after 14:00 local time."""
    moment = (START + timedelta(seconds=seconds)).replace(tzinfo=dt_util.get_default_time_zone())
    freezer.move_to(dt_util.as_utc(moment))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, value: float) -> None:
    """A meter reading; force_update: also an unchanged value is a reading."""
    hass.states.async_set(entity_id, value, KWH, force_update=True)
    await hass.async_block_till_done()


async def _setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, config: dict[str, Any] = CONFIG
) -> None:
    await _at(hass, freezer, 0)
    hass.states.async_set("sensor.p1_import", 100, KWH)
    hass.states.async_set("sensor.p1_export", 50, KWH)
    hass.states.async_set("sensor.solar", 10, KWH)
    hass.states.async_set("sensor.price", 0.30, PRICE)
    hass.states.async_set("sensor.feed_in", 0.10, PRICE)
    entry = make_entry(config)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def test_spread_energy() -> None:
    # Evenly over the minutes between two readings
    assert spread_energy(1.0, 30, 150, 15, 60) == pytest.approx({0: 0.25, 1: 0.5, 2: 0.25})
    # No time in between: all in the minute of the reading
    assert spread_energy(1.0, 100, 100, 15, 60) == {1: 1.0}
    # The end of the quarter belongs to the last minute
    assert spread_energy(1.0, 900, 900, 15, 60) == {14: 1.0}
    # Started before the quarter: moved to its first minutes, same length
    assert spread_energy(1.0, -90, 30, 15, 60) == pytest.approx({0: 0.5, 1: 0.5})


async def test_import_and_export_in_one_quarter_are_not_netted(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Kettle on grid power for 5 minutes, then 5 minutes of solar to the grid."""
    await _setup(hass, freezer)
    for minute in range(1, 6):
        await _at(hass, freezer, minute * 60)
        await _set(hass, "sensor.p1_import", 100 + 0.03 * minute)
        await _set(hass, "sensor.p1_export", 50)
        await _set(hass, "sensor.solar", 10)
    for minute in range(6, 11):
        await _at(hass, freezer, minute * 60)
        await _set(hass, "sensor.solar", 10 + 0.03 * (minute - 5))
        await _set(hass, "sensor.p1_export", 50 + 0.03 * (minute - 5))
        await _set(hass, "sensor.p1_import", 100.15)

    # Per quarter this was 0 import and 0 export; per minute it is both
    assert _val(hass, "sensor.ef_output_grid_home_kwh") == pytest.approx(0.15)
    assert _val(hass, "sensor.ef_output_solar_grid_kwh") == pytest.approx(0.15)
    assert _val(hass, "sensor.ef_output_solar_home_kwh") == 0
    assert _val(hass, "sensor.ef_output_house_kwh") == pytest.approx(0.15)

    # The costs of the quarter: import at 0.30, feed in at 0.10
    await _at(hass, freezer, 15 * 60)
    assert _val(hass, "sensor.ef_grid_price_grid_home_day") == pytest.approx(0.045)
    assert _val(hass, "sensor.ef_solar_price_solar_grid_day") == pytest.approx(0.015)


async def test_slow_solar_meter_is_spread(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Solar updates every 3 minutes, the P1 meter every minute.

    The house uses 1.2 kW and the panels give 3 kW all the time, so every
    minute 0.02 kWh goes to home and 0.03 kWh to the grid. Without spreading
    the solar reading would fall in one minute and the other two would look
    like grid to home.
    """
    await _setup(hass, freezer)
    for minute in range(1, 7):
        await _at(hass, freezer, minute * 60)
        if minute % 3 == 0:
            await _set(hass, "sensor.solar", 10 + 0.05 * minute)
        await _set(hass, "sensor.p1_export", 50 + 0.03 * minute)

    assert _val(hass, "sensor.ef_output_solar_home_kwh") == pytest.approx(0.12)
    assert _val(hass, "sensor.ef_output_solar_grid_kwh") == pytest.approx(0.18)
    assert _val(hass, "sensor.ef_output_grid_home_kwh") == 0


async def test_spread_is_limited_after_a_standstill(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The first reading after a long standstill only counts for the last 5 minutes."""
    await _setup(hass, freezer)
    # Grid import in minute 0 only, solar only reported at 14:12
    await _at(hass, freezer, 60)
    await _set(hass, "sensor.p1_import", 100.1)
    await _at(hass, freezer, 12 * 60)
    await _set(hass, "sensor.solar", 10.1)

    # Spread over 14:07-14:12, not over the import of minute 0
    assert _val(hass, "sensor.ef_output_grid_home_kwh") == pytest.approx(0.1)
    assert _val(hass, "sensor.ef_output_solar_home_kwh") == pytest.approx(0.1)
    assert _val(hass, "sensor.ef_output_house_kwh") == pytest.approx(0.2)


async def test_restore_storage_of_older_version(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict[str, Any]
) -> None:
    """Storage without minutes (0.10.2) continues the quarter."""
    entry = make_entry(CONFIG)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "period_start": START.replace(tzinfo=dt_util.get_default_time_zone()).isoformat(),
            "last_value": {"sensor.solar": 10.0},
            "period_energy": {"sensor.solar": 0.4},
            "source_reset": {},
            "prices": {},
        },
    }
    await _at(hass, freezer, 4 * 60)
    hass.states.async_set("sensor.p1_import", 100, KWH)
    hass.states.async_set("sensor.p1_export", 50, KWH)
    hass.states.async_set("sensor.solar", 10.0, KWH)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _val(hass, "sensor.ef_output_solar_home_kwh") == pytest.approx(0.4)

    # Written back with the minutes and the time of the last reading
    assert await hass.config_entries.async_unload(entry.entry_id)
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert sum(stored["slot_energy"]["sensor.solar"]) == pytest.approx(0.4)
    assert "sensor.solar" in stored["last_time"]
