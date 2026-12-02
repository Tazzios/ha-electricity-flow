"""Test the heat pump: a consumer whose energy is divided over its modes."""

from datetime import datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util

from custom_components.electricity_flow.const import DOMAIN
from custom_components.electricity_flow.modes import (
    ModeTimeline,
    combined_mode,
    entity_mode,
)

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
CLIMATES = ["climate.woonkamer", "climate.slaapkamer"]


def _heat_pump(name: str = "Airco", **extra: Any):
    return device(
        "heat_pump",
        name,
        {"consumer_sensors": ["sensor.airco"], "climate_entities": CLIMATES, **extra},
    )


def _val(hass: HomeAssistant, entity_id: str) -> float:
    return float(hass.states.get(entity_id).state)


async def _at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    """Move to a number of seconds after the start (local time)."""
    moment = (START + timedelta(seconds=seconds)).replace(tzinfo=dt_util.get_default_time_zone())
    freezer.move_to(dt_util.as_utc(moment))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, value: float) -> None:
    hass.states.async_set(entity_id, value, KWH, force_update=True)
    await hass.async_block_till_done()


async def _climate(hass: HomeAssistant, entity_id: str, state: str, **attributes: Any) -> None:
    hass.states.async_set(entity_id, state, attributes)
    await hass.async_block_till_done()


async def _setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, devices: list[Any]
) -> MockConfigEntry:
    await _at(hass, freezer, 0)
    hass.states.async_set("sensor.p1_import", 100, KWH)
    hass.states.async_set("sensor.p1_export", 50, KWH)
    hass.states.async_set("sensor.solar", 10, KWH)
    hass.states.async_set("sensor.airco", 0, KWH)
    hass.states.async_set("sensor.price", 0.30, PRICE)
    hass.states.async_set("sensor.solar_value", 0.10, PRICE)
    hass.states.async_set("climate.woonkamer", "heat")
    hass.states.async_set("climate.slaapkamer", "off")
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={},
        options={"diagnostic_sensors": True},
        subentries_data=[device("grid", "Grid", GRID), device("solar", "Solar", SOLAR), *devices],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_entity_mode() -> None:
    # Climate: the hvac mode, or the hvac_action when it tells the mode
    assert entity_mode("climate.a", "heat") == "heating"
    assert entity_mode("climate.a", "cool") == "cooling"
    assert entity_mode("climate.a", "off") == "standby"
    assert entity_mode("climate.a", "fan_only") == "other"
    assert entity_mode("climate.a", "dry") == "other"
    assert entity_mode("climate.a", "auto", "heating") == "heating"
    assert entity_mode("climate.a", "heat_cool", "cooling") == "cooling"
    assert entity_mode("climate.a", "heat", "defrosting") == "heating"
    # idle tells nothing: the hvac mode counts
    assert entity_mode("climate.a", "heat", "idle") == "heating"
    assert entity_mode("climate.a", "unavailable") is None
    # A mode sensor: its state
    assert entity_mode("sensor.airco_mode", " Koelen ") == "cooling"
    assert entity_mode("sensor.airco_mode", "Verwarmen") == "heating"
    assert entity_mode("sensor.airco_mode", "Standby") == "standby"
    assert entity_mode("sensor.airco_mode", "Ventileren") == "other"
    assert entity_mode("select.mode", "unknown") is None


def test_combined_mode() -> None:
    assert combined_mode(["heating", "other"]) == "heating"
    assert combined_mode(["heating", "cooling"]) == "cooling"
    assert combined_mode(["standby", "other"]) == "other"
    assert combined_mode(["standby", "standby"]) == "standby"
    # Unknown counts as other, nothing known is other
    assert combined_mode(["standby", None]) == "other"
    assert combined_mode([]) == "other"


def test_timeline_fractions() -> None:
    start = datetime(2026, 11, 21, 14, 0)
    timeline = ModeTimeline()
    timeline.set(start, "heating")
    timeline.set(start + timedelta(seconds=90), "cooling")
    assert not timeline.set(start + timedelta(seconds=100), "cooling")
    assert timeline.fractions(start, start + timedelta(seconds=60)) == {"heating": 1.0}
    assert timeline.fractions(
        start + timedelta(seconds=60), start + timedelta(seconds=120)
    ) == pytest.approx({"heating": 0.5, "cooling": 0.5})
    assert timeline.mode_at(start - timedelta(seconds=1)) == "heating"
    timeline.prune(start + timedelta(seconds=100))
    assert timeline.changes == [(start + timedelta(seconds=90), "cooling")]


