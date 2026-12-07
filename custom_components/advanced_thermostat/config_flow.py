"""Select a thermometer, relay, and equipment type."""

try:
    import probatio as vol
except ImportError:
    import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.helpers import selector

from .planner import DOMAIN

FORM = vol.Schema(
    {
        vol.Required("name", default="Advanced Thermostat"): selector.TextSelector(),
        vol.Required("sensor"): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor", device_class=SensorDeviceClass.TEMPERATURE)
        ),
        vol.Required("relay"): selector.EntitySelector(
            selector.EntitySelectorConfig(domain=["switch", "input_boolean"])
        ),
        vol.Required("equipment", default="heat"): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=["heat", "cool"], translation_key="equipment"
            )
        ),
        vol.Required("minimum_off_minutes", default=5): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=60, step=1, unit_of_measurement="min",
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
    }
)


class AdvancedThermostatConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure a thermostat helper from the Home Assistant UI."""

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            name = user_input["name"].strip()
            if not name:
                errors["name"] = "name_required"
            elif any(
                entry.data["relay"] == user_input["relay"]
                for entry in self._async_current_entries()
            ):
                errors["relay"] = "relay_in_use"
            else:
                return self.async_create_entry(
                    title=name,
                    data={
                        **user_input,
                        "name": name,
                        "unit": self.hass.config.units.temperature_unit,
                    },
                )
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(FORM, user_input),
            errors=errors,
        )
