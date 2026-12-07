"""Advanced Thermostat helper and dashboard resource."""

from pathlib import Path

try:
    import probatio as vol
except ImportError:
    import voluptuous as vol
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.helpers import service
from homeassistant.helpers.storage import Store

from .planner import DOMAIN


async def async_setup(hass, config):
    """Register the dashboard module and entity actions."""
    card = Path(__file__).parent / "advanced-thermostat-card.js"
    await hass.http.async_register_static_paths(
        [StaticPathConfig("/advanced_thermostat/card.js", str(card), False)]
    )
    for name, schema, method in (
        (
            "set_manual",
            {
                vol.Required("temperature"): vol.Any(int, float),
                vol.Optional("expires_at"): str,
            },
            "async_set_manual",
        ),
        ("resume_weekly", {}, "async_resume_weekly"),
        (
            "save_plan",
            {
                vol.Required("profiles"): list,
                vol.Required("week"): list,
                vol.Required("templates"): list,
                vol.Required("revision"): int,
            },
            "async_save_plan",
        ),
    ):
        service.async_register_platform_entity_service(
            hass, DOMAIN, name, entity_domain=Platform.CLIMATE, schema=schema, func=method
        )
    return True


async def async_setup_entry(hass, entry):
    """Set up a climate entity for this helper."""
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.CLIMATE])
    return True


async def async_unload_entry(hass, entry):
    """Unload the climate entity and its listeners."""
    return await hass.config_entries.async_unload_platforms(entry, [Platform.CLIMATE])


def settings_store(hass, entry_id):
    """Use a private settings file for each helper instance."""
    return Store(hass, 1, f"{DOMAIN}.{entry_id}", atomic_writes=True)


async def async_remove_entry(hass, entry):
    """Remove the saved plan when its helper is deleted."""
    await settings_store(hass, entry.entry_id).async_remove()