async def test_energy_and_costs_per_mode(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, [_heat_pump(energy_sensors=True)])
    assert hass.states.get("sensor.ef_airco_mode").state == "heating"
    assert hass.states.get("sensor.ef_airco_mode").name == "Airco Mode"

    # Minute 1: 1 kWh solar, all of it for the airco, heating
    await _at(hass, freezer, 60)
    await _set(hass, "sensor.solar", 11)
    await _set(hass, "sensor.p1_import", 100)
    await _set(hass, "sensor.airco", 1)
    # Minute 2: 1 kWh from the grid; halfway the airco switches to cooling
    await _at(hass, freezer, 90)
    await _climate(hass, "climate.woonkamer", "cool")
    assert hass.states.get("sensor.ef_airco_mode").state == "cooling"
    await _at(hass, freezer, 120)
    await _set(hass, "sensor.solar", 11)
    await _set(hass, "sensor.p1_import", 101)
    await _set(hass, "sensor.airco", 2)
    # Minute 3: everything off, 0.1 kWh from the grid
    await _climate(hass, "climate.woonkamer", "off")
    await _at(hass, freezer, 180)
    await _set(hass, "sensor.p1_import", 101.1)
    await _set(hass, "sensor.airco", 2.1)
    assert hass.states.get("sensor.ef_airco_mode").state == "standby"

    assert _val(hass, "sensor.ef_output_house_kwh") == 2.1
    assert _val(hass, "sensor.ef_output_airco_kwh") == 2.1
    assert _val(hass, "sensor.ef_output_airco_heating_kwh") == 1.5
    assert _val(hass, "sensor.ef_output_airco_cooling_kwh") == 0.5
    assert _val(hass, "sensor.ef_output_airco_standby_kwh") == 0.1
    assert _val(hass, "sensor.ef_output_airco_other_kwh") == 0.0
    assert _val(hass, "sensor.ef_output_rest_kwh") == 0.0
    assert (
        hass.states.get("sensor.ef_output_airco_heating_kwh").name
        == "Airco kWh quarter – Airco heating"
    )

    await _at(hass, freezer, 15 * 60)
    # Heating: 1 kWh solar x 0.10 + 0.5 kWh grid x 0.30; cooling 0.5 x 0.30; stand-by 0.1 x 0.30
    assert round(_val(hass, "sensor.ef_price_airco_heating_day"), 5) == 0.25
    assert round(_val(hass, "sensor.ef_price_airco_cooling_day"), 5) == 0.15
    assert round(_val(hass, "sensor.ef_price_airco_standby_day"), 5) == 0.03
    assert round(_val(hass, "sensor.ef_price_airco_other_day"), 5) == 0.0
    assert round(_val(hass, "sensor.ef_price_airco_day"), 5) == 0.43
    assert round(_val(hass, "sensor.ef_price_airco_heating_month"), 5) == 0.25
    assert hass.states.get("sensor.ef_price_airco_heating_day").name == (
        "Airco Day € – Airco heating"
    )
    # kWh of the day and month
    assert _val(hass, "sensor.ef_kwh_airco_day") == 2.1
    assert _val(hass, "sensor.ef_kwh_airco_heating_day") == 1.5
    assert _val(hass, "sensor.ef_kwh_airco_cooling_day") == 0.5
    assert _val(hass, "sensor.ef_kwh_airco_standby_day") == 0.1
    assert _val(hass, "sensor.ef_kwh_airco_other_day") == 0.0
    assert _val(hass, "sensor.ef_kwh_airco_month") == 2.1
    state = hass.states.get("sensor.ef_kwh_airco_heating_day")
    assert state.attributes["unit_of_measurement"] == "kWh"
    assert "icon" not in state.attributes
    # A cost sensor has the sign of the currency as icon (Home Assistant uses EUR here)
    cost = hass.states.get("sensor.ef_price_airco_day")
    assert cost.attributes["icon"] == f"mdi:currency-{hass.config.currency.lower()}"
    assert state.name == "Airco Day kWh – Airco heating"


async def test_no_energy_sensors_without_option(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, freezer, [_heat_pump()])
    assert hass.states.get("sensor.ef_price_airco_heating_day") is not None
    assert hass.states.get("sensor.ef_kwh_airco_day") is None
    assert hass.states.get("sensor.ef_kwh_airco_heating_day") is None


