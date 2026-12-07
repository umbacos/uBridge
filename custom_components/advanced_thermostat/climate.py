"""Expose a weekly schedule and manual override as a Home Assistant climate entity."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from math import isfinite

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF, STATE_ON, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_utc_time_change,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from . import settings_store
from .planner import (
    default_settings,
    effective_target,
    parse_expiry,
    relay_demand,
    temperature,
    validate_plan,
)

_LOGGER = logging.getLogger(__name__)
_RELAY_RETRY = timedelta(seconds=30)
PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    """Load the saved planner and create a climate entity."""
    store = settings_store(hass, entry.entry_id)
    async_add_entities([AdvancedThermostat(entry, store, await store.async_load())])


class AdvancedThermostat(ClimateEntity):
    """Control one heating or cooling relay from an independent thermometer."""

    _attr_should_poll = False
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, entry, store, saved):
        self._attr_name = entry.data["name"]
        self._attr_unique_id = entry.entry_id
        self._sensor = entry.data["sensor"]
        self._relay = entry.data["relay"]
        self._relay_domain = self._relay.partition(".")[0]
        self._equipment = HVACMode(entry.data["equipment"])
        self._attr_hvac_modes = [HVACMode.OFF, self._equipment]
        self._attr_temperature_unit = UnitOfTemperature(entry.data["unit"])
        fahrenheit = self._attr_temperature_unit == UnitOfTemperature.FAHRENHEIT
        self._attr_min_temp, self._attr_max_temp = (45, 95) if fahrenheit else (7, 35)
        self._attr_target_temperature_step = 1 if fahrenheit else 0.5
        self._minimum_off = timedelta(minutes=entry.data["minimum_off_minutes"])
        self._store = store
        self._settings = {
            **default_settings(self._equipment == HVACMode.COOL, fahrenheit), **(saved or {})
        }
        self._lock = asyncio.Lock()
        self._ready = False
        self._removed = False
        self._cancel_expiry = None
        self._pending = None
        self._relay_state = None
        self._sensor_available = False
        self._active_day = 0
        self._active_hour = 0
        self._attr_hvac_action = HVACAction.OFF

    @property
    def hvac_mode(self):
        return self._equipment if self._settings["enabled"] else HVACMode.OFF

    @property
    def extra_state_attributes(self):
        return {
            "advanced_thermostat": {
                **{key: self._settings[key] for key in ("profiles", "week", "templates", "revision")},
                "override": self._settings["override"],
                "unit": self.temperature_unit,
                "min": self.min_temp,
                "max": self.max_temp,
                "step": self.target_temperature_step,
                "target": self.target_temperature,
                "measured": self.current_temperature,
                "equipment": self._equipment,
                "active_day": self._active_day,
                "active_hour": self._active_hour,
                "sensor_available": self._sensor_available,
                "relay_available": self._relay_state in (STATE_ON, STATE_OFF),
                "time_zone": self.hass.config.time_zone,
            }
        }

    async def async_added_to_hass(self):
        """Start control once the source integrations have started."""
        await super().async_added_to_hass()
        self._refresh(datetime.now(UTC))
        self.async_on_remove(async_at_started(self.hass, self._async_start))
        self.async_on_remove(self._clear_expiry_timer)

    async def _async_start(self, _hass):
        if self._removed:
            return
        self._ready = True
        self.async_on_remove(
            async_track_state_change_event(self.hass, [self._sensor, self._relay], self._async_tick)
        )
        self.async_on_remove(async_track_utc_time_change(self.hass, self._async_tick, second=0))
        self._schedule_expiry()
        await self._async_tick()

    async def async_will_remove_from_hass(self):
        """Release control with the relay off."""
        self._removed = True
        async with self._lock:
            self._ready = False
            relay = self.hass.states.get(self._relay)
            if (relay and relay.state == STATE_ON) or self._pending:
                await self._async_set_relay(False, datetime.now(UTC))
        await super().async_will_remove_from_hass()

    def _read_temperature(self):
        sensor = self.hass.states.get(self._sensor)
        if sensor is None:
            return None
        try:
            value = TemperatureConverter.convert(
                float(sensor.state), sensor.attributes.get("unit_of_measurement"),
                self.temperature_unit,
            )
        except (TypeError, ValueError, HomeAssistantError):
            return None
        return value if isfinite(value) else None

    def _refresh(self, now):
        local_now = dt_util.as_local(now)
        self._active_day = local_now.weekday()
        self._active_hour = local_now.hour
        self._attr_target_temperature = effective_target(self._settings, local_now)
        self._attr_current_temperature = self._read_temperature()
        self._sensor_available = self.current_temperature is not None
        relay = self.hass.states.get(self._relay)
        self._relay_state = relay.state if relay else None
        if not self._settings["enabled"]:
            self._attr_hvac_action = HVACAction.OFF
        elif self._relay_state == STATE_ON:
            self._attr_hvac_action = (
                HVACAction.COOLING if self._equipment == HVACMode.COOL else HVACAction.HEATING
            )
        else:
            self._attr_hvac_action = HVACAction.IDLE
        return relay

    def _clear_expiry_timer(self):
        if self._cancel_expiry:
            self._cancel_expiry()
            self._cancel_expiry = None

    def _schedule_expiry(self):
        self._clear_expiry_timer()
        override = self._settings["override"]
        if self._ready and override and override["expires_at"]:
            expiry = datetime.fromisoformat(override["expires_at"]).astimezone(UTC)
            if expiry > datetime.now(UTC):
                self._cancel_expiry = async_track_point_in_utc_time(
                    self.hass, self._async_expiry, expiry
                )

    async def _async_expiry(self, _time):
        self._cancel_expiry = None
        await self._async_tick()

    async def _async_tick(self, _event=None):
        async with self._lock:
            if self._removed:
                return
            now = datetime.now(UTC)
            override = self._settings["override"]
            if (
                override and override["expires_at"]
                and datetime.fromisoformat(override["expires_at"]) <= now
            ):
                # The saved expiry already guarantees the same result after a restart.
                self._settings = {**self._settings, "override": None}
                self._clear_expiry_timer()
            await self._async_reconcile(now)

    async def _async_reconcile(self, now):
        relay = self._refresh(now)
        self.async_write_ha_state()
        if not self._ready or self._removed or self._relay_state not in (STATE_ON, STATE_OFF):
            return
        running = self._relay_state == STATE_ON
        if self._pending and self._pending[0] == running:
            self._pending = None
        demand = self._settings["enabled"] and self._sensor_available and relay_demand(
            self._equipment == HVACMode.COOL, running,
            self.current_temperature, self.target_temperature, self.target_temperature_step,
        )
        if demand and not running and now - relay.last_changed < self._minimum_off:
            demand = False

        # Reverse an outstanding command if demand changes before the relay reports it.
        if self._pending:
            requested, sent_at = self._pending
            if requested == demand and now - sent_at < _RELAY_RETRY:
                return
            if requested != demand:
                await self._async_set_relay(demand, now)
                return
        if running != demand:
            await self._async_set_relay(demand, now)

    async def _async_set_relay(self, turn_on, now):
        self._pending = (turn_on, now)
        try:
            await self.hass.services.async_call(
                self._relay_domain, "turn_on" if turn_on else "turn_off",
                {"entity_id": self._relay}, blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Could not control %s: %s", self._relay, err)

    async def _async_update(self, **changes):
        """Save a consistent snapshot before publishing or acting on it."""
        settings = {**self._settings, **changes}
        await self._store.async_save(settings)
        self._settings = settings
        if "override" in changes:
            self._schedule_expiry()
        await self._async_reconcile(datetime.now(UTC))

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode not in self.hvac_modes:
            raise ServiceValidationError("Select Off or the configured equipment mode.")
        async with self._lock:
            await self._async_update(enabled=hvac_mode != HVACMode.OFF)

    async def async_turn_on(self):
        await self.async_set_hvac_mode(self._equipment)

    async def async_turn_off(self):
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs):
        """Honor native thermostat cards and standard climate actions."""
        async with self._lock:
            changes = {}
            if (mode := kwargs.get("hvac_mode")) is not None:
                if mode not in self.hvac_modes:
                    raise ServiceValidationError("Select Off or the configured equipment mode.")
                changes["enabled"] = mode != HVACMode.OFF
            if (target := kwargs.get(ATTR_TEMPERATURE)) is not None:
                expiry = (self._settings["override"] or {}).get("expires_at")
                if expiry and datetime.fromisoformat(expiry) <= datetime.now(UTC):
                    expiry = None
                changes["override"] = self._validated_override(target, expiry)
            if changes:
                await self._async_update(**changes)

    def _validated_override(self, target, expires_at):
        try:
            return {
                "temperature": temperature(target, self.min_temp, self.max_temp),
                "expires_at": parse_expiry(expires_at, datetime.now(UTC)),
            }
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    async def async_set_manual(self, temperature, expires_at=None):
        async with self._lock:
            await self._async_update(override=self._validated_override(temperature, expires_at))

    async def async_resume_weekly(self):
        async with self._lock:
            await self._async_update(override=None)

    async def async_save_plan(self, profiles, week, templates, revision):
        async with self._lock:
            if revision != self._settings["revision"]:
                raise ServiceValidationError("The weekly plan changed elsewhere. Reset and try again.")
            try:
                plan = validate_plan(profiles, week, templates, self.min_temp, self.max_temp)
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
            await self._async_update(**plan, revision=revision + 1)
