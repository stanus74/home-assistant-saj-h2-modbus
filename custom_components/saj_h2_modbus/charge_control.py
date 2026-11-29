"""Optimized charge control with exponential backoff and improved error handling."""

from __future__ import annotations
import asyncio
import logging
import random
import re
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later

if TYPE_CHECKING:
    from .hub import SAJModbusHub

from .utils import create_logged_task

_LOGGER = logging.getLogger(__name__)

CHARGE_PENDING_SUFFIXES = ("start", "end", "day_mask", "power_percent")

# App Mode Constants
APP_MODE_SELF_CONSUMPTION = 0
APP_MODE_FORCE_CHARGE_DISCHARGE = 1
APP_MODE_PASSIVE = 3

# Default Power Percent
DEFAULT_POWER_PERCENT = 10


def _slot_label(mode_type: str, index: int) -> str:
    """Key prefix the readers use for a slot: slot 1 has no number.

    charge_day_mask / charge2_day_mask / ... (modbus_readers._decode_time_power_slots).
    """
    return mode_type if index == 0 else f"{mode_type}{index + 1}"

# Retry configuration for handler write operations
MAX_HANDLER_RETRIES = 3

# How long shutdown() waits for an in-flight command to finish before cancelling
# it. A healthy write takes milliseconds; this only has to bridge that, not the
# retry storm a dead device produces (see shutdown()).
_SHUTDOWN_DRAIN_TIMEOUT: float = 10.0

# Minimum interval between HA state flushes (debounce)
_FIRST_FLUSH_DELAY: float = 0.2       # Erster Flush: 200ms
_SUBSEQUENT_FLUSH_DELAY: float = 0.5   # Weitere Flushes: 500ms
_FLUSH_MIN_INTERVAL: float = 0.15      # Min-Intervall zwischen Flushes

# --- Definitions for Pending Setter (Restored for compatibility) ---
PENDING_FIELDS: list[tuple[str, str]] = (
    [
        (f"charge{i}_{suffix}", f"charges[{i - 1}][{suffix}]")
        for i in range(1, 8)
        for suffix in ["start", "end", "day_mask", "power_percent"]
    ]
    + [
        (f"discharge{i}_{suffix}", f"discharges[{i - 1}][{suffix}]")
        for i in range(1, 8)
        for suffix in ["start", "end", "day_mask", "power_percent"]
    ]
    + [
        ("export_limit", "export_limit"),
        ("charging", "charging_state"),
        ("discharging", "discharging_state"),
        ("app_mode", "app_mode"),
        ("charge_time_enable", "charge_time_enable"),
        ("discharge_time_enable", "discharge_time_enable"),
        ("battery_on_grid_discharge_depth", "battery_on_grid_discharge_depth"),
        ("battery_off_grid_discharge_depth", "battery_off_grid_discharge_depth"),
        ("battery_capacity_charge_upper_limit", "battery_capacity_charge_upper_limit"),
        ("battery_charge_power_limit", "battery_charge_power_limit"),
        ("battery_discharge_power_limit", "battery_discharge_power_limit"),
        ("grid_max_charge_power", "grid_max_charge_power"),
        ("grid_max_discharge_power", "grid_max_discharge_power"),
        ("passive_charge_enable", "passive_charge_enable"),
        ("passive_grid_charge_power", "passive_grid_charge_power"),
        ("passive_grid_discharge_power", "passive_grid_discharge_power"),
        ("passive_bat_charge_power", "passive_bat_charge_power"),
        ("passive_bat_discharge_power", "passive_bat_discharge_power"),
        ("tou_outside_mode", "tou_outside_mode"),
        ("time_bat_dis", "time_bat_dis"),
    ]
)

