"""Test a device whose energy is divided over the states of its mode sensor."""

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.electricity_flow.modes import device_mode

from .helpers import device
from .test_heat_pump import _at, _set, _setup, _val

MODE = "select.program"


def _washer(**extra: Any):
    return device(
        "consumer",
        "Washer",
        {"consumer_sensors": ["sensor.airco"], "energy_sensors": True, **extra},
    )


async def _mode(hass: HomeAssistant, state: str) -> None:
    hass.states.async_set(MODE, state)
    await hass.async_block_till_done()


async def _use(hass: HomeAssistant, total: float) -> None:
    """Let the device use energy, all of it from the grid."""
    await _set(hass, "sensor.p1_import", 100 + total)
    await _set(hass, "sensor.airco", total)


async def _reconfigure(
    hass: HomeAssistant, entry: Any, second: dict[str, Any], forget: list[str] | None = None
) -> None:
    washer = next(s for s in entry.subentries.values() if s.title == "Washer")
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "device"),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": washer.subentry_id},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Washer", "consumer_sensors": "sensor.airco", "energy_sensors": True},
    )
    assert result["step_id"] == "reconfigure_consumer_modes"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], second)
    if forget is not None:
        assert result["step_id"] == "reconfigure_consumer_forget"
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"forget_modes": forget}
        )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()


def test_device_mode() -> None:
    assert device_mode(" Eco 50 ") == ("eco_50", "Eco 50")
    assert device_mode("Overig") == ("other", "Overig")
    assert device_mode("Stand-by") == ("standby", "Stand-by")
    # A name that would clash with another sensor of the device
    assert device_mode("Solar") == ("solar_2", "Solar")
    assert device_mode("Total") == ("total_2", "Total")
    assert device_mode("unavailable") is None
    assert device_mode("  ") is None


async def test_modes_from_the_sensor(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(MODE, "Eco")
    entry = await _setup(hass, freezer, [_washer(mode_sensor=MODE)])
    assert hass.states.get("sensor.ef_washer_mode").state == "Eco"
    assert hass.states.get("sensor.ef_price_washer_eco_day") is not None
    assert hass.states.get("sensor.ef_price_washer_intensive_day") is None

    await _at(hass, freezer, 60)
    await _use(hass, 0.1)
    await _mode(hass, "Intensive")
    # A new state: its sensors are made right away
    assert hass.states.get("sensor.ef_price_washer_intensive_day") is not None
    assert hass.states.get("sensor.ef_kwh_washer_intensive_month") is not None
    await _at(hass, freezer, 120)
    await _use(hass, 0.3)
    assert hass.states.get("sensor.ef_washer_mode").state == "Intensive"
    assert _val(hass, "sensor.ef_output_washer_eco_kwh") == pytest.approx(0.1)
    assert _val(hass, "sensor.ef_output_washer_intensive_kwh") == pytest.approx(0.2)

    await _at(hass, freezer, 900)
    assert _val(hass, "sensor.ef_price_washer_eco_day") == pytest.approx(0.03)
    assert _val(hass, "sensor.ef_price_washer_intensive_day") == pytest.approx(0.06)
    assert _val(hass, "sensor.ef_price_washer_day") == pytest.approx(0.09)
    assert _val(hass, "sensor.ef_kwh_washer_intensive_day") == pytest.approx(0.2)

    # The modes stay after a reload, also the ones that are not active
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _val(hass, "sensor.ef_price_washer_eco_day") == pytest.approx(0.03)

    # Remove a mode: its sensors go, the others and the total stay
    await _reconfigure(hass, entry, {"mode_sensor": MODE}, ["eco"])
    registry = er.async_get(hass)
    assert registry.async_get("sensor.ef_price_washer_eco_day") is None
    assert registry.async_get("sensor.ef_kwh_washer_eco_day") is None
    assert hass.states.get("sensor.ef_price_washer_intensive_day") is not None
    assert _val(hass, "sensor.ef_price_washer_day") == pytest.approx(0.09)

    # Without mode sensor and stand-by power: as a device without modes
    await _reconfigure(hass, entry, {})
    assert registry.async_get("sensor.ef_price_washer_intensive_day") is None
    assert registry.async_get("sensor.ef_washer_mode") is None
    assert hass.states.get("sensor.ef_price_washer_day") is not None


async def test_only_standby_power(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, [_washer(standby_power=100)])
    assert hass.states.get("sensor.ef_washer_mode") is None
    assert hass.states.get("sensor.ef_price_washer_standby_day") is not None
    assert hass.states.get("sensor.ef_price_washer_other_day") is not None
    # 60 W in the first minute, 1200 W in the second
    await _at(hass, freezer, 60)
    await _use(hass, 0.001)
    await _at(hass, freezer, 120)
    await _use(hass, 0.021)
    assert _val(hass, "sensor.ef_output_washer_standby_kwh") == pytest.approx(0.001)
    assert _val(hass, "sensor.ef_output_washer_other_kwh") == pytest.approx(0.02)
