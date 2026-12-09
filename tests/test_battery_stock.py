"""Tests of the price of the energy in a battery."""

from __future__ import annotations

import pytest

from homeassistant.core import State

from custom_components.electricity_flow.battery_stock import BatteryStock, soc_to_kwh


def test_empty_has_no_price() -> None:
    """A battery without priced energy has no price."""
    assert BatteryStock().price is None


def test_charging_weights_the_price() -> None:
    """Two charges: the price is the weighted average."""
    stock = BatteryStock()
    stock.charge(2.0, 0.2)  # 0.10 per kWh
    stock.charge(2.0, 0.6)  # 0.30 per kWh
    assert stock.kwh == pytest.approx(4.0)
    assert stock.price == pytest.approx(0.2)


def test_discharging_keeps_the_average() -> None:
    """Discharging takes energy out at the average price."""
    stock = BatteryStock()
    stock.charge(2.0, 0.2)
    stock.charge(2.0, 0.6)
    stock.discharge(1.0)
    assert stock.kwh == pytest.approx(3.0)
    assert stock.price == pytest.approx(0.2)
    stock.charge(1.0, 0.8)
    assert stock.price == pytest.approx((0.6 + 0.8) / 4)


def test_discharging_more_than_inside_empties() -> None:
    """Never negative; empty again means no price."""
    stock = BatteryStock()
    stock.charge(1.0, 0.3)
    stock.discharge(5.0)
    assert stock.kwh == 0.0
    assert stock.price is None


def test_charging_without_price_keeps_the_average() -> None:
    """Energy without a price counts as having the average price."""
    stock = BatteryStock()
    stock.charge(1.0, 0.3)
    stock.charge(1.0, None)
    assert stock.kwh == pytest.approx(2.0)
    assert stock.price == pytest.approx(0.3)


def test_scale_down_keeps_price() -> None:
    """A lower real content keeps the average price."""
    stock = BatteryStock()
    stock.charge(4.0, 1.0)
    stock.scale(1.0)
    assert stock.kwh == pytest.approx(1.0)
    assert stock.price == pytest.approx(0.25)


def test_store_round_trip() -> None:
    """The state survives a restart; bad data gives an empty stock."""
    stock = BatteryStock()
    stock.charge(3.0, 0.9)
    again = BatteryStock.from_dict(stock.as_dict())
    assert again.kwh == pytest.approx(3.0)
    assert again.price == pytest.approx(0.3)
    assert BatteryStock.from_dict({"kwh": "x"}).kwh == 0.0
    assert BatteryStock.from_dict(None).kwh == 0.0


@pytest.mark.parametrize(
    ("state", "unit", "capacity", "expected"),
    [
        ("50", "%", 10.0, 5.0),
        ("50", "%", None, None),
        ("120", "%", 10.0, None),
        ("4200", "Wh", None, 4.2),
        ("3.5", "kWh", None, 3.5),
        ("unavailable", "%", 10.0, None),
        ("5", "V", 10.0, None),
    ],
)
def test_soc_to_kwh(state: str, unit: str, capacity: float | None, expected: float | None) -> None:
    """A % needs the capacity, an energy unit is the content itself."""
    result = soc_to_kwh(State("sensor.soc", state, {"unit_of_measurement": unit}), capacity)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)
