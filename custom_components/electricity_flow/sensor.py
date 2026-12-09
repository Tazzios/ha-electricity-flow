"""Sensors of the Electricity Flow integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import ElectricityFlowConfigEntry
from .const import (
    CONF_DIAGNOSTIC_SENSORS,
    CONSUMPTION_KEY,
    DOMAIN,
    HOME_FLOWS,
    MODE_OTHER,
    MODE_STANDBY,
    MODES,
    OUTPUT_KEYS,
    OUTPUT_PRECISION,
    REST_KEY,
    TOTAL_KEY,
)
from .cost import QuarterBooking, day_start, month_start
from .engine import ElectricityFlowEngine
from .issues import TEMPLATE_PREFIX
from .naming import (
    consumer_energy_entity_id,
    cost_entity_id,
    device_energy_entity_id,
    energy_entity_id,
    mode_cost_entity_id,
    mode_entity_id,
    mode_quarter_entity_id,
    stock_price_entity_id,
    total_entity_id,
)
from .units import KIND_BATTERY, KIND_CONSUMER, KIND_FLOWS, KIND_HEAT_PUMP, Unit, house_subentry


@dataclass(frozen=True, kw_only=True)
class ElectricityFlowSensorDescription(SensorEntityDescription):
    """Describes an Electricity Flow sensor."""

    value_fn: Callable[[ElectricityFlowEngine], float]


def _period_sensor(
    key: str, value_fn: Callable[[ElectricityFlowEngine], float]
) -> ElectricityFlowSensorDescription:
    """A flow in kWh in the current quarter: diagnostic, for debugging.

    Without state class, so they do not create statistics.
    """
    return ElectricityFlowSensorDescription(
        key=key,
        translation_key=key,
        value_fn=value_fn,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=OUTPUT_PRECISION,
        entity_category=EntityCategory.DIAGNOSTIC,
    )


def _result_fn(key: str) -> Callable[[ElectricityFlowEngine], float]:
    return lambda engine: float(getattr(engine.result, key))


# Calculated flows of the totals (the "EF Output ..." sensors of the package)
OUTPUT_SENSORS: tuple[ElectricityFlowSensorDescription, ...] = tuple(
    _period_sensor(key, _result_fn(key)) for key in OUTPUT_KEYS
)
# What a consumer used, and the rest of the house (not measured by a consumer)
CONSUMPTION_SENSOR = _period_sensor(
    CONSUMPTION_KEY,
    lambda engine: 0.0,
)
REST_SENSOR = _period_sensor(
    REST_KEY, lambda engine: float(engine.rest_result.get(CONSUMPTION_KEY, 0.0))
)
_OUTPUTS_BY_KEY = {
    description.key: description for description in (*OUTPUT_SENSORS, CONSUMPTION_SENSOR)
}


def subentry_device(entry: ElectricityFlowConfigEntry, subentry_id: str, name: str) -> DeviceInfo:
    """Return the device of a sub-entry: the house, grid, a solar set or a battery."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{subentry_id}")},
        name=name,
        entry_type=DeviceEntryType.SERVICE,
    )


def unit_device(entry: ElectricityFlowConfigEntry, unit: Unit) -> DeviceInfo:
    """Return the device of the grid, a solar set or a battery (named after the sub-entry)."""
    return subentry_device(entry, unit.id, unit.name)


def _unit_value_fn(unit_id: str, key: str) -> Callable[[ElectricityFlowEngine], float]:
    """Return a value function that reads the flows of a device."""

    def value_fn(engine: ElectricityFlowEngine) -> float:
        return engine.unit_results.get(unit_id, {}).get(key, 0.0)

    return value_fn


def unit_descriptions(unit: Unit) -> list[ElectricityFlowSensorDescription]:
    """Return the flow sensors of a device.

    The flows of a consumer are named after it ("Solar to <name>", "<name>").
    """
    return [
        replace(
            _OUTPUTS_BY_KEY[key],
            value_fn=_unit_value_fn(unit.id, key),
            translation_key=f"consumer_{key}" if unit.is_consumer else key,
        )
        for key in KIND_FLOWS[unit.kind]
    ]


