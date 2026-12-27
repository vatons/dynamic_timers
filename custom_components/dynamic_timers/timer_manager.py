"""Timer Manager for Dynamic Timers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import Any
import uuid

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.script import DATA_SCRIPTS, Script, script_stack_cv
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .actions import async_check_permission, async_compile_actions, to_storable
from .const import (
    DATA_RESTART_HANDLED,
    DOMAIN,
    EVENT_TIMER_CANCELLED,
    EVENT_TIMER_CREATED,
    EVENT_TIMER_EXPIRED,
    RESTART_EXECUTE,
    RESTART_RESUME,
    SAVE_DELAY,
    SIGNAL_TIMERS_UPDATED,
    STATE_ACTIVE,
    STATE_PAUSED,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


class TimerManager:
    """Manage dynamic timers.

    Active timers are stored as absolute UTC expiry timestamps and each has
    a single point-in-time callback scheduled for its exact expiry moment —
    there is no polling.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the timer manager."""
        self.hass = hass
        self._timers: dict[str, dict[str, Any]] = {}
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._unsub_expiry: dict[str, CALLBACK_TYPE] = {}
        self._unsub_started: CALLBACK_TYPE | None = None
        self._running: set[Script] = set()
        self._ready = False
        self._stopped = False

    @property
    def ready(self) -> bool:
        """Return if the manager is ready."""
        return self._ready

    @property
    def timers(self) -> dict[str, dict[str, Any]]:
        """Return all timers with their current state."""
        return {
            name: self._get_timer_state(name, timer)
            for name, timer in self._timers.items()
        }

    def _get_timer_state(self, name: str, timer: dict[str, Any]) -> dict[str, Any]:
        """Get the current state of a timer."""
        state = {
            "name": name,
            "state": timer["state"],
            "groups": timer.get("groups", []),
            "restart_behavior": timer.get("restart_behavior", RESTART_RESUME),
            "duration": timer.get("duration"),
            "created_at": timer.get("created_at"),
            "actions": timer.get("actions", []),
        }

        if timer["state"] == STATE_ACTIVE and timer.get("expiry"):
            state["expiry"] = timer["expiry"]
        elif timer["state"] == STATE_PAUSED:
            state["paused_duration"] = timer.get("remaining_duration", 0)

        return state

    @staticmethod
    def _parse_expiry(value: Any) -> datetime | None:
        """Parse an expiry value into an aware UTC datetime.

        Naive timestamps (user-supplied new_expiry) are assumed to be local
        time.
        """
        if not isinstance(value, str):
            return None
        parsed = dt_util.parse_datetime(value)
        if parsed is None:
            return None
        try:
            return dt_util.as_utc(parsed)
        except OverflowError:
            return None

    @staticmethod
    def _add_seconds(start: datetime, seconds: float) -> datetime:
        """Add seconds to a datetime, raising a validation error on overflow."""
        try:
            return start + timedelta(seconds=seconds)
        except OverflowError as err:
            raise ServiceValidationError(
                f"Duration of {seconds} seconds is too long",
                translation_domain=DOMAIN,
                translation_key="duration_too_long",
                translation_placeholders={"duration": str(seconds)},
            ) from err

    def _raise_not_found(self, name: str) -> None:
        """Raise a validation error for an unknown timer."""
        raise ServiceValidationError(
            f"Timer '{name}' not found",
            translation_domain=DOMAIN,
            translation_key="timer_not_found",
            translation_placeholders={"name": name},
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_load(self) -> None:
        """Load timers from storage and start once HA is fully running."""
        data = await self._store.async_load()

        if data is not None:
            self._timers = data.get("timers", {})
            _LOGGER.debug("Loaded %d timer(s) from storage", len(self._timers))

        # Only timers restored from storage are subject to restart behavior;
        # timers created before startup completes must not be affected. Keep the
        # timer objects, not just names, so a replacement is recognised as new.
        restored = dict(self._timers)

        if self.hass.is_running:
            self._async_start(restored)
        else:
            # Restart-behavior actions may call services on integrations that
            # are still loading during setup, so wait for HA to fully start.
            async def _async_on_started(event) -> None:
                self._unsub_started = None
                # Automations attach their triggers on this same event. Yield so
                # they are listening before any expired events are fired.
                await asyncio.sleep(0)
                if not self._stopped:
                    self._async_start(restored)

            self._unsub_started = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, _async_on_started
            )

    def _async_start(self, restored: dict[str, dict[str, Any]]) -> None:
        """Process restart behavior, schedule timers, and mark ready."""
        # Reloading the config entry is not a restart: 'execute' timers that are
        # still running must not be cut short by it.
        domain_data = self.hass.data.setdefault(DOMAIN, {})
        restarted = not domain_data.get(DATA_RESTART_HANDLED, False)
        domain_data[DATA_RESTART_HANDLED] = True

        to_execute = self._process_restored_timers(restored, restarted)

        for name in self._timers:
            if name not in self._unsub_expiry:
                self._schedule_timer(name)

        self._ready = True
        self._notify_update()
        _LOGGER.info("Timer manager ready with %d timer(s)", len(self._timers))

        # Execute last so a timer re-created with the same name during
        # execution is not clobbered by the cleanup above.
        for name, timer in to_execute:
            self._fire_expired(name, timer)
            self.hass.async_create_task(self._execute_timer_actions(name, timer))

    def _process_restored_timers(
        self, restored: dict[str, dict[str, Any]], restarted: bool
    ) -> list[tuple[str, dict[str, Any]]]:
        """Clean up restored timers and return those to execute, in expiry order.

        `restarted` is False when the config entry was merely reloaded, in which
        case only timers that have really expired are due.
        """
        timers_to_remove: list[str] = []
        timers_to_execute: list[tuple[datetime, str, dict[str, Any]]] = []
        now = dt_util.utcnow()

        for name, timer in restored.items():
            if self._timers.get(name) is not timer:
                # Cancelled or replaced before startup completed
                continue

            try:
                restart_behavior = timer.get("restart_behavior", RESTART_RESUME)

                if timer.get("state") == STATE_ACTIVE and timer.get("expiry"):
                    expiry = self._parse_expiry(timer["expiry"])
                    if expiry is None:
                        _LOGGER.error(
                            "Timer '%s' has invalid expiry timestamp '%s'. Removing timer.",
                            name,
                            timer.get("expiry"),
                        )
                        timers_to_remove.append(name)
                        continue

                    is_expired = expiry <= now

                    if restart_behavior == RESTART_EXECUTE and (
                        restarted or is_expired
                    ):
                        _LOGGER.info(
                            "Executing timer '%s' due to restart behavior", name
                        )
                        timers_to_remove.append(name)
                        timers_to_execute.append((expiry, name, timer))
                    elif is_expired:
                        if restart_behavior == RESTART_RESUME:
                            _LOGGER.info(
                                "Executing expired timer '%s' (resume behavior)", name
                            )
                            timers_to_execute.append((expiry, name, timer))
                        else:
                            _LOGGER.info("Skipping expired timer '%s'", name)
                        timers_to_remove.append(name)
                    else:
                        _LOGGER.debug(
                            "Timer '%s' will continue, expires at %s", name, expiry
                        )

                elif timer.get("state") == STATE_PAUSED:
                    _LOGGER.debug("Timer '%s' is paused, keeping", name)
                else:
                    _LOGGER.warning(
                        "Timer '%s' has invalid state '%s'. Removing timer.",
                        name,
                        timer.get("state"),
                    )
                    timers_to_remove.append(name)

            except Exception:
                _LOGGER.exception(
                    "Error processing timer '%s' during restart. Removing timer.", name
                )
                timers_to_remove.append(name)

        for name in timers_to_remove:
            self._timers.pop(name, None)
            self._unschedule_timer(name)

        if timers_to_remove:
            self._schedule_save()
            _LOGGER.info(
                "Processed %d expired/invalid timer(s) during startup",
                len(timers_to_remove),
            )

        timers_to_execute.sort(key=lambda item: item[0])
        return [(name, timer) for _, name, timer in timers_to_execute]

    async def async_stop(self) -> None:
        """Stop the timer manager and persist state."""
        self._stopped = True
        if self._unsub_started:
            self._unsub_started()
            self._unsub_started = None

        for unsub in self._unsub_expiry.values():
            unsub()
        self._unsub_expiry.clear()

        # Do not wait for a script that is waiting for us, which happens when a
        # timer's own actions reload this integration.
        stack = script_stack_cv.get() or []
        await asyncio.gather(
            *(
                script.async_stop(update_state=False)
                for script in self._running
                if script.unique_id not in stack
            )
        )

        self._ready = False
        await self._store.async_save({"timers": self._timers})
        _LOGGER.info("Timer manager stopped")

    async def async_remove_storage(self) -> None:
        """Delete all persisted timers."""
        await self._store.async_remove()

    # ------------------------------------------------------------------
    # Persistence and notifications
    # ------------------------------------------------------------------

    def _schedule_save(self) -> None:
        """Schedule a debounced save of timers to storage."""
        self._store.async_delay_save(lambda: {"timers": self._timers}, SAVE_DELAY)

    def _notify_update(self) -> None:
        """Notify entities that timer state changed."""
        async_dispatcher_send(self.hass, SIGNAL_TIMERS_UPDATED)

    # ------------------------------------------------------------------
    # Expiry scheduling
    # ------------------------------------------------------------------

    def _schedule_timer(self, name: str) -> None:
        """Schedule the expiry callback for an active timer."""
        self._unschedule_timer(name)

        timer = self._timers.get(name)
        if timer is None or timer.get("state") != STATE_ACTIVE:
            return

        expiry = self._parse_expiry(timer.get("expiry"))
        if expiry is None:
            _LOGGER.error(
                "Timer '%s' has invalid expiry timestamp '%s', not scheduling",
                name,
                timer.get("expiry"),
            )
            return

        self._unsub_expiry[name] = async_track_point_in_time(
            self.hass, partial(self._async_handle_expiry, name), expiry
        )

    def _unschedule_timer(self, name: str) -> None:
        """Cancel the expiry callback for a timer, if scheduled."""
        if unsub := self._unsub_expiry.pop(name, None):
            unsub()

    async def _async_handle_expiry(self, name: str, now: datetime) -> None:
        """Handle a timer reaching its expiry time."""
        self._unsub_expiry.pop(name, None)

        timer = self._timers.pop(name, None)
        if timer is None:
            return

        self._schedule_save()
        self._notify_update()

        _LOGGER.info("Timer '%s' expired", name)
        self._fire_expired(name, timer)

        await self._execute_timer_actions(name, timer)

    def _fire_expired(self, name: str, timer: dict[str, Any]) -> None:
        """Fire the expired lifecycle event for a timer."""
        self.hass.bus.async_fire(
            EVENT_TIMER_EXPIRED,
            {"name": name, "groups": timer.get("groups", [])},
            context=self._timer_context(timer),
        )

    # ------------------------------------------------------------------
    # Action execution
    # ------------------------------------------------------------------

    async def _execute_timer_actions(self, name: str, timer: dict[str, Any]) -> None:
        """Run a timer's actions as a Home Assistant script."""
        try:
            sequence = await async_compile_actions(self.hass, timer.get("actions", []))
        except ServiceValidationError as err:
            _LOGGER.error("Cannot run the actions of timer '%s': %s", name, err)
            return

        script = Script(
            self.hass,
            sequence,
            name,
            DOMAIN,
            running_description="timer actions",
            logger=_LOGGER,
        )
        self._running.add(script)
        try:
            await script.async_run(context=self._timer_context(timer))
        except Exception:  # noqa: BLE001
            # The script has already logged what went wrong and where
            _LOGGER.error("The actions of timer '%s' were stopped by an error", name)
        finally:
            self._running.discard(script)
            self._forget_script(script)

    def _forget_script(self, script: Script) -> None:
        """Remove a finished script from Home Assistant's list of scripts.

        Scripts are normally long-lived, so Home Assistant never drops them. We
        create one per expired timer, which would leak memory. The list must not
        be emptied: Home Assistant would register another shutdown listener.
        """
        scripts = self.hass.data.get(DATA_SCRIPTS, [])
        if len(scripts) > 1:
            scripts[:] = [item for item in scripts if item["instance"] is not script]

    @staticmethod
    def _timer_context(timer: dict[str, Any]) -> Context:
        """Return a context attributing work to the timer's creator.

        Without this, actions would run as the system and bypass the
        permission checks that apply to the user who created the timer.
        """
        return Context(user_id=timer.get("user_id"), parent_id=timer.get("context_id"))

    # ------------------------------------------------------------------
    # Timer operations
    # ------------------------------------------------------------------

    async def create_timer(
        self,
        name: str | None,
        duration: float,
        actions: list[dict[str, Any]] | dict[str, Any],
        restart_behavior: str = RESTART_RESUME,
        groups: list[str] | None = None,
        context: Context | None = None,
    ) -> str:
        """Create a new timer and return its name."""
        if groups is None:
            groups = []

        # Convert single action dict to list
        if isinstance(actions, dict):
            actions = [actions]

        # Validate before touching any existing timer with this name, so a
        # rejected call leaves it running.
        user_id = context.user_id if context else None
        actions = to_storable(actions)
        sequence = await async_compile_actions(self.hass, actions)
        await async_check_permission(self.hass, sequence, user_id)

        # Generate name if not provided
        if not name:
            name = str(uuid.uuid4())

        now = dt_util.utcnow()
        expiry = self._add_seconds(now, duration)

        timer = {
            "state": STATE_ACTIVE,
            "expiry": expiry.isoformat(),
            "duration": duration,
            "created_at": now.isoformat(),
            "actions": actions,
            "restart_behavior": restart_behavior,
            "groups": groups,
            "user_id": user_id,
            "context_id": context.id if context else None,
        }

        replaced = self._timers.pop(name, None)
        self._timers[name] = timer
        self._schedule_timer(name)
        self._schedule_save()
        self._notify_update()

        if replaced is not None:
            _LOGGER.debug("Replaced existing timer '%s'", name)
            self._fire_cancelled(name, replaced, replaced=True)

        self.hass.bus.async_fire(
            EVENT_TIMER_CREATED,
            {"name": name, "expiry": expiry.isoformat(), "groups": groups},
            context=context,
        )

        _LOGGER.info("Created timer '%s' with duration %s seconds", name, duration)
        return name

    def _pause_timer(self, name: str) -> bool:
        """Pause a timer without saving. Return True if changed."""
        timer = self._timers[name]

        if timer["state"] != STATE_ACTIVE:
            _LOGGER.debug("Timer '%s' is already paused", name)
            return False

        self._unschedule_timer(name)

        expiry = self._parse_expiry(timer.get("expiry"))
        if expiry is None:
            _LOGGER.error(
                "Timer '%s' has invalid expiry timestamp '%s', pausing with 0 remaining",
                name,
                timer.get("expiry"),
            )
            remaining = 0.0
        else:
            remaining = (expiry - dt_util.utcnow()).total_seconds()

        timer["state"] = STATE_PAUSED
        timer["remaining_duration"] = max(0, remaining)
        timer.pop("expiry", None)

        _LOGGER.info("Paused timer '%s'", name)
        return True

    async def pause_timer(self, name: str) -> None:
        """Pause a timer."""
        if name not in self._timers:
            self._raise_not_found(name)

        if self._pause_timer(name):
            self._schedule_save()
            self._notify_update()

    def _resume_timer(self, name: str) -> bool:
        """Resume a paused timer without saving. Return True if changed."""
        timer = self._timers[name]

        if timer["state"] != STATE_PAUSED:
            _LOGGER.debug("Timer '%s' is already active", name)
            return False

        # Calculate new expiry from remaining duration
        remaining = timer.get("remaining_duration", 0)
        expiry = self._add_seconds(dt_util.utcnow(), remaining)

        timer["state"] = STATE_ACTIVE
        timer["expiry"] = expiry.isoformat()
        timer.pop("remaining_duration", None)

        self._schedule_timer(name)

        _LOGGER.info("Resumed timer '%s'", name)
        return True

    async def resume_timer(self, name: str) -> None:
        """Resume a paused timer."""
        if name not in self._timers:
            self._raise_not_found(name)

        if self._resume_timer(name):
            self._schedule_save()
            self._notify_update()

    def _cancel_timer(self, name: str) -> bool:
        """Cancel a timer without saving. Return True if changed."""
        timer = self._timers.pop(name, None)
        if timer is None:
            return False

        self._unschedule_timer(name)

        self._fire_cancelled(name, timer, replaced=False)

        _LOGGER.info("Cancelled timer '%s'", name)
        return True

    def _fire_cancelled(
        self, name: str, timer: dict[str, Any], *, replaced: bool
    ) -> None:
        """Fire the cancelled lifecycle event for a timer."""
        self.hass.bus.async_fire(
            EVENT_TIMER_CANCELLED,
            {"name": name, "groups": timer.get("groups", []), "replaced": replaced},
        )

    async def cancel_timer(self, name: str) -> None:
        """Cancel a timer.

        Cancelling is idempotent: cancelling a timer that does not exist is
        not an error, so automations can safely cancel-and-recreate.
        """
        if self._cancel_timer(name):
            self._schedule_save()
            self._notify_update()
        else:
            _LOGGER.debug("Timer '%s' not found, nothing to cancel", name)

    def _extend_timer(
        self,
        name: str,
        add_duration: float | None = None,
        new_expiry: str | None = None,
    ) -> bool:
        """Extend a timer without saving. Return True if changed."""
        timer = self._timers[name]

        if timer["state"] != STATE_ACTIVE:
            raise ServiceValidationError(
                f"Timer '{name}' is not active and cannot be extended",
                translation_domain=DOMAIN,
                translation_key="timer_not_active",
                translation_placeholders={"name": name},
            )

        if new_expiry:
            new_expiry_dt = self._parse_expiry(new_expiry)
            if new_expiry_dt is None:
                raise ServiceValidationError(
                    f"Invalid new_expiry '{new_expiry}'",
                    translation_domain=DOMAIN,
                    translation_key="invalid_expiry",
                    translation_placeholders={"expiry": str(new_expiry)},
                )
            timer["expiry"] = new_expiry_dt.isoformat()
            _LOGGER.info("Set timer '%s' expiry to %s", name, timer["expiry"])
        else:
            current_expiry = self._parse_expiry(timer.get("expiry"))
            if current_expiry is None:
                _LOGGER.error(
                    "Timer '%s' has invalid expiry timestamp '%s', cannot extend",
                    name,
                    timer.get("expiry"),
                )
                return False

            timer["expiry"] = self._add_seconds(
                current_expiry, add_duration
            ).isoformat()
            _LOGGER.info("Extended timer '%s' by %s seconds", name, add_duration)

        self._schedule_timer(name)
        return True

    async def extend_timer(
        self,
        name: str,
        add_duration: float | None = None,
        new_expiry: str | None = None,
    ) -> None:
        """Extend a timer."""
        if name not in self._timers:
            self._raise_not_found(name)

        if self._extend_timer(name, add_duration, new_expiry):
            self._schedule_save()
            self._notify_update()

    # ------------------------------------------------------------------
    # Group operations
    # ------------------------------------------------------------------

    def _group_members(self, group: str) -> list[str]:
        """Return a snapshot of timer names belonging to a group."""
        return [
            name
            for name, timer in self._timers.items()
            if group in timer.get("groups", [])
        ]

    async def pause_group(self, group: str) -> int:
        """Pause all timers in a group. Return the number paused."""
        count = sum(1 for name in self._group_members(group) if self._pause_timer(name))

        if count:
            self._schedule_save()
            self._notify_update()

        _LOGGER.info("Paused %d timer(s) in group '%s'", count, group)
        return count

    async def resume_group(self, group: str) -> int:
        """Resume all timers in a group. Return the number resumed."""
        count = sum(
            1 for name in self._group_members(group) if self._resume_timer(name)
        )

        if count:
            self._schedule_save()
            self._notify_update()

        _LOGGER.info("Resumed %d timer(s) in group '%s'", count, group)
        return count

    async def cancel_group(self, group: str) -> int:
        """Cancel all timers in a group. Return the number cancelled."""
        count = sum(
            1 for name in self._group_members(group) if self._cancel_timer(name)
        )

        if count:
            self._schedule_save()
            self._notify_update()

        _LOGGER.info("Cancelled %d timer(s) in group '%s'", count, group)
        return count

    async def extend_group(
        self,
        group: str,
        add_duration: float | None = None,
        new_expiry: str | None = None,
    ) -> int:
        """Extend all active timers in a group. Return the number extended."""
        count = 0
        try:
            for name in self._group_members(group):
                if self._timers[name]["state"] != STATE_ACTIVE:
                    continue
                if self._extend_timer(name, add_duration, new_expiry):
                    count += 1
        finally:
            # Members changed before a failure still need saving
            if count:
                self._schedule_save()
                self._notify_update()

        _LOGGER.info("Extended %d timer(s) in group '%s'", count, group)
        return count
