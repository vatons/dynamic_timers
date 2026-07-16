"""Tests for the Dynamic Timers config flow."""

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.dynamic_timers.const import DOMAIN


async def test_user_flow_creates_entry(hass):
    """Test the user flow creates a config entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dynamic Timers"


async def test_single_instance(hass, init_integration):
    """Test that only a single instance can be configured."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_yaml_import(hass):
    """Test that YAML configuration is imported into a config entry."""
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {}})
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].title == "Dynamic Timers"

    # A repair issue should point the user at removing the YAML
    from homeassistant.helpers import issue_registry as ir

    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "deprecated_yaml") is not None
