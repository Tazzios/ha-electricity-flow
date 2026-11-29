# Changelog

All notable changes per version. Versions without a release were test versions on the
way to the next release.

## 0.13.4 - unreleased

### Changed
- The cost sensors show the sign of the currency of Home Assistant as icon (for example
  € for EUR, $ for USD), instead of a cash icon.

## 0.13.2 - 0.13.3 - unreleased

### Fixed
- The stand-by power of a heat pump is a slider (0 to 300 W, 0 = off) with its label as a
  heading, like the other fields on that page.

## 0.13.1 - unreleased

Nothing changes for existing devices: the new option is off.

### Added
- **kWh sensors per day and month** is now an option of every device (grid, solar set,
  battery, consumer, heat pump), on the first page of its form. A device gets a sensor
  for today and this month of every flow, for example `sensor.ef_kwh_marstek_battery_home_day`;
  a consumer what it used (`sensor.ef_kwh_<name>_day`) and its part from solar, battery and
  grid (`sensor.ef_kwh_<name>_solar_day`, ...); a heat pump also every mode.

### Changed
- The heat pump form has two pages. The second has the **climate devices** (the
  integration finds the active mode from them), an optional **mode sensor** and the
  stand-by power. A mode sensor wins over the climate devices; while it is unavailable
  the climate devices count.

## 0.13.0 - unreleased

Nothing changes until you add a heat pump.

### Added
- **Heat pump**: add a heat pump or airco with **Add device → Heat pump**. It is a
  consumer with one energy meter, whose energy is also divided over the mode it runs in:
  **cooling**, **heating**, **other** or **stand-by**, every minute by the seconds in each
  mode. Each mode gets the same mix of solar, battery and grid as the house in that minute.
- The mode comes from one or more climate entities (their `hvac_action` when they have
  one, otherwise their mode; optional, without them all energy is other except the minutes
  below the stand-by power) or from a sensor or select with the mode as state (`cool`, `heat`,
  `off`, `Koelen`, `Verwarmen`, `Standby`, ...). With more than one, cooling wins over
  heating and heating over other; it is stand-by only when all are off. Fan, dry and auto
  count as other. An unavailable entity keeps its mode for 5 minutes, then it is other.
- Optional **stand-by power** (W): a minute with an average power below it is stand-by,
  whatever the mode.
- Sensors per heat pump: its mode now (`sensor.ef_<name>_mode`), the cost per mode for
  today and this month (`sensor.ef_price_<name>_heating_day`, also `cooling`, `other`,
  `standby`), next to its total `sensor.ef_price_<name>_day`. With the option **kWh sensors
  per day and month**: `sensor.ef_kwh_<name>_day` and `sensor.ef_kwh_<name>_<mode>_day`
  (also `_month`). With the diagnostic sensors also the kWh per mode in the quarter.
- The modes together are exactly the total of the heat pump.

## 0.12.1 - unreleased

Existing sensors get their new entity id by themselves (with their history). Update
dashboards and automations that use the old ids.

### Changed
- The total of a device is named after the device instead of "Total", like the House:
  `sensor.ef_price_<device>_day` / `_month`, "Day € – <device>". For example
  `sensor.ef_net_price_total_day` "Day € – Total" becomes `sensor.ef_price_net_day`
  "Day € – Net". For the grid, solar sets, batteries and consumers.
- The kWh sensors of a consumer are named after it: `sensor.ef_output_<consumer>_kwh`
  "kWh quarter – <consumer>" and `sensor.ef_output_solar_<consumer>_kwh` "kWh quarter –
  Solar to <consumer>" (also battery and grid).
- An entity id you changed yourself stays as it is. A device whose name would give the
  id of a House sensor (for example "Rest") gets `_2` in its ids.

## 0.12.0 - unreleased

Nothing changes until you add a consumer.

### Added
- **Consumers**: add a device in the house with its own energy meter, for example a
  car charger or a heat pump, with **Add device → Consumer**. Every minute it gets its
  share of the house consumption, with the same mix of solar, battery and grid as the
  house in that minute. Its cost is that energy at the prices of those sources.
- Per consumer a total for today and this month (when the flows to home have a
  price) and, with the diagnostic sensors, its kWh per source and its consumption in
  the current quarter.
- **Rest of house** on the House device: the part of the house that no consumer
  measures, as cost sensors `sensor.ef_price_rest_day` / `_month` and diagnostic
  sensor `sensor.ef_output_rest_kwh`. Only while there is at least one consumer. The
  consumers and the rest together are exactly the house.
