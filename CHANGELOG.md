# Changelog

All notable changes per version. A version that is not released yet has "unreleased"
instead of a date; the release workflow fills in the date. Test versions are not listed:
their changes are in the section of the next release.

## 0.14.0 - unreleased

### Added
- **Warning when the meters differ from the energy dashboard**: a repair issue lists the
  kWh meters of grid import and export, solar, battery charge and discharge that are only
  in the energy dashboard or only in Electricity Flow. It is checked at start-up and when
  the dashboard changes, and it goes away by itself when they match (prices are not
  compared).
- **Energy dashboard, all at once**: **Add device → Copy everything from the energy
  dashboard** adds the grid, all solar sets and all batteries of the dashboard in one go
  (grid only if it is not added yet; it only shows when there is something to add). The
  individual devices of the dashboard are added too, as devices with their own meter and
  their name from the dashboard. They are all switched on in the form; switch one off to
  skip it. The devices are not part of the warning about differing meters.
- **Energy dashboard**: a new grid, solar set or battery starts filled in with the meters
  of the Home Assistant energy dashboard (a solar set or battery gets the first source
  that no other device uses). The grid import price (entity or fixed price) is taken for
  grid to home and grid to battery, the return price for solar to grid and battery to
  grid. It is a one-time copy and everything can be changed. Without a dashboard the form
  stays empty. When changing a grid, solar set or battery, tick **Copy from the energy
  dashboard** to fill the form in again.

### Changed
- Heat pump modes (cooling, heating, standby) are only created once they occur. Without a
  climate or mode sensor only 'other' exists; standby only with a standby power or once
  seen.

## 0.13.1 - 2026-11-30

Includes the unreleased versions 0.11.0 to 0.13.0. Existing sensors get new entity ids
by themselves (with their history); update dashboards and automations that use the old
ids. Your numbers will look different than before (see Changed).

### Added
- **Consumers**: add a device in the house with its own energy meter, for example a
  car charger, with **Add device → Device**. Every minute it gets its share of the
  house consumption, with the same mix of solar, battery and grid as the house in that
  minute. Its cost is that energy at the prices of those sources.
- **Rest of house** on the House device: the part of the house that no consumer
  measures (`sensor.ef_price_rest_day` / `_month`). The consumers and the rest together
  are exactly the house.
- Per consumer the **Maximum spread** (1 to 60 minutes, default 5): for a meter that
  updates slowly, set it to about the time between two updates.
- **Heat pump**: add a heat pump or airco with **Add device → Heat pump**. It is a
  consumer whose energy is also divided over the mode it runs in: **cooling**,
  **heating**, **other** or **stand-by**, with the cost per mode. The mode comes from
  climate entities or from a mode sensor; an optional **stand-by power** (W) counts
  minutes below it as stand-by.
- **Modes of a device** (optional): choose a **mode sensor** and every state becomes a
  mode with its own cost and kWh sensors, and/or a **stand-by power**. Old modes can be
  removed when changing the device; emptying the mode sensor removes their sensors.
- **kWh sensors per day and month** as an option of every device
  (for example `sensor.ef_kwh_marstek_battery_home_day`).
- Repair issue when the meter of a consumer measured more than 5% more than fitted in
  the house consumption during a day (checked at midnight).

### Changed
- The flows are calculated **per minute** and added up per quarter. Grid import and
  export are only netted within one minute instead of within a quarter. You will see
  more grid → home and solar → grid, and somewhat less solar → home, closer to what
  your meter and energy supplier count.
- The energy of a meter reading is spread over the time since the previous reading
  of that meter (at most 5 minutes), so meters that update at different rates still
  line up. Costs are still booked per quarter with the average price of the quarter.
- The total of a device is named after the device, like the House:
  `sensor.ef_price_<device>_day` / `_month`, "Day € – <device>" (for example
  `sensor.ef_net_price_total_day` becomes `sensor.ef_price_net_day`). The kWh sensors of
  a consumer are named after it too. An entity id you changed yourself stays as it is.
- When the consumers together measure more than the house used in a minute, the excess
  moves to minutes of the same quarter with room left; only what does not fit in the
  whole quarter is left out.
- All meters are required in the forms; a battery needs both its charge and its
  discharge meter.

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
- Repair issues under **Settings → System → Repairs** when a sensor is selected
  for more than one role, a meter or price is unavailable for over an hour, a meter
  or price has an unsupported unit, or a price is in another currency than Home
  Assistant. They clear by themselves once fixed.
- Release workflow: a version tag creates the GitHub release, with
  `electricity_flow.zip` for HACS.

### Changed
- Every price is set on the device that is the source of the flow (grid, solar set
  or battery). The House page is gone; the house cost is the sum of solar, grid and
  battery to home.
- Per quarter the flows are divided over the solar sets and batteries by each one's
  share of the production, charge or discharge.
- A solar set has one meter; a battery one charge and one discharge meter.
- Meter pickers only show energy sensors (Wh, kWh, MWh), price pickers only prices
  per energy.
- Entity ids contain the name of the device, for example
  `sensor.ef_marstek_price_battery_home_day`.

### Removed
- The input sensors (measured kWh per meter) and the grid net sensor.
- Sensors that are no longer made are removed from Home Assistant.

### Fixed
- No more warnings about deprecated `via_device` and `async_get_device`.
- Works with the schema types of the newest Home Assistant.

## 0.7.0 - 2026-11-21

First version released in this repository (moved from Tazzios/Home-Assistant), with a
HACS layout and MIT license.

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
- Minimum Home Assistant version 2025.3.0.

### Added
- Energy flows per quarter between solar, battery, grid and home, without utility
  meters or template sensors.
- Cost sensors per flow for today and this month, with a price entity or a template
  per flow.
- Checks on GitHub: hassfest, HACS validation, ruff, pytest and mypy.