def _unit_energy_entity_id(unit: Unit, key: str) -> str:
    if unit.is_consumer:
        return consumer_energy_entity_id(key, unit.name)
    return energy_entity_id(key, unit.name)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ElectricityFlowConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors of the totals and of every device.

    Sensors of this integration that are no longer made (a removed price, the
    diagnostic sensors switched off, old versions) are removed.
    """
    engine = entry.runtime_data
    diagnostic = bool(entry.options.get(CONF_DIAGNOSTIC_SENSORS, False))
    currency = currency_symbol(hass.config.currency)
    # The house (a sub-entry made at setup) has the totals
    house = house_subentry(entry)
    house_id = house.subentry_id if house is not None else ""
    device = subentry_device(entry, house_id, house.title if house is not None else "House")

    groups: list[tuple[list[SensorEntity], str | None]] = []
    sensors: list[SensorEntity] = []
    if diagnostic:
        sensors += [
            _with_entity_id(
                ElectricityFlowSensor(
                    engine, f"{entry.entry_id}_{house_id}_{description.key}", device, description
                ),
                energy_entity_id(description.key),
            )
            for description in (*OUTPUT_SENSORS, *((REST_SENSOR,) if engine.consumers else ()))
        ]
    sensors += _cost_sensors(
        engine,
        entry,
        None,
        device,
        currency,
        sorted_keys(engine.main_cost_keys),
        None,
        id_part=house_id,
    )
    groups.append((sensors, house_id or None))

    # The grid, every solar set, battery and consumer is a sub-entry with its own device
    for unit in engine.units:
        unit_dev = unit_device(entry, unit)
        unit_sensors: list[SensorEntity] = []
        if diagnostic:
            unit_sensors += [
                _with_entity_id(
                    ElectricityFlowSensor(
                        engine,
                        f"{entry.entry_id}_{unit.id}_{description.key}",
                        unit_dev,
                        description,
                        {"name": unit.name},
                    ),
                    _unit_energy_entity_id(unit, description.key),
                    # The entity id of version 0.12.0
                    energy_entity_id(description.key, unit.name)
                    if unit.kind == KIND_CONSUMER
                    else None,
                )
                for description in unit_descriptions(unit)
            ]
        keys = sorted_keys(engine.unit_cost_keys(unit))
        if engine.unit_has_total(unit):
            keys.append(TOTAL_KEY)
        unit_sensors += _cost_sensors(engine, entry, unit.id, unit_dev, currency, keys, unit.name)
        if unit.has_modes:
            # A device with only a stand-by power has no current mode to show
            if unit.kind == KIND_HEAT_PUMP or unit.mode_sensor:
                unit_sensors.append(
                    _with_entity_id(
                        ElectricityFlowModeSensor(engine, entry, unit, unit_dev),
                        mode_entity_id(unit.name),
                    )
                )
            unit_sensors += _mode_sensors(
                engine,
                entry,
                unit,
                unit_dev,
                currency,
                engine.unit_modes(unit),
                diagnostic=diagnostic,
            )
        if unit.energy_sensors:
            keys = energy_keys(unit, engine.unit_modes(unit) if unit.has_modes else ())
            unit_sensors += _energy_sensors(engine, entry, unit, unit_dev, keys)
        # Only a battery with a state of charge sensor gets a price of its content
        if unit.kind == KIND_BATTERY and unit.soc_sensor and engine.has_prices:
            unit_sensors.append(
                _with_entity_id(
                    ElectricityFlowStockPriceSensor(engine, entry, unit, unit_dev),
                    stock_price_entity_id(unit.name),
                )
            )
        groups.append((unit_sensors, unit.id))

    # Remove the sensors that are not made any more
    wanted = {sensor.unique_id for group, _ in groups for sensor in group}
    registry = er.async_get(hass)
    _rename_old_entity_ids(registry, [sensor for group, _ in groups for sensor in group])
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.domain == "sensor" and reg_entry.unique_id not in wanted:
            registry.async_remove(reg_entry.entity_id)
    # The main device of older versions is replaced by the house
    devices = dr.async_get(hass)
    for old in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if (DOMAIN, entry.entry_id) in old.identifiers:
            devices.async_remove_device(old.id)

    for group, subentry_id in groups:
        if subentry_id is None:
            async_add_entities(group)
        else:
            async_add_entities(group, config_subentry_id=subentry_id)

    @callback
    def add_mode(unit: Unit, mode: str) -> None:
        """Make the sensors of a mode a device reports for the first time."""
        unit_dev = unit_device(entry, unit)
        new = _mode_sensors(engine, entry, unit, unit_dev, currency, [mode], diagnostic=diagnostic)
        if unit.energy_sensors:
            new += _energy_sensors(engine, entry, unit, unit_dev, [mode])
        if new:
            async_add_entities(new, config_subentry_id=unit.id)

    entry.async_on_unload(engine.async_add_mode_listener(add_mode))


def _mode_translation(unit: Unit, mode: str) -> str:
    """Return the start of the translation key of a sensor of a mode."""
    if unit.kind == KIND_HEAT_PUMP or mode in (MODE_OTHER, MODE_STANDBY):
        return f"heat_pump_{mode}"
    return "device_mode"


def _mode_sensors(
    engine: ElectricityFlowEngine,
    entry: ElectricityFlowConfigEntry,
    unit: Unit,
    device: DeviceInfo,
    currency: str,
    modes: list[str],
    *,
    diagnostic: bool,
) -> list[SensorEntity]:
    """Return the sensors of modes of a device.

    The costs per mode (when the house has costs) and, with the diagnostic
    sensors, the kWh per mode in the current quarter.
    """
    sensors: list[SensorEntity] = []
    if engine.unit_has_total(unit):
        for mode in modes:
            for period in (PERIOD_DAY, PERIOD_MONTH):
                sensor = ElectricityFlowCostSensor(
                    engine, entry, mode, period, currency, device, unit.id
                )
                sensor._attr_translation_key = f"{_mode_translation(unit, mode)}_cost_{period}"
                sensor._attr_translation_placeholders = {
                    "currency": currency,
                    "name": unit.name,
                    "mode": engine.mode_name(unit.id, mode),
                }
                sensors.append(
                    _with_entity_id(sensor, mode_cost_entity_id(mode, period, unit.name))
                )
    if diagnostic:
        for mode in modes:
            description = _period_sensor(mode, _mode_value_fn(unit.id, mode))
            sensors.append(
                _with_entity_id(
                    ElectricityFlowSensor(
                        engine,
                        f"{entry.entry_id}_{unit.id}_{mode}",
                        device,
                        replace(description, translation_key=_mode_translation(unit, mode)),
                        {"name": unit.name, "mode": engine.mode_name(unit.id, mode)},
                    ),
                    mode_quarter_entity_id(mode, unit.name),
                )
            )
    return sensors


def energy_keys(unit: Unit, modes: Iterable[str] = ()) -> list[str]:
    """Return the keys of the kWh sensors of a device for the day and month.

    A consumer: what it used ("total") and its share of every flow to home, one
    with modes also every mode. Another device: its flows.
    """
    if not unit.is_consumer:
        return list(KIND_FLOWS[unit.kind])
    return [TOTAL_KEY, *modes, *HOME_FLOWS]


def _energy_sensors(
    engine: ElectricityFlowEngine,
    entry: ElectricityFlowConfigEntry,
    unit: Unit,
    device: DeviceInfo,
    keys: list[str],
) -> list[SensorEntity]:
    """Return the kWh sensors of keys of a device for today and this month."""
    sensors: list[SensorEntity] = []
    for key in keys:
        if key == TOTAL_KEY:
            translation_key = "total_energy"
        elif not unit.is_consumer:
            translation_key = f"{key}_energy"
        elif key in HOME_FLOWS:
            translation_key = f"consumer_{key}_energy"
        else:
            translation_key = f"{_mode_translation(unit, key)}_energy"
        for period in (PERIOD_DAY, PERIOD_MONTH):
            energy = ElectricityFlowEnergySensor(engine, entry, key, period, device, unit.id)
            energy._attr_translation_key = f"{translation_key}_{period}"
            energy._attr_translation_placeholders = {
                "name": unit.name,
                "mode": engine.mode_name(unit.id, key),
            }
            sensors.append(
                _with_entity_id(
                    energy,
                    device_energy_entity_id(key, period, unit.name, consumer=unit.is_consumer),
                )
            )
    return sensors


def _mode_value_fn(unit_id: str, mode: str) -> Callable[[ElectricityFlowEngine], float]:
    """Return a value function that reads the kWh of a mode of a device."""

    def value_fn(engine: ElectricityFlowEngine) -> float:
        return engine.mode_results.get(unit_id, {}).get(mode, 0.0)

    return value_fn


def sorted_keys(keys: Iterable[str]) -> list[str]:
    """Return flow keys in the order of the outputs (the rest of the house last)."""
    return [key for key in (*OUTPUT_KEYS, REST_KEY) if key in set(keys)]


# Sensor -> the entity id an older version gave it (renamed once to the new one)
_OLD_ENTITY_IDS: dict[int, str] = {}


def _with_entity_id[T: SensorEntity](
    sensor: T, entity_id: str, old_entity_id: str | None = None
) -> T:
    """Ask for an entity id in the style of the package (used when first added).

    old_entity_id: the id of an older version, which is changed to entity_id.
    """
    sensor.entity_id = entity_id
    if old_entity_id is not None and old_entity_id != entity_id:
        _OLD_ENTITY_IDS[id(sensor)] = old_entity_id
    return sensor


@callback
def _rename_old_entity_ids(registry: er.EntityRegistry, sensors: list[SensorEntity]) -> None:
    """Give sensors that still have the entity id of an older version the new one.

    Only when the id is still the one the old version made (an id the user
    changed stays) and the new id is free. The unique id stays the same, so
    the history stays with the sensor.
    """
    for sensor in sensors:
        old = _OLD_ENTITY_IDS.pop(id(sensor), None)
        if old is None or sensor.unique_id is None:
            continue
        current = registry.async_get_entity_id("sensor", DOMAIN, sensor.unique_id)
        if current == old and registry.async_get(sensor.entity_id) is None:
            registry.async_update_entity(old, new_entity_id=sensor.entity_id)


def _cost_sensors(
    engine: ElectricityFlowEngine,
    entry: ElectricityFlowConfigEntry,
    unit_id: str | None,
    device: DeviceInfo,
    currency: str,
    keys: Iterable[str],
    device_name: str | None,
    *,
    id_part: str | None = None,
) -> list[SensorEntity]:
    """Return the day and month cost sensors of the given flows (or total).

    The total of a device is named after it: sensor.ef_price_<name>_day,
    "Day € - <name>".
    """
    sensors: list[SensorEntity] = []
    for key in keys:
        for period in (PERIOD_DAY, PERIOD_MONTH):
            sensor = ElectricityFlowCostSensor(
                engine, entry, key, period, currency, device, unit_id, id_part=id_part
            )
            if key == TOTAL_KEY and device_name:
                sensor._attr_translation_placeholders = {"currency": currency, "name": device_name}
                sensors.append(
                    _with_entity_id(
                        sensor,
                        total_entity_id(period, device_name),
                        cost_entity_id(key, period, device_name),
                    )
                )
            else:
                sensors.append(_with_entity_id(sensor, cost_entity_id(key, period, device_name)))
    return sensors


class ElectricityFlowSensor(SensorEntity):
    """Energy in the current 15 minute period."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    entity_description: ElectricityFlowSensorDescription

    def __init__(
        self,
        engine: ElectricityFlowEngine,
        unique_id: str,
        device: DeviceInfo,
        description: ElectricityFlowSensorDescription,
        placeholders: dict[str, str] | None = None,
    ) -> None:
        """Initialize the sensor."""
        self._engine = engine
        self.entity_description = description
        if placeholders:
            self._attr_translation_placeholders = placeholders
        self._attr_unique_id = unique_id
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        """Register for updates of the engine."""
        self.async_on_remove(self._engine.async_add_listener(self.async_write_ha_state))

    @property
    def native_value(self) -> float:
        """Return the energy of the current period."""
        # Rounded: summed meter deltas carry float noise (0.700000000000728)
        return round(self.entity_description.value_fn(self._engine), OUTPUT_PRECISION) + 0.0