async def test_standby_power(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Heating, but 60 W on average in a minute: below 100 W it is stand-by."""
    await _setup(hass, freezer, [_heat_pump(standby_power=100)])
    await _at(hass, freezer, 60)
    await _set(hass, "sensor.p1_import", 100.001)
    await _set(hass, "sensor.airco", 0.001)
    await _at(hass, freezer, 120)
    await _set(hass, "sensor.p1_import", 101.001)
    await _set(hass, "sensor.airco", 1.001)
    assert _val(hass, "sensor.ef_output_airco_standby_kwh") == 0.001
    assert _val(hass, "sensor.ef_output_airco_heating_kwh") == 1.0


async def test_unavailable_mode_entity(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """An unavailable climate keeps its mode for 5 minutes, then it is other."""
    await _setup(hass, freezer, [_heat_pump()])
    await _at(hass, freezer, 60)
    await _climate(hass, "climate.woonkamer", "unavailable")
    await _at(hass, freezer, 200)
    assert hass.states.get("sensor.ef_airco_mode").state == "heating"
    await _at(hass, freezer, 60 + 5 * 60 + 2)
    assert hass.states.get("sensor.ef_airco_mode").state == "other"
    await _climate(hass, "climate.woonkamer", "heat", hvac_action="idle")
    assert hass.states.get("sensor.ef_airco_mode").state == "heating"


async def _add_heat_pump(
    hass: HomeAssistant, entry: MockConfigEntry, first: dict[str, Any], second: dict[str, Any]
) -> Any:
    """Add a heat pump with the two pages of the form."""
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "device"), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "heat_pump"}
    )
    assert result["step_id"] == "heat_pump"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], first)
    assert result["step_id"] == "heat_pump_modes"
    assert result["description_placeholders"] == {"name": first["name"]}
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], second)
    await hass.async_block_till_done()
    return result


async def test_add_and_change_heat_pump(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _setup(hass, freezer, [])
    result = await _add_heat_pump(
        hass,
        entry,
        {
            "name": "Airco",
            "consumer_sensors": "sensor.airco",
            "max_spread_minutes": 5,
            "energy_sensors": True,
        },
        {"climate_entities": CLIMATES, "standby_power": 30},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "kind": "heat_pump",
        "consumer_sensors": ["sensor.airco"],
        "max_spread_minutes": 5,
        "energy_sensors": True,
        "climate_entities": CLIMATES,
        "standby_power": 30.0,
    }
    assert hass.states.get("sensor.ef_airco_mode").state == "heating"
    assert hass.states.get("sensor.ef_kwh_airco_heating_day") is not None
    assert hass.states.get("sensor.ef_kwh_airco_solar_day") is not None
    assert hass.states.get("sensor.ef_price_rest_day") is not None

    pump = next(s for s in entry.subentries.values() if s.title == "Airco")
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "device"),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": pump.subentry_id},
    )
    assert result["step_id"] == "reconfigure_heat_pump"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Airco",
            "consumer_sensors": "sensor.airco",
            "max_spread_minutes": 5,
            "energy_sensors": False,
        },
    )
    assert result["step_id"] == "reconfigure_heat_pump_modes"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"climate_entities": ["climate.woonkamer"], "standby_power": 0}
    )
    assert result["reason"] == "reconfigure_successful"
    data = entry.subentries[pump.subentry_id].data
    assert data["climate_entities"] == ["climate.woonkamer"]
    assert "standby_power" not in data
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ef_kwh_airco_heating_day") is None


async def test_heat_pump_without_mode_entities(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Without climate devices everything is other, below the stand-by power stand-by."""
    entry = await _setup(hass, freezer, [])
    result = await _add_heat_pump(
        hass,
        entry,
        {"name": "Airco", "consumer_sensors": "sensor.airco", "energy_sensors": False},
        {"standby_power": 100},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["climate_entities"] == []
    assert hass.states.get("sensor.ef_airco_mode").state == "other"

    await _at(hass, freezer, 60)
    await _set(hass, "sensor.p1_import", 100.001)
    await _set(hass, "sensor.airco", 0.001)
    await _at(hass, freezer, 120)
    await _set(hass, "sensor.p1_import", 101.001)
    await _set(hass, "sensor.airco", 1.001)
    assert _val(hass, "sensor.ef_output_airco_standby_kwh") == 0.001
    assert _val(hass, "sensor.ef_output_airco_other_kwh") == 1.0
    # With a stand-by power: other and stand-by, but no cooling or heating
    assert hass.states.get("sensor.ef_output_airco_cooling_kwh") is None
    assert hass.states.get("sensor.ef_output_airco_heating_kwh") is None


async def test_only_the_modes_that_can_be_found(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """No climate, mode sensor or stand-by power: only "other" is made."""
    await _setup(
        hass,
        freezer,
        [device("heat_pump", "Airco", {"consumer_sensors": ["sensor.airco"]})],
    )
    assert hass.states.get("sensor.ef_price_airco_other_day") is not None
    for mode in ("cooling", "heating", "standby"):
        assert hass.states.get(f"sensor.ef_price_airco_{mode}_day") is None
        assert hass.states.get(f"sensor.ef_output_airco_{mode}_kwh") is None


async def test_modes_are_made_when_they_occur(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """With climates, a mode gets its sensors the first time it occurs."""
    await _setup(hass, freezer, [_heat_pump()])
    assert hass.states.get("sensor.ef_price_airco_heating_day") is not None
    assert hass.states.get("sensor.ef_price_airco_cooling_day") is None
    assert hass.states.get("sensor.ef_price_airco_standby_day") is None
    await _at(hass, freezer, 60)
    await _climate(hass, "climate.woonkamer", "cool")
    assert hass.states.get("sensor.ef_price_airco_cooling_day") is not None


async def test_mode_sensor_wins_over_climates(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set("sensor.airco_mode", "Koelen")
    await _setup(hass, freezer, [_heat_pump(mode_sensor="sensor.airco_mode")])
    # The climates say heating, the mode sensor cooling
    assert hass.states.get("sensor.ef_airco_mode").state == "cooling"
    await _climate(hass, "sensor.airco_mode", "Standby")
    assert hass.states.get("sensor.ef_airco_mode").state == "standby"
    # Unavailable for longer than 5 minutes: the climates count again
    await _climate(hass, "sensor.airco_mode", "unavailable")
    await _at(hass, freezer, 5 * 60 + 2)
    assert hass.states.get("sensor.ef_airco_mode").state == "heating"


async def test_mode_entities_of_a_test_version(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A test version kept the climates and the mode sensor in one list."""
    hass.states.async_set("sensor.airco_mode", "Koelen")
    pump = device(
        "heat_pump",
        "Airco",
        {"consumer_sensors": ["sensor.airco"], "mode_entities": ["climate.woonkamer"]},
    )
    await _setup(hass, freezer, [pump])
    assert hass.states.get("sensor.ef_airco_mode").state == "heating"


async def test_energy_sensors_of_other_devices(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The kWh per day and month is an option of every device."""
    solar = {**SOLAR, "energy_sensors": True}
    consumer = device(
        "consumer", "Laadpaal", {"consumer_sensors": ["sensor.charger"], "energy_sensors": True}
    )
    hass.states.async_set("sensor.charger", 0, KWH)
    await _at(hass, freezer, 0)
    hass.states.async_set("sensor.p1_import", 100, KWH)
    hass.states.async_set("sensor.p1_export", 50, KWH)
    hass.states.async_set("sensor.solar", 10, KWH)
    hass.states.async_set("sensor.price", 0.30, PRICE)
    hass.states.async_set("sensor.solar_value", 0.10, PRICE)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={},
        options={},
        subentries_data=[
            device("grid", "Grid", GRID),
            device("solar", "Zon", solar),
            consumer,
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Not for the grid: its option is off
    assert hass.states.get("sensor.ef_kwh_grid_grid_home_day") is None

    await _at(hass, freezer, 60)
    await _set(hass, "sensor.solar", 11)
    await _set(hass, "sensor.p1_import", 101)
    await _set(hass, "sensor.p1_export", 50)
    await _set(hass, "sensor.charger", 1)
    await _at(hass, freezer, 15 * 60)
    assert _val(hass, "sensor.ef_kwh_zon_solar_home_day") == 1.0
    assert _val(hass, "sensor.ef_kwh_zon_solar_grid_month") == 0.0
    assert hass.states.get("sensor.ef_kwh_zon_solar_home_day").name == "Zon Day kWh – Solar to home"
    # The charger: half of the house, with the same mix
    assert _val(hass, "sensor.ef_kwh_laadpaal_day") == 1.0
    assert _val(hass, "sensor.ef_kwh_laadpaal_solar_day") == 0.5
    assert _val(hass, "sensor.ef_kwh_laadpaal_grid_day") == 0.5
    assert (
        hass.states.get("sensor.ef_kwh_laadpaal_grid_day").name
        == "Laadpaal Day kWh – Grid to Laadpaal"
    )


async def test_moved_energy_keeps_its_mode(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The house meter reports early, the airco later, when it is already cooling."""
    await _setup(hass, freezer, [device("grid", "Grid", GRID), _heat_pump(max_spread_minutes=5)])
    await _at(hass, freezer, 5 * 60)
    await _set(hass, "sensor.p1_import", 101)
    await _set(hass, "sensor.airco", 0)
    await _climate(hass, "climate.woonkamer", "cool")
    await _at(hass, freezer, 10 * 60)
    # Heating in the first 5 minutes had no energy: all 0.8 kWh is cooling,
    # measured in minutes without house consumption
    await _set(hass, "sensor.airco", 0.8)
    assert _val(hass, "sensor.ef_output_airco_cooling_kwh") == pytest.approx(0.8)
    assert _val(hass, "sensor.ef_output_airco_heating_kwh") == 0.0
