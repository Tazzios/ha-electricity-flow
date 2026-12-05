"""Config flow for the Electricity Flow integration.

Like ha-power-insight: the grid, every solar set, every battery and every
consumer or heat pump in the house are added one at a time with "Add device" on the
integration page (config sub-entries) and changed or removed with their own
menu there. The integration itself only
has the choice for the diagnostic sensors (also with Configure).

Every flow has an optional price at its source (the device it comes from): a
price entity or a template (currency per kWh).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.template import Template

from .const import (
    CONF_BATTERY_CAPACITY,
    CONF_BATTERY_CHARGE_SENSORS,
    CONF_BATTERY_DISCHARGE_SENSORS,
    CONF_BATTERY_SOC_SENSOR,
    CONF_CLIMATE_ENTITIES,
    CONF_CONSUMER_SENSORS,
    CONF_DASHBOARD_DEVICES,
    CONF_DIAGNOSTIC_SENSORS,
    CONF_ENERGY_SENSORS,
    CONF_FORGET_MODES,
    CONF_GRID_EXPORT_SENSOR,
    CONF_GRID_IMPORT_SENSOR,
    CONF_MAX_SPREAD_MINUTES,
    CONF_MODE_ENTITIES,
    CONF_MODE_SENSOR,
    CONF_STANDBY_POWER,
    CONF_USE_ENERGY_DASHBOARD,
    DEFAULT_SPREAD_MINUTES,
    DOMAIN,
    MAX_SPREAD_MINUTES_LIMIT,
    price_option,
    price_template_option,
)
from .cost import price_factor
from .energy_dashboard import (
    async_dashboard_consumers,
    async_dashboard_defaults,
    async_dashboard_devices,
)
from .engine import UNIT_TO_KWH
from .units import (
    CONF_KIND,
    CONSUMER_KINDS,
    KIND_BATTERY,
    KIND_CONSUMER,
    KIND_GRID,
    KIND_HEAT_PUMP,
    KIND_HOUSE,
    KIND_METERS,
    KIND_PRICED_FLOWS,
    KIND_SOLAR,
    SUBENTRY_TYPE,
    grid_subentry,
    mode_settings,
    parse_standby_power,
    spread_minutes,
)

PRICE_DOMAINS = ("sensor", "input_number", "number")


def _matching_entities(
    hass: HomeAssistant, domains: tuple[str, ...], unit_ok: Any, current: Any
) -> list[str]:
    """Return the entities whose unit passes unit_ok, plus the current choice."""
    registry = er.async_get(hass)
    found = [
        state.entity_id
        for domain in domains
        for state in hass.states.async_all(domain)
        if unit_ok(state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
        # Not our own sensors: they are results, not meters or prices
        and not (
            (reg := registry.async_get(state.entity_id)) is not None and reg.platform == DOMAIN
        )
    ]
    for value in [current] if isinstance(current, str) else current or []:
        if value and value not in found:
            found.append(value)
    return sorted(found)


def _is_energy_unit(unit: Any) -> bool:
    return unit in UNIT_TO_KWH


def _is_price_unit(unit: Any) -> bool:
    return isinstance(unit, str) and price_factor(unit) is not None


def meter_selector(hass: HomeAssistant, current: Any, multiple: bool) -> selector.EntitySelector:
    """Only energy meters (Wh, kWh or MWh) can be picked."""
    return selector.EntitySelector(
        selector.EntitySelectorConfig(
            include_entities=_matching_entities(hass, ("sensor",), _is_energy_unit, current),
            multiple=multiple,
        )
    )


def price_selector(hass: HomeAssistant, current: Any) -> selector.EntitySelector:
    """Only prices per energy (EUR/kWh, ct/kWh, EUR/MWh, ...) can be picked."""
    return selector.EntitySelector(
        selector.EntitySelectorConfig(
            include_entities=_matching_entities(hass, PRICE_DOMAINS, _is_price_unit, current)
        )
    )


PRICE_TEMPLATE = selector.TemplateSelector()


def _validate_sources(hass: HomeAssistant, sources: dict[str, Any]) -> dict[str, str]:
    """Check that all selected sensors are energy meters (Wh, kWh or MWh)."""
    errors: dict[str, str] = {}
    for key, value in sources.items():
        entity_ids = value if isinstance(value, list) else [value]
        for entity_id in entity_ids:
            state = hass.states.get(entity_id)
            if state is None:
                # Sensor may not be loaded yet; accept it
                continue
            unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            if unit is not None and unit not in UNIT_TO_KWH:
                errors[key] = "invalid_unit"
    if CONF_GRID_IMPORT_SENSOR in sources and sources.get(CONF_GRID_IMPORT_SENSOR) == sources.get(
        CONF_GRID_EXPORT_SENSOR
    ):
        errors[CONF_GRID_EXPORT_SENSOR] = "same_grid_sensor"
    return errors


def _validate_prices(
    hass: HomeAssistant, outputs: tuple[str, ...], prices: dict[str, str]
) -> dict[str, str]:
    """Check the price entities (price per energy) and templates (a number)."""
    errors: dict[str, str] = {}
    for output in outputs:
        entity_id = prices.get(price_option(output))
        template = prices.get(price_template_option(output))
        if entity_id and template:
            errors[price_template_option(output)] = "price_and_template"
            continue
        if (
            entity_id
            and (state := hass.states.get(entity_id)) is not None
            and price_factor(state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)) is None
        ):
            errors[price_option(output)] = "invalid_price_unit"
        if template:
            try:
                result = Template(template, hass).async_render(parse_result=False)
            except TemplateError:
                errors[price_template_option(output)] = "invalid_template"
                continue
            try:
                float(result)
            except ValueError:
                errors[price_template_option(output)] = "template_not_number"
    return errors


def _price_fields(
    hass: HomeAssistant, outputs: tuple[str, ...], defaults: dict[str, Any]
) -> dict[Any, Any]:
    """A price entity and a price template for every flow (all optional)."""
    fields: dict[Any, Any] = {}
    for output in outputs:
        for option, field_selector in (
            (price_option(output), price_selector(hass, defaults.get(price_option(output)))),
            (price_template_option(output), PRICE_TEMPLATE),
        ):
            fields[vol.Optional(option, description={"suggested_value": defaults.get(option)})] = (
                field_selector
            )
    return fields


def _clean_prices(outputs: tuple[str, ...], values: dict[str, Any]) -> dict[str, Any]:
    """Return only the filled in prices (an empty field means: no costs)."""
    prices: dict[str, Any] = {}
    for output in outputs:
        for option in (price_option(output), price_template_option(output)):
            value = values.get(option)
            if isinstance(value, str):
                value = value.strip()
            if value:
                prices[option] = value
    return prices


# Schemas are typed Any: newer HA expects probatio schemas, older HA voluptuous.
def _settings_schema(defaults: dict[str, Any]) -> Any:
    """The settings of the integration: only the diagnostic sensors."""
    return vol.Schema(
        {
            vol.Required(
                CONF_DIAGNOSTIC_SENSORS,
                default=bool(defaults.get(CONF_DIAGNOSTIC_SENSORS, False)),
            ): selector.BooleanSelector()
        }
    )


class ElectricityFlowConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up Electricity Flow, the devices are added afterwards."""

    VERSION = 3
    MINOR_VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Only the diagnostic sensors, the rest goes per device."""
        if user_input is not None:
            return self.async_create_entry(
                title="Electricity Flow",
                data={},
                options={CONF_DIAGNOSTIC_SENSORS: bool(user_input[CONF_DIAGNOSTIC_SENSORS])},
            )
        return self.async_show_form(step_id="user", data_schema=_settings_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> ElectricityFlowOptionsFlow:
        """Return the options flow."""
        return ElectricityFlowOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """The grid, solar sets and batteries are added as devices (sub-entries)."""
        return {SUBENTRY_TYPE: DeviceSubentryFlow}


class ElectricityFlowOptionsFlow(OptionsFlow):
    """Switch the diagnostic sensors on or off."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The kWh per quarter sensors, for debugging."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_DIAGNOSTIC_SENSORS: bool(user_input[CONF_DIAGNOSTIC_SENSORS])}
            )
        return self.async_show_form(
            step_id="init", data_schema=_settings_schema(dict(self.config_entry.options))
        )


