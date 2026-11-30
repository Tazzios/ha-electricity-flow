"""Test the consumers in the house (a car charger, a heat pump) and the rest of the house."""

from datetime import datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.electricity_flow.calculation import (
    FlowResult,
    fit_to_house,
    split_consumers,
)
from custom_components.electricity_flow.const import DOMAIN

from .helpers import device

KWH = {"unit_of_measurement": "kWh"}
PRICE = {"unit_of_measurement": "EUR/kWh"}
START = datetime(2026, 11, 21, 14, 0, 0)
GRID = {
    "grid_import_sensor": "sensor.p1_import",
    "grid_export_sensor": "sensor.p1_export",
    "price_grid_to_home": "sensor.price",
}
SOLAR = {"solar_sensors": ["sensor.solar"], "price_solar_to_home": "sensor.solar_value"}


def _consumer(name: str, meter: str, **extra: Any):
    return device("consumer", name, {"consumer_sensors": [meter], **extra})


def _val(hass: HomeAssistant, entity_id: str) -> float:
    return float(hass.states.get(entity_id).state)


async def _at(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float, start: datetime = START
) -> None:
    """Move to a number of seconds after the start (local time)."""
    moment = (start + timedelta(seconds=seconds)).replace(tzinfo=dt_util.get_default_time_zone())
    freezer.move_to(dt_util.as_utc(moment))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, value: float) -> None:
    """A meter reading; force_update: also an unchanged value is a reading."""
    hass.states.async_set(entity_id, value, KWH, force_update=True)
    await hass.async_block_till_done()


async def _setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    consumers: list[Any],
    start: datetime = START,
) -> MockConfigEntry:
    await _at(hass, freezer, 0, start)
    hass.states.async_set("sensor.p1_import", 100, KWH)
    hass.states.async_set("sensor.p1_export", 50, KWH)
    hass.states.async_set("sensor.solar", 10, KWH)
    hass.states.async_set("sensor.charger", 0, KWH)
    hass.states.async_set("sensor.heat_pump", 0, KWH)
    hass.states.async_set("sensor.price", 0.30, PRICE)
    hass.states.async_set("sensor.solar_value", 0.10, PRICE)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={},
        options={"diagnostic_sensors": True},
        subentries_data=[device("grid", "Grid", GRID), device("solar", "Solar", SOLAR), *consumers],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_split_consumers_same_mix_and_scaling() -> None:
    result = FlowResult(house=2.0, solar_to_home=1.5, grid_to_home=0.5)
    units = {"sun": {"solar_to_home": 1.5}, "grid": {"grid_to_home": 0.5}}
    split = split_consumers(result, units, {"car": 1.0}, "rest", "consumption")
    # Half of the house: half of every flow to home
    assert split.flows["car"] == pytest.approx(
        {"solar_to_home": 0.75, "battery_to_home": 0, "grid_to_home": 0.25, "consumption": 1.0}
    )
    assert split.flows["rest"]["consumption"] == pytest.approx(1.0)
    assert split.sources["car"] == pytest.approx(
        {("sun", "solar_to_home"): 0.75, ("grid", "grid_to_home"): 0.25}
    )

    # Together more than the house: scaled down, the rest is 0
    split = split_consumers(result, units, {"car": 2.0, "pump": 1.0}, "rest", "consumption")
    assert split.counted == pytest.approx({"car": 4 / 3, "pump": 2 / 3})
    assert split.measured == {"car": 2.0, "pump": 1.0}
    assert split.flows["rest"]["consumption"] == 0
    assert split.flows["car"]["solar_to_home"] == pytest.approx(1.0)

    # No house consumption: nothing fits
    split = split_consumers(FlowResult(), {}, {"car": 1.0}, "rest", "consumption")
    assert split.counted == {"car": 0.0}


def test_fit_to_house_moves_excess_to_minutes_with_room() -> None:
    # Too much in the first minute, room in the next two: nothing is lost
    slots = fit_to_house([1.0, 2.0, 3.0], [{"car": 2.0}, {"car": 1.0}, {"car": 1.0}])
    assert [s.counted["car"] for s in slots] == pytest.approx([1.0, 4 / 3, 5 / 3])
    assert sum(s.excess["car"] for s in slots) == 1.0

    # More than the house over the whole period: only that is left out
    slots = fit_to_house([0.0, 1.0], [{"car": 2.0, "pump": 1.0}, {"car": 0.0, "pump": 0.0}])
    assert slots[0].counted == {"car": 0.0, "pump": 0.0}
    assert slots[1].counted == pytest.approx({"car": 2 / 3, "pump": 1 / 3})