# --- Centralized Modbus Address Definitions ---
MODBUS_ADDRESSES = {
    "power_states": {
        "charging": {"address": 0x3604, "label": "charging state"},
        "discharging": {"address": 0x3605, "label": "discharging state"},
    },
    "time_enables": {
        "charge": {"address": 0x3604, "label": "charge time enable"},
        "discharge": {"address": 0x3605, "label": "discharge time enable"},
    },
    "slots": {
        "charge": [
            {
                "start": 0x3606 + i * 3,
                "end": 0x3606 + i * 3 + 1,
                "day_mask_power": 0x3606 + i * 3 + 2,
            }
            for i in range(7)
        ],
        "discharge": [
            {
                "start": 0x361B + i * 3,
                "end": 0x361B + i * 3 + 1,
                "day_mask_power": 0x361B + i * 3 + 2,
            }
            for i in range(7)
        ],
    },
    # "cache_key": key the reader stores the register under (modbus_readers.py),
    # where it differs from the entity key. The optimistic cache update after a
    # write must use it, or sensors and the AppMode logic keep reading the old
    # value until the next slow poll. Same mapping as "source" in number.py.
    "simple_settings": {
        "export_limit": {
            "address": 0x365A,
            "label": "export limit",
            "cache_key": "AntiRefluxPowerLimit",
        },
        "app_mode": {"address": 0x3647, "label": "app mode", "cache_key": "AppMode"},
        "charge_time_enable": {"address": 0x3604, "label": "charge time enable"},
        "discharge_time_enable": {"address": 0x3605, "label": "discharge time enable"},
        "battery_on_grid_discharge_depth": {
            "address": 0x3644,
            "label": "battery on grid discharge depth",
            "cache_key": "BatOnGridDisDepth",
        },
        "battery_off_grid_discharge_depth": {
            "address": 0x3645,
            "label": "battery off grid discharge depth",
            "cache_key": "BatOffGridDisDepth",
        },
        "battery_capacity_charge_upper_limit": {
            "address": 0x3646,
            "label": "battery capacity charge upper limit",
            "cache_key": "BatcharDepth",
        },
        "battery_charge_power_limit": {
            "address": 0x364D,
            "label": "battery charge power limit",
            "cache_key": "BatChargePower",
        },
        "battery_discharge_power_limit": {
            "address": 0x364E,
            "label": "battery discharge power limit",
            "cache_key": "BatDischargePower",
        },
        "grid_max_charge_power": {
            "address": 0x364F,
            "label": "grid max charge power",
            "cache_key": "GridChargePower",
        },
        "grid_max_discharge_power": {
            "address": 0x3650,
            "label": "grid max discharge power",
            "cache_key": "GridDischargePower",
        },
        "passive_charge_enable": {"address": 0x3636, "label": "passive charge enable"},
        "passive_grid_charge_power": {
            "address": 0x3637,
            "label": "passive grid charge power",
        },
        "passive_grid_discharge_power": {
            "address": 0x3638,
            "label": "passive grid discharge power",
        },
        "passive_bat_charge_power": {
            "address": 0x3639,
            "label": "passive battery charge power",
        },
        "passive_bat_discharge_power": {
            "address": 0x363A,
            "label": "passive battery discharge power",
        },
        "tou_outside_mode": {"address": 0x365F, "label": "tou outside mode"},
        "time_bat_dis": {
            "address": 0x3660,
            "label": "time-sharing battery charge/discharge allow",
        },
    },
}


# Packed slot registers (day_mask in the high byte, power_percent in the low
# byte) must only be modified via read-modify-write (merge_write_register),
# never through a direct _write_register call — a direct write would clobber
# the other field. The state/mask registers 0x3604/0x3605 are covered
# separately by hub._merge_locks.
RMW_REGISTER_ADDRESSES: frozenset[int] = frozenset(
    slot["day_mask_power"]
    for mode_slots in MODBUS_ADDRESSES["slots"].values()
    for slot in mode_slots
)


class CommandType(Enum):
    CHARGE_SLOT = "charge_slot"
    DISCHARGE_SLOT = "discharge_slot"
    CHARGING_STATE = "charging_state"
    DISCHARGING_STATE = "discharging_state"
    PASSIVE_MODE = "passive_mode"
    SIMPLE_SETTING = "simple_setting"


@dataclass
class Command:
    type: CommandType
    payload: dict


