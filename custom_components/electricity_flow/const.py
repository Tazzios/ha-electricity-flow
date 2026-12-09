"""Constants for the Electricity Flow integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "electricity_flow"

# Config entry keys (source sensors, all cumulative energy meters)
CONF_SOLAR_SENSORS: Final = "solar_sensors"
CONF_BATTERY_CHARGE_SENSORS: Final = "battery_charge_sensors"
CONF_BATTERY_DISCHARGE_SENSORS: Final = "battery_discharge_sensors"
# Optional state of charge of a battery (% with the capacity in kWh, or a kWh sensor)
CONF_BATTERY_SOC_SENSOR: Final = "soc_sensor"
CONF_BATTERY_CAPACITY: Final = "capacity"
CONF_GRID_IMPORT_SENSOR: Final = "grid_import_sensor"
CONF_GRID_EXPORT_SENSOR: Final = "grid_export_sensor"
# Meter of a consumer (a device under the house, like a car charger)
CONF_CONSUMER_SENSORS: Final = "consumer_sensors"
# Maximum spread of a consumer meter reading, in minutes (for slow meters)
CONF_MAX_SPREAD_MINUTES: Final = "max_spread_minutes"

# Roles a source sensor can have
ROLE_SOLAR: Final = "solar"
ROLE_BATTERY_CHARGE: Final = "battery_charge"
ROLE_BATTERY_DISCHARGE: Final = "battery_discharge"
ROLE_GRID_IMPORT: Final = "grid_import"
ROLE_GRID_EXPORT: Final = "grid_export"
ROLE_CONSUMER: Final = "consumer"

# Length of one aggregation period in minutes (the old utility_meter "quarter-hourly").
# Costs are booked per period, with the average price of the period.
PERIOD_MINUTES: Final = 15

# Within a period the flows are calculated per slot of this many seconds (one
# minute) and added up, so import and export are only netted within a minute.
SLOT_SECONDS: Final = 60
SLOTS_PER_PERIOD: Final = PERIOD_MINUTES * 60 // SLOT_SECONDS

# The energy of a meter reading is spread evenly over the time since the
# previous reading, but over at most this many seconds. HA only writes a new
# state when the value changes, so after a long standstill (solar at night)
# the energy belongs to the last moments, not to the whole gap.
MAX_SPREAD_SECONDS: Final = 5 * 60
# A consumer can set its own maximum spread (a meter that updates slowly)
DEFAULT_SPREAD_MINUTES: Final = MAX_SPREAD_SECONDS // 60
MAX_SPREAD_MINUTES_LIMIT: Final = 60

# Number of decimals for the calculated values (output_precision in the package)
OUTPUT_PRECISION: Final = 3

STORAGE_VERSION: Final = 1

# Keys of the calculated flows (fields of FlowResult and sensor keys)
OUTPUT_KEYS: Final = (
    "house",
    "solar_to_home",
    "solar_to_battery",
    "solar_to_grid",
    "grid_to_home",
    "grid_to_battery",
    "battery_to_home",
    "battery_to_grid",
)

# The flows to the house, which are divided over the consumers
HOME_FLOWS: Final = ("solar_to_home", "battery_to_home", "grid_to_home")
# The part of the house that is not measured by a consumer ("Overig huis")
REST_KEY: Final = "rest"
# The energy a consumer used (its share of the house)
CONSUMPTION_KEY: Final = "consumption"

# Option key of the price entity of an output: "price_<output key>"
CONF_PRICE_PREFIX: Final = "price_"


def price_option(output_key: str) -> str:
    """Return the option key of the price entity of an output flow."""
    return f"{CONF_PRICE_PREFIX}{output_key}"


# Option key of a price template of an output: "price_template_<output key>"
CONF_PRICE_TEMPLATE_PREFIX: Final = "price_template_"


def price_template_option(output_key: str) -> str:
    """Return the option key of the price template of an output flow."""
    return f"{CONF_PRICE_TEMPLATE_PREFIX}{output_key}"


# Option: also create the kWh per quarter sensors (diagnostic, for debugging)
CONF_DIAGNOSTIC_SENSORS: Final = "diagnostic_sensors"

# Key of the total cost sensors of a device (all its flows together)
TOTAL_KEY: Final = "total"

# A heat pump: a consumer whose energy is divided over the modes it runs in
# Entities that tell the mode (climate, or a sensor/select with the mode)
CONF_MODE_ENTITIES: Final = "mode_entities"
# Optional: a minute with an average power below this (W) counts as stand-by
CONF_STANDBY_POWER: Final = "standby_power"
# Option: also make kWh sensors per mode for the day and the month
CONF_ENERGY_SENSORS: Final = "energy_sensors"

MODE_COOLING: Final = "cooling"
MODE_HEATING: Final = "heating"
MODE_OTHER: Final = "other"
MODE_STANDBY: Final = "standby"
MODES: Final = (MODE_COOLING, MODE_HEATING, MODE_OTHER, MODE_STANDBY)
# An unavailable mode entity keeps its last mode this long, then it is "other"
MODE_UNAVAILABLE_SECONDS: Final = 5 * 60
# The climate entities of a heat pump: the integration tells the mode from them
CONF_CLIMATE_ENTITIES: Final = "climate_entities"
# Optional: a sensor or select whose state is the mode (wins over the climates)
CONF_MODE_SENSOR: Final = "mode_sensor"
# Form field of a device: modes that are removed when it is saved
CONF_FORGET_MODES: Final = "forget_modes"

# Form field of the grid, solar and battery: copy the meters and prices (again) from
# the energy dashboard of Home Assistant
CONF_USE_ENERGY_DASHBOARD: Final = "use_energy_dashboard"
# Form field of "add everything": the devices of the dashboard that are added
CONF_DASHBOARD_DEVICES: Final = "devices"