PERIOD_DAY = "day"
PERIOD_MONTH = "month"

_PERIOD_START: dict[str, Callable[[datetime], datetime]] = {
    PERIOD_DAY: day_start,
    PERIOD_MONTH: month_start,
}

# Internal precision of the totals (the frontend shows 2 decimals)
COST_PRECISION = 5


class ElectricityFlowCostSensor(RestoreSensor):
    """Cost (kWh x price per quarter) of one flow, summed per day or month."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    # Change every quarter: keep them out of the recorder database
    _unrecorded_attributes = frozenset(
        {"last_quarter_start", "last_quarter_kwh", "last_quarter_price", "last_quarter_cost"}
    )

    def __init__(
        self,
        engine: ElectricityFlowEngine,
        entry: ElectricityFlowConfigEntry,
        output_key: str,
        period: str,
        currency: str,
        device: DeviceInfo,
        unit_id: str | None = None,
        *,
        id_part: str | None = None,
    ) -> None:
        """Initialize the cost sensor (of a device when unit_id is set).

        output_key is a flow, or TOTAL_KEY for the total of a device.
        """
        self._engine = engine
        self._output_key = output_key
        self._unit_id = unit_id
        self._period = period
        self._period_start_fn = _PERIOD_START[period]
        self._attr_translation_key = f"{output_key}_cost_{period}"
        self._attr_translation_placeholders = {"currency": currency}
        # The sub-entry in the unique id: the device, or the house for the totals
        part = unit_id or id_part
        unit_part = f"{part}_" if part else ""
        self._attr_unique_id = f"{entry.entry_id}_{unit_part}{output_key}_cost_{period}"
        self._attr_device_info = device
        self._total = 0.0
        self._last_reset = self._period_start_fn(dt_util.now())
        self._last_quarter: dict[str, object] = {}

    async def async_added_to_hass(self) -> None:
        """Restore the total and listen for finished quarters."""
        self._attr_native_unit_of_measurement = self.hass.config.currency
        self._attr_icon = currency_icon(self.hass.config.currency)
        last_state = await self.async_get_last_state()
        last_data = await self.async_get_last_sensor_data()
        if last_state is not None and last_data is not None:
            restored_reset = dt_util.parse_datetime(str(last_state.attributes.get("last_reset")))
            if (
                restored_reset is not None
                and dt_util.as_local(restored_reset) == self._last_reset
                and isinstance(last_data.native_value, (int, float))
            ):
                # Same day/month: continue counting. Otherwise start at 0.
                self._total = float(last_data.native_value)
        self.async_on_remove(self._engine.async_add_booking_listener(self._handle_booking))

    @callback
    def _handle_booking(self, booking: QuarterBooking) -> None:
        """Add the cost of the finished quarter and roll over to a new day/month."""
        quarter = self._quarter(booking)
        if quarter is not None:
            cost, details = quarter
            booking_period = self._period_start_fn(dt_util.as_local(booking.quarter_start))
            if booking_period > self._last_reset:
                self._start_period(booking_period)
            if cost is not None and booking_period == self._last_reset:
                self._total += cost
            self._last_quarter = {
                "last_quarter_start": booking.quarter_start.isoformat(),
                **details,
                "last_quarter_cost": cost,
            }
            self.async_write_ha_state()
        # The quarter that ends at midnight belongs to the old day: its final
        # total was written above, only now start the new day/month.
        current = self._period_start_fn(dt_util.now())
        if current > self._last_reset:
            self._start_period(current)
            self.async_write_ha_state()

    def _quarter(self, booking: QuarterBooking) -> tuple[float | None, dict[str, object]] | None:
        """Return the cost of this sensor in a finished quarter, with details.

        None when the quarter has nothing for this sensor.
        """
        if self._output_key == TOTAL_KEY:
            if self._unit_id is None or self._unit_id not in booking.unit_totals:
                return None
            return booking.unit_totals[self._unit_id], {}
        costs = (
            booking.costs if self._unit_id is None else booking.unit_costs.get(self._unit_id, {})
        )
        if (quarter_cost := costs.get(self._output_key)) is None:
            return None
        return quarter_cost.cost, {
            "last_quarter_kwh": quarter_cost.kwh,
            "last_quarter_price": quarter_cost.price,
        }

    @callback
    def _start_period(self, start: datetime) -> None:
        self._total = 0.0
        self._last_reset = start

    @property
    def native_value(self) -> float:
        """Return the total cost of the current day or month."""
        return round(self._total, COST_PRECISION) + 0.0

    @property
    def last_reset(self) -> datetime:
        """Return the start of the current day or month."""
        return self._last_reset

    def _price_source(self) -> str:
        if self._unit_id is None:
            return ""
        for unit in self._engine.units:
            if unit.id == self._unit_id:
                return unit.prices.get(self._output_key, "")
        return ""

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return the price entity and the details of the last quarter."""
        return {
            **_price_source_attributes(self._price_source()),
            **self._last_quarter,
        }


