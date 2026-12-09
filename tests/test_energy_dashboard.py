"""Test taking the grid, solar and battery over from the energy dashboard."""

from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.electricity_flow.const import DOMAIN
from custom_components.electricity_flow.energy_dashboard import async_dashboard_defaults

KWH = {"unit_of_measurement": "kWh"}
PRICE = {"unit_of_measurement": "EUR/kWh"}

SOURCES = [
    {
        "type": "grid",
        "stat_energy_from": "sensor.p1_import",
        "stat_energy_to": "sensor.p1_export",
        "stat_cost": None,
        "entity_energy_price": "sensor.tariff",
        "number_energy_price": None,
        "entity_energy_price_export": None,
        "number_energy_price_export": 0.05,
    },
    {"type": "solar", "stat_energy_from": "sensor.solar_1"},
    {"type": "solar", "stat_energy_from": "sensor.solar_2"},
    {"type": "solar", "stat_energy_from": "external:statistic"},
    {"type": "battery", "stat_energy_from": "sensor.bat_out", "stat_energy_to": "sensor.bat_in"},
    {"type": "gas", "stat_energy_from": "sensor.gas"},
]


def _dashboard(sources, devices=()):
    manager = SimpleNamespace(
        data={"energy_sources": sources, "device_consumption": list(devices)},
        async_listen_updates=lambda listener: lambda: None,
    )

    async def get_manager(hass):
        return manager

    return patch("homeassistant.components.energy.data.async_get_manager", get_manager)


def _states(hass):
    for entity in (
        "p1_import",
        "p1_export",
        "solar_1",
        "solar_2",
        "bat_out",
        "bat_in",
    ):
        hass.states.async_set(f"sensor.{entity}", 1, KWH)
    hass.states.async_set("sensor.tariff", 0.3, PRICE)


async def test_defaults(hass: HomeAssistant) -> None:
    """Meters and prices are read from the dashboard, used meters are skipped."""
    _states(hass)
    with _dashboard(SOURCES):
        grid = await async_dashboard_defaults(hass, "grid", set())
        solar = await async_dashboard_defaults(hass, "solar", set())
        solar_2 = await async_dashboard_defaults(hass, "solar", {"sensor.solar_1"})
        solar_3 = await async_dashboard_defaults(
            hass, "solar", {"sensor.solar_1", "sensor.solar_2"}
        )
        battery = await async_dashboard_defaults(hass, "battery", set())
        battery_used = await async_dashboard_defaults(hass, "battery", {"sensor.bat_in"})
    assert grid == {
        "grid_import_sensor": "sensor.p1_import",
        "grid_export_sensor": "sensor.p1_export",
        "price_grid_to_home": "sensor.tariff",
        "price_grid_to_battery": "sensor.tariff",
    }
    assert solar == {"solar_sensors": "sensor.solar_1", "price_template_solar_to_grid": "0.05"}
    assert solar_2["solar_sensors"] == "sensor.solar_2"
    # An external statistic is not a meter: nothing left for a third set
    assert solar_3 == {}
    assert battery == {
        "battery_charge_sensors": "sensor.bat_in",
        "battery_discharge_sensors": "sensor.bat_out",
        "price_template_battery_to_grid": "0.05",
    }
    assert battery_used == {}


async def test_old_grid_format(hass: HomeAssistant) -> None:
    """The old format with lists of flows works too."""
    _states(hass)
    old = [
        {
            "type": "grid",
            "flow_from": [{"stat_energy_from": "sensor.p1_import", "number_energy_price": 0.4}],
            "flow_to": [
                {"stat_energy_to": "sensor.p1_export", "entity_energy_price": "sensor.tariff"}
            ],
        }
    ]
    with _dashboard(old):
        grid = await async_dashboard_defaults(hass, "grid", set())
        solar = await async_dashboard_defaults(hass, "solar", set())
    assert grid["price_template_grid_to_home"] == "0.4"
    assert grid["grid_import_sensor"] == "sensor.p1_import"
    assert solar == {}


async def test_no_dashboard(hass: HomeAssistant) -> None:
    """Without a dashboard the forms stay empty."""
    _states(hass)
    with _dashboard([]):
        assert await async_dashboard_defaults(hass, "grid", set()) == {}
    with patch("homeassistant.components.energy.data.async_get_manager", side_effect=KeyError):
        assert await async_dashboard_defaults(hass, "battery", set()) == {}


async def test_new_device_and_reconfigure(hass: HomeAssistant) -> None:
    """A new device starts filled in; changing one can fill it in again."""
    _states(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"diagnostic_sensors": False})
    entry.add_to_hass(hass)
    with _dashboard(SOURCES):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "device"), context={"source": "user"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "solar"}
        )
        assert result["step_id"] == "solar"
        # Prefilled with the first solar source, no checkbox for a new device
        keys = {str(k): k for k in result["data_schema"].schema}
        assert keys["solar_sensors"].description["suggested_value"] == "sensor.solar_1"
        assert "use_energy_dashboard" not in keys
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {"name": "Dak", "solar_sensors": "sensor.solar_2"},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        # Changing the set: tick the box and the form is filled in again
        subentry = next(iter(entry.subentries.values()))
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "device"),
            context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {"name": "Dak", "solar_sensors": "sensor.solar_2", "use_energy_dashboard": True},
        )
        assert result["type"] is FlowResultType.FORM
        keys = {str(k): k for k in result["data_schema"].schema}
        # solar_2 is this device's own meter, so solar_1 is the next free one
        assert keys["solar_sensors"].description["suggested_value"] == "sensor.solar_1"
        assert keys["name"].description["suggested_value"] == "Dak"


