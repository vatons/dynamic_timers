"""Fixtures for Dynamic Timers tests."""

import sys

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dynamic_timers.const import DOMAIN

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading custom integrations in all tests."""
    yield


if sys.platform == "win32":
    # On Windows, asyncio event loops are built on a socketpair, which
    # pytest-socket blocks. Allow sockets locally; Linux CI keeps them blocked.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None


@pytest.fixture
async def init_integration(hass):
    """Set up the Dynamic Timers integration from a config entry."""
    entry = MockConfigEntry(domain=DOMAIN, title="Dynamic Timers")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