async def test_meters_out_of_step_lose_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The house meter and the consumer report in different minutes."""
    await _setup(hass, freezer, [_consumer("Laadpaal", "sensor.charger", max_spread_minutes=1)])
    await _at(hass, freezer, 5 * 60)
    await _set(hass, "sensor.p1_import", 101)
    await _at(hass, freezer, 10 * 60)
    await _set(hass, "sensor.charger", 0.8)
    assert _val(hass, "sensor.ef_output_laadpaal_kwh") == pytest.approx(0.8)
    assert _val(hass, "sensor.ef_output_rest_kwh") == pytest.approx(0.2)


async def test_consumer_gets_its_share_and_costs(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, [_consumer("Laadpaal", "sensor.charger")])

    # Minute 1: 1 kWh solar to the house, the charger uses nothing
    await _at(hass, freezer, 60)
    await _set(hass, "sensor.solar", 11)
    await _set(hass, "sensor.p1_import", 100)
    await _set(hass, "sensor.charger", 0)
    # Minute 2: 1 kWh from the grid, all of it for the charger
    await _at(hass, freezer, 120)
    await _set(hass, "sensor.solar", 11)
    await _set(hass, "sensor.p1_import", 101)
    await _set(hass, "sensor.charger", 1)

    assert _val(hass, "sensor.ef_output_house_kwh") == 2.0
    # Per minute the same mix as the house: the charger only got grid power
    assert _val(hass, "sensor.ef_output_laadpaal_kwh") == 1.0
    assert _val(hass, "sensor.ef_output_grid_laadpaal_kwh") == 1.0
    assert _val(hass, "sensor.ef_output_solar_laadpaal_kwh") == 0.0
    assert _val(hass, "sensor.ef_output_rest_kwh") == 1.0
    # Names of the new sensors
    assert hass.states.get("sensor.ef_output_rest_kwh").name == "House kWh quarter – Rest of house"
    assert hass.states.get("sensor.ef_price_rest_day").name == "House Day € – Rest of house"
    assert hass.states.get("sensor.ef_price_laadpaal_day").name == "Laadpaal Day € – Laadpaal"

    await _at(hass, freezer, 15 * 60)
    # House: 1 x 0.10 + 1 x 0.30; the charger the grid part, the rest the solar part
    assert round(_val(hass, "sensor.ef_price_house_day"), 5) == 0.4
    assert round(_val(hass, "sensor.ef_price_laadpaal_day"), 5) == 0.3
    assert round(_val(hass, "sensor.ef_price_rest_day"), 5) == 0.1
    assert hass.states.get("sensor.ef_laadpaal_price_grid_home_day") is None


async def test_consumers_more_than_house_are_scaled(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(
        hass,
        freezer,
        [_consumer("Laadpaal", "sensor.charger"), _consumer("Warmtepomp", "sensor.heat_pump")],
    )
    await _at(hass, freezer, 60)
    await _set(hass, "sensor.p1_import", 102)
    await _set(hass, "sensor.charger", 3)
    await _set(hass, "sensor.heat_pump", 1)
    assert _val(hass, "sensor.ef_output_house_kwh") == 2.0
    assert _val(hass, "sensor.ef_output_laadpaal_kwh") == 1.5
    assert _val(hass, "sensor.ef_output_warmtepomp_kwh") == 0.5
    assert _val(hass, "sensor.ef_output_rest_kwh") == 0.0


async def test_slow_meter_with_own_spread(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A heat pump meter that updates every 10 minutes, the house uses 0.1 kWh a minute."""
    await _setup(
        hass,
        freezer,
        [
            _consumer("Laadpaal", "sensor.charger"),
            _consumer("Warmtepomp", "sensor.heat_pump", max_spread_minutes=10),
        ],
    )
    for minute in range(1, 11):
        await _at(hass, freezer, minute * 60)
        await _set(hass, "sensor.p1_import", round(100 + 0.1 * minute, 3))
    # Both report 1 kWh for the last 10 minutes; the default spread is 5 minutes
    await _set(hass, "sensor.charger", 1)
    await _set(hass, "sensor.heat_pump", 1)
    assert _val(hass, "sensor.ef_output_house_kwh") == 1.0
    # The heat pump is spread over 10 minutes, the charger over the last 5 only
    # (in those minutes the two share the house)
    assert _val(hass, "sensor.ef_output_warmtepomp_kwh") == pytest.approx(0.667, 0.01)
    assert _val(hass, "sensor.ef_output_laadpaal_kwh") == pytest.approx(0.333, 0.01)


