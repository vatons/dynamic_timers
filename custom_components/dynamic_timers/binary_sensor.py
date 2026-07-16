"""Binary sensor platform for Dynamic Timers."""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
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
    """Set up the Dynamic Timers binary sensor platform."""
    manager: TimerManager = hass.data[DOMAIN]["manager"]
    async_add_entities([DynamicTimersReadySensor(manager)])


class DynamicTimersReadySensor(DynamicTimersEntity, BinarySensorEntity):
    """Binary sensor showing if the timer system is ready."""

    _attr_name = "Ready"
    _attr_icon = "mdi:check-circle"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, manager: TimerManager) -> None:
        """Initialize the binary sensor."""
        super().__init__(manager)
        self._attr_unique_id = f"{DOMAIN}_ready"

    @property
    def is_on(self) -> bool:
        """Return true if the timer system is ready."""
        return self._manager.ready
