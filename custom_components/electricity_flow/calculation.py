"""Pure energy flow calculation, a 1:1 port of the template in the package.

Kept free of Home Assistant imports so it is easy to test.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .const import HOME_FLOWS


@dataclass(frozen=True, slots=True)
class FlowInput:
    """Energy (kWh) measured in one period."""

    solar: float = 0.0
    battery_charge: float = 0.0
    battery_discharge: float = 0.0
    grid_import: float = 0.0
    grid_export: float = 0.0


@dataclass(frozen=True, slots=True)
class FlowResult:
    """Calculated energy flows (kWh) for one period."""

    grid_net: float = 0.0
    house: float = 0.0
    solar_to_home: float = 0.0
    solar_to_battery: float = 0.0
    solar_to_grid: float = 0.0
    battery_to_home: float = 0.0
    battery_to_grid: float = 0.0
    grid_to_home: float = 0.0
    grid_to_battery: float = 0.0

    def as_dict(self) -> dict[str, float]:
        """Return the result as a dict."""
        return asdict(self)


def calculate_flow(data: FlowInput, precision: int = 3) -> FlowResult:
    """Distribute the measured energy over the possible flows.

    Priority (see the Technical Design Document):
    solar -> home -> battery -> grid, battery -> grid -> home,
    grid -> battery -> home.
    """
    solar_production = data.solar
    battery_charge = data.battery_charge
    battery_discharge = data.battery_discharge

    # The package nets import and export per period ("EF Grid kWh Quarter")
    grid_power = round(data.grid_import - data.grid_export, precision)
    grid_import = max(grid_power, 0.0)
    grid_export = max(-grid_power, 0.0)

    house_consumption = max(
        solar_production + battery_discharge + grid_import - battery_charge - grid_export,
        0.0,
    )

    solar_to_home = min(solar_production, house_consumption)
    solar_surplus = max(solar_production - solar_to_home, 0.0)
    solar_to_battery = min(battery_charge, solar_surplus)
    solar_to_grid = max(solar_surplus - solar_to_battery, 0.0)

    battery_to_grid = min(battery_discharge, grid_export)
    battery_to_home = min(
        max(battery_discharge - battery_to_grid, 0.0),
        max(house_consumption - solar_to_home, 0.0),
    )

    grid_to_battery = max(battery_charge - solar_to_battery, 0.0)
    grid_to_home = max(house_consumption - solar_to_home - battery_to_home, 0.0)

    def r(value: float) -> float:
        # "+ 0.0" turns a possible -0.0 into 0.0
        return round(value, precision) + 0.0

    return FlowResult(
        grid_net=r(grid_power),
        house=r(house_consumption),
        solar_to_home=r(solar_to_home),
        solar_to_battery=r(solar_to_battery),
        solar_to_grid=r(solar_to_grid),
        battery_to_home=r(battery_to_home),
        battery_to_grid=r(battery_to_grid),
        grid_to_home=r(grid_to_home),
        grid_to_battery=r(grid_to_battery),
    )


def spread_energy(
    energy: float, start: float, end: float, slots: int, slot_seconds: float
) -> dict[int, float]:
    """Spread energy evenly over the slots of a period (linear interpolation).

    start and end are seconds since the start of the period: the time of the
    previous reading and of this reading. A start before the period (energy of
    a reading that came in just after the period started) is moved to the
    start of the period, keeping its length: the energy is counted in the
    first minutes of this period, not lumped into the first one.
    Returns slot index -> energy; together it is always all of the energy.
    """
    if start < 0:
        start, end = 0.0, end - start
    end = min(max(end, 0.0), slots * slot_seconds)
    start = min(max(start, 0.0), end)
    if end - start <= 0:
        return {min(int(end // slot_seconds), slots - 1): energy}
    length = end - start
    spread: dict[int, float] = {}
    index = int(start // slot_seconds)
    while index < slots and index * slot_seconds < end:
        low = max(start, index * slot_seconds)
        high = min(end, (index + 1) * slot_seconds)
        if high > low:
            spread[index] = energy * (high - low) / length
        index += 1
    return spread


def add_results(results: list[FlowResult], precision: int = 3) -> FlowResult:
    """Return the sum of the flows of several slots, rounded once."""
    return FlowResult(
        **{
            key: round(sum(getattr(result, key) for result in results), precision) + 0.0
            for key in FlowResult.__slots__
        }
    )


# Flows that are divided over the solar sets, by share of the production
SOLAR_UNIT_FLOWS: tuple[str, ...] = ("solar_to_home", "solar_to_battery", "solar_to_grid")
# Flows that are divided over the batteries, by share of the discharge
BATTERY_DISCHARGE_FLOWS: tuple[str, ...] = ("battery_to_home", "battery_to_grid")
# Flows that are divided over the batteries, by share of the charge
BATTERY_CHARGE_FLOWS: tuple[str, ...] = ("solar_to_battery", "grid_to_battery")
BATTERY_UNIT_FLOWS: tuple[str, ...] = BATTERY_DISCHARGE_FLOWS + BATTERY_CHARGE_FLOWS


def _share(part: float, total: float) -> float:
    return part / total if total > 0 else 0.0


def split_solar(
    data: FlowInput,
    result: FlowResult,
    production: dict[str, float],
    precision: int = 3,
) -> dict[str, dict[str, float]]:
    """Divide the solar flows over the solar sets, by their share of the production.

    production: unit id -> energy produced by that set in the period. The
    share is taken of data.solar (all solar meters, also the ones that
    are not part of a set), so the sets together never get more than the total.
    """
    total = data.solar
    return {
        unit: {
            key: round(getattr(result, key) * _share(energy, total), precision) + 0.0
            for key in SOLAR_UNIT_FLOWS
        }
        for unit, energy in production.items()
    }


def split_battery(
    data: FlowInput,
    result: FlowResult,
    charge: dict[str, float],
    discharge: dict[str, float],
    precision: int = 3,
) -> dict[str, dict[str, float]]:
    """Divide the battery flows over the batteries.

    Discharge flows go by share of the discharged energy, charge flows by share
    of the charged energy (unit id -> energy in the period). The shares are
    taken of the totals in data, which include meters without a battery name.
    """
    total_charge = data.battery_charge
    total_discharge = data.battery_discharge
    split: dict[str, dict[str, float]] = {}
    for unit in {**charge, **discharge}:
        discharge_share = _share(discharge.get(unit, 0.0), total_discharge)
        charge_share = _share(charge.get(unit, 0.0), total_charge)
        flows = {key: getattr(result, key) * discharge_share for key in BATTERY_DISCHARGE_FLOWS}
        flows |= {key: getattr(result, key) * charge_share for key in BATTERY_CHARGE_FLOWS}
        split[unit] = {key: round(value, precision) + 0.0 for key, value in flows.items()}
    return split


@dataclass(slots=True)
class ConsumerSplit:
    """The share of the consumers (and the rest of the house) in one period.

    flows: consumer id -> flow to home (and "consumption") -> kWh.
    sources: consumer id -> (unit id, flow) -> kWh, the part of the flow of a
    solar set, battery or the grid, to price it at that source.
    measured / counted: consumer id -> kWh of its meter, and the part of it
    that fitted in the house consumption.
    """

    flows: dict[str, dict[str, float]] = field(default_factory=dict)
    sources: dict[str, dict[tuple[str, str], float]] = field(default_factory=dict)
    measured: dict[str, float] = field(default_factory=dict)
    counted: dict[str, float] = field(default_factory=dict)

    def add(self, other: ConsumerSplit) -> None:
        """Add the split of another period (minute) to this one."""
        for consumer, flows in other.flows.items():
            own_flows = self.flows.setdefault(consumer, {})
            for key, value in flows.items():
                own_flows[key] = own_flows.get(key, 0.0) + value
        for consumer, sources in other.sources.items():
            own_sources = self.sources.setdefault(consumer, {})
            for part, value in sources.items():
                own_sources[part] = own_sources.get(part, 0.0) + value
        for consumer, value in other.measured.items():
            self.measured[consumer] = self.measured.get(consumer, 0.0) + value
        for consumer, value in other.counted.items():
            self.counted[consumer] = self.counted.get(consumer, 0.0) + value


@dataclass(slots=True)
class FittedSlot:
    """The consumption of the consumers in one minute, fitted into the house.

    kept: what fitted in this minute itself; excess: what did not; moved:
    the excess of other minutes that is counted in this minute.
    """

    kept: dict[str, float]
    excess: dict[str, float]
    moved: dict[str, float]

    @property
    def counted(self) -> dict[str, float]:
        """Return what is counted for every consumer in this minute."""
        return {
            consumer: energy + self.moved.get(consumer, 0.0)
            for consumer, energy in self.kept.items()
        }


def fit_to_house(house: list[float], consumption: list[dict[str, float]]) -> list[FittedSlot]:
    """Fit the consumers into the house consumption of a period of minutes.

    Meters do not report at the same moment, so in one minute the consumers
    can measure more than the house used and less in the next. What does not
    fit in its own minute is moved to the minutes of the period with room
    left, in proportion to that room. Only what the consumers measured more
    than the house over the whole period is left out.
    house and consumption (consumer id -> kWh) have one item per minute.
    """
    slots: list[FittedSlot] = []
    rooms: list[float] = []
    excess_total: dict[str, float] = {}
    for used, minute in zip(house, consumption, strict=True):
        measured = {consumer: max(energy, 0.0) for consumer, energy in minute.items()}
        total = sum(measured.values())
        scale = 1.0 if total <= used else used / total
        kept = {consumer: energy * scale for consumer, energy in measured.items()}
        excess = {consumer: energy - kept[consumer] for consumer, energy in measured.items()}
        for consumer, energy in excess.items():
            excess_total[consumer] = excess_total.get(consumer, 0.0) + energy
        slots.append(FittedSlot(kept, excess, {}))
        rooms.append(max(used - total, 0.0))

    room_total = sum(rooms)
    too_much = sum(excess_total.values())
    if room_total > 0 and too_much > 0:
        fraction = min(room_total / too_much, 1.0)
        for slot, room in zip(slots, rooms, strict=True):
            slot.moved = {
                consumer: energy * fraction * room / room_total
                for consumer, energy in excess_total.items()
            }
    return slots


def split_consumers(
    result: FlowResult,
    unit_flows: dict[str, dict[str, float]],
    consumption: dict[str, float],
    rest_key: str,
    consumption_key: str,
    measured: dict[str, float] | None = None,
) -> ConsumerSplit:
    """Divide the flows to the house over the consumers and the rest of the house.

    Every consumer gets the same mix of sources as the house: its share of
    the house consumption of every flow to home. When the consumers together
    have more than the house used, they are scaled down to the house
    consumption and the rest is 0, never negative.
    unit_flows: unit id -> flow -> kWh of the solar sets, batteries and grid
    in this period; consumption: consumer id -> kWh to count; measured: what
    the meters measured, when that differs (see fit_to_house).
    """
    house = result.house
    wanted = {consumer: max(energy, 0.0) for consumer, energy in consumption.items()}
    total = sum(wanted.values())
    scale = 1.0 if total <= house else (house / total if total > 0 else 0.0)
    counted = {consumer: energy * scale for consumer, energy in wanted.items()}
    meters = wanted if measured is None else measured
    measured = {consumer: max(energy, 0.0) for consumer, energy in meters.items()}
    rest = max(house - sum(counted.values()), 0.0)
    split = ConsumerSplit(measured=measured, counted=counted)
    for consumer, energy in {**counted, rest_key: rest}.items():
        share = energy / house if house > 0 else 0.0
        split.flows[consumer] = {
            **{key: getattr(result, key) * share for key in HOME_FLOWS},
            consumption_key: energy,
        }
        split.sources[consumer] = {
            (unit, key): flows[key] * share
            for unit, flows in unit_flows.items()
            for key in HOME_FLOWS
            if key in flows
        }
    return split