class ChargeSettingHandler:
    """Handler for all Charge/Discharge-Settings using a Command Queue."""

    def __init__(self, hub: "SAJModbusHub") -> None:
        self.hub = hub
        self._command_queue: asyncio.Queue = asyncio.Queue()
        self._is_processing = False
        self._processing_lock = asyncio.Lock()
        self._worker_task: asyncio.Task | None = None
        self._stop_processing = False

        # Locks & Caches
        self._app_mode_before_passive: int | None = None
        self._app_mode_before_tou: int | None = None

        # Debounce for HA state flushes
        self._flush_pending: bool = False
        self._last_flush_time: float = 0.0
        self._flush_handle: Callable[[], None] | None = None
        # Locks removed
        # Cache removed

        # Initialize hub pending states (kept for compatibility if hub accesses them directly)

        # Command Dispatcher
        self._handlers = {
            CommandType.SIMPLE_SETTING: self._handle_simple_setting,
            CommandType.CHARGE_SLOT: lambda p: self._handle_slot_setting("charge", p),
            CommandType.DISCHARGE_SLOT: lambda p: self._handle_slot_setting(
                "discharge", p
            ),
            CommandType.CHARGING_STATE: lambda p: self._handle_power_state(
                "charging", p.get("value")
            ),
            CommandType.DISCHARGING_STATE: lambda p: self._handle_power_state(
                "discharging", p.get("value")
            ),
            CommandType.PASSIVE_MODE: lambda p: self._handle_passive_mode(
                p.get("value")
            ),
        }

    # ========== QUEUE MANAGEMENT ==========

    async def _ensure_worker(self) -> None:
        """Start the queue worker unless one is already running.

        This is the ONLY place that may create a `_process_queue()` task. The
        `_is_processing` check and the task creation have to happen together
        under `_processing_lock`: without that, two callers can both observe
        `_is_processing == False` and start a worker each, so two workers drain
        the same queue in parallel and issue concurrent read-modify-write
        sequences on shared registers (0x3604/0x3605), clobbering each other.
        Assigning `_worker_task` here also keeps the task cancellable from
        `shutdown()`.
        """
        async with self._processing_lock:
            if self._is_processing:
                return
            self._is_processing = True
            self._worker_task = asyncio.create_task(self._process_queue())
            self._worker_task.add_done_callback(self._clear_worker_task)

    def _clear_worker_task(self, task: asyncio.Task) -> None:
        """Drop the worker reference, unless a successor has already taken over.

        Workers now retire whenever the queue drains, so a finished task's
        callback can fire after the next one has been registered. An
        unconditional reset would discard that live task's handle and leave
        shutdown() with nothing to wait for.
        """
        if self._worker_task is task:
            self._worker_task = None

    async def queue_command(self, command: Command) -> None:
        """Adds a new command to the queue and starts processing if needed."""
        if self._stop_processing:
            _LOGGER.debug("Queue is stopped; ignoring command %s", command.type)
            return
        await self._command_queue.put(command)
        await self._ensure_worker()

    async def _process_queue(self) -> None:
        """Processes the command queue."""
        try:
            while True:
                if self._stop_processing and self._command_queue.empty():
                    break

                try:
                    command = await asyncio.wait_for(
                        self._command_queue.get(), timeout=0.5
                    )
                except asyncio.TimeoutError:
                    if await self._retire_if_idle():
                        return
                    continue

                try:
                    await self._execute_command(command)
                except Exception as e:
                    _LOGGER.error(
                        "Error executing command %s: %s", command.type, e, exc_info=True
                    )
                finally:
                    self._command_queue.task_done()

                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            _LOGGER.debug("Command queue processing cancelled")
        finally:
            async with self._processing_lock:
                # Only clear the flag if we are still the registered worker. A
                # successor may already have been started (see
                # _retire_if_idle), and clearing it then would let a third
                # worker start alongside it.
                if self._worker_task is asyncio.current_task():
                    self._is_processing = False

    async def _retire_if_idle(self) -> bool:
        """Stand down when the queue has drained. Returns True if the worker should stop.

        Without this the loop spins for the lifetime of the integration, waking
        twice a second forever after the first command. Clearing _is_processing
        happens under the same lock _ensure_worker() checks it under, so a
        concurrent queue_command() either still sees a live worker or starts a
        fresh one – it can never observe neither and leave a command stranded.
        """
        async with self._processing_lock:
            if not self._command_queue.empty():
                return False
            self._is_processing = False
            self._worker_task = None
            return True

    async def _execute_command(self, command: Command) -> None:
        """Executes a single command based on its type."""
        handler = self._handlers.get(command.type)
        if handler:
            await handler(command.payload)
        else:
            _LOGGER.warning("No handler for command type: %s", command.type)

    def _drain_queue(self) -> None:
        """Discard every command that has not started executing yet."""
        while not self._command_queue.empty():
            try:
                self._command_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            else:
                self._command_queue.task_done()

    async def shutdown(self) -> None:
        """Stop queue processing and drain pending commands."""
        self._stop_processing = True

        # Cancel any pending debounced flush so it can't fire after teardown
        # and call async_set_updated_data on an already-unloaded coordinator.
        # async_call_later returns a cancel callback, not a TimerHandle.
        if self._flush_handle is not None:
            self._flush_handle()
            self._flush_handle = None
        self._flush_pending = False

        # Drop everything that has not started yet, so the worker only has to
        # finish the command it is currently executing before its loop exits
        # (it breaks on _stop_processing once the queue is empty).
        self._drain_queue()

        if self._worker_task and not self._worker_task.done():
            # A single command may write several registers in sequence – a
            # schedule slot is three (start / end / day_mask_power). Cancelling
            # between them leaves the inverter with a half-applied slot that
            # nothing ever corrects, so give the in-flight command a chance to
            # finish first. The Modbus connection is still open here: the hub
            # closes it only after shutdown() returns.
            #
            # The wait is bounded because "finished" is not guaranteed: against
            # an unresponsive device a single command can retry for minutes
            # (3 handler attempts x 3 Modbus retries x socket/connect timeouts),
            # far longer than Home Assistant will wait for an unload. The bound
            # covers the healthy case, where the writes take milliseconds.
            try:
                await asyncio.wait_for(
                    self._worker_task, timeout=_SHUTDOWN_DRAIN_TIMEOUT
                )
            except asyncio.TimeoutError:
                # wait_for already cancelled and awaited the task.
                _LOGGER.warning(
                    "Command worker did not finish within %.0fs and was cancelled. "
                    "A multi-register write may have been left incomplete – "
                    "re-apply the affected charge/discharge slot to be sure.",
                    _SHUTDOWN_DRAIN_TIMEOUT,
                )
            except asyncio.CancelledError:
                # Our own task is being cancelled (HA teardown); pass it on.
                raise

        self._drain_queue()

        # Reset queue so new handler instances start clean after reload
        self._command_queue = asyncio.Queue()
        self._is_processing = False
        self._worker_task = None

    # ========== COMMAND HANDLERS ==========

    async def _handle_simple_setting(self, payload: dict) -> None:
        key = payload.get("key")
        value = payload.get("value")

        if not isinstance(key, str):
            _LOGGER.error("Invalid simple setting key: %s", key)
            return

        setting_def = MODBUS_ADDRESSES["simple_settings"].get(key)
        if not setting_def:
            _LOGGER.warning("Unknown simple setting: %s", key)
            return

        # Special handling for passive_charge_enable if it comes through simple settings
        # Number entities should NOT change AppMode - only write register
        if key == "passive_charge_enable":
            await self._handle_simple_passive_charge(value)
            return

        # charge_time_enable / discharge_time_enable are pure bitmasks (Bit 0-6 = Slot 1-7)
        if key in ("charge_time_enable", "discharge_time_enable"):
            mask_bits = self._coerce_int(value, key)
            if mask_bits is None:
                return
            mask_bits &= 0x7F  # Bits 0-6 = Slots 1-7

            addr = setting_def["address"]

            def modifier(_current: int) -> int:
                return mask_bits

            ok, new_val = await self.hub.merge_write_register(
                addr, modifier, f"{key} (merged)"
            )
            if ok:
                updates = {key: new_val}
                # Update enabled state based on mask presence (any slot active)
                is_enabled = new_val > 0
                if key == "charge_time_enable":
                    updates["charging_enabled"] = is_enabled
                else:
                    updates["discharging_enabled"] = is_enabled
                await self._update_cache(updates)
                # Sync AppMode: enabling any slot requires AppMode=1 (Force Charge/Discharge)
                chg, dchg = self._get_power_states()
                await self._update_app_mode_from_states(
                    charge_enabled=chg, discharge_enabled=dchg
                )
            else:
                _LOGGER.warning(
                    "Failed to write %s=%s to 0x%04x; inverter value unchanged",
                    key,
                    mask_bits,
                    addr,
                )
            return

        int_value = self._coerce_int(value, key)
        if int_value is None:
            return

        # Write and update cache immediately
        ok = await self._write_and_cache(
            setting_def["address"],
            int_value,
            setting_def["label"],
            {setting_def.get("cache_key", key): int_value},
        )
        if ok and key == "app_mode":
            # An explicit App Mode from the user wins over any mode remembered
            # for a later restore; otherwise the next slot or passive change
            # would write the remembered mode back over the user's choice.
            _LOGGER.debug(
                "Manual AppMode %s: dropping remembered modes (tou=%s, passive=%s)",
                int_value,
                self._app_mode_before_tou,
                self._app_mode_before_passive,
            )
            self._app_mode_before_tou = None
            self._app_mode_before_passive = None

    async def _handle_slot_setting(self, mode_type: str, payload: dict) -> None:
        """Handles settings for a specific slot (charge/discharge)."""
        index = payload.get("index")  # 0-based index
        field = payload.get("field")
        value = payload.get("value")

        if index is None or index < 0 or index > 6:
            _LOGGER.error("Invalid slot index: %s", index)
            return

        slot_defs = MODBUS_ADDRESSES["slots"][mode_type][index]
        label = _slot_label(mode_type, index)

        if field in ["start", "end"]:
            reg_val = self._parse_time_to_register(value)
            if reg_val is not None:
                # No cache update: the slot time entities are inputs, and the
                # matching sensors are filled by the reader under its own keys
                # (charge_start_time / charge2_start_time / ...) on the next poll.
                await self._write_register_with_backoff(
                    slot_defs[field],
                    reg_val,
                    f"{label} {field}",
                )
            else:
                _LOGGER.error("Invalid time format for %s %s: %s", label, field, value)

        elif field in ["day_mask", "power_percent"]:
            # For day_mask and power_percent, we need read-modify-write
            await self._update_day_mask_and_power(
                slot_defs["day_mask_power"],
                value if field == "day_mask" else None,
                value if field == "power_percent" else None,
                label,
            )

        # NOTE: Editing a slot's time/day-mask/power does NOT auto-enable it.
        # The time_enable bitmask (0x3604/0x3605) is owned by the user via the
        # dedicated *_time_enable entity, so a slot the user intentionally
        # disabled stays disabled when its values are edited.

    async def _handle_power_state(self, state_type: str, value: bool) -> None:
        """Handles charging or discharging state changes generically."""
        addr = MODBUS_ADDRESSES["power_states"][state_type]["address"]
        write_value = 1 if value else 0
        pending_attr = f"_pending_{state_type}_state"

        # Mark pending before awaiting I/O so the UI reflects the transition immediately
        setattr(self.hub, pending_attr, value)
        self._schedule_flush()

        write_success = False
        updates: dict[str, Any] = {f"{state_type}_enabled": write_value}

        try:
            if addr in (0x3604, 0x3605):

                def modifier(cur: int) -> int:
                    # If disabling, clear entire register (all slots) per user requirement
                    if not value:
                        return 0
                    # If enabling, toggle bit 0 (Slot 1) based on value
                    return (cur & ~0x1) | (write_value & 0x1)

                write_success, merged_val = await self.hub.merge_write_register(
                    addr, modifier, f"{state_type} state (merged)"
                )
                # Keep the bitmask sensor in step with the register, under the
                # reader's key (charge_time_enable / discharge_time_enable).
                mask_key = (
                    "charge_time_enable"
                    if state_type == "charging"
                    else "discharge_time_enable"
                )
                updates[mask_key] = merged_val
            else:
                write_success = await self._write_register_with_backoff(
                    addr, write_value, f"{state_type} state"
                )

            if write_success:
                # Update cache immediately so entities reflect new state
                await self._update_cache(updates)

                # Update AppMode logic after cache reflects current state
                chg, dchg = self._get_power_states()
                await self._update_app_mode_from_states(
                    charge_enabled=chg, discharge_enabled=dchg
                )
            else:
                _LOGGER.warning(
                    "Failed to write %s state. AppMode not changed.", state_type
                )
        except Exception as e:
            _LOGGER.error(
                "Exception in _handle_power_state for %s: %s",
                state_type,
                e,
                exc_info=True,
            )
        finally:
            # Always clear pending so UI does not stick when write fails
            self._clear_pending_state(state_type)

            # Push latest pending flag / state to HA regardless of outcome
            self._schedule_flush()

    async def _handle_passive_mode(self, value: int | None) -> None:
        if value is None:
            return
        desired_int = self._coerce_int(value, "passive_charge_enable")
        if desired_int is None:
            return

        addr = MODBUS_ADDRESSES["simple_settings"]["passive_charge_enable"]["address"]
        try:
            if await self._write_register_with_backoff(
                addr, desired_int, "passive charge enable"
            ):
                # Update cache immediately
                await self._update_cache({"passive_charge_enable": desired_int})

                if desired_int > 0:
                    await self._activate_passive_mode()
                else:
                    await self._deactivate_passive_mode()
        finally:
            self._clear_pending_state("passive_mode")
            # Force UI update to clear pending flag and show new state
            self._schedule_flush()

    async def _activate_passive_mode(self) -> None:
        """Activate passive mode by capturing current app mode and setting to passive."""
        self._capture_app_mode_before_passive()
        await self._set_app_mode(APP_MODE_PASSIVE, "passive mode activation")

    async def _deactivate_passive_mode(self) -> None:
        """Deactivate passive mode by restoring previous app mode or calculating from states."""
        restored = False
        # A remembered 1 (Time of Use) is only right while a slot is still
        # active; the slots may have been cleared during passive mode. Let the
        # state calculation decide in that case instead of forcing 1 back.
        if self._app_mode_before_passive not in (
            None,
            APP_MODE_FORCE_CHARGE_DISCHARGE,
        ):
            await self._set_app_mode(
                self._app_mode_before_passive, "restore from passive mode", force=True
            )
            restored = True

        if not restored:
            chg, dchg = self._get_power_states()
            await self._update_app_mode_from_states(
                charge_enabled=chg, discharge_enabled=dchg, force=True
            )
        self._app_mode_before_passive = None

    async def _handle_simple_passive_charge(self, value: Any) -> None:
        """Handle passive_charge_enable via number entity - NO AppMode change.

        This method only writes to register 0x3636 without changing AppMode.
        Used by number entities to allow free switching between
        0=Standby, 1=Discharge, 2=Charge while staying in Passive Mode.

        Args:
            value: The desired value (0=Standby, 1=Discharge, 2=Charge)
        """
        desired_int = self._coerce_int(value, "passive_charge_enable")
        if desired_int is None:
            return
        addr = MODBUS_ADDRESSES["simple_settings"]["passive_charge_enable"]["address"]

        try:
            if await self._write_and_cache(
                addr,
                desired_int,
                "passive charge enable",
                {"passive_charge_enable": desired_int},
            ):
                _LOGGER.debug(
                    "Passive charge enable set to %s (no AppMode change)",
                    desired_int,
                )
        finally:
            self._clear_pending_state("passive_charge_enable")
            # Force UI update to clear pending flag and show new state
            self._schedule_flush()

    def _get_power_states(self) -> tuple[bool, bool]:
        """Get current charging and discharging states from inverter data."""
        chg = bool(self.hub.inverter_data.get("charging_enabled", 0))
        dchg = bool(self.hub.inverter_data.get("discharging_enabled", 0))
        return chg, dchg

    def _clear_pending_state(self, state_type: str) -> None:
        """Clear pending state for the given type."""
        if state_type in ("charging", "discharging", "passive_mode"):
            setattr(self.hub, f"_pending_{state_type}_state", None)
            return
        if state_type == "passive_charge_enable":
            setattr(self.hub, "_pending_passive_mode_state", None)
            return
        setattr(self.hub, f"_pending_{state_type}_state", None)

    # ========== HELPER METHODS ==========

    async def _update_cache(self, updates: dict[str, Any]) -> None:
        """Update hub inverter_data and notify listeners (acquires _data_lock)."""
        async with self.hub._data_lock:
            self.hub.inverter_data.update(updates)
        self._schedule_flush()

    def _schedule_flush(self) -> None:
        """Schedule a debounced state flush.

        Multiple calls within the same window are coalesced into a
        single ``async_set_updated_data`` call so rapid consecutive writes
        (e.g. slot batch updates) do not flood the HA state machine.
        """
        if self._flush_pending:
            return
            
        self._flush_pending = True
        is_first = not self._last_flush_time
        
        if is_first:
            delay = _FIRST_FLUSH_DELAY
        else:
            delay = max(_FLUSH_MIN_INTERVAL, _SUBSEQUENT_FLUSH_DELAY - (time.monotonic() - self._last_flush_time))
            
        self._flush_handle = async_call_later(
            self.hub.hass, max(0.0, delay), self._do_flush
        )

    @callback
    def _do_flush(self, now=None) -> None:
        """Perform the actual state flush and reset the debounce guard."""
        self._flush_handle = None
        self._flush_pending = False
        self._last_flush_time = time.monotonic()
        self.hub.async_set_updated_data(self.hub.inverter_data)

    def _coerce_int(self, value: Any, key: str) -> int | None:
        """Convert value to int with consistent logging on failure."""
        try:
            return int(value)
        except (ValueError, TypeError):
            _LOGGER.error("Invalid value for %s: %s", key, value)
            return None

    async def _write_and_cache(
        self,
        address: int,
        value: int,
        label: str,
        updates: dict[str, Any],
    ) -> bool:
        """Write a register and update cache on success."""
        if await self._write_register_with_backoff(address, value, label):
            await self._update_cache(updates)
            return True
        return False

    def _parse_time_to_register(self, time_str: Any) -> int | None:
        """Validates and converts time string HH:MM to register value."""
        if not isinstance(time_str, str):
            _LOGGER.debug("Invalid time format: not a string: %s", time_str)
            return None
        try:
            hours, minutes = map(int, time_str.split(":"))
            if 0 <= hours < 24 and 0 <= minutes < 60:
                return (hours << 8) | minutes
            _LOGGER.debug("Invalid time range: hours=%s, minutes=%s", hours, minutes)
        except ValueError as e:
            _LOGGER.debug("Invalid time format '%s': %s", time_str, e)
        except AttributeError as e:
            _LOGGER.debug("Invalid time format '%s': %s", time_str, e)
        return None

    def _capture_app_mode_before_tou(self) -> None:
        """Remember the mode in effect before a slot forced Time of Use."""
        if self._app_mode_before_tou is not None:
            return
        current_mode = self.hub.inverter_data.get("AppMode")
        if current_mode is None:
            return
        try:
            current = int(current_mode)
        except (TypeError, ValueError):
            return
        # Only a mode the user can return to; 1 is the state we are leaving.
        # Passive (3) is ended through its own switch – clearing the last slot
        # must not put the inverter back into passive mode.
        if current not in (APP_MODE_FORCE_CHARGE_DISCHARGE, APP_MODE_PASSIVE):
            self._app_mode_before_tou = current

    def _capture_app_mode_before_passive(self) -> None:
        if self._app_mode_before_passive is not None:
            return
        current_mode = self.hub.inverter_data.get("AppMode")
        if current_mode is not None:
            try:
                self._app_mode_before_passive = int(current_mode)
            except (TypeError, ValueError):
                pass

    async def _set_app_mode(
        self, desired_app_mode: int, reason: str, force: bool = False
    ) -> None:
        current_app_mode = self.hub.inverter_data.get("AppMode")
        if not force and current_app_mode == desired_app_mode:
            return

        addr = MODBUS_ADDRESSES["simple_settings"]["app_mode"]["address"]
        if await self._write_register_with_backoff(
            addr, desired_app_mode, f"AppMode ({reason})"
        ):
            # Update cache (lock-protected); only notify HA when value actually changed
            async with self.hub._data_lock:
                self.hub.inverter_data["AppMode"] = desired_app_mode
            if current_app_mode != desired_app_mode:
                self._schedule_flush()

    async def _update_app_mode_from_states(
        self, charge_enabled: bool, discharge_enabled: bool, force: bool = False
    ) -> None:
        """Update AppMode based on current charge/discharge states."""

        # Determine whether Passive Mode is active
        passive_active = int(self.hub.inverter_data.get("passive_charge_enable", 0)) > 0

        # AppMode logic:
        # 3 = Passive (priority 1)
        # 1 = Force Charge/Discharge (priority 2)
        # 0 = Self Consumption (priority 3)

        if passive_active:
            desired_app_mode = APP_MODE_PASSIVE
        elif charge_enabled or discharge_enabled:
            # A slot became active: remember the mode the user had chosen so
            # clearing the last slot can put it back instead of assuming 0.
            self._capture_app_mode_before_tou()
            desired_app_mode = APP_MODE_FORCE_CHARGE_DISCHARGE
        elif self._app_mode_before_tou is not None:
            desired_app_mode = self._app_mode_before_tou
            self._app_mode_before_tou = None
        else:
            desired_app_mode = APP_MODE_SELF_CONSUMPTION

        # Apply
        await self._set_app_mode(desired_app_mode, "state synchronization", force=force)

    async def _write_register_with_backoff(
        self, address: int, value: int, label: str = "register"
    ) -> bool:
        """Write register with exponential backoff retry."""
        last_error: Exception | None = None
        for attempt in range(1, MAX_HANDLER_RETRIES + 1):
            try:
                ok = await self.hub._write_register(address, int(value))
                if ok:
                    _LOGGER.info(
                        "Successfully wrote %s=%s to 0x%04x", label, value, address
                    )
                    return True
                last_error = None
            except ValueError as err:
                # Deterministic rejection (e.g. merge-locked register) – retrying
                # won't help, so abort immediately instead of burning attempts.
                _LOGGER.error("Write aborted for %s: %s", label, err)
                return False
            except Exception as e:
                last_error = e
                _LOGGER.error(
                    "Error writing %s (attempt %d/%d): %s",
                    label,
                    attempt,
                    MAX_HANDLER_RETRIES,
                    e,
                )

            if attempt < MAX_HANDLER_RETRIES:
                delay = min(2.0, 2 ** (attempt - 1)) + random.uniform(0.1, 0.5)
                await asyncio.sleep(delay)

        if last_error is not None:
            _LOGGER.error(
                "Giving up writing %s to 0x%04x after %d attempts; last error: %s",
                label,
                address,
                MAX_HANDLER_RETRIES,
                last_error,
                exc_info=last_error,
            )
        else:
            _LOGGER.error(
                "Giving up writing %s to 0x%04x after %d attempts; device rejected the write",
                label,
                address,
                MAX_HANDLER_RETRIES,
            )
        return False

    async def _update_day_mask_and_power(
        self, address: int, day_mask: int | None, power_percent: int | None, label: str
    ) -> None:
        """Updates the day mask and power percentage using generic modifier."""
        if day_mask is None and power_percent is None:
            # Nothing to change. Without this, a cleared register would still
            # get DEFAULT_POWER_PERCENT written into its low byte.
            _LOGGER.debug("%s day_mask_power: no value given, skipping write", label)
            return

        def modifier(current_value):
            current_day_mask = (current_value >> 8) & 0xFF
            current_power_percent = current_value & 0xFF

            new_day_mask = current_day_mask if day_mask is None else day_mask

            if power_percent is not None:
                new_power_percent = power_percent
            elif current_value == 0:
                new_power_percent = DEFAULT_POWER_PERCENT
            else:
                new_power_percent = current_power_percent

            return (new_day_mask << 8) | new_power_percent

        success, new_value = await self.hub.merge_write_register(
            address, modifier, f"{label} day_mask_power"
        )
        if success:
            # Update cache
            await self._update_cache(
                {
                    f"{label}_day_mask": (new_value >> 8) & 0xFF,
                    f"{label}_power_percent": new_value & 0xFF,
                }
            )
        else:
            _LOGGER.warning(
                "Failed to write %s day mask/power (day_mask=%s, power=%s) to 0x%04x; "
                "inverter value unchanged",
                label,
                day_mask,
                power_percent,
                address,
            )

    # --- Public API (Adapters to Queue) ---

    def _queue_command_async(self, command: Command) -> None:
        """Queue a command asynchronously."""
        create_logged_task(self.hub.hass, self.queue_command(command), logger=_LOGGER)

    def set_pending(self, key: str, value: Any) -> None:
        """Generic setter that queues commands."""
        # Handle array-based keys (e.g. charges[0][start]) using regex
        match = re.match(r"(charges|discharges)\[(\d+)\]\[(\w+)\]", key)
        if match:
            base, idx_str, field = match.groups()
            idx = int(idx_str)
            cmd_type = (
                CommandType.CHARGE_SLOT
                if base == "charges"
                else CommandType.DISCHARGE_SLOT
            )
            self._queue_command_async(
                Command(cmd_type, {"index": idx, "field": field, "value": value})
            )
            return

        # Handle simple attributes
        self._queue_command_async(
            Command(CommandType.SIMPLE_SETTING, {"key": key, "value": value})
        )

    def _set_state_with_pending(
        self, state_type: str, command_type: CommandType, value: Any
    ) -> None:
        """Set a state with pending flag and queue command."""
        setattr(self.hub, f"_pending_{state_type}_state", value)
        self._queue_command_async(Command(command_type, {"value": value}))

    def set_charging_state(self, value: bool) -> None:
        """Set the charging state."""
        self._set_state_with_pending("charging", CommandType.CHARGING_STATE, value)

    def set_discharging_state(self, value: bool) -> None:
        """Set the discharging state."""
        self._set_state_with_pending(
            "discharging", CommandType.DISCHARGING_STATE, value
        )

    def set_passive_mode(self, value: int | None) -> None:
        """Set the passive mode."""
        self._set_state_with_pending("passive_mode", CommandType.PASSIVE_MODE, value)

    # --- Legacy / Compatibility Methods ---

    async def process_pending(self) -> None:
        """Legacy method. Queue processing is now automatic."""
        # Ensure processing is running if queue is not empty. Goes through
        # _ensure_worker() so this cannot race with queue_command() and spawn
        # a second worker on the same queue.
        if not self._command_queue.empty():
            await self._ensure_worker()
