"""Sensor platform for Dynamic Timers."""

from __future__ import annotations

import logging

from homeassistant.components.sensor import SensorEntity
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
    async_add_entities([DynamicTimersSensor(manager)])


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
