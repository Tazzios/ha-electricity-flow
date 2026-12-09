"""Engine that replaces the utility meters and the trigger based template.

For every configured source sensor (a cumulative energy meter) the engine keeps
track of how much energy was added in each minute of the current 15 minute
period. The energy of a reading is spread over the time since the previous
reading (at most a few minutes), so meters that update at different rates
still line up. On every change of a source sensor the flows of every minute
are recalculated and added up for the quarter, and the sensors are updated.
At every quarter (hh:00, hh:15, hh:30, hh:45) the costs are booked and the
period is reset.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components.sensor import ATTR_LAST_RESET
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfEnergy,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers.event import (
    TrackTemplate,
    TrackTemplateResult,
    async_call_later,
    async_track_state_change_event,
    async_track_template_result,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util

from .battery_stock import BatteryStock, soc_to_kwh
from .calculation import (
    BATTERY_CHARGE_FLOWS,
    BATTERY_DISCHARGE_FLOWS,
    ConsumerSplit,
    FlowInput,
    FlowResult,
    add_results,
    calculate_flow,
    fit_to_house,
    split_battery,
    split_consumers,
    split_solar,
    spread_energy,
)
from .const import (
    CONF_BATTERY_CHARGE_SENSORS,
    CONF_BATTERY_DISCHARGE_SENSORS,
    CONF_CONSUMER_SENSORS,
    CONF_GRID_EXPORT_SENSOR,
    CONF_GRID_IMPORT_SENSOR,
    CONF_SOLAR_SENSORS,
    CONSUMPTION_KEY,
    DOMAIN,
    HOME_FLOWS,
    MAX_SPREAD_SECONDS,
    MODE_COOLING,
    MODE_HEATING,
    MODE_OTHER,
    MODE_STANDBY,
    MODE_UNAVAILABLE_SECONDS,
    OUTPUT_PRECISION,
    PERIOD_MINUTES,
    REST_KEY,
    ROLE_BATTERY_CHARGE,
    ROLE_BATTERY_DISCHARGE,
    ROLE_CONSUMER,
    ROLE_GRID_EXPORT,
    ROLE_GRID_IMPORT,
    ROLE_SOLAR,
    SLOT_SECONDS,
    SLOTS_PER_PERIOD,
    STORAGE_VERSION,
    TOTAL_KEY,
)
from .cost import (
    PriceAverager,
    QuarterBooking,
    QuarterCost,
    combine_costs,
    price_currency,
    price_factor,
    signed_total,
)
from .issues import TEMPLATE_PREFIX, IssueTracker, price_key
from .modes import ModeTimeline, combined_mode, device_mode, entity_mode
from .units import (
    FLOW_SOURCE,
    KIND_BATTERY,
    KIND_FLOWS,
    KIND_GRID,
    KIND_HEAT_PUMP,
    Unit,
    sources_from_entry,
    units_from_entry,
)

_LOGGER = logging.getLogger(__name__)

# Precision of the flows of one minute; only the sum per quarter is rounded
# to OUTPUT_PRECISION, so rounding errors do not add up over the minutes.
SLOT_PRECISION = 9

# Conversion factors to kWh
UNIT_TO_KWH: dict[str, float] = {
    UnitOfEnergy.WATT_HOUR: 0.001,
    UnitOfEnergy.KILO_WATT_HOUR: 1.0,
    UnitOfEnergy.MEGA_WATT_HOUR: 1000.0,
}

# A drop of the meter value below this fraction of the previous value is seen
# as a meter reset (for example a "per day" counter at midnight). Smaller drops
# are treated as measurement noise and ignored.
RESET_THRESHOLD = 0.5

# One update of a meter can not plausibly add more energy than this (kWh).
# Larger jumps come from a meter that briefly reported 0 or a wrong value (or
# was unavailable for a long time) and are ignored instead of being booked in
# one quarter.
MAX_DELTA_KWH = 10.0

# A consumer whose meter measured more than this fraction above what fitted in
# the house consumption during a day gets a repair issue (not for very small
# amounts, to avoid noise).
CONSUMER_OVER_FRACTION = 0.05
CONSUMER_OVER_MIN_KWH = 0.5


def period_start(moment: datetime) -> datetime:
    """Return the start of the 15 minute period that contains moment."""
    return moment.replace(
        minute=(moment.minute // PERIOD_MINUTES) * PERIOD_MINUTES,
        second=0,
        microsecond=0,
    )


def sources_from_config(config: dict[str, Any]) -> dict[str, list[str]]:
    """Map every role to the list of configured entity ids (no duplicates).

    config has the meters in the flat format of sources_from_entry.
    """

    def meters(key: str) -> list[str]:
        value = config.get(key) or []
        return list(dict.fromkeys([value] if isinstance(value, str) else value))

    return {
        ROLE_SOLAR: meters(CONF_SOLAR_SENSORS),
        ROLE_BATTERY_CHARGE: meters(CONF_BATTERY_CHARGE_SENSORS),
        ROLE_BATTERY_DISCHARGE: meters(CONF_BATTERY_DISCHARGE_SENSORS),
        ROLE_GRID_IMPORT: meters(CONF_GRID_IMPORT_SENSOR),
        ROLE_GRID_EXPORT: meters(CONF_GRID_EXPORT_SENSOR),
        # Not part of the flow calculation: the consumers share the house
        ROLE_CONSUMER: meters(CONF_CONSUMER_SENSORS),
    }


def state_to_kwh(state: State | None) -> float | None:
    """Return the value of a meter state in kWh, or None if not usable."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit is None:
        # Assumption: sensors without a unit are in kWh
        return value
    factor = UNIT_TO_KWH.get(unit)
    if factor is None:
        _LOGGER.warning(
            "Sensor %s has unsupported unit %s, expected Wh, kWh or MWh",
            state.entity_id,
            unit,
        )
        return None
    return value * factor


def template_result_to_price(result: Any) -> float | None:
    """Return the rendered template as price per kWh, or None if not a number."""
    if isinstance(result, TemplateError):
        return None
    try:
        return float(result)
    except (TypeError, ValueError):
        return None