CONF_NAME = "name"

GRID_TITLES = {"nl": "Net", "de": "Netz"}


def _dashboard_schema(consumers: list[str]) -> Any:
    """The devices of the dashboard to add: all on, switch off to skip one."""
    if not consumers:
        return vol.Schema({})
    options = [selector.SelectOptionDict(value=title, label=title) for title in consumers]
    return vol.Schema(
        {
            vol.Required(CONF_DASHBOARD_DEVICES, default=consumers): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        }
    )


DASHBOARD_KINDS = (KIND_GRID, KIND_SOLAR, KIND_BATTERY)


def _device_schema(
    hass: HomeAssistant, kind: str, defaults: dict[str, Any], offer_dashboard: bool = False
) -> Any:
    """Name (not for the grid), meters and the prices of the flows from this device."""
    fields: dict[Any, Any] = {}
    if kind == KIND_GRID:
        for key in KIND_METERS[kind]:
            fields[vol.Required(key, description={"suggested_value": defaults.get(key)})] = (
                meter_selector(hass, defaults.get(key), multiple=False)
            )
    else:
        fields[
            vol.Required(CONF_NAME, description={"suggested_value": defaults.get(CONF_NAME)})
        ] = selector.TextSelector()
    if kind in (KIND_SOLAR, KIND_BATTERY, *CONSUMER_KINDS):
        # One meter per field (stored as a list of one)
        for key in KIND_METERS[kind]:
            current = _single(defaults.get(key))
            fields[vol.Required(key, description={"suggested_value": current})] = meter_selector(
                hass, current, multiple=False
            )
    if kind in CONSUMER_KINDS:
        fields[
            vol.Required(
                CONF_MAX_SPREAD_MINUTES,
                default=spread_minutes(defaults.get(CONF_MAX_SPREAD_MINUTES)),
            )
        ] = SPREAD_SELECTOR
    # kWh sensors of the device for the day and month (every kind)
    fields[
        vol.Required(CONF_ENERGY_SENSORS, default=bool(defaults.get(CONF_ENERGY_SENSORS, False)))
    ] = selector.BooleanSelector()
    fields.update(_price_fields(hass, KIND_PRICED_FLOWS[kind], defaults))
    if offer_dashboard:
        # Tick and save: the form comes back filled in from the energy dashboard
        fields[vol.Optional(CONF_USE_ENERGY_DASHBOARD, default=False)] = selector.BooleanSelector()
    return vol.Schema(fields)


