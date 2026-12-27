"""Constants for the Dynamic Timers integration."""

DOMAIN = "dynamic_timers"
STORAGE_KEY = "dynamic_timers.timers"
STORAGE_VERSION = 1

# hass.data flag: restart behavior was already applied since HA started
DATA_RESTART_HANDLED = "restart_handled"

# Delay (seconds) before persisting timer changes to disk. Writes are
# debounced so bursts of changes result in a single write; a final write
# always happens at shutdown.
SAVE_DELAY = 1.0

# Timer states
STATE_ACTIVE = "active"
STATE_PAUSED = "paused"

# Restart behaviors
RESTART_RESUME = "resume"  # Continue timer, execute if expired
RESTART_SKIP = "skip"  # Discard timer if expired
RESTART_EXECUTE = "execute"  # Always execute immediately

# Dispatcher signal fired whenever any timer changes
SIGNAL_TIMERS_UPDATED = f"{DOMAIN}_updated"

# Public lifecycle events fired on the event bus
EVENT_TIMER_CREATED = f"{DOMAIN}.created"
EVENT_TIMER_EXPIRED = f"{DOMAIN}.expired"
EVENT_TIMER_CANCELLED = f"{DOMAIN}.cancelled"
EVENT_TIMER_PAUSED = f"{DOMAIN}.paused"
EVENT_TIMER_RESUMED = f"{DOMAIN}.resumed"
EVENT_TIMER_EXTENDED = f"{DOMAIN}.extended"
