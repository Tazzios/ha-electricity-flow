# Electricity Flow integration

<img align="right" width="150" height="150" src="custom_components/electricity_flow/brand/icon.png">

Custom Home Assistant integration that calculates every minute how energy flows between solar, battery, grid, home and devices, and shows what each flow costs or earns. 
Prices can be set per flow.

More explanation is in the [wiki](https://github.com/Tazzios/ha-electricity-flow/wiki).
Changes per version are in the [changelog](CHANGELOG.md).

## Installation

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Tazzios&repository=ha-electricity-flow&category=integration)

1. Click the button above and install **Electricity Flow**.
2. Restart Home Assistant.
3. Click Setup.
4. Click 'Add device' and choose 'Copy everything from the energy dashboard'

Or add them manually:

- **Grid connection**: the import and export meter.
- **Solar set**: a name and its energy meter.
- **Battery**: a name and its charge and discharge meter.
- **Device**: a name and an energy meter, optionally a mode sensor and a stand-by power.
- **Heat pump**: a name and an energy meter, and its climate entities or a mode sensor.

## Sensors

With prices set, every device gets cost sensors for today and this month. The option
**kWh sensors per day and month** adds the energy per flow. 