def _modes_schema(defaults: dict[str, Any]) -> Any:
    """Second page of a heat pump: how its mode is found, and the stand-by power."""
    climates, sensor = mode_settings(defaults)
    return vol.Schema(
        {
            vol.Optional(
                CONF_CLIMATE_ENTITIES, description={"suggested_value": climates or None}
            ): CLIMATE_SELECTOR,
            vol.Optional(CONF_MODE_SENSOR, description={"suggested_value": sensor}): (
                MODE_SENSOR_SELECTOR
            ),
            # A default (0 = off) so the field always shows its label
            vol.Optional(
                CONF_STANDBY_POWER,
                default=parse_standby_power(defaults.get(CONF_STANDBY_POWER)) or 0,
            ): STANDBY_SELECTOR,
        }
    )


def _soc_schema(defaults: dict[str, Any]) -> Any:
    """Second page of a battery: its state of charge sensor and capacity."""
    capacity = parse_standby_power(defaults.get(CONF_BATTERY_CAPACITY))
    return vol.Schema(
        {
            vol.Optional(
                CONF_BATTERY_SOC_SENSOR,
                description={"suggested_value": defaults.get(CONF_BATTERY_SOC_SENSOR)},
            ): SOC_SELECTOR,
            # A default (0 = not set) so the field always shows its label
            vol.Optional(CONF_BATTERY_CAPACITY, default=capacity or 0): CAPACITY_SELECTOR,
        }
    )