- Per consumer the **Maximum spread** (1 to 60 minutes, default 5): for a meter that
  updates slowly, set it to about the time between two updates.
- Repair issue when the meter of a consumer measured more than 5% more than fitted in
  the house consumption during a day (checked at midnight).

### Changed
- When the consumers together measure more than the house used in a minute, they are
  scaled down to the house consumption and the rest of the house is 0, never negative.

## 0.11.0 - unreleased

Nothing to set: this works by itself after the update. Your numbers will look
different than before (see Changed).

### Changed
- The flows are calculated **per minute** and added up per quarter. Grid import and
  export are only netted within one minute instead of within a quarter. You will see
  more grid → home and solar → grid, and somewhat less solar → home, closer to what
  your meter and energy supplier count.
- The energy of a meter reading is spread over the time since the previous reading
  of that meter (at most 5 minutes), so meters that update at different rates (a P1
  meter every second, an inverter every few minutes) still line up.
- Flows are divided over solar sets and batteries per minute.
- Costs are still booked per quarter with the average price of the quarter. Entity
  ids, names and sensors are unchanged.
- A quarter that was running during the update continues; its energy so far is
  spread over its minutes.

## 0.10.2 - 2026-11-23

Your installation is converted automatically. Prices of older versions are removed:
set them again on the devices.

### Added
- The installation is built from devices, added one at a time with **Add device**:
  the grid (once), any number of solar sets and any number of batteries.
- A **House** device, created automatically, with the house costs.
- Per device a **Total** for today and this month:
  - Solar set: the value of all it delivered.
  - Battery: what it delivered minus what charging it cost, at the price of the
    source. It can go down.
  - Grid: what it delivered minus the energy fed back, at its price. It can go down.
- Option **Diagnostic sensors** (at setup and via **Configure**): only then the kWh per
  quarter sensors are created, as diagnostic sensors without long term statistics.
- A release now includes `electricity_flow.zip` for HACS.

### Changed
- Every price is set on the device that is the source of the flow (grid, solar set
  or battery). The House page is gone; the house cost is the sum of solar, grid and
  battery to home.
- Per quarter the flows are divided over the solar sets and batteries by each one's
  share of the production, charge or discharge.
- A solar set has one meter; a battery one charge and one discharge meter.
- Meter pickers only show energy sensors (Wh, kWh, MWh), price pickers only prices
  per energy.
- Price fields are labelled "Price – <flow>".
- Entity ids contain the name of the device, for example
  `sensor.ef_marstek_price_battery_home_day`.

### Removed
- The input sensors (measured kWh per meter) and the grid net sensor.
- Sensors that are no longer made are removed from Home Assistant.

### Fixed
- No more warnings about deprecated `via_device` and `async_get_device`.
- Works with the schema types of the newest Home Assistant.

## 0.10.0 - 0.10.1 (test versions)

First versions with prices at the source, device totals and diagnostic sensors;
included in 0.10.2.

## 0.9.0 - 0.9.2 (test versions)

First versions with the grid, solar sets and batteries as separate devices;
included in 0.10.2.

## 0.8.0 - 2026-11-22

### Added
- Repair issues under **Settings → System → Repairs** when a sensor is selected
  for more than one role, a meter or price is unavailable for over an hour, a meter
  or price has an unsupported unit, or a price is in another currency than Home
  Assistant. They clear by themselves once fixed.
- Release workflow: a version tag creates the GitHub release.

## 0.7.0 - 2026-11-21

### Fixed
- Implausible meter jumps (more than 10 kWh per update) are ignored, so a meter that
  briefly reports 0 no longer books its whole reading in one quarter.
- Small decreases keep the old baseline (noise was counted twice).
- Meter resets are detected from the `last_reset` of the source (daily counters).
- Quarter sensors are rounded to 3 decimals.
- The state is saved on unload and reload, and removed with the integration.

### Changed
- New installations get entity ids generated by Home Assistant; existing ones keep
  theirs.
- Quarter attributes of the cost sensors are not recorded.
- Minimum Home Assistant version 2025.3.0.

### Added
- Checks on GitHub: hassfest, HACS validation, ruff, pytest and mypy.

## 0.6.0 - 2026-11-21

First version in this repository (moved from Tazzios/Home-Assistant), with a HACS
layout and MIT license.

- Energy flows per quarter between solar, battery, grid and home, without utility
  meters or template sensors.
- Cost sensors per flow for today and this month, with a price entity or a template
  per flow.