async def test_add_everything(hass: HomeAssistant) -> None:
    """One menu choice adds the grid, all solar sets and all batteries."""
    _states(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"diagnostic_sensors": False})
    entry.add_to_hass(hass)
    with _dashboard(SOURCES):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "device"), context={"source": "user"}
        )
        assert "dashboard" in result["menu_options"]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "dashboard"}
        )
        assert result["step_id"] == "dashboard"
        assert "Solar 1" in result["description_placeholders"]["devices"]
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        subs = {s.title: s.data for s in entry.subentries.values()}
        assert set(subs) == {"Grid", "Solar 1", "Solar 2", "Battery"}
        assert subs["Grid"]["grid_import_sensor"] == "sensor.p1_import"
        assert subs["Solar 2"]["solar_sensors"] == ["sensor.solar_2"]
        assert subs["Battery"]["battery_charge_sensors"] == ["sensor.bat_in"]

        # Everything is added: no menu choice for it any more
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "device"), context={"source": "user"}
        )
        assert "dashboard" not in result["menu_options"]


def test_differences() -> None:
    """Only meters are compared, per role."""
    from custom_components.electricity_flow.energy_dashboard import dashboard_differences

    devices = [
        {
            "kind": "grid",
            "grid_import_sensor": "sensor.p1_import",
            "grid_export_sensor": "sensor.p1_export",
        },
        {"kind": "solar", "solar_sensors": ["sensor.solar_1"]},
        {
            "kind": "battery",
            "battery_charge_sensors": ["sensor.bat_in"],
            "battery_discharge_sensors": ["sensor.bat_out"],
        },
    ]
    assert dashboard_differences(SOURCES, devices) == [
        "solar: only in the energy dashboard: external:statistic, sensor.solar_2"
    ]
    # A meter that Electricity Flow has and the dashboard has not
    extra = [*devices, {"kind": "solar", "solar_sensors": ["sensor.other"]}]
    assert "solar: only in Electricity Flow: sensor.other" in dashboard_differences(SOURCES, extra)
    # No dashboard sources: nothing to compare
    assert dashboard_differences([], devices) == []
    assert dashboard_differences([{"type": "gas", "stat_energy_from": "sensor.gas"}], devices) == []


async def test_mismatch_issue(hass: HomeAssistant) -> None:
    """A repair issue appears while the meters differ and goes when they match."""
    from homeassistant.helpers import issue_registry as ir

    _states(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"diagnostic_sensors": False})
    entry.add_to_hass(hass)
    with _dashboard(SOURCES[:2]):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        registry = ir.async_get(hass)
        assert registry.async_get_issue(DOMAIN, "dashboard_mismatch_meters") is not None

        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(
                    {
                        "kind": "grid",
                        "grid_import_sensor": "sensor.p1_import",
                        "grid_export_sensor": "sensor.p1_export",
                    }
                ),
                subentry_type="device",
                title="Grid",
                unique_id=None,
            ),
        )
        await hass.async_block_till_done()
        assert registry.async_get_issue(DOMAIN, "dashboard_mismatch_meters") is not None
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType({"kind": "solar", "solar_sensors": ["sensor.solar_1"]}),
                subentry_type="device",
                title="Solar",
                unique_id=None,
            ),
        )
        await hass.async_block_till_done()
        assert registry.async_get_issue(DOMAIN, "dashboard_mismatch_meters") is None


DEVICES = [
    {"stat_consumption": "sensor.dishwasher", "name": "Vaatwasser"},
    {"stat_consumption": "sensor.charger"},
    {"stat_consumption": "sensor.solar_1"},  # used by a solar set: skipped
    {"stat_consumption": "sensor.dishwasher"},  # twice: once
    {"stat_consumption": "external:statistic"},
]


async def test_add_everything_with_devices(hass: HomeAssistant) -> None:
    """The individual devices are added too; the ones switched off are not."""
    _states(hass)
    hass.states.async_set("sensor.dishwasher", 1, KWH)
    hass.states.async_set("sensor.charger", 1, {**KWH, "friendly_name": "Laadpaal"})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"diagnostic_sensors": False})
    entry.add_to_hass(hass)
    with _dashboard(SOURCES, DEVICES):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "device"), context={"source": "user"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "dashboard"}
        )
        schema = {str(k): k for k in result["data_schema"].schema}
        assert result["step_id"] == "dashboard"
        # The list only has what is always added; the devices are the option below
        listed = result["description_placeholders"]["devices"]
        assert "Solar 1" in listed
        assert "Vaatwasser" not in listed
        assert "Laadpaal" not in listed
        # All devices of the dashboard are on by default
        assert schema["devices"].default() == ["Vaatwasser", "Laadpaal"]
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"devices": ["Laadpaal"]}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        subs = {s.title: s.data for s in entry.subentries.values()}
        assert set(subs) == {"Grid", "Solar 1", "Solar 2", "Battery", "Laadpaal"}
        assert subs["Laadpaal"]["kind"] == "consumer"
        assert subs["Laadpaal"]["consumer_sensors"] == ["sensor.charger"]


async def test_only_devices_left_has_a_page_of_its_own(hass: HomeAssistant) -> None:
    """Nothing to list (grid, solar and battery are in): only the devices are offered."""
    _states(hass)
    hass.states.async_set("sensor.dishwasher", 1, KWH)
    hass.states.async_set("sensor.charger", 1, {**KWH, "friendly_name": "Laadpaal"})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"diagnostic_sensors": False})
    entry.add_to_hass(hass)
    with _dashboard([], DEVICES):
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, "device"), context={"source": "user"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"next_step_id": "dashboard"}
        )
        assert result["step_id"] == "dashboard_devices"
        assert result["description_placeholders"]["devices"] == ""
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"devices": ["Laadpaal"]}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert {s.title for s in entry.subentries.values()} == {"Laadpaal"}