class ElectricityFlowEnergySensor(ElectricityFlowCostSensor):
    """kWh of a device (a flow, a mode or what it used), summed per day or month."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_suggested_display_precision = OUTPUT_PRECISION
    _unrecorded_attributes = frozenset({"last_quarter_start", "last_quarter_kwh"})

    def __init__(
        self,
        engine: ElectricityFlowEngine,
        entry: ElectricityFlowConfigEntry,
        key: str,
        period: str,
        device: DeviceInfo,
        unit_id: str,
    ) -> None:
        """Initialize the sensor: key is "total" or a mode."""
        super().__init__(engine, entry, key, period, "", device, unit_id)
        self._attr_unique_id = f"{entry.entry_id}_{unit_id}_{key}_energy_{period}"
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    async def async_added_to_hass(self) -> None:
        """Restore the total and listen for finished quarters (in kWh)."""
        await super().async_added_to_hass()
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_icon = None

    def _quarter(self, booking: QuarterBooking) -> tuple[float | None, dict[str, object]] | None:
        """Return the kWh of this sensor in a finished quarter."""
        energy = booking.unit_energy.get(self._unit_id or "")
        if energy is None:
            return None
        kwh = energy.get(self._output_key, 0.0)
        return kwh, {"last_quarter_kwh": round(kwh, OUTPUT_PRECISION) + 0.0}

    @property
    def native_value(self) -> float:
        """Return the kWh of the current day or month."""
        return round(self._total, OUTPUT_PRECISION) + 0.0

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return the details of the last quarter."""
        return {k: v for k, v in self._last_quarter.items() if k != "last_quarter_cost"}


