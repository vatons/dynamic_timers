"""Tests for Dynamic Timers restart behavior and storage migration."""

from datetime import datetime, timedelta

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.dynamic_timers.const import DOMAIN, STORAGE_KEY

SENSOR = "sensor.dynamic_timers"
READY = "binary_sensor.dynamic_timers_ready"


def seed_storage(hass_storage, timers: dict) -> None:
    """Seed stored timers as if persisted by a previous run."""
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"timers": timers},
    }


def make_timer(
    expiry: datetime | str | None,
    restart_behavior: str = "resume",
    state: str = "active",
    **extra,
) -> dict:
    """Build a stored timer dict."""
    timer = {
        "state": state,
        "actions": [{"action": "test.automation"}],
        "restart_behavior": restart_behavior,
        "groups": [],
        **extra,
    }
    if expiry is not None:
        timer["expiry"] = expiry.isoformat() if isinstance(expiry, datetime) else expiry
    return timer


async def setup_entry(hass) -> MockConfigEntry:
    """Set up the integration from a config entry."""
    entry = MockConfigEntry(domain=DOMAIN, title="Dynamic Timers")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_resume_expired_timer_executes(hass, hass_storage):
    """Test an expired 'resume' timer executes its actions on startup."""
    calls = async_mock_service(hass, "test", "automation")
    seed_storage(
        hass_storage,
        {"old": make_timer(dt_util.utcnow() - timedelta(minutes=5), "resume")},
    )

    await setup_entry(hass)

    assert len(calls) == 1
    assert hass.states.get(SENSOR).state == "0"


async def test_skip_expired_timer_discards(hass, hass_storage):
    """Test an expired 'skip' timer is discarded without executing."""
    calls = async_mock_service(hass, "test", "automation")
    seed_storage(
        hass_storage,
        {"old": make_timer(dt_util.utcnow() - timedelta(minutes=5), "skip")},
    )

    await setup_entry(hass)

    assert len(calls) == 0
    assert hass.states.get(SENSOR).state == "0"


async def test_execute_behavior_always_runs(hass, hass_storage):
    """Test an 'execute' timer runs immediately even if not expired."""
    calls = async_mock_service(hass, "test", "automation")
    seed_storage(
        hass_storage,
        {"future": make_timer(dt_util.utcnow() + timedelta(hours=1), "execute")},
    )

    await setup_entry(hass)

    assert len(calls) == 1
    assert hass.states.get(SENSOR).state == "0"


async def test_active_timer_continues(hass, hass_storage, freezer):
    """Test a not-yet-expired timer survives restart and fires on time."""
    calls = async_mock_service(hass, "test", "automation")
    seed_storage(
        hass_storage,
        {"future": make_timer(dt_util.utcnow() + timedelta(seconds=120), "resume")},
    )

    await setup_entry(hass)

    assert hass.states.get(SENSOR).state == "1"
    assert len(calls) == 0

    freezer.tick(timedelta(seconds=121))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_paused_timer_kept(hass, hass_storage):
    """Test a paused timer is kept across restart."""
    seed_storage(
        hass_storage,
        {"paused": make_timer(None, state="paused", remaining_duration=90)},
    )

    await setup_entry(hass)

    state = hass.states.get(SENSOR)
    assert state.state == "1"
    assert state.attributes["timers"]["paused"]["paused_duration"] == 90


async def test_naive_timestamp_migrated_to_utc(hass, hass_storage):
    """Test a naive stored timestamp (v1 data) is migrated to aware UTC."""
    aware_local = dt_util.now() + timedelta(hours=2)
    naive_local = aware_local.replace(tzinfo=None)
    seed_storage(hass_storage, {"legacy": make_timer(naive_local.isoformat())})

    await setup_entry(hass)

    expiry = hass.states.get(SENSOR).attributes["timers"]["legacy"]["expiry"]
    parsed = datetime.fromisoformat(expiry)
    assert parsed.tzinfo is not None
    assert parsed == dt_util.as_utc(aware_local)


async def test_invalid_timer_removed(hass, hass_storage):
    """Test timers with corrupt data are removed on startup."""
    seed_storage(
        hass_storage,
        {
            "bad_expiry": make_timer("not-a-timestamp"),
            "bad_state": make_timer(None, state="bogus"),
        },
    )

    await setup_entry(hass)

    assert hass.states.get(SENSOR).state == "0"


async def test_start_deferred_until_ha_started(hass, hass_storage):
    """Test restart handling waits for HA to fully start."""
    calls = async_mock_service(hass, "test", "automation")
    seed_storage(
        hass_storage,
        {"old": make_timer(dt_util.utcnow() - timedelta(minutes=5), "resume")},
    )

    hass.set_state(CoreState.not_running)
    await setup_entry(hass)

    # Not executed yet, system not ready
    assert len(calls) == 0
    assert hass.states.get(READY).state == "off"

    # A timer created before HA finished starting must not be treated as
    # restored (restart behavior must not apply to it)
    await hass.services.async_call(
        DOMAIN,
        "create",
        {
            "name": "fresh",
            "duration": 3600,
            "actions": [{"action": "test.automation"}],
            "restart_behavior": "execute",
        },
        blocking=True,
    )

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    # The restored expired timer executed; the fresh timer did not
    assert len(calls) == 1
    assert hass.states.get(READY).state == "on"
    assert hass.states.get(SENSOR).state == "1"
    assert "fresh" in hass.states.get(SENSOR).attributes["timers"]


async def test_unload_entry(hass, init_integration):
    """Test unloading the entry stops the manager and services error cleanly."""
    from homeassistant.exceptions import ServiceValidationError
    import pytest

    entry = init_integration
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "cancel", {"name": "whatever"}, blocking=True
        )
