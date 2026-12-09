"""The energy in a battery and what it cost: a running weighted average price."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.const import PERCENTAGE, UnitOfEnergy

_UNIT_TO_KWH = {
    UnitOfEnergy.WATT_HOUR: 0.001,
    UnitOfEnergy.KILO_WATT_HOUR: 1.0,
    UnitOfEnergy.MEGA_WATT_HOUR: 1000.0,
}


@dataclass(slots=True)
class BatteryStock:
    """The kWh in a battery and the cost of the part whose price is known.

    Charging adds kWh with their cost. Discharging takes kWh out at the
    average price, so the average does not change. Energy of which the price
    is not known (the content at the first start, charging without a price)
    counts as having the average price of the known part.
    """

    kwh: float = 0.0
    # The kWh that have a price, and what they cost together
    priced_kwh: float = 0.0
    value: float = 0.0

    @property
    def price(self) -> float | None:
        """Return the average price per kWh, None when no price is known."""
        if self.priced_kwh <= 0:
            return None
        return self.value / self.priced_kwh

    def charge(self, kwh: float, cost: float | None) -> None:
        """Add charged energy with its cost (None: no price)."""
        if kwh <= 0:
            return
        self.kwh += kwh
        if cost is not None:
            self.priced_kwh += kwh
            self.value += cost

    def discharge(self, kwh: float) -> None:
        """Take energy out at the average price."""
        if kwh <= 0 or self.kwh <= 0:
            return
        self.scale(max(self.kwh - kwh, 0.0))

    def scale(self, kwh: float) -> None:
        """Set the content to kwh, keeping the average price."""
        kwh = max(kwh, 0.0)
        if kwh < self.kwh:
            factor = kwh / self.kwh
            self.priced_kwh *= factor
            self.value *= factor
        self.kwh = kwh
        if kwh <= 0:
            self.priced_kwh = 0.0
            self.value = 0.0

    def as_dict(self) -> dict[str, float]:
        """Return the state to store."""
        return {"kwh": self.kwh, "priced_kwh": self.priced_kwh, "value": self.value}

    @classmethod
    def from_dict(cls, data: Any) -> BatteryStock:
        """Return the stock from stored data (empty when it is not usable)."""
        try:
            stock = cls(
                kwh=float(data["kwh"]),
                priced_kwh=float(data["priced_kwh"]),
                value=float(data["value"]),
            )
        except (KeyError, TypeError, ValueError):
            return cls()
        if stock.kwh < 0 or stock.priced_kwh < 0 or stock.priced_kwh > stock.kwh + 1e-9:
            return cls()
        return stock


def soc_to_kwh(state: Any, capacity: float | None) -> float | None:
    """Return the content of a battery in kWh from its state of charge sensor.

    A sensor in % needs the capacity (kWh); one in Wh, kWh or MWh is the
    content itself. None when the state is not usable.
    """
    if state is None or state.state in ("unavailable", "unknown"):
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    unit = state.attributes.get("unit_of_measurement")
    if unit in _UNIT_TO_KWH:
        return value * _UNIT_TO_KWH[unit]
    if unit in (PERCENTAGE, None):
        if not capacity or capacity <= 0 or not 0 <= value <= 100:
            return None
        return value / 100 * capacity
    return None