class ElectricityFlowStockPriceSensor(SensorEntity):
    """The average price per kWh of the energy that is in a battery now.

    Charging comes in at the price of its source (solar or grid), discharging
    goes out at the average price. Updated every finished quarter.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_translation_key = "stock_price"
    _unrecorded_attributes = frozenset({"stock_kwh", "stock_cost"})

    def __init__(
        self,
        engine: ElectricityFlowEngine,
        entry: ElectricityFlowConfigEntry,
        unit: Unit,
        device: DeviceInfo,
    ) -> None:
        """Initialize the sensor."""
        self._engine = engine
        self._unit_id = unit.id
        self._attr_unique_id = f"{entry.entry_id}_{unit.id}_stock_price"
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        """Update after every finished quarter."""
        currency = self.hass.config.currency
        self._attr_native_unit_of_measurement = f"{currency}/{UnitOfEnergy.KILO_WATT_HOUR}"
        self._attr_icon = currency_icon(currency)
        self.async_on_remove(self._engine.async_add_booking_listener(self._handle_booking))

    @callback
    def _handle_booking(self, booking: QuarterBooking) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """Return the average price of the energy in the battery."""
        price = self._engine.battery_stocks[self._unit_id].price
        return None if price is None else round(price, COST_PRECISION)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return the energy in the battery and what it is worth.

        The cost is that of the whole content at the average price (also the
        part without a price of its own), so cost / kWh is the sensor value.
        """
        stock = self._engine.battery_stocks[self._unit_id]
        price = stock.price
        return {
            "stock_kwh": round(stock.kwh, OUTPUT_PRECISION),
            "stock_cost": None if price is None else round(price * stock.kwh, COST_PRECISION),
        }


