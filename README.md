# Electricity Flow integration

Custom Home Assistant integration that calculates every minute how energy flows
between solar, battery, grid and home, and optionally what each flow costs or earns
(booked per quarter).

No utility meters, template sensors or helpers are needed: the integration keeps track
of the energy per minute and per quarter itself.

More explanation is in the [wiki](https://github.com/Tazzios/ha-electricity-flow/wiki).
Changes per version are in the [changelog](CHANGELOG.md).

## Installation

**HACS** (custom repository)

1. In HACS open the menu (three dots) → **Custom repositories**.
2. Add `https://github.com/Tazzios/ha-electricity-flow` with type **Integration**.
3. Install **Electricity Flow** and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Electricity Flow**.

**Manual**

1. Copy `custom_components/electricity_flow` to `/config/custom_components/electricity_flow`.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Electricity Flow**.

## Configuration

Setting up the integration only asks whether you want the diagnostic sensors (changed
later via **Configure**). It then creates the **House** device by itself. Add the rest of
your installation one device at a time with **Add device** on the integration page:

Grid, solar set and battery start filled in with the meters and prices of the Home
Assistant energy dashboard, when it has them (a one-time copy, you can change everything).
**Add device → Copy everything from the energy dashboard** adds the grid, all solar sets
and all batteries at once, and the individual devices of the dashboard (you can switch
off the ones you do not want). Electricity Flow also warns (Settings → System → Repairs) when its kWh meters differ
from those of the energy dashboard. When changing one of them, tick **Copy from the energy dashboard** to fill it in again.

- **Grid connection**: the grid import and export meter (only one grid), and optionally
  the prices of grid to home and grid to battery.
- **Solar set**: a name, the energy meter of the set and optionally the prices of solar
  to home, solar to grid and solar to battery.
- **Battery**: a name, its charge and discharge meter and optionally the prices of
  battery to home and battery to grid.
- **Device**: a device in the house with its own energy meter (a car charger, a
  dishwasher), with a name and the maximum spread of its readings (for a slow meter). It has
  no prices: it pays the prices of the sources of the house. On a second, optional page: a
  mode sensor (every state becomes a mode with its own sensors) and a stand-by power. A
  third page when changing it removes old modes. Emptying the mode sensor removes the
  sensors of its modes.
- **Heat pump**: a consumer (a heat pump or airco) whose energy is also divided over the
  mode it runs in: cooling, heating, other or stand-by. On a second page: its climate
  devices (the integration finds the active mode from them), optionally a sensor or select
  with the mode as state, and a stand-by power (a minute below it counts as stand-by).

Every meter is required. Every device has the option **kWh sensors per day and month**.

Every price is set at the source of the flow, as a price entity or as a template.
Only energy sensors (Wh, kWh or MWh) can be selected as meter and only prices per energy
(EUR/kWh, ct/kWh, ...) as price. Per quarter the flows are divided over the solar sets
and batteries by each one's share of the production, charge or discharge, so the totals
stay exactly the same. Every minute each device or heat pump (a consumer) gets its share of the house, with the
same mix of solar, battery and grid as the house; what the consumers do not measure is
the rest of the house. Change or remove a device with its menu on the integration page.

An installation of version 0.8.0 or older is converted automatically: the grid meters
become the grid, every solar meter a solar set and the battery meters one battery.
Prices of older versions are removed: set them again on the devices.

## Sensors

With prices set, the devices get cost sensors for today and for this month:

- **House**: only the cost of the energy used in the house, the sum of solar, grid and
  battery to home.
- **Solar set**: per priced flow, and as total the value of all it delivered (to home, grid
  and battery).
- **Battery**: per priced flow, and as total what it delivered (to home and grid) minus what
  charging it cost, at the price of the solar set or grid the energy came from. It can
  go down.
- **Grid**: per priced flow, and as total what it delivered (to home and battery) minus the
  energy fed back (solar and battery to grid, at their price). It can go down.
- **Device**: as total what it used, at the prices of the sources. With consumers, the
  House also gets the cost of the **rest of house** (`sensor.ef_price_rest_day`). With modes
  also the cost per mode (`sensor.ef_price_<name>_<mode>_day`) and, with a mode sensor, its
  mode now (`sensor.ef_<name>_mode`).
- **Heat pump**: like a device, and per mode: `sensor.ef_price_<name>_cooling_day`
  (also `heating`, `other`, `standby` and `_month`) and its mode now
  (`sensor.ef_<name>_mode`).

With the option **kWh sensors per day and month** a device also gets its kWh of today and
this month per flow (`sensor.ef_kwh_<name>_<flow>_day`), a consumer what it used
(`sensor.ef_kwh_<name>_day`) and one with modes also per mode (`sensor.ef_kwh_<name>_heating_day`).

The entity ids start with `sensor.ef_` and the name of the device, for example
`sensor.ef_marstek_price_battery_home_day`; the total of a device is named after it, for
example `sensor.ef_price_marstek_month` ("Month € – Marstek");
the house costs are `sensor.ef_price_house_day` and `sensor.ef_price_house_month`.

With **Diagnostic sensors** switched on, every device also gets a sensor per flow with
its energy (kWh) in the current quarter, to check the calculation. Switched off, these
sensors are removed again.

Problems with the selected sensors (missing or unavailable for over an hour, wrong unit,
price in another currency, one sensor selected twice, a consumer meter that measures
more than the house) show up under
**Settings → System → Repairs** and clear by themselves once fixed.
See the wiki for
[all sensors](https://github.com/Tazzios/ha-electricity-flow/wiki/Sensors),
[devices and modes](https://github.com/Tazzios/ha-electricity-flow/wiki/Devices-and-modes) and
[how costs are calculated](https://github.com/Tazzios/ha-electricity-flow/wiki/Cost-calculation).

## Development

```bash
pip install -r requirements_test.txt ruff
pytest
ruff check . && ruff format --check .
mypy
```

GitHub Actions run the same checks plus hassfest and the HACS validation.

To release: raise `version` in `manifest.json`, add a section `## <version> - unreleased`
to `CHANGELOG.md` (with the changes of any test versions since the last release folded
in) and merge to main. Then start **Actions → Release → Run workflow**: it puts the date
in place of "unreleased", creates the tag `v<version>` and the GitHub release, with that
section as release note and `electricity_flow.zip`, the file HACS installs. Without a
changelog section or for a version that already has a tag the release stops with an error.

## License

MIT, see [LICENSE](LICENSE).