def _forget_schema(known: dict[str, str]) -> Any:
    """Third page of a changed device: the modes to remove."""
    options = [selector.SelectOptionDict(value=key, label=name) for key, name in known.items()]
    return vol.Schema(
        {
            vol.Optional(CONF_FORGET_MODES): selector.SelectSelector(
                selector.SelectSelectorConfig(options=options, multiple=True)
            )
        }
    )


def _device_modes_schema(defaults: dict[str, Any]) -> Any:
    """Second page of a device: its mode sensor and stand-by power."""
    fields: dict[Any, Any] = {
        vol.Optional(
            CONF_MODE_SENSOR, description={"suggested_value": defaults.get(CONF_MODE_SENSOR)}
        ): DEVICE_MODE_SELECTOR,
        # A default (0 = off) so the field always shows its label
        vol.Optional(
            CONF_STANDBY_POWER,
            default=parse_standby_power(defaults.get(CONF_STANDBY_POWER)) or 0,
        ): STANDBY_SELECTOR,
    }
    return vol.Schema(fields)


SPREAD_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1,
        max=MAX_SPREAD_MINUTES_LIMIT,
        step=1,
        mode=selector.NumberSelectorMode.BOX,
        unit_of_measurement="min",
    )
)


# The climate entities of a heat pump (the integration finds the mode from them)
CLIMATE_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="climate", multiple=True)
)
# Optional: a sensor or select whose state is the mode
MODE_SENSOR_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=["sensor", "select", "input_select"])
)

# The mode sensor of a device: every state is a mode
DEVICE_MODE_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        domain=["sensor", "select", "input_select", "binary_sensor", "input_boolean", "climate"]
    )
)

# The state of charge of a battery (% or kWh)
SOC_SELECTOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
CAPACITY_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0,
        max=1000,
        step=0.1,
        mode=selector.NumberSelectorMode.BOX,
        unit_of_measurement="kWh",
    )
)

STANDBY_SELECTOR = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=0,
        max=5000,
        step=1,
        mode=selector.NumberSelectorMode.BOX,
        unit_of_measurement="W",
    )
)


def _single(value: Any) -> str | None:
    """Return the one meter of a solar or battery field (stored as a list)."""
    if isinstance(value, list):
        return value[0] if value else None
    return value or None


