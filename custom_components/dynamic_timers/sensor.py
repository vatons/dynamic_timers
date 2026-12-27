"""Sensor platform for Dynamic Timers."""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import DynamicTimersEntity
from .timer_manager import TimerManager

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Dynamic Timers sensor platform."""
    manager: TimerManager = hass.data[DOMAIN]["manager"]
    async_add_entities([DynamicTimersSensor(manager), NextExpirySensor(manager)])


class DynamicTimersSensor(DynamicTimersEntity, SensorEntity):
    """Sensor entity showing all timers."""

    _attr_name = None  # Use the device name ("Dynamic Timers")
    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = "timers"
    # Full timer detail is available on the live state but would bloat the
    # recorder database, so keep it out of history.
    _unrecorded_attributes = frozenset({"timers"})

    def __init__(self, manager: TimerManager) -> None:
        """Initialize the sensor."""
        super().__init__(manager)
        self._attr_unique_id = f"{DOMAIN}_active_timers"

    @property
    def native_value(self) -> int:
        """Return the number of timers."""
        return len(self._manager.timers)

    @property
    def extra_state_attributes(self) -> dict:
        """Return the state attributes."""
        return {
            "timers": self._manager.timers,
        }


class NextExpirySensor(DynamicTimersEntity, SensorEntity):
    """Sensor showing when the next active timer expires."""

    _attr_name = "Next expiry"
    _attr_icon = "mdi:timer-sand"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, manager: TimerManager) -> None:
        """Initialize the sensor."""
        super().__init__(manager)
        self._attr_unique_id = f"{DOMAIN}_next_expiry"

    @property
    def native_value(self) -> datetime | None:
        """Return the expiry of the next timer."""
        upcoming = self._manager.next_expiry
        return upcoming[1] if upcoming else None

    @property
    def extra_state_attributes(self) -> dict:
        """Return the name of the next timer."""
        upcoming = self._manager.next_expiry
        return {"timer": upcoming[0] if upcoming else None}
