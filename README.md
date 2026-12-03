# Electricity Flow integration

Custom Home Assistant integration that calculates every minute how energy flows
between solar, battery, grid and home, and optionally what each flow costs or earns.
No utility meters, template sensors or helpers are needed.

More explanation is in the [wiki](https://github.com/Tazzios/ha-electricity-flow/wiki).
Changes per version are in the [changelog](CHANGELOG.md).

## Installation

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Tazzios&repository=ha-electricity-flow&category=integration)

1. Click the button above and install **Electricity Flow**.
2. Restart Home Assistant.
3. Add the integration:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=electricity_flow)

## Configuration

Add your installation with **Add device** on the integration page:

- **Copy everything from the energy dashboard**: adds the grid, solar sets, batteries
  and devices of the Home Assistant energy dashboard.

Or add them manually:

- **Grid connection**: the import and export meter.
- **Solar set**: a name and its energy meter.
- **Battery**: a name and its charge and discharge meter.
- **Device**: a name and an energy meter, optionally a mode sensor and a stand-by power.
- **Heat pump**: a name and an energy meter, and its climate entities or a mode sensor.

## Sensors

With prices set, every device gets cost sensors for today and this month. The option
**kWh sensors per day and month** adds the energy per flow. Entity ids start with
`sensor.ef_` and the name of the device. Problems with meters or prices, or meters that
differ from the energy dashboard, show up under **Settings → System → Repairs**.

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

To release: raise `version` in `manifest.json`, add a section `## <version> - unreleased`
to `CHANGELOG.md` and merge to main. Then start **Actions → Release → Run workflow**.

## License

MIT, see [LICENSE](LICENSE).
