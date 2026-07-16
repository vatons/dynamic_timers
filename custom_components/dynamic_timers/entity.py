"""Base entity for Dynamic Timers."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SIGNAL_TIMERS_UPDATED
from .timer_manager import TimerManager


class DynamicTimersEntity(Entity):
    """Base entity that updates when the timer manager reports changes."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_info = DeviceInfo(
        identifiers={(DOMAIN, "manager")},
        name="Dynamic Timers",
        entry_type=DeviceEntryType.SERVICE,
    )

    def __init__(self, manager: TimerManager) -> None:
        """Initialize the entity."""
        self._manager = manager

    async def async_added_to_hass(self) -> None:
        """Register dispatcher callback when entity is added."""

        @callback
        def _handle_update() -> None:
            self.async_write_ha_state()

        # The manager sends this signal on every timer change (create, pause,
        # resume, cancel, extend, expiry) and when it becomes ready, so no
        # polling is needed.
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_TIMERS_UPDATED, _handle_update)
        )