async def test_add_and_change_consumer(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = await _setup(hass, freezer, [])
    # Without consumers there is no rest of the house
    assert hass.states.get("sensor.ef_output_rest_kwh") is None
    assert hass.states.get("sensor.ef_price_rest_day") is None

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "device"), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "consumer"}
    )
    assert result["step_id"] == "consumer"
    # A meter of another device can not be a consumer too
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Laadpaal", "consumer_sensors": "sensor.p1_import"}
    )
    assert result["errors"] == {"consumer_sensors": "meter_in_use"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Laadpaal", "consumer_sensors": "sensor.charger", "max_spread_minutes": 15},
    )
    # The second page (modes) left empty: a device without modes
    assert result["step_id"] == "consumer_modes"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "kind": "consumer",
        "consumer_sensors": ["sensor.charger"],
        "max_spread_minutes": 15,
        "energy_sensors": False,
    }
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ef_output_laadpaal_kwh") is not None
    assert hass.states.get("sensor.ef_price_laadpaal_day") is not None
    assert hass.states.get("sensor.ef_output_rest_kwh") is not None
    assert hass.states.get("sensor.ef_price_rest_day") is not None

    consumer = next(s for s in entry.subentries.values() if s.title == "Laadpaal")
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "device"),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": consumer.subentry_id},
    )
    assert result["step_id"] == "reconfigure_consumer"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Laadpaal", "consumer_sensors": "sensor.charger", "max_spread_minutes": 30.0},
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    # Whole minutes
    assert entry.subentries[consumer.subentry_id].data["max_spread_minutes"] == 30


async def test_issue_when_consumer_measures_too_much(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    start = datetime(2026, 11, 21, 23, 30, 0)
    entry = await _setup(hass, freezer, [_consumer("Laadpaal", "sensor.charger")], start)
    consumer_id = next(s.subentry_id for s in entry.subentries.values() if s.title == "Laadpaal")
    issue_id = f"consumer_too_high_{consumer_id}"

    # The charger measures 1 kWh, the house used only 0.5
    await _at(hass, freezer, 60, start)
    await _set(hass, "sensor.p1_import", 100.5)
    await _set(hass, "sensor.charger", 1)
    await _at(hass, freezer, 15 * 60, start)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

    # At midnight the day is checked
    await _at(hass, freezer, 30 * 60, start)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"name": "Laadpaal", "percent": "50"}

    # It stays after a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    # A day that is fine removes it
    await _at(hass, freezer, 31 * 60, start)
    await _set(hass, "sensor.p1_import", 101.5)
    await _set(hass, "sensor.charger", 1.5)
    await _at(hass, freezer, 24 * 3600 + 30 * 60, start)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_old_entity_ids_are_renamed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The totals and consumer sensors of 0.12.0 get the ids named after the device."""
    registry = er.async_get(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="e1",
        version=3,
        data={},
        options={"diagnostic_sensors": True},
        subentries_data=[
            ConfigSubentryData(
                subentry_type="device",
                title="Grid",
                data={"kind": "grid", **GRID},
                subentry_id="g",
                unique_id=None,
            ),
            ConfigSubentryData(
                subentry_type="device",
                title="Laadpaal",
                data={"kind": "consumer", "consumer_sensors": ["sensor.charger"]},
                subentry_id="c",
                unique_id=None,
            ),
            ConfigSubentryData(
                subentry_type="device",
                title="Rest",
                data={"kind": "consumer", "consumer_sensors": ["sensor.heat_pump"]},
                subentry_id="r",
                unique_id=None,
            ),
        ],
    )
    entry.add_to_hass(hass)
    for unique_id, entity_id in (
        ("e1_g_total_cost_day", "sensor.ef_grid_price_total_day"),
        ("e1_c_total_cost_day", "sensor.ef_laadpaal_price_total_day"),
        ("e1_c_consumption", "sensor.ef_laadpaal_output_consumption_kwh"),
        # Changed by the user: stays
        ("e1_c_total_cost_month", "sensor.my_charger_month"),
    ):
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            unique_id,
            config_entry=entry,
            suggested_object_id=entity_id.removeprefix("sensor."),
        )
    await _at(hass, freezer, 0)
    hass.states.async_set("sensor.p1_import", 100, KWH)
    hass.states.async_set("sensor.p1_export", 50, KWH)
    hass.states.async_set("sensor.charger", 0, KWH)
    hass.states.async_set("sensor.heat_pump", 0, KWH)
    hass.states.async_set("sensor.price", 0.30, PRICE)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get_entity_id("sensor", DOMAIN, "e1_g_total_cost_day") == (
        "sensor.ef_price_grid_day"
    )
    assert registry.async_get_entity_id("sensor", DOMAIN, "e1_c_total_cost_day") == (
        "sensor.ef_price_laadpaal_day"
    )
    assert registry.async_get_entity_id("sensor", DOMAIN, "e1_c_consumption") == (
        "sensor.ef_output_laadpaal_kwh"
    )
    assert registry.async_get_entity_id("sensor", DOMAIN, "e1_c_total_cost_month") == (
        "sensor.my_charger_month"
    )
    assert hass.states.get("sensor.ef_output_battery_laadpaal_kwh").name == (
        "Laadpaal kWh quarter – Battery to Laadpaal"
    )
    # A consumer called "Rest" does not take the ids of the rest of the house
    assert hass.states.get("sensor.ef_price_rest_day").name == "House Day € – Rest of house"
    assert hass.states.get("sensor.ef_price_rest_2_day").name == "Rest Day € – Rest"
    assert hass.states.get("sensor.ef_output_rest_2_kwh") is not None
