# Changelog

## 2.0.0

### Breaking changes

- Setup is now via the UI (config flow). Existing `dynamic_timers:` YAML configuration is imported automatically on first restart and a repair issue reminds you to remove it.
- `pause`, `resume`, and `extend` now raise a validation error when the named timer does not exist (previously they logged a warning and silently succeeded). `cancel` remains idempotent.
- Service calls are now validated: `duration` must be a number ≥ 1, `restart_behavior` must be one of `resume`/`skip`/`execute`, `pause`/`resume`/`cancel`/`extend` require `name` or `group`, and `extend` requires `add_duration` or `new_expiry`.

### Added

- Exact per-timer scheduling: each timer fires at its precise expiry moment (previously checked once per second).
- Lifecycle events on the event bus: `dynamic_timers.created`, `dynamic_timers.expired`, `dynamic_timers.cancelled`.
- `dynamic_timers.create` optionally returns the timer name as response data (`response_variable`).
- Timers now store `duration` and `created_at`.
- Entities are grouped under a "Dynamic Timers" service device; the ready sensor is a diagnostic entity.
- Translations (`strings.json`/`en.json`) and service icons.
- Full test suite (pytest + pytest-homeassistant-custom-component) and CI running hassfest, HACS validation, ruff, and tests.

### Fixed

- All timestamps are stored as timezone-aware UTC; timers are no longer affected by DST transitions. Naive timestamps stored by v1 are migrated automatically.
- Restart-behavior actions now wait for Home Assistant to fully start before executing, so service calls reach integrations that are still loading.
- Timer state writes to disk are debounced; group operations persist once per batch instead of once per timer.
- Group operations no longer risk `dictionary changed size during iteration` under concurrent service calls.
- A timer re-created with the same name while its predecessor's actions are executing is no longer deleted.

## 1.0.0

- Initial release.