class DeviceSubentryFlow(ConfigSubentryFlow):
    """Add or change the grid, a solar set, a battery, a consumer or a heat pump."""

    # A device or heat pump: title and data of page one, until page two is done
    _pending: tuple[str, dict[str, Any]] | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Choose what to add (the grid only once)."""
        options = [KIND_SOLAR, KIND_BATTERY, KIND_CONSUMER, KIND_HEAT_PUMP]
        if grid_subentry(self._get_entry()) is None:
            options.insert(0, KIND_GRID)
        if await self._dashboard_devices():
            options.insert(0, "dashboard")
        return self.async_show_menu(step_id="user", menu_options=options)

    async def _dashboard_devices(self) -> list[tuple[str, str, dict[str, Any]]]:
        """The devices of the energy dashboard that are not added yet: (kind, title, data)."""
        entry = self._get_entry()
        found = await async_dashboard_devices(
            self.hass, self._meters_in_use(), grid_subentry(entry) is None
        )
        language = self.hass.config.language
        names = {
            KIND_SOLAR: {"nl": "Zon", "de": "Solar"}.get(language, "Solar"),
            KIND_BATTERY: {"nl": "Accu", "de": "Batterie"}.get(language, "Battery"),
        }
        taken = {sub.title.casefold() for sub in entry.subentries.values()}
        counts = {kind: sum(1 for k, _ in found if k == kind) for kind in names}
        devices: list[tuple[str, str, dict[str, Any]]] = []
        seen = dict.fromkeys(names, 0)
        for kind, fields in found:
            if kind == KIND_GRID:
                title = GRID_TITLES.get(language, "Grid")
                data: dict[str, Any] = dict(fields)
            else:
                seen[kind] += 1
                # "Solar", or "Solar 1", "Solar 2" ...; never a name that is taken
                number = seen[kind] if counts[kind] > 1 or names[kind].casefold() in taken else 0
                title = f"{names[kind]} {number}" if number else names[kind]
                while title.casefold() in taken:
                    number += 1
                    title = f"{names[kind]} {number}"
                taken.add(title.casefold())
                data = {
                    key: [value] if isinstance(value, str) and key in KIND_METERS[kind] else value
                    for key, value in fields.items()
                }
            devices.append((kind, title, {CONF_KIND: kind, **data, CONF_ENERGY_SENSORS: False}))
        # The individual devices of the dashboard (not the meters used above)
        used = self._meters_in_use()
        for _, _, data in devices:
            for key in KIND_METERS.get(data[CONF_KIND], ()):
                value = data.get(key) or []
                used.update([value] if isinstance(value, str) else value)
        for meter, name in await async_dashboard_consumers(self.hass, used):
            title, number = name, 1
            while title.casefold() in taken:
                number += 1
                title = f"{name} {number}"
            taken.add(title.casefold())
            devices.append(
                (
                    KIND_CONSUMER,
                    title,
                    {
                        CONF_KIND: KIND_CONSUMER,
                        CONF_CONSUMER_SENSORS: [meter],
                        CONF_MAX_SPREAD_MINUTES: DEFAULT_SPREAD_MINUTES,
                        CONF_ENERGY_SENSORS: False,
                    },
                )
            )
        return devices

    async def async_step_dashboard(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add the grid, all solar sets and all batteries of the energy dashboard at once."""
        return await self._async_dashboard(user_input)

    async def async_step_dashboard_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The same when only devices are left to add (the page of the devices)."""
        return await self._async_dashboard(user_input)

    async def _async_dashboard(self, user_input: dict[str, Any] | None) -> SubentryFlowResult:
        devices = await self._dashboard_devices()
        if not devices:
            return await self.async_step_user()
        consumers = [title for kind, title, _ in devices if kind == KIND_CONSUMER]
        # The grid, solar sets and batteries are always added: they are listed.
        # The devices are the option below; without a list a page of their own.
        listed = [f"- {title}" for kind, title, _ in devices if kind != KIND_CONSUMER]
        if user_input is None:
            return self.async_show_form(
                step_id="dashboard" if listed else "dashboard_devices",
                data_schema=_dashboard_schema(consumers),
                description_placeholders={"devices": "\n".join(listed)},
            )
        # Devices that are switched off in the form are not added
        chosen = set(user_input.get(CONF_DASHBOARD_DEVICES, consumers))
        devices = [d for d in devices if d[0] != KIND_CONSUMER or d[1] in chosen]
        if not devices:
            return self.async_abort(reason="nothing_to_add")
        entry = self._get_entry()
        # The last device is the result of this flow, the others are added directly
        for _, title, data in devices[:-1]:
            self.hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(data),
                    subentry_type=SUBENTRY_TYPE,
                    title=title,
                    unique_id=None,
                ),
            )
        _, title, data = devices[-1]
        return self.async_create_entry(title=title, data=data)

    async def async_step_grid(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add the grid connection."""
        if grid_subentry(self._get_entry()) is not None:
            return self.async_abort(reason="grid_already_added")
        return await self._async_device_form(KIND_GRID, user_input)

    async def async_step_solar(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a solar set."""
        return await self._async_device_form(KIND_SOLAR, user_input)

    async def async_step_battery(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a battery."""
        return await self._async_device_form(KIND_BATTERY, user_input)

    async def async_step_consumer(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a consumer in the house (a car charger, a heat pump)."""
        return await self._async_device_form(KIND_CONSUMER, user_input)

    async def async_step_heat_pump(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a heat pump or airco: a consumer with its energy per mode."""
        return await self._async_device_form(KIND_HEAT_PUMP, user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change the meters, prices (and name) of the grid, a solar set or a battery."""
        subentry = self._get_reconfigure_subentry()
        kind = subentry.data.get(CONF_KIND, KIND_SOLAR)
        if kind == KIND_HOUSE:
            return self.async_abort(reason="house_nothing_to_change")
        return await self._async_device_form(
            kind,
            user_input,
            step_id=f"reconfigure_{kind}",
            defaults={**subentry.data, CONF_NAME: subentry.title},
        )

    async def async_step_reconfigure_grid(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Form of the grid when it is changed."""
        return await self.async_step_reconfigure(user_input)

    async def async_step_reconfigure_solar(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Form of a solar set when it is changed."""
        return await self.async_step_reconfigure(user_input)

    async def async_step_reconfigure_battery(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Form of a battery when it is changed."""
        return await self.async_step_reconfigure(user_input)

    async def async_step_reconfigure_consumer(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Form of a consumer when it is changed."""
        return await self.async_step_reconfigure(user_input)

    async def async_step_reconfigure_heat_pump(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Form of a heat pump when it is changed."""
        return await self.async_step_reconfigure(user_input)

    async def async_step_battery_soc(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Second page of a new battery: its state of charge."""
        return await self._async_soc_form(user_input, "battery_soc")

    async def async_step_reconfigure_battery_soc(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Second page of a battery when it is changed."""
        return await self._async_soc_form(user_input, "reconfigure_battery_soc")

    async def _async_soc_form(
        self, user_input: dict[str, Any] | None, step_id: str
    ) -> SubentryFlowResult:
        if self._pending is None:
            return await self.async_step_user()
        title, data = self._pending
        if user_input is None:
            defaults = dict(self._get_reconfigure_subentry().data) if self._reconfiguring else {}
            return self.async_show_form(
                step_id=step_id,
                data_schema=_soc_schema(defaults),
                description_placeholders={"name": title},
            )
        skip = (CONF_BATTERY_SOC_SENSOR, CONF_BATTERY_CAPACITY)
        data = {k: v for k, v in data.items() if k not in skip}
        if sensor := user_input.get(CONF_BATTERY_SOC_SENSOR):
            data[CONF_BATTERY_SOC_SENSOR] = sensor
        if (capacity := parse_standby_power(user_input.get(CONF_BATTERY_CAPACITY))) is not None:
            data[CONF_BATTERY_CAPACITY] = capacity
        self._pending = None
        return self._async_save(title, data)

    async def async_step_heat_pump_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Second page of a new heat pump: its mode and stand-by power."""
        return await self._async_modes_form(user_input, "heat_pump_modes")

    async def async_step_reconfigure_heat_pump_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Second page of a heat pump when it is changed."""
        return await self._async_modes_form(user_input, "reconfigure_heat_pump_modes")

    async def async_step_consumer_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Second page of a new device: its mode sensor and stand-by power."""
        return await self._async_device_modes_form(user_input, "consumer_modes")

    async def async_step_reconfigure_consumer_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Second page of a device when it is changed."""
        return await self._async_device_modes_form(user_input, "reconfigure_consumer_modes")

    async def _async_device_modes_form(
        self, user_input: dict[str, Any] | None, step_id: str
    ) -> SubentryFlowResult:
        if self._pending is None:
            return await self.async_step_user()
        title, data = self._pending
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry() if self._reconfiguring else None
        engine = entry.runtime_data if entry.state is ConfigEntryState.LOADED else None
        if user_input is None:
            return self.async_show_form(
                step_id=step_id,
                data_schema=_device_modes_schema(dict(subentry.data) if subentry else {}),
                description_placeholders={"name": title},
            )
        data = dict(data)
        if sensor := user_input.get(CONF_MODE_SENSOR):
            data[CONF_MODE_SENSOR] = sensor
        if (power := parse_standby_power(user_input.get(CONF_STANDBY_POWER))) is not None:
            data[CONF_STANDBY_POWER] = power
        # The same mode sensor with modes seen before: ask which to remove
        if (
            subentry
            and engine
            and engine.known_modes.get(subentry.subentry_id)
            and data.get(CONF_MODE_SENSOR)
            and data[CONF_MODE_SENSOR] == subentry.data.get(CONF_MODE_SENSOR)
        ):
            self._pending = (title, data)
            return await self.async_step_reconfigure_consumer_forget()
        self._pending = None
        return self._async_save(title, data)

    async def async_step_reconfigure_consumer_forget(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Third page of a device when it is changed: modes to remove."""
        if self._pending is None:
            return await self.async_step_user()
        title, data = self._pending
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        engine = entry.runtime_data if entry.state is ConfigEntryState.LOADED else None
        if user_input is None:
            known = engine.known_modes.get(subentry.subentry_id, {}) if engine else {}
            return self.async_show_form(
                step_id="reconfigure_consumer_forget",
                data_schema=_forget_schema(dict(known)),
                description_placeholders={"name": title},
            )
        self._pending = None
        forget = user_input.get(CONF_FORGET_MODES)
        if forget and engine:
            engine.forget_modes(subentry.subentry_id, forget)
            if dict(subentry.data) == data and subentry.title == title:
                # Nothing else changed: reload to remove the sensors
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self._async_save(title, data)

    async def _async_modes_form(
        self, user_input: dict[str, Any] | None, step_id: str
    ) -> SubentryFlowResult:
        if self._pending is None:
            return await self.async_step_user()
        title, data = self._pending
        if user_input is None:
            defaults = dict(self._get_reconfigure_subentry().data) if self._reconfiguring else {}
            return self.async_show_form(
                step_id=step_id,
                data_schema=_modes_schema(defaults),
                description_placeholders={"name": title},
            )
        climates = user_input.get(CONF_CLIMATE_ENTITIES) or []
        data = {
            **data,
            CONF_CLIMATE_ENTITIES: list(
                dict.fromkeys([climates] if isinstance(climates, str) else climates)
            ),
        }
        data.pop(CONF_MODE_ENTITIES, None)
        if sensor := user_input.get(CONF_MODE_SENSOR):
            data[CONF_MODE_SENSOR] = sensor
        if (power := parse_standby_power(user_input.get(CONF_STANDBY_POWER))) is not None:
            data[CONF_STANDBY_POWER] = power
        self._pending = None
        return self._async_save(title, data)

    def _async_save(self, title: str, data: dict[str, Any]) -> SubentryFlowResult:
        """Create the device, or change it (and close the form)."""
        if self._reconfiguring:
            subentry = self._get_reconfigure_subentry()
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=subentry.title if data.get(CONF_KIND) == KIND_GRID else title,
                data=data,
            )
        return self.async_create_entry(title=title, data=data)

    @property
    def _reconfiguring(self) -> bool:
        return self.source == "reconfigure"

    def _others(self) -> list[Any]:
        """The other devices (not the one that is being changed)."""
        entry = self._get_entry()
        own_id = self._get_reconfigure_subentry().subentry_id if self._reconfiguring else None
        return [sub for sub in entry.subentries.values() if sub.subentry_id != own_id]

    def _meters_in_use(self) -> set[str]:
        """The meters of the other devices."""
        in_use: set[str] = set()
        for sub in self._others():
            for key in KIND_METERS.get(sub.data.get(CONF_KIND, ""), ()):
                value = sub.data.get(key) or []
                in_use.update([value] if isinstance(value, str) else value)
        return in_use

    def _validate(self, kind: str, values: dict[str, Any]) -> dict[str, str]:
        others = self._others()
        errors: dict[str, str] = {}
        meter_keys = KIND_METERS[kind]

        if kind == KIND_GRID:
            if values[CONF_GRID_IMPORT_SENSOR] == values[CONF_GRID_EXPORT_SENSOR]:
                errors[CONF_GRID_EXPORT_SENSOR] = "same_grid_sensor"
        else:
            name = values[CONF_NAME]
            if not name:
                errors[CONF_NAME] = "name_required"
            elif any(sub.title.casefold() == name.casefold() for sub in others):
                errors[CONF_NAME] = "name_not_unique"
            errors.update({key: "no_meters" for key in meter_keys if not values[key]})
            if kind == KIND_BATTERY and set(values[CONF_BATTERY_CHARGE_SENSORS]) & set(
                values[CONF_BATTERY_DISCHARGE_SENSORS]
            ):
                errors[CONF_BATTERY_DISCHARGE_SENSORS] = "same_battery_meter"

        # A meter belongs to one device only, otherwise it is counted twice
        in_use = self._meters_in_use()
        for key in meter_keys:
            value = values[key]
            if any(meter in in_use for meter in ([value] if isinstance(value, str) else value)):
                errors[key] = "meter_in_use"

        sources = {key: values[key] for key in meter_keys}
        return {**_validate_sources(self.hass, sources), **errors}

    async def _async_device_form(
        self,
        kind: str,
        user_input: dict[str, Any] | None,
        *,
        step_id: str | None = None,
        defaults: dict[str, Any] | None = None,
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        dashboard: dict[str, Any] = {}
        if kind in DASHBOARD_KINDS:
            dashboard = await async_dashboard_defaults(self.hass, kind, self._meters_in_use())
        if user_input is None and dashboard and not self._reconfiguring:
            # A new device: start from the energy dashboard (one time, all can be changed)
            defaults = dashboard
        if user_input is not None:
            flat = user_input
            values: dict[str, Any]
            prices = _clean_prices(KIND_PRICED_FLOWS[kind], flat)
            if kind == KIND_GRID:
                values = {key: flat.get(key) or "" for key in KIND_METERS[kind]}
            else:
                values = {
                    CONF_NAME: str(flat.get(CONF_NAME) or "").strip(),
                    **{
                        key: [m] if (m := _single(flat.get(key))) else []
                        for key in KIND_METERS[kind]
                    },
                }
                if kind in CONSUMER_KINDS:
                    values[CONF_MAX_SPREAD_MINUTES] = spread_minutes(
                        flat.get(CONF_MAX_SPREAD_MINUTES, DEFAULT_SPREAD_MINUTES)
                    )
            values[CONF_ENERGY_SENSORS] = bool(flat.get(CONF_ENERGY_SENSORS, False))
            errors = {
                **self._validate(kind, values),
                **_validate_prices(self.hass, KIND_PRICED_FLOWS[kind], prices),
            }
            values.update(prices)
            if flat.get(CONF_USE_ENERGY_DASHBOARD) and dashboard:
                # Fill the form again from the energy dashboard
                values = {**values, **dashboard}
                errors = {}
                defaults = values
                return self.async_show_form(
                    step_id=step_id or kind,
                    data_schema=_device_schema(self.hass, kind, defaults, self._reconfiguring),
                )
            if not errors:
                if kind == KIND_GRID:
                    title = GRID_TITLES.get(self.hass.config.language, "Grid")
                else:
                    title = str(values.pop(CONF_NAME))
                data = {CONF_KIND: kind, **values}
                if kind in CONSUMER_KINDS:
                    # The modes and stand-by power on a second page
                    self._pending = (title, data)
                    modes_form = (
                        self._async_modes_form
                        if kind == KIND_HEAT_PUMP
                        else self._async_device_modes_form
                    )
                    return await modes_form(None, f"{step_id or kind}_modes")
                if kind == KIND_BATTERY:
                    # The state of charge on a second page
                    self._pending = (title, data)
                    return await self._async_soc_form(None, f"{step_id or kind}_soc")
                return self._async_save(title, data)
            defaults = values
        return self.async_show_form(
            step_id=step_id or kind,
            data_schema=_device_schema(
                self.hass, kind, defaults or {}, bool(dashboard) and self._reconfiguring
            ),
            errors=errors,
        )