class ElectricityFlowModeSensor(SensorEntity):
    """The mode of a device now.

    A heat pump: cooling, heating, other or stand-by. Another device: the
    state of its mode sensor.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self,
        engine: ElectricityFlowEngine,
        entry: ElectricityFlowConfigEntry,
        unit: Unit,
        device: DeviceInfo,
    ) -> None:
        """Initialize the sensor."""
        self._engine = engine
        self._unit_id = unit.id
        self._attr_unique_id = f"{entry.entry_id}_{unit.id}_mode"
        self._unit = unit
        self._attr_translation_key = (
            "heat_pump_mode" if unit.kind == KIND_HEAT_PUMP else "device_current_mode"
        )
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        """Register for updates of the engine."""
        self.async_on_remove(self._engine.async_add_listener(self.async_write_ha_state))

    @property
    def options(self) -> list[str]:
        """Return the modes the device can be in."""
        if self._unit.kind == KIND_HEAT_PUMP:
            return list(MODES)
        modes = dict.fromkeys((*self._engine.unit_modes(self._unit), MODE_STANDBY))
        return [self._engine.mode_name(self._unit_id, mode) for mode in modes]

    @property
    def native_value(self) -> str | None:
        """Return the mode now."""
        if (mode := self._engine.current_mode(self._unit_id)) is None:
            return None
        return self._engine.mode_name(self._unit_id, mode)


def _price_source_attributes(source: str) -> dict[str, str]:
    """Return the price entity or the price template as attribute."""
    if not source:
        # A total of devices with each their own price, or charging a battery
        return {}
    if source.startswith(TEMPLATE_PREFIX):
        return {"price_template": source.removeprefix(TEMPLATE_PREFIX)}
    return {"price_entity": source}


_CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥", "INR": "₹"}


def currency_symbol(currency: str) -> str:
    """Return the sign of a currency code (or the code itself)."""
    return _CURRENCY_SYMBOLS.get(currency, currency)


# Icon of the cost sensors: the sign of the currency of Home Assistant
_CURRENCY_ICONS = {
    "EUR": "mdi:currency-eur",
    "USD": "mdi:currency-usd",
    "GBP": "mdi:currency-gbp",
    "JPY": "mdi:currency-jpy",
    "INR": "mdi:currency-inr",
    "CNY": "mdi:currency-cny",
    "KRW": "mdi:currency-krw",
    "TRY": "mdi:currency-try",
    "CHF": "mdi:currency-fra",
}


def currency_icon(currency: str) -> str:
    """Return the icon of a currency (a cash icon when it has no own sign)."""
    return _CURRENCY_ICONS.get(currency, "mdi:cash")