def state_to_price(state: State | None) -> float | None:
    """Return the price per kWh of a price state, or None if not usable."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    factor = price_factor(state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
    if factor is None:
        _LOGGER.warning(
            "Price entity %s has unsupported unit %s, expected a price per kWh",
            state.entity_id,
            state.attributes.get(ATTR_UNIT_OF_MEASUREMENT),
        )
        return None
    return value * factor


def create_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the store with the period state of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


class ElectricityFlowEngine:
    """Collects the period energy per source and calculates the flows."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the engine."""
        self.hass = hass
        self.entry = entry
        # The grid, solar sets and batteries, each a device (sub-entry) with
        # the prices of the flows it is the source of
        self.units: list[Unit] = units_from_entry(entry)
        self.sources = sources_from_config(sources_from_entry(entry))
        # unit id -> flow key -> energy of that unit in the current period
        self.unit_results: dict[str, dict[str, float]] = {}
        # The consumers (devices in the house, also heat pumps) and the rest of the house
        self.consumers: list[Unit] = [unit for unit in self.units if unit.is_consumer]
        self.rest_result: dict[str, float] = {}
        self.consumer_split = ConsumerSplit()
        # The devices with modes (heat pumps, devices with a mode sensor or
        # stand-by power): their mode over time and their share per mode
        # (a ConsumerSplit with the modes as consumers)
        self.mode_units: list[Unit] = [unit for unit in self.units if unit.has_modes]
        self._timelines: dict[str, ModeTimeline] = {u.id: ModeTimeline() for u in self.mode_units}
        # Unit id -> key -> name of the modes seen so far (a mode gets its
        # sensors when it occurs for the first time)
        self.known_modes: dict[str, dict[str, str]] = {u.id: {} for u in self.mode_units}
        # unit id -> (last known mode, moment its mode sensor became unavailable)
        self._device_values: dict[str, tuple[str | None, datetime | None]] = {}
        self._mode_listeners: list[Callable[[Unit, str], None]] = []
        # mode entity -> (last known mode, moment it became unavailable)
        self._entity_modes: dict[str, tuple[str | None, datetime | None]] = {}
        self.mode_split: dict[str, ConsumerSplit] = {}
        # unit id -> mode -> kWh in the current period
        self.mode_results: dict[str, dict[str, float]] = {}
        self._mode_timer: Callable[[], None] | None = None
        # Maximum spread (seconds) of the meters of consumers that set their own
        self._spread_seconds: dict[str, int] = {
            meter: unit.spread_seconds for unit in self.consumers for meter in unit.consumption
        }
        # Per consumer the kWh measured and the kWh that fitted in the house,
        # in the finished quarters of the current day (for the repair issue)
        self._day: str = dt_util.now().date().isoformat()
        self._day_measured: dict[str, float] = {}
        self._day_counted: dict[str, float] = {}
        # Consumers whose meter was too high on the last finished day
        self._too_high: dict[str, int] = {}
        self.period_start: datetime = period_start(dt_util.now())
        self.result = FlowResult()
        self.period_input = FlowInput()
        # Costs of the last finished quarter (None until the first one ends)
        self.last_booking: QuarterBooking | None = None
        # battery id -> the energy in the battery and what it cost
        self.battery_stocks: dict[str, BatteryStock] = {
            unit.id: BatteryStock() for unit in self._units_of(KIND_BATTERY)
        }

        # last seen meter value (kWh) and the moment it was seen, per entity
        self._last_value: dict[str, float] = {}
        self._last_time: dict[str, datetime] = {}
        # energy per minute (slot) of the current period, per entity
        self._slot_energy: dict[str, list[float]] = {}
        # last seen last_reset attribute per entity (meters that report resets)
        self._source_reset: dict[str, str] = {}
        # price source -> average price of the current period
        self._price_avg: dict[str, PriceAverager] = {
            source: PriceAverager() for source in {s for u in self.units for s in u.prices.values()}
        }

        self._listeners: list[Callable[[], None]] = []
        self._booking_listeners: list[Callable[[QuarterBooking], None]] = []
        self._store: Store[dict[str, Any]] = create_store(hass, entry.entry_id)
        self.issues = IssueTracker(hass)

    def _units_of(self, kind: str) -> list[Unit]:
        return [unit for unit in self.units if unit.kind == kind]

    @property
    def total_price_keys(self) -> set[str]:
        """Return the flows of the totals that have costs.

        A flow has costs when one of its sources has a price. The house has
        costs when one of the flows to home has.
        """
        keys = {key for unit in self.units for key in unit.prices}
        if keys & set(HOME_FLOWS):
            keys.add("house")
            if self.consumers:
                keys.add(REST_KEY)
        return keys

    @property
    def has_prices(self) -> bool:
        """Return whether any price is set."""
        return bool(self._price_avg)

    @property
    def main_cost_keys(self) -> set[str]:
        """Return the cost sensors of the main device: the house (and its rest).

        The costs of every flow are on the device it comes from.
        """
        return self.total_price_keys & {"house", REST_KEY}

    def unit_cost_keys(self, unit: Unit) -> set[str]:
        """Return the flows of a device with a cost sensor: the ones it has a price for.

        Charging a battery is not a sensor of the battery (that would double
        the sensor of the source), but it is part of the battery total.
        """
        return set(unit.prices)

    def unit_has_total(self, unit: Unit) -> bool:
        """Return whether a device gets a total cost sensor."""
        keys = set(self.unit_cost_keys(unit))
        if unit.is_consumer:
            # The same prices as the house: the sources of the flows to home
            return "house" in self.total_price_keys
        if unit.kind == KIND_BATTERY:
            keys |= {"solar_to_battery", "grid_to_battery"} & self.total_price_keys
        if unit.kind == KIND_GRID:
            keys |= {"solar_to_grid", "battery_to_grid"} & self.total_price_keys
        return bool(keys)

    @property
    def entity_ids(self) -> list[str]:
        """Return all source entity ids (without duplicates)."""
        seen: dict[str, None] = {}
        for entity_ids in self.sources.values():
            for entity_id in entity_ids:
                seen[entity_id] = None
        return list(seen)

    # ------------------------------------------------------------------ setup

    async def async_start(self) -> None:
        """Restore state, take the first readings and start listening."""
        await self._async_restore()
        for battery in self._units_of(KIND_BATTERY):
            self.sync_battery_stock(battery)

        self.issues.check_duplicates(self.sources)
        self._update_consumer_issues()
        self._start_modes()
        for entity_id in self.entity_ids:
            self._process_state(entity_id, self.hass.states.get(entity_id))
        self._recalculate()

        now = dt_util.now()
        price_entities = [s for s in self._price_avg if not s.startswith(TEMPLATE_PREFIX)]
        for entity_id in price_entities:
            state = self.hass.states.get(entity_id)
            self._check_price_entity(entity_id, state)
            self._price_avg[entity_id].update(state_to_price(state), now)

        self.entry.async_on_unload(
            async_track_state_change_event(self.hass, self.entity_ids, self._handle_source_change)
        )
        if mode_entities := self.mode_entity_ids:
            self.entry.async_on_unload(self._cancel_mode_timer)
            self.entry.async_on_unload(
                async_track_state_change_event(self.hass, mode_entities, self._handle_mode_change)
            )
        if price_entities:
            self.entry.async_on_unload(
                async_track_state_change_event(self.hass, price_entities, self._handle_price_change)
            )
        for source in self._price_avg:
            if source.startswith(TEMPLATE_PREFIX):
                self._track_price_template(source)
        self.entry.async_on_unload(
            async_track_time_change(
                self.hass,
                self._handle_new_period,
                minute=list(range(0, 60, PERIOD_MINUTES)),
                second=0,
            )
        )

    async def _async_restore(self) -> None:
        """Continue the current period after a restart of Home Assistant."""
        data = await self._store.async_load()
        if not data:
            return
        try:
            stored_start = dt_util.parse_datetime(data["period_start"])
        except (KeyError, TypeError):
            return
        same_period = stored_start is not None and stored_start == self.period_start
        self._restore_consumer_day(data)
        self._restore_modes(data)
        stocks = data.get("battery_stocks", {})
        for battery_id in self.battery_stocks:
            if isinstance(stocks, dict) and battery_id in stocks:
                self.battery_stocks[battery_id] = BatteryStock.from_dict(stocks[battery_id])
        prices = data.get("prices", {})
        for entity_id, averager in self._price_avg.items():
            if isinstance(prices.get(entity_id), dict):
                averager.restore(prices[entity_id], same_period)
        if not same_period:
            # A different period, the energy in between can not be assigned
            return
        configured = set(self.entity_ids)
        self._last_value = {
            k: float(v) for k, v in data.get("last_value", {}).items() if k in configured
        }
        for k, v in data.get("last_time", {}).items():
            moment = dt_util.parse_datetime(str(v))
            if k in configured and moment is not None:
                self._last_time[k] = moment
        slots = data.get("slot_energy", {})
        for k, v in data.get("period_energy", {}).items():
            if k not in configured:
                continue
            stored = slots.get(k)
            if isinstance(stored, list) and len(stored) == SLOTS_PER_PERIOD:
                self._slot_energy[k] = [float(x) for x in stored]
            else:
                # Stored by a version without minutes: spread over the minutes so far
                self._slot_energy[k] = [0.0] * SLOTS_PER_PERIOD
                for index, energy in spread_energy(
                    float(v),
                    0.0,
                    (dt_util.now() - self.period_start).total_seconds(),
                    SLOTS_PER_PERIOD,
                    SLOT_SECONDS,
                ).items():
                    self._slot_energy[k][index] += energy
        self._source_reset = {
            k: str(v) for k, v in data.get("source_reset", {}).items() if k in configured
        }

    def _restore_modes(self, data: dict[str, Any]) -> None:
        """Take the modes seen before (only those of the same mode sensor)."""
        stored = data.get("device_modes", {})
        for unit in self.mode_units:
            if unit.id not in self.known_modes:
                continue
            found = stored.get(unit.id)
            if isinstance(found, dict) and found.get("sensor") == unit.mode_sensor:
                self.known_modes[unit.id].update(found.get("modes", {}))

    def _restore_consumer_day(self, data: dict[str, Any]) -> None:
        """Continue the daily check of the consumer meters (same day only)."""
        consumers = {unit.id for unit in self.consumers}
        too_high = data.get("consumer_too_high", {})
        if isinstance(too_high, dict):
            self._too_high = {k: int(v) for k, v in too_high.items() if k in consumers}
        day = data.get("consumer_day", {})
        if not isinstance(day, dict) or day.get("day") != self._day:
            return
        for target, key in ((self._day_measured, "measured"), (self._day_counted, "counted")):
            values = day.get(key, {})
            if isinstance(values, dict):
                target.update({k: float(v) for k, v in values.items() if k in consumers})

    async def async_save(self) -> None:
        """Write the period state now (on unload), instead of delayed."""
        await self._store.async_save(self._data_to_save())

    def _data_to_save(self) -> dict[str, Any]:
        now = dt_util.now()
        return {
            "period_start": self.period_start.isoformat(),
            "last_value": self._last_value,
            "last_time": {k: v.isoformat() for k, v in self._last_time.items()},
            "period_energy": {k: sum(v) for k, v in self._slot_energy.items()},
            "slot_energy": self._slot_energy,
            "source_reset": self._source_reset,
            "consumer_day": {
                "day": self._day,
                "measured": self._day_measured,
                "counted": self._day_counted,
            },
            "consumer_too_high": self._too_high,
            "device_modes": {
                unit.id: {"sensor": unit.mode_sensor, "modes": self.known_modes[unit.id]}
                for unit in self.mode_units
                if unit.id in self.known_modes
            },
            "prices": {
                entity_id: averager.as_dict(now) for entity_id, averager in self._price_avg.items()
            },
            "battery_stocks": {
                battery_id: stock.as_dict() for battery_id, stock in self.battery_stocks.items()
            },
        }

    # -------------------------------------------------------------- listeners

    @callback
    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        """Register a callback that is called after every recalculation."""
        self._listeners.append(update_callback)

        @callback
        def remove() -> None:
            self._listeners.remove(update_callback)

        return remove

    @callback
    def async_add_booking_listener(
        self, booking_callback: Callable[[QuarterBooking], None]
    ) -> Callable[[], None]:
        """Register a callback that is called when a quarter has been finished."""
        self._booking_listeners.append(booking_callback)

        @callback
        def remove() -> None:
            self._booking_listeners.remove(booking_callback)

        return remove

    @callback
    def _notify(self) -> None:
        for update_callback in list(self._listeners):
            update_callback()

    # ----------------------------------------------------------------- events

    @callback
    def _handle_source_change(self, event: Event[EventStateChangedData]) -> None:
        """Handle a new value of a source meter."""
        # Safety net: if the quarter timer has not fired yet (it runs at
        # second 0), make sure energy is not booked in an old period.
        if period_start(dt_util.now()) != self.period_start:
            self._start_new_period(dt_util.now())
        self._process_state(event.data["entity_id"], event.data["new_state"])
        self._recalculate()
        self._notify()

    @callback
    def _handle_new_period(self, now: datetime) -> None:
        """Reset all period counters at hh:00, hh:15, hh:30 and hh:45."""
        self.issues.check_unusable(now)
        if period_start(now) == self.period_start:
            return
        self._start_new_period(now)
        self._recalculate()
        self._notify()

    @callback
    def _track_price_template(self, source: str) -> None:
        """Follow the result of a price template (re-rendered on every change)."""
        template = Template(source.removeprefix(TEMPLATE_PREFIX), self.hass)

        @callback
        def _template_changed(
            event: Event[EventStateChangedData] | None,
            updates: list[TrackTemplateResult],
        ) -> None:
            price = template_result_to_price(updates[-1].result)
            self.issues.usable(price_key(source), price is not None, dt_util.now())
            if price is None:
                _LOGGER.warning(
                    "Price template %s did not give a number: %s",
                    template.template,
                    updates[-1].result,
                )
            self._price_update(source, price)

        info = async_track_template_result(
            self.hass, [TrackTemplate(template, None)], _template_changed
        )
        info.async_refresh()
        self.entry.async_on_unload(info.async_remove)

    @callback
    def _handle_price_change(self, event: Event[EventStateChangedData]) -> None:
        """Track a new value of a price entity for the average of the quarter."""
        entity_id = event.data["entity_id"]
        self._check_price_entity(entity_id, event.data["new_state"])
        self._price_update(entity_id, state_to_price(event.data["new_state"]))

    @callback
    def _check_price_entity(self, entity_id: str, state: State | None) -> None:
        """Update the repair issues of a price entity."""
        unit = None if state is None else state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        bad_unit = state is not None and price_factor(unit) is None
        self.issues.price_unit(entity_id, unit if bad_unit else None)
        self.issues.price_currency(entity_id, None if bad_unit else price_currency(unit))
        # A wrong unit has its own issue, so it does not count as unavailable
        usable = bad_unit or state_to_price(state) is not None
        self.issues.usable(price_key(entity_id), usable, dt_util.now())

    @callback
    def _price_update(self, source: str, price: float | None) -> None:
        now = dt_util.now()
        if period_start(now) != self.period_start:
            # The quarter timer has not run yet: finish the old quarter first
            self._start_new_period(now)
            self._recalculate()
            self._notify()
        averager = self._price_avg.get(source)
        if averager is not None:
            averager.update(price, now)
            self._store.async_delay_save(self._data_to_save, 10)

    @callback
    def _start_new_period(self, now: datetime) -> None:
        self._book_finished_period(period_start(now))
        self._finish_consumer_quarter(period_start(now))
        self.period_start = period_start(now)
        self._slot_energy = {}
        for timeline in self._timelines.values():
            timeline.prune(self.period_start)

    # ------------------------------------------------------------------ modes

    @property
    def mode_entity_ids(self) -> list[str]:
        """Return the entities that tell the modes (no duplicates)."""
        return list(dict.fromkeys(e for unit in self.mode_units for e in unit.mode_entities))

    def unit_modes(self, unit: Unit) -> list[str]:
        """Return the modes of a device with modes (the built-in ones last)."""
        modes: list[str]
        if unit.kind == KIND_HEAT_PUMP:
            known = self.known_modes.get(unit.id, {})
            modes = [m for m in (MODE_COOLING, MODE_HEATING) if m in known]
            modes.append(MODE_OTHER)
            if unit.standby_power is not None or MODE_STANDBY in known:
                modes.append(MODE_STANDBY)
            return modes
        known = self.known_modes.get(unit.id, {})
        modes = [key for key in known if key != MODE_STANDBY]
        modes.append(MODE_OTHER)
        if unit.standby_power is not None or MODE_STANDBY in known:
            modes.append(MODE_STANDBY)
        return modes

    def mode_name(self, unit_id: str, mode: str) -> str:
        """Return the name of a mode: the state it came from, or the built-in key."""
        if mode in (MODE_OTHER, MODE_STANDBY):
            return mode
        return self.known_modes.get(unit_id, {}).get(mode, mode)

    @callback
    def forget_modes(self, unit_id: str, modes: list[str]) -> None:
        """Remove modes of a device; one that comes back is made again."""
        for mode in modes:
            self.known_modes.get(unit_id, {}).pop(mode, None)
        self._store.async_delay_save(self._data_to_save, 10)

    @callback
    def async_add_mode_listener(
        self, mode_callback: Callable[[Unit, str], None]
    ) -> Callable[[], None]:
        """Register a callback that is called when a device gets a new mode."""
        self._mode_listeners.append(mode_callback)

        @callback
        def remove() -> None:
            self._mode_listeners.remove(mode_callback)

        return remove

    def current_mode(self, unit_id: str) -> str | None:
        """Return the mode of a device now (None for a device without modes)."""
        timeline = self._timelines.get(unit_id)
        return None if timeline is None else timeline.current

    @callback
    def _start_modes(self) -> None:
        """Take the modes at start: they count from the start of the period."""
        now = dt_util.now()
        for entity_id in self.mode_entity_ids:
            self._set_mode_state(entity_id, self.hass.states.get(entity_id), now)
        for unit in self.mode_units:
            mode = self._unit_mode(unit, now)
            self._learn_heat_pump_mode(unit, mode)
            self._timelines[unit.id].set(self.period_start, mode)

    @callback
    def _set_entity_mode(self, entity_id: str, state: State | None, now: datetime) -> None:
        """Remember the mode of an entity (an unavailable one keeps its last mode)."""
        mode = entity_mode(
            entity_id,
            None if state is None else state.state,
            None if state is None else state.attributes.get("hvac_action"),
        )
        last, since = self._entity_modes.get(entity_id, (None, None))
        if mode is not None:
            self._entity_modes[entity_id] = (mode, None)
        else:
            self._entity_modes[entity_id] = (last, since or now)

    def _set_mode_state(self, entity_id: str, state: State | None, now: datetime) -> bool:
        """Take a new state of a mode entity; return whether it is unavailable."""
        unavailable = False
        for unit in self.mode_units:
            if entity_id not in unit.mode_entities:
                continue
            if unit.kind == KIND_HEAT_PUMP:
                self._set_entity_mode(entity_id, state, now)
                unavailable |= self._entity_modes[entity_id][1] is not None
            else:
                self._set_device_mode(unit, state, now)
                unavailable |= self._device_values[unit.id][1] is not None
        return unavailable

    @callback
    def _set_device_mode(self, unit: Unit, state: State | None, now: datetime) -> None:
        """Remember the mode of a device, and learn it when it is new."""
        value = None if state is None else state.state
        if state is not None and state.entity_id.startswith("climate."):
            action = state.attributes.get("hvac_action")
            if isinstance(action, str) and action != "idle" and device_mode(value):
                value = action
        if (found := device_mode(value)) is None:
            last, since = self._device_values.get(unit.id, (None, None))
            self._device_values[unit.id] = (last, since or now)
            return
        mode, name = found
        self._device_values[unit.id] = (mode, None)
        known = self.known_modes[unit.id]
        if mode == MODE_OTHER or mode in known:
            return
        new = mode not in self.unit_modes(unit)
        known[mode] = name
        self._store.async_delay_save(self._data_to_save, 10)
        if new:
            for mode_callback in list(self._mode_listeners):
                mode_callback(unit, mode)

    def _learn_heat_pump_mode(self, unit: Unit, mode: str) -> None:
        """Remember a mode of a heat pump that occurs for the first time."""
        if unit.kind != KIND_HEAT_PUMP or mode == MODE_OTHER:
            return
        known = self.known_modes[unit.id]
        if mode in known:
            return
        new = mode not in self.unit_modes(unit)
        known[mode] = mode
        self._store.async_delay_save(self._data_to_save, 10)
        if new:
            for mode_callback in list(self._mode_listeners):
                mode_callback(unit, mode)

    def _unit_mode(self, unit: Unit, now: datetime) -> str:
        """Return the mode of a device.

        A device: what its mode sensor tells. A heat pump: the mode sensor
        when it has one and it tells a mode, otherwise the
        mode the integration finds from its climate entities.
        """
        if unit.kind != KIND_HEAT_PUMP:
            mode, since = self._device_values.get(unit.id, (None, None))
            if since is not None and (now - since).total_seconds() >= MODE_UNAVAILABLE_SECONDS:
                return MODE_OTHER
            return mode or MODE_OTHER
        if unit.mode_sensor and (mode := self._known_mode(unit.mode_sensor, now)) is not None:
            return mode
        return combined_mode(self._known_mode(e, now) for e in unit.climate_entities)

    def _known_mode(self, entity_id: str, now: datetime) -> str | None:
        """Return the mode of an entity (None when unavailable for too long)."""
        mode, since = self._entity_modes.get(entity_id, (None, now))
        if since is not None and (now - since).total_seconds() >= MODE_UNAVAILABLE_SECONDS:
            return None
        return mode

    @callback
    def _handle_mode_change(self, event: Event[EventStateChangedData]) -> None:
        """Follow a new state of a climate entity or mode sensor."""
        now = dt_util.now()
        if period_start(now) != self.period_start:
            self._start_new_period(now)
        entity_id = event.data["entity_id"]
        if self._set_mode_state(entity_id, event.data["new_state"], now):
            # Look again when it stays unavailable
            if self._mode_timer is not None:
                self._mode_timer()
            self._mode_timer = async_call_later(
                self.hass, MODE_UNAVAILABLE_SECONDS + 1, self._handle_mode_timeout
            )
        self._update_modes(now)

    @callback
    def _handle_mode_timeout(self, now: datetime) -> None:
        """A mode entity may have been unavailable for too long."""
        self._mode_timer = None
        self._update_modes(dt_util.now())

    @callback
    def _cancel_mode_timer(self) -> None:
        if self._mode_timer is not None:
            self._mode_timer()
            self._mode_timer = None

    @callback
    def _update_modes(self, now: datetime) -> None:
        changed = False
        for unit in self.mode_units:
            mode = self._unit_mode(unit, now)
            self._learn_heat_pump_mode(unit, mode)
            changed |= self._timelines[unit.id].set(now, mode)
        if changed:
            self._recalculate()
            self._notify()

    def _slot_modes(self, unit: Unit, slot: int, energy: float) -> dict[str, float]:
        """Return the part of the energy of one minute in every mode of a device.

        By the seconds in every mode. A minute with an average power below the
        stand-by power is stand-by completely.
        """
        start = self.period_start + timedelta(seconds=slot * SLOT_SECONDS)
        end = min(start + timedelta(seconds=SLOT_SECONDS), max(dt_util.now(), start))
        if unit.standby_power is not None:
            seconds = max((end - start).total_seconds(), 1.0)
            if energy * 3_600_000 / seconds < unit.standby_power:
                return {MODE_STANDBY: 1.0}
        return self._timelines[unit.id].fractions(start, end)

    @callback
    def _finish_consumer_quarter(self, new_start: datetime) -> None:
        """Add the finished quarter to the daily check of the consumer meters.

        At the end of a day, a consumer whose meter measured clearly more than
        what fitted in the house gets a repair issue (until a day is fine).
        """
        if not self.consumers:
            return
        for consumer in self.consumers:
            uid = consumer.id
            measured = self.consumer_split.measured.get(uid, 0.0)
            counted = self.consumer_split.counted.get(uid, 0.0)
            self._day_measured[uid] = self._day_measured.get(uid, 0.0) + measured
            self._day_counted[uid] = self._day_counted.get(uid, 0.0) + counted
        new_day = dt_util.as_local(new_start).date().isoformat()
        if new_day == self._day:
            return
        self._too_high = {}
        for consumer in self.consumers:
            measured = self._day_measured.get(consumer.id, 0.0)
            over = measured - self._day_counted.get(consumer.id, 0.0)
            if measured >= CONSUMER_OVER_MIN_KWH and over > CONSUMER_OVER_FRACTION * measured:
                self._too_high[consumer.id] = round(100 * over / measured)
        self._day = new_day
        self._day_measured = {}
        self._day_counted = {}
        self._update_consumer_issues()

    @callback
    def _update_consumer_issues(self) -> None:
        for consumer in self.consumers:
            self.issues.consumer_too_high(
                consumer.id, consumer.name, self._too_high.get(consumer.id)
            )

    @callback
    def _book_finished_period(self, end: datetime) -> None:
        """Calculate kWh x average price per output for the quarter that ended."""
        if not self._price_avg and not any(unit.energy_sensors for unit in self.units):
            return
        # Close the price averages at the real end of the quarter
        averages = {
            entity_id: averager.finish(end) for entity_id, averager in self._price_avg.items()
        }
        for source, price in averages.items():
            if price is None:
                _LOGGER.warning(
                    "No valid price from %s for the quarter starting %s, cost not booked",
                    source,
                    self.period_start,
                )
        # Every device with the prices of the flows it is the source of
        unit_costs: dict[str, dict[str, QuarterCost]] = {}
        for unit in self.units:
            flows = self.unit_results.get(unit.id, {})
            unit_costs[unit.id] = {
                key: QuarterCost(kwh=flows.get(key, 0.0), price=averages[source])
                for key, source in unit.prices.items()
            }
        # The totals: every flow is the sum of its sources
        costs: dict[str, QuarterCost] = {}
        for key, kind in FLOW_SOURCE.items():
            parts = [unit_costs[u.id][key] for u in self._units_of(kind) if key in unit_costs[u.id]]
            if parts:
                costs[key] = combine_costs(parts)
        to_home = [
            costs[k] for k in ("solar_to_home", "grid_to_home", "battery_to_home") if k in costs
        ]
        if to_home:
            costs["house"] = combine_costs(to_home)
        # The consumers and the rest of the house: their part of every flow to
        # home, at the price of the solar set, battery or grid it comes from
        if self.consumers:
            prices = {unit.id: unit.prices for unit in self.units}
            shares: dict[str, dict[str, QuarterCost]] = {}
            for consumer_id, sources in self.consumer_split.sources.items():
                flow_parts: dict[str, list[QuarterCost]] = {}
                for (unit_id, key), kwh in sources.items():
                    if (price_source := prices.get(unit_id, {}).get(key)) is not None:
                        flow_parts.setdefault(key, []).append(
                            QuarterCost(kwh=kwh, price=averages[price_source])
                        )
                shares[consumer_id] = {key: combine_costs(p) for key, p in flow_parts.items()}
            for consumer in self.consumers:
                unit_costs[consumer.id] = shares.get(consumer.id, {})
            # With modes: also the cost of every mode (all its sources together)
            for unit in self.mode_units:
                split = self.mode_split.get(unit.id, ConsumerSplit())
                for mode in self.unit_modes(unit):
                    parts = [
                        QuarterCost(kwh=kwh, price=averages[price_source])
                        for (unit_id, key), kwh in split.sources.get(mode, {}).items()
                        if (price_source := prices.get(unit_id, {}).get(key)) is not None
                    ]
                    unit_costs[unit.id][mode] = (
                        combine_costs(parts) if parts else QuarterCost(0.0, None)
                    )
            if "house" in costs:
                rest = list(shares.get(REST_KEY, {}).values())
                costs[REST_KEY] = combine_costs(rest) if rest else QuarterCost(0.0, None)
        # A battery pays for its charging with the (average) price of the source
        for battery in self._units_of(KIND_BATTERY):
            flows = self.unit_results.get(battery.id, {})
            for key in ("solar_to_battery", "grid_to_battery"):
                if key in costs:
                    unit_costs[battery.id][key] = QuarterCost(
                        kwh=flows.get(key, 0.0), price=costs[key].price
                    )
        self._book_battery_stocks(unit_costs)
        unit_totals = {
            unit.id: signed_total(self._total_parts(unit, unit_costs[unit.id], costs))
            for unit in self.units
        }
        self.last_booking = QuarterBooking(
            quarter_start=self.period_start,
            costs=costs,
            unit_costs=unit_costs,
            unit_totals=unit_totals,
            unit_energy={unit.id: self._unit_energy(unit) for unit in self.units},
        )
        for booking_callback in list(self._booking_listeners):
            booking_callback(self.last_booking)

    def _book_battery_stocks(self, unit_costs: dict[str, dict[str, QuarterCost]]) -> None:
        """Add what the batteries charged, take out what they delivered.

        Charging comes in at the price of its source, discharging goes out at
        the average price. With a state of charge sensor the content is then
        set to the real one (the average price stays).
        """
        for battery in self._units_of(KIND_BATTERY):
            stock = self.battery_stocks[battery.id]
            flows = self.unit_results.get(battery.id, {})
            for key in BATTERY_CHARGE_FLOWS:
                kwh = flows.get(key, 0.0)
                cost = unit_costs[battery.id].get(key)
                stock.charge(kwh, None if cost is None else cost.cost)
            stock.discharge(sum(flows.get(key, 0.0) for key in BATTERY_DISCHARGE_FLOWS))
            self.sync_battery_stock(battery)

    @callback
    def sync_battery_stock(self, battery: Unit) -> None:
        """Set the content of a battery to its state of charge sensor (if it has one)."""
        if not battery.soc_sensor:
            return
        kwh = soc_to_kwh(self.hass.states.get(battery.soc_sensor), battery.capacity)
        if kwh is None:
            return
        stock = self.battery_stocks[battery.id]
        if kwh < stock.kwh:
            stock.scale(kwh)
        else:
            stock.kwh = kwh

    def _unit_energy(self, unit: Unit) -> dict[str, float]:
        """Return the kWh of a device in the period that ends, for its kWh sensors.

        Every flow of the device; a consumer its share of every flow to home and
        as total what it used, one with modes also every mode.
        """
        if not unit.is_consumer:
            return dict(self.unit_results.get(unit.id, {}))
        flows = self.consumer_split.flows.get(unit.id, {})
        return {
            **{key: flows.get(key, 0.0) for key in HOME_FLOWS},
            TOTAL_KEY: self.consumer_split.counted.get(unit.id, 0.0),
            **self.mode_split.get(unit.id, ConsumerSplit()).counted,
        }

    @staticmethod
    def _total_parts(
        unit: Unit, own: dict[str, QuarterCost], totals: dict[str, QuarterCost]
    ) -> list[tuple[int, QuarterCost]]:
        """Return the costs of a device with their sign for its total.

        A solar set: the value of all it delivers. A battery: what it delivers
        minus what charging cost. The grid: what it delivers minus the
        energy fed back (solar and battery to grid, priced at their source).
        """
        if unit.kind == KIND_BATTERY:
            signs = {
                "battery_to_home": 1,
                "battery_to_grid": 1,
                "solar_to_battery": -1,
                "grid_to_battery": -1,
            }
        elif unit.is_consumer:
            # A consumer: what it used, from every source
            signs = dict.fromkeys(HOME_FLOWS, 1)
        else:
            signs = dict.fromkeys(KIND_FLOWS[unit.kind], 1)
        parts = [(sign, own[key]) for key, sign in signs.items() if key in own]
        if unit.kind == KIND_GRID:
            parts += [(-1, totals[k]) for k in ("solar_to_grid", "battery_to_grid") if k in totals]
        return parts

    # ------------------------------------------------------------ calculation

    @callback
    def _process_state(self, entity_id: str, state: State | None) -> None:
        """Process a new state of a source meter."""
        self._check_source(entity_id, state)
        value = state_to_kwh(state)
        if state is None or value is None:
            return
        last_reset = state.attributes.get(ATTR_LAST_RESET)
        self._process_value(
            entity_id, value, None if last_reset is None else str(last_reset), dt_util.now()
        )

    @callback
    def _check_source(self, entity_id: str, state: State | None) -> None:
        """Update the repair issues of a source meter."""
        usable = False
        bad_unit = None
        if state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            try:
                float(state.state)
            except ValueError:
                pass
            else:
                usable = True
                unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
                if unit is not None and unit not in UNIT_TO_KWH:
                    bad_unit = str(unit)
        self.issues.source_unit(entity_id, bad_unit)
        self.issues.usable(entity_id, usable, dt_util.now())

    @callback
    def _process_value(
        self, entity_id: str, value: float, last_reset: str | None, now: datetime
    ) -> None:
        """Add the increase of a meter to the energy of the minutes of the period.

        last_reset is the last_reset attribute of the meter (if it has one). A
        change of it means the meter started again from zero, like a daily
        counter at midnight.
        """
        previous_reset = self._source_reset.get(entity_id)
        if last_reset is not None:
            self._source_reset[entity_id] = last_reset
        previous = self._last_value.get(entity_id)
        if previous is None:
            self._last_value[entity_id] = value
            self._last_time[entity_id] = now
            return
        delta = value - previous
        if last_reset is not None and previous_reset is not None and last_reset != previous_reset:
            # The meter reports a reset: all of its value is new energy
            _LOGGER.debug("Meter %s reports a reset (last_reset %s)", entity_id, last_reset)
            delta = value
        elif delta < 0:
            if value >= previous * RESET_THRESHOLD:
                # Measurement noise: keep the old reading as baseline, so the
                # dip is not counted again when the meter goes back up
                _LOGGER.debug(
                    "Ignoring small decrease of %s (%s -> %s)", entity_id, previous, value
                )
                return
            # Meter was reset (e.g. daily counter), count from zero
            _LOGGER.debug("Meter reset detected for %s", entity_id)
            delta = value
        self._last_value[entity_id] = value
        since = self._last_time.get(entity_id, now)
        self._last_time[entity_id] = now
        max_spread = self._spread_seconds.get(entity_id, MAX_SPREAD_SECONDS)
        # A slow meter may add more in one reading (a car charger in an hour)
        if delta > MAX_DELTA_KWH * max(1.0, max_spread / 1800):
            _LOGGER.warning(
                "Ignoring implausible increase of %s kWh for %s (%s -> %s)",
                round(delta, OUTPUT_PRECISION),
                entity_id,
                previous,
                value,
            )
            return
        if delta:
            # Spread over the time since the previous reading, at most a few
            # minutes (a consumer with a slow meter can set more)
            start = max(since, now - timedelta(seconds=max_spread))
            slots = self._slot_energy.setdefault(entity_id, [0.0] * SLOTS_PER_PERIOD)
            for index, energy in spread_energy(
                delta,
                (start - self.period_start).total_seconds(),
                (now - self.period_start).total_seconds(),
                SLOTS_PER_PERIOD,
                SLOT_SECONDS,
            ).items():
                slots[index] += energy

    def _energy(self, entity_ids: tuple[str, ...] | list[str], slot: int | None = None) -> float:
        """Return the energy of meters in one minute, or in the whole period."""
        if slot is None:
            return sum(sum(self._slot_energy.get(e, ())) for e in entity_ids)
        return sum(self._slot_energy[e][slot] for e in entity_ids if e in self._slot_energy)

    def _input(self, slot: int | None = None) -> FlowInput:
        return FlowInput(
            solar=self._energy(self.sources[ROLE_SOLAR], slot),
            battery_charge=self._energy(self.sources[ROLE_BATTERY_CHARGE], slot),
            battery_discharge=self._energy(self.sources[ROLE_BATTERY_DISCHARGE], slot),
            grid_import=self._energy(self.sources[ROLE_GRID_IMPORT], slot),
            grid_export=self._energy(self.sources[ROLE_GRID_EXPORT], slot),
        )

    @callback
    def _recalculate(self) -> None:
        """Calculate the flows of every minute and add them up for the quarter."""
        self.period_input = self._input()
        results: list[FlowResult] = []
        unit_slots: dict[str, list[dict[str, float]]] = {}
        consumer_split = ConsumerSplit()
        mode_split: dict[str, ConsumerSplit] = {}
        # The minutes with data: slot, flows of the devices, flows, consumers
        minutes: list[tuple[int, dict[str, dict[str, float]], FlowResult, dict[str, float]]] = []
        for slot in range(SLOTS_PER_PERIOD):
            slot_input = self._input(slot)
            consumption = {u.id: self._energy(u.consumption, slot) for u in self.consumers}
            if slot_input == FlowInput() and not any(consumption.values()):
                continue
            result = calculate_flow(slot_input, SLOT_PRECISION)
            results.append(result)
            split = self._split_over_units(slot, slot_input, result)
            for unit_id, flows in split.items():
                unit_slots.setdefault(unit_id, []).append(flows)
            if self.consumers:
                minutes.append((slot, split, result, consumption))
        # The consumers are fitted into the house over the whole quarter
        fitted = fit_to_house([m[2].house for m in minutes], [m[3] for m in minutes])
        modes = {
            unit.id: [self._slot_modes(unit, m[0], m[3][unit.id]) for m in minutes]
            for unit in self.mode_units
        }
        # Energy that is moved to another minute keeps its mode
        moved_modes = {
            uid: _weighted_modes([(f.excess[uid], m) for f, m in zip(fitted, parts, strict=True)])
            for uid, parts in modes.items()
        }
        for index, ((_, split, result, consumption), fit) in enumerate(
            zip(minutes, fitted, strict=True)
        ):
            slot_split = split_consumers(
                result, split, fit.counted, REST_KEY, CONSUMPTION_KEY, consumption
            )
            consumer_split.add(slot_split)
            for unit in self.mode_units:
                own = modes[unit.id][index]
                parts = [
                    (fit.kept[unit.id], own),
                    (fit.moved.get(unit.id, 0.0), moved_modes[unit.id]),
                ]
                mode_split.setdefault(unit.id, ConsumerSplit()).add(
                    _split_modes(slot_split, unit.id, _weighted_modes(parts) or own)
                )
        self.result = add_results(results, OUTPUT_PRECISION)
        self.consumer_split = consumer_split
        self.mode_split = mode_split
        self.mode_results = {
            unit.id: {
                mode: round(
                    mode_split.get(unit.id, ConsumerSplit()).counted.get(mode, 0.0),
                    OUTPUT_PRECISION,
                )
                + 0.0
                for mode in self.unit_modes(unit)
            }
            for unit in self.mode_units
        }
        for consumer_id, flows in consumer_split.flows.items():
            unit_slots[consumer_id] = [flows]
        self.rest_result = {
            key: round(value, OUTPUT_PRECISION) + 0.0
            for key, value in consumer_split.flows.get(REST_KEY, {}).items()
        }
        self.unit_results = {
            unit.id: {
                key: round(
                    sum(flows.get(key, 0.0) for flows in unit_slots.get(unit.id, [])),
                    OUTPUT_PRECISION,
                )
                + 0.0
                for key in KIND_FLOWS[unit.kind]
            }
            for unit in self.units
        }
        self._store.async_delay_save(self._data_to_save, 10)

    def _split_over_units(
        self, slot: int, data: FlowInput, result: FlowResult
    ) -> dict[str, dict[str, float]]:
        """Divide the flows of one minute over the devices (solar sets and batteries by share)."""
        if not self.units:
            return {}
        production = {u.id: self._energy(u.solar, slot) for u in self.units if u.solar}
        charge = {u.id: self._energy(u.charge, slot) for u in self.units if u.charge}
        discharge = {u.id: self._energy(u.discharge, slot) for u in self.units if u.discharge}
        return {
            **split_solar(data, result, production, SLOT_PRECISION),
            **split_battery(data, result, charge, discharge, SLOT_PRECISION),
            # The grid (one at most) has the grid flows completely
            **{
                u.id: {key: getattr(result, key) for key in KIND_FLOWS[KIND_GRID]}
                for u in self._units_of(KIND_GRID)
            },
        }


def _weighted_modes(parts: list[tuple[float, dict[str, float]]]) -> dict[str, float]:
    """Return the average of mode fractions, weighted by energy ({} without energy)."""
    total = sum(energy for energy, _ in parts)
    if total <= 0:
        return {}
    average: dict[str, float] = {}
    for energy, fractions in parts:
        for mode, part in fractions.items():
            average[mode] = average.get(mode, 0.0) + part * energy / total
    return average


def _split_modes(split: ConsumerSplit, unit_id: str, fractions: dict[str, float]) -> ConsumerSplit:
    """Return the share of a device in one minute, divided over its modes."""
    flows = split.flows.get(unit_id, {})
    sources = split.sources.get(unit_id, {})
    measured = split.measured.get(unit_id, 0.0)
    counted = split.counted.get(unit_id, 0.0)
    return ConsumerSplit(
        flows={mode: {k: v * part for k, v in flows.items()} for mode, part in fractions.items()},
        sources={
            mode: {k: v * part for k, v in sources.items()} for mode, part in fractions.items()
        },
        measured={mode: measured * part for mode, part in fractions.items()},
        counted={mode: counted * part for mode, part in fractions.items()},
    )
