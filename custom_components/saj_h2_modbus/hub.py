"""SAJ Modbus Hub with optimized processing and fixed interval system."""

from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import logging
import time
from typing import Any, Callable
from datetime import timedelta

from homeassistant.core import HomeAssistant, callback, CoreState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL, EVENT_HOMEASSISTANT_STARTED
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.event import async_track_time_interval, async_call_later
from homeassistant.config_entries import ConfigEntry

from .const import (
    CONF_FAST_ENABLED,
    CONF_ULTRA_FAST_ENABLED,
    CONF_MQTT_TOPIC_PREFIX,
    CONF_MQTT_PUBLISH_ALL,
    CONF_USE_HA_MQTT,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    CONF_MQTT_USER,
    CONF_MQTT_PASSWORD,
    DEFAULT_CONFIG_SCHEMA,
)
from . import modbus_readers
from .modbus_utils import (
    try_read_registers,
    try_write_registers,
    ReconnectionNeededError,
    BlockUnsupportedError,
    CircuitBreakerOpenError,
    _CIRCUIT_BREAKER_CTX,
)
from .charge_control import (
    ChargeSettingHandler,
    PENDING_FIELDS,
    RMW_REGISTER_ADDRESSES,
)
from .services import ModbusConnectionManager, MqttPublisher
from .utils import get_config_values, create_logged_task

_LOGGER = logging.getLogger(__name__)

# Hub-local config defaults
ADVANCED_LOGGING = False
FAST_UPDATE_INTERVAL = 10
ULTRA_FAST_UPDATE_INTERVAL = 1
STARTUP_DELAY_RUNNING = 1

# A block is permanently excluded after this many consecutive unsupported responses.
# Using 3 guards against a single garbled response; the device will give the same
# deterministic rejection on every subsequent poll anyway.
_BLOCK_PERMANENT_FAILURE_THRESHOLD = 3

FAST_POLL_SENSORS = {
    "TotalLoadPower",
    "pvPower",
    "batteryPower",
    "totalgridPower",
    "inverterPower",
    "gridPower",
    "directionPV",
    "directionBattery",
    "directionGrid",
    "directionOutput",
    "CT_GridPowerWatt",
    "CT_GridPowerVA",
    "CT_PVPowerWatt",
    "CT_PVPowerVA",
    "totalgridPowerVA",
    "TotalInvPowerVA",
    "BackupTotalLoadPowerWatt",
    "BackupTotalLoadPowerVA",
    # pv1Power/pv2Power come from read_additional_modbus_data_1_part_1.
    # That function is read in the 10 s fast loop (non-ultra) but NOT in the
    # 1 s ultra-fast loop (which only reads part_2). These keys therefore
    # update at 10 s in fast mode and at 60 s in ultra-fast mode.
    "pv1Power",
    "pv2Power",
    # CT_GridPower_total is the sum of the three Meter A phase powers and comes
    # from read_meter_a_data. Like the part_1 keys above it is read in the 10 s
    # loop but not in the 1 s ultra-fast loop, so it updates at 10 s in fast
    # mode and at 60 s in ultra-fast mode. It exists on the fast path because
    # newer H1 firmware leaves the legacy CT register (0x40A1,
    # CT_GridPowerWatt) at 0 while still serving the meter registers, so this
    # is the only fast grid-meter reading available there (issue #196).
    "CT_GridPower_total",
    # Meter_B_Power_total: sum of the three Meter B phase powers (second
    # external meter, e.g. AC-coupled PV, issue #210). Same cadence as
    # CT_GridPower_total; devices without a Meter B just skip it.
    "Meter_B_Power_total",
}

# TTL for static inverter data (serial, firmware, model). Re-read after this many seconds.
_STATIC_DATA_TTL = 3600.0

_LOCK_ORDER = {
    "merge": 0,
    "slow": 1,
    "fast": 1,
    "write": 2,
}
_LOCK_STACK: ContextVar[tuple[str, ...]] = ContextVar("saj_lock_stack", default=())

# All reader groups executed sequentially in the 60 s slow poll.
# Defined once at module level to avoid re-creating the list on every cycle (F16).
_READER_GROUPS = [
    [modbus_readers.read_modbus_realtime_data],
    [
        modbus_readers.read_additional_modbus_data_1_part_1,
        modbus_readers.read_additional_modbus_data_1_part_2,
    ],
    [
        modbus_readers.read_additional_modbus_data_2_part_1,
        modbus_readers.read_additional_modbus_data_2_part_2,
    ],
    [
        modbus_readers.read_additional_modbus_data_3,
        modbus_readers.read_additional_modbus_data_3_2,
        modbus_readers.read_additional_modbus_data_4,
    ],
    [
        modbus_readers.read_battery_data,
        modbus_readers.read_inverter_phase_data,
        modbus_readers.read_offgrid_output_data,
    ],
    [
        modbus_readers.read_side_net_data,
        modbus_readers.read_passive_battery_data,
        modbus_readers.read_meter_a_data,
        modbus_readers.read_meter_a_status,
        modbus_readers.read_meter_b_data,
        modbus_readers.read_inverter_settings_data,
    ],
    [modbus_readers.read_charge_data, modbus_readers.read_discharge_data],
]


class SAJModbusHub(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry) -> None:
        self._config_entry = config_entry

        config = get_config_values(config_entry, DEFAULT_CONFIG_SCHEMA)

        # Config extraction - Connection
        host = config[CONF_HOST]
        port = config[CONF_PORT]
        scan_interval = config[CONF_SCAN_INTERVAL]

        super().__init__(
            hass,
            _LOGGER,
            name=config_entry.title,
            config_entry=config_entry,
            update_interval=timedelta(seconds=scan_interval),
            update_method=self._async_update_data,
        )

        # Robust config loading (options priority, then data)
        self.ultra_fast_enabled = config[CONF_ULTRA_FAST_ENABLED]
        self.fast_enabled = config[CONF_FAST_ENABLED]

        # Config extraction - MQTT (Fallback logic options -> data -> default)
        mqtt_host = config[CONF_MQTT_HOST]
        mqtt_port = config[CONF_MQTT_PORT]
        mqtt_user = config[CONF_MQTT_USER]
        mqtt_password = config[CONF_MQTT_PASSWORD]
        mqtt_topic_prefix = config[CONF_MQTT_TOPIC_PREFIX]
        mqtt_publish_all = config[CONF_MQTT_PUBLISH_ALL]
        use_ha_mqtt = config[CONF_USE_HA_MQTT]

        _LOGGER.info(
            "SAJ Hub Initialized. Host: %s, Fast: %s, Ultra: %s, MQTT Prefix: '%s', MQTT Host: '%s'",
            host,
            self.fast_enabled,
            self.ultra_fast_enabled,
            mqtt_topic_prefix,
            mqtt_host,
        )

        # --- SERVICES ---
        self.connection = ModbusConnectionManager(hass, host, port)
        self.mqtt = MqttPublisher(
            hass,
            mqtt_host,
            mqtt_port,
            mqtt_user,
            mqtt_password,
            mqtt_topic_prefix,
            mqtt_publish_all,
            self.ultra_fast_enabled,
            use_ha_mqtt,
        )

        # Log which strategy was picked
        _LOGGER.info("SAJ MQTT Strategy initialized: %s", self.mqtt.strategy)

        self._init_locks()
        self._init_fast_poll_state()
        self._init_charge_control(use_ha_mqtt)

    def _init_locks(self) -> None:
        """Initialise all asyncio locks and synchronisation primitives."""
        # SINGLE socket lock for ALL Modbus socket access (reads, writes and
        # reconnect). pymodbus' AsyncModbusTcpClient cannot serve concurrent
        # operations on the same TCP connection, so reads and writes must not
        # run in parallel. The lock lives on the connection manager (with the
        # client) so the reconnect path can hold the very same lock; _read_lock
        # and _write_lock are kept as aliases to minimise call-site churn.
        self._read_lock = self.connection.socket_lock

        # Merge locks for shared state/mask registers
        self._merge_locks: dict[int, asyncio.Lock] = {
            0x3604: asyncio.Lock(),  # charging state + charge_time_enable mask
            0x3605: asyncio.Lock(),  # discharging state + discharge_time_enable mask
        }

        # Read-modify-write locks for non-merge-locked registers. One entry per
        # register that is ever merged, created on first use. The set of
        # reachable addresses is fixed at import time – the 14 day_mask_power
        # registers of RMW_REGISTER_ADDRESSES (7 charge + 7 discharge slots) –
        # so this dict cannot grow without bound and needs no eviction.
        self._rmw_locks: dict[int, asyncio.Lock] = {}
        self._rmw_dict_lock = asyncio.Lock()

        # Writes share the same socket lock as reads (see above). Writer
        # priority is preserved via the _write_done event: reads wait on it
        # before acquiring the socket lock, and ultra-fast ticks skip entirely
        # while a write is pending.
        self._write_lock = self.connection.socket_lock
        self._write_done = asyncio.Event()
        self._write_done.set()
        self._pending_writes = 0
        self._ultra_fast_pending = False

        self.inverter_data: dict[str, Any] = {}
        self.updating_settings = False
        self._data_lock = asyncio.Lock()

    def _init_fast_poll_state(self) -> None:
        """Initialise fast/ultra-fast polling callback handles and listener registry."""
        self._cancel_fast_update = None
        self._cancel_ultra_fast_update = None
        self._pending_fast_start_cancel: Callable | None = None
        self._pending_ultra_fast_start_cancel: Callable | None = None
        self._cache_cleanup_unsub = None
        self._fast_listeners: set[Callable[[], None]] = set()
        self._fast_poll_sensor_keys = FAST_POLL_SENSORS

        # Keys the fast loop published on its last cycle. The slow loop skips
        # these when publishing to MQTT to avoid sending a value twice.
        self._fast_published_keys: set[str] = set()

        # Set once the device rejects the Meter A block, so the 10 s loop stops
        # asking for it. Reset by the daily exclusion reset in
        # _async_cleanup_cache, same as _permanently_failed_blocks.
        self._fast_meter_a_unsupported = False
        self._fast_meter_b_unsupported = False

        self._inverter_static_data: dict[str, Any] | None = None
        self._inverter_static_data_loaded_at: float | None = None
        self._warned_missing_states: bool = False

        # Block-exclusion tracking: counts consecutive unsupported responses per
        # reader function; once the threshold is reached the function is added to
        # _permanently_failed_blocks and skipped for the rest of the session.
        # Daily reset (see _async_cleanup_cache) allows firmware updates to take
        # effect without requiring an HA restart.
        self._block_failure_counts: dict[str, int] = {}
        self._permanently_failed_blocks: set = set()
        self._last_exclusion_reset_time: float = time.monotonic()
        self._last_exclusion_report_time: float = time.monotonic()

        # Keys each reader produced on its last successful run. Needed because
        # inverter_data is merged rather than replaced (see _async_update_data):
        # when a block is permanently disabled its values would otherwise stay
        # frozen at whatever was read last, which is worse than showing nothing.
        self._block_keys: dict[str, set[str]] = {}
        self._stale_keys_to_drop: set[str] = set()

    def _init_charge_control(self, use_ha_mqtt: bool) -> None:
        """Initialise charge/discharge control handler, setters and cache cleanup timer."""
        self._pending_charging_state = None
        self._pending_discharging_state = None
        self._pending_passive_mode_state = None
        self._setting_handler = ChargeSettingHandler(self)
        self.use_ha_mqtt = use_ha_mqtt

        self._init_setters()

        self._cache_cleanup_unsub = async_track_time_interval(
            self.hass,
            self._async_cleanup_cache,
            timedelta(seconds=300),
        )

    def _init_setters(self) -> None:
        """Initializes dynamic setters."""
        for name, attr_path in PENDING_FIELDS:

            def make_setter(path: str):
                async def setter(value: Any) -> None:
                    self._setting_handler.set_pending(path, value)

                return setter

            setattr(self, f"set_{name}", make_setter(attr_path))

        # Explicit setters for power states
        self.set_charging = self._set_charging_state
        self.set_discharging = self._set_discharging_state
        self.set_passive_mode = self._set_passive_mode

    def _set_power_state(
        self, value: bool | int | None, handler_method: str
    ) -> None:
        """Set a power state with pending flag and trigger processing.

        The handler owns _pending_<x>_state and queues the command; queue_command()
        starts the worker itself, so no extra processing task is needed here. It runs
        before the state push so the switch's pending_write attribute is already set
        when HA reads it.
        """
        getattr(self._setting_handler, handler_method)(value)
        self.async_set_updated_data(self.inverter_data)

    async def _set_charging_state(self, value: bool) -> None:
        self._set_power_state(value, "set_charging_state")

    async def _set_discharging_state(self, value: bool) -> None:
        self._set_power_state(value, "set_discharging_state")

    async def _set_passive_mode(self, value: int | None) -> None:
        self._set_power_state(value, "set_passive_mode")

    async def process_pending_now(self) -> None:
        """Immediately process pending settings."""
        try:
            await self._setting_handler.process_pending()
        except Exception as e:
            _LOGGER.error("Immediate pending processing failed: %s", e)

    # --- COORDINATOR METHODS ---

    @property
    def _poll_timeout(self) -> float:
        """Upper bound for one full poll cycle, in seconds.

        DataUpdateCoordinator does NOT impose a timeout on its update method –
        that is the integration's job. Without one, a single await that never
        returns (e.g. a connect against an unresponsive host) leaves the
        coordinator waiting forever: it never schedules another refresh and
        logs nothing at all, so polling stops dead until the user reloads the
        integration.

        The bound is deliberately generous rather than tight. Its job is to turn
        "never" into "eventually", not to police slow-but-healthy cycles: a
        degraded cycle that retries several unresponsive register blocks can
        legitimately run longer than the scan interval, and timing those out
        would trade a silent stall for a permanent failure loop.
        """
        interval = (
            self.update_interval.total_seconds() if self.update_interval else 60.0
        )
        return min(max(interval * 2.0, 90.0), 300.0)

    async def _async_update_data(self) -> dict[str, Any]:
        """Regular poll cycle (slow)."""
        timeout = self._poll_timeout
        try:
            async with asyncio.timeout(timeout):
                client = await self.connection.get_client()  # Ensure connected

                await self._setting_handler.process_pending()

                cache = await self._run_reader_methods(client)

                if not cache:
                    _LOGGER.warning(
                        "Poll cycle returned no data at all – keeping the previous "
                        "values. Check whether the device is still responding."
                    )

                async with self._data_lock:
                    # Merge instead of replace. A single degraded cycle (one bad
                    # read, or several blocks already excluded) must not wipe every
                    # other sensor: entities would report no value at all, which HA
                    # shows as "unknown" while still counting the update as a
                    # success. Keys of permanently disabled blocks are dropped
                    # explicitly, so nothing keeps showing a frozen reading.
                    if self._stale_keys_to_drop:
                        for key in self._stale_keys_to_drop:
                            self.inverter_data.pop(key, None)
                        self._stale_keys_to_drop.clear()
                    self.inverter_data.update(cache)

                if self.mqtt.publish_all and self.inverter_data:
                    # Skip keys the active fast loop already publishes, so the same
                    # value is not sent twice.
                    #
                    # This tracks what the fast loop ACTUALLY published, not the
                    # whole FAST_POLL_SENSORS set: the 1 s ultra-fast loop reads
                    # only part_2, so excluding every fast key would silence the
                    # part_1 ones (pv1Power/pv2Power) here without anything else
                    # ever publishing them. The set is empty until the first fast
                    # cycle runs and is cleared when the loops stop, so the slow
                    # loop covers everything whenever no fast loop is live.
                    publish_cache = {
                        k: v
                        for k, v in self.inverter_data.items()
                        if k not in self._fast_published_keys
                    }
                    if publish_cache:
                        await self.mqtt.publish_data(publish_cache)

                return self.inverter_data
        except TimeoutError as err:
            # Something inside the cycle stalled. Raising lets the coordinator
            # log the failure and schedule the next refresh, instead of waiting
            # on this cycle forever and silently stopping to poll.
            _LOGGER.error(
                "Poll cycle exceeded %.0fs and was aborted – the connection or a "
                "register read appears stalled. Polling continues with the next cycle.",
                timeout,
            )
            raise UpdateFailed(f"Poll cycle timed out after {timeout:.0f}s") from err
        except (ConnectionError, ReconnectionNeededError) as err:
            raise UpdateFailed(f"Connection error: {err}") from err
        except Exception as err:
            _LOGGER.error("Update cycle failed: %s", err)
            raise UpdateFailed(f"Update cycle failed: {err}") from err

    async def _run_reader_methods(self, client: Any) -> dict[str, Any]:
        """Executes all readers using the provided client."""
        # Give writes priority over the slow poll, as the fast loops
        # (_async_update_fast, which skip instead of waiting) and the RMW read
        # path (_read_registers) do. A full slow poll runs through every reader group and takes several
        # seconds; without this wait it can interleave with an in-flight write
        # sequence and overwrite inverter_data with pre-write values, which a
        # subsequent merge_write_register() would then read back as "current".
        await self._wait_for_write_done()

        # Activate the per-instance circuit breaker for the entire read session.
        # All downstream try_read_registers() calls pick this up via the ContextVar.
        cb_token = _CIRCUIT_BREAKER_CTX.set(self.connection.circuit_breaker)
        try:
            new_cache: dict[str, Any] = {}

            # Load Static Data – refresh after TTL expires (default 1 h).
            _static_expired = (
                self._inverter_static_data_loaded_at is None
                or (time.monotonic() - self._inverter_static_data_loaded_at)
                > _STATIC_DATA_TTL
            )
            if _static_expired:
                try:
                    self._inverter_static_data = (
                        await modbus_readers.read_modbus_inverter_data(
                            client, self._read_lock
                        )
                    )
                    self._inverter_static_data_loaded_at = time.monotonic()
                except Exception as e:
                    _LOGGER.error("Failed to load static data: %s", e)
                    self._inverter_static_data = {}
                    self._inverter_static_data_loaded_at = time.monotonic()

            if self._inverter_static_data:
                new_cache.update(self._inverter_static_data)

            for group in _READER_GROUPS:
                for method in group:
                    if method in self._permanently_failed_blocks:
                        continue
                    try:
                        res = await method(client, self._read_lock)
                        if isinstance(res, dict):
                            new_cache.update(res)
                            if res:
                                # Remember which keys this block owns, so they can
                                # be dropped again if it is ever disabled.
                                self._block_keys[method.__name__] = set(res)
                        # Clear any previous failure streak on success
                        self._block_failure_counts.pop(method.__name__, None)
                    except CircuitBreakerOpenError:
                        # The breaker is open: every remaining reader would be
                        # rejected the same way, so end the cycle here. No
                        # notify_error()/reconnect() – the breaker opened
                        # precisely to stop contacting the device, and it closes
                        # itself again once its timeout elapses. Propagates as a
                        # ConnectionError subclass, so _async_update_data turns
                        # it into UpdateFailed like any other failed cycle.
                        _LOGGER.debug(
                            "Aborting poll cycle at %s: circuit breaker is open",
                            method.__name__,
                        )
                        raise
                    except ReconnectionNeededError:
                        await self.connection.notify_error()
                        await self.connection.reconnect()
                        raise
                    except BlockUnsupportedError as e:
                        count = self._block_failure_counts.get(method.__name__, 0) + 1
                        self._block_failure_counts[method.__name__] = count
                        if count >= _BLOCK_PERMANENT_FAILURE_THRESHOLD:
                            self._permanently_failed_blocks.add(method)
                            # Values from this block will never be refreshed
                            # again this session – drop them instead of leaving
                            # stale readings behind once the merge takes over.
                            self._stale_keys_to_drop |= self._block_keys.pop(
                                method.__name__, set()
                            )
                            _LOGGER.warning(
                                "Block %s permanently disabled: not supported by this "
                                "device firmware. Skipping for the rest of this session. "
                                "(%s)",
                                method.__name__,
                                e,
                            )
                        else:
                            _LOGGER.debug(
                                "Block %s unsupported by device (failure %d/%d): %s",
                                method.__name__,
                                count,
                                _BLOCK_PERMANENT_FAILURE_THRESHOLD,
                                e,
                            )
                    except Exception as e:
                        _LOGGER.warning("Reader %s error: %s", method.__name__, e)

            return new_cache
        finally:
            try:
                _CIRCUIT_BREAKER_CTX.reset(cb_token)
            except LookupError:
                _LOGGER.debug(
                    "Circuit breaker context reset skipped in _run_reader_methods "
                    "(task cancelled?)"
                )

    # --- FAST POLLING ---

    @callback
    def _start_update_loop(
        self, interval: int, cancel_attr: str, ultra: bool = False
    ) -> None:
        """Start an update loop with the given interval."""
        if cancel_attr == "_cancel_fast_update":
            self._pending_fast_start_cancel = None
        else:
            self._pending_ultra_fast_start_cancel = None

        if getattr(self, cancel_attr):
            return

        _LOGGER.info("Starting fast update loop (%ds)", interval)

        async def runner(now):
            await self._async_update_fast(now, ultra=ultra)

        setattr(
            self,
            cancel_attr,
            async_track_time_interval(self.hass, runner, timedelta(seconds=interval)),
        )

    @callback
    def _schedule_update_loop(
        self, interval: int, cancel_attr: str, ultra: bool = False
    ) -> None:
        """Schedule an update loop robustly based on HA startup state."""
        pending_attr = (
            "_pending_ultra_fast_start_cancel"
            if cancel_attr == "_cancel_ultra_fast_update"
            else "_pending_fast_start_cancel"
        )

        # Replace any existing pending handle for the same loop
        pending_handle = getattr(self, pending_attr, None)
        if pending_handle:
            pending_handle()

        is_running = (
            self.hass.state == CoreState.running
            if hasattr(CoreState, "running")
            else False
        )

        if not is_running:
            _LOGGER.debug("HA not fully started, delaying %s loop", cancel_attr)
            cancel_listener = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED,
                lambda _: self._start_update_loop(interval, cancel_attr, ultra)
            )
            setattr(self, pending_attr, cancel_listener)
        else:
            setattr(
                self,
                pending_attr,
                async_call_later(
                    self.hass,
                    STARTUP_DELAY_RUNNING,
                    lambda _: self._start_update_loop(interval, cancel_attr, ultra),
                ),
            )

    async def start_fast_updates(self) -> None:
        """Start fast update loops based on configuration."""
        # Start the 10s Fast Loop only when Ultra is disabled
        if self.fast_enabled and not self.ultra_fast_enabled:
            if self._cancel_fast_update:
                self._cancel_fast_update()
                self._cancel_fast_update = None
            if self._pending_fast_start_cancel:
                self._pending_fast_start_cancel()
                self._pending_fast_start_cancel = None

            self._schedule_update_loop(
                FAST_UPDATE_INTERVAL, "_cancel_fast_update", False
            )
        else:
            if self._cancel_fast_update:
                self._cancel_fast_update()
                self._cancel_fast_update = None
            if self._pending_fast_start_cancel:
                self._pending_fast_start_cancel()
                self._pending_fast_start_cancel = None

        # Start the 1s Ultra Loop independently if enabled
        if self.ultra_fast_enabled:
            if self._cancel_ultra_fast_update:
                self._cancel_ultra_fast_update()
                self._cancel_ultra_fast_update = None
            if self._pending_ultra_fast_start_cancel:
                self._pending_ultra_fast_start_cancel()
                self._pending_ultra_fast_start_cancel = None

            self._schedule_update_loop(
                ULTRA_FAST_UPDATE_INTERVAL, "_cancel_ultra_fast_update", True
            )

    async def _run_fast_modbus_read(
        self, client: Any, lock: asyncio.Lock, ultra: bool
    ) -> dict[str, Any] | None:
        """Execute Modbus read with one-shot retry for fast poll cycle.

        Returns the raw result dict, an empty dict if the device returned
        nothing, or None if both the initial attempt and the retry failed
        (already logged; caller should skip the update cycle).
        ReconnectionNeededError is always re-raised for hub-level handling.
        """
        for attempt in (1, 2):
            try:
                if ultra:
                    return await modbus_readers.read_additional_modbus_data_1_part_2(
                        client, lock
                    )
                part_1 = await modbus_readers.read_additional_modbus_data_1_part_1(
                    client, lock
                )
                part_2 = await modbus_readers.read_additional_modbus_data_1_part_2(
                    client, lock
                )
                meter_a = await self._read_fast_meter_a(client, lock)
                meter_b = await self._read_fast_meter_b(client, lock)
                return {**part_1, **part_2, **meter_a, **meter_b}
            except ReconnectionNeededError:
                raise
            except Exception as e:
                if attempt == 1:
                    _LOGGER.debug("Fast poll failed, attempting one retry: %s", e)
                else:
                    _LOGGER.debug(
                        "Ultra-fast poll retry failed, skipping update cycle: %s", e
                    )
                    return None

    async def _read_fast_meter_a(
        self, client: Any, lock: asyncio.Lock
    ) -> dict[str, Any]:
        """Read the Meter A block for the 10 s loop. Never fatal.

        Only CT_GridPower_total is kept downstream (it is the single Meter A key
        in FAST_POLL_SENSORS); the rest of the block stays on the 60 s cycle.

        Failures return {} instead of propagating. Not every installation has a
        Meter A, and _run_fast_modbus_read turns an exception into a skipped
        cycle for the WHOLE fast update – so letting this fail loudly would cost
        those users every other fast sensor as well.
        """
        if self._fast_meter_a_unsupported:
            return {}
        try:
            return await modbus_readers.read_meter_a_data(client, lock)
        except ReconnectionNeededError:
            raise
        except BlockUnsupportedError as e:
            self._fast_meter_a_unsupported = True
            _LOGGER.info(
                "Meter A block not supported by this device – dropping it from the "
                "fast poll. CT_GridPower_total keeps updating on the %ss cycle. (%s)",
                int(self.update_interval.total_seconds()) if self.update_interval else 60,
                e,
            )
            return {}
        except Exception as e:
            _LOGGER.debug("Fast Meter A read failed, skipping it this cycle: %s", e)
            return {}

    async def _read_fast_meter_b(
        self, client: Any, lock: asyncio.Lock
    ) -> dict[str, Any]:
        """Read the Meter B block for the 10 s loop. Never fatal.

        Same pattern as _read_fast_meter_a: only Meter_B_Power_total is kept
        downstream, and a failure returns {} so installations without a second
        meter keep all other fast sensors.
        """
        if self._fast_meter_b_unsupported:
            return {}
        try:
            return await modbus_readers.read_meter_b_data(client, lock)
        except ReconnectionNeededError:
            raise
        except BlockUnsupportedError as e:
            self._fast_meter_b_unsupported = True
            _LOGGER.info(
                "Meter B block not supported by this device – dropping it from the "
                "fast poll. Meter_B_Power_total keeps updating on the %ss cycle. (%s)",
                int(self.update_interval.total_seconds()) if self.update_interval else 60,
                e,
            )
            return {}
        except Exception as e:
            _LOGGER.debug("Fast Meter B read failed, skipping it this cycle: %s", e)
            return {}

    async def _publish_fast_mqtt(self, fast_data: dict[str, Any]) -> None:
        """Publish fast-poll sensor values to MQTT."""
        await self.mqtt.publish_data(fast_data)

    def _notify_fast_listeners(self) -> None:
        """Notify HA entity listeners about updated fast-poll sensor data.

        Only called from the 10 s loop – not from ultra-fast (1 s) mode –
        to avoid flooding the HA recorder database.
        """
        for listener in tuple(self._fast_listeners):
            listener()

    async def _async_update_fast(self, now=None, ultra: bool = False) -> None:
        """Perform fast update of sensor data with performance optimizations.

        PERFORMANCE OPTIMIZATIONS:
        1. Slow, fast and ultra-fast reads and all writes share the single
           Modbus connection.socket_lock (_read_lock and _write_lock are both
           that lock), so requests on the one socket never interleave
        2. Skip the update (1 s and 10 s loop) if a write is in progress
        """
        if not self.fast_enabled and not ultra:
            return

        loop_name = "ultra-fast" if ultra else "fast"

        # Skip immediately if a write operation is in progress, in both loops.
        # Reading in the middle of a write sequence would publish pre-write
        # register values. No wait: the write may outlast the interval, and
        # async_track_time_interval does not stop ticks from piling up behind a
        # waiting one. Ultra-fast gets a catch-up via _ultra_fast_pending; the
        # 10 s loop simply catches up on its next tick.
        if not self._write_done.is_set():
            _LOGGER.debug("Skipping %s update - write operation in progress", loop_name)
            return

        try:
            client = await self.connection.get_client()

            # TOCTOU guard: a write may have started while we awaited get_client().
            # Re-check _write_done before touching the Modbus socket.
            if not self._write_done.is_set():
                _LOGGER.debug(
                    "Skipping %s update after get_client – write in progress",
                    loop_name,
                )
                return

            # PERFORMANCE OPTIMIZATION: Use dedicated single lock for all reads.
            lock = self._read_lock
            lock_name = "fast"  # must match a key in _LOCK_ORDER

            # Activate per-instance circuit breaker for this fast-poll read session.
            cb_token = _CIRCUIT_BREAKER_CTX.set(self.connection.circuit_breaker)
            try:
                async with self._lock_order_guard(lock_name):
                    result = await self._run_fast_modbus_read(client, lock, ultra)
                    if result is None:
                        return  # both attempts failed, already logged

                    if not result:
                        _LOGGER.warning(
                            "Fast poll returned an empty result – skipping update cycle"
                        )
                        return

                    fast_data = {
                        k: v
                        for k, v in result.items()
                        if k in self._fast_poll_sensor_keys
                    }
                    if not fast_data:
                        _LOGGER.warning(
                            "Fast poll: result contained no matching sensor keys "
                            "(got %d raw keys, 0 matched FAST_POLL_SENSORS)",
                            len(result),
                        )
                        return

                    async with self._data_lock:
                        self.inverter_data.update(fast_data)

                    self._fast_published_keys = set(fast_data)
                    await self._publish_fast_mqtt(fast_data)

                    # Only the 10s loop should push to HA entities to avoid DB spam.
                    if not ultra:
                        self._notify_fast_listeners()
            finally:
                try:
                    _CIRCUIT_BREAKER_CTX.reset(cb_token)
                except LookupError:
                    _LOGGER.debug(
                        "Circuit breaker context reset skipped in fast update "
                        "(task cancelled?)"
                    )

        except CircuitBreakerOpenError:
            # Expected while the breaker is open. At a 1 s/10 s cadence this
            # would otherwise emit a warning per tick for the whole outage.
            _LOGGER.debug("Fast update skipped: circuit breaker is open")
        except ReconnectionNeededError:
            await self.connection.notify_error()
            await self.connection.reconnect()
        except Exception as e:
            _LOGGER.warning("Fast update failed: %s", e)

    @callback
    def async_add_fast_listener(
        self, update_callback: Callable[[], None]
    ) -> Callable[[], None]:
        self._fast_listeners.add(update_callback)

        @callback
        def remove_listener() -> None:
            self._fast_listeners.discard(update_callback)

        return remove_listener

    # --- CONFIG & LIFECYCLE ---

    async def update_connection_settings(
        self,
        host: str,
        port: int,
        scan_interval: int,
        fast_enabled: bool,
        ultra_fast_enabled: bool,
        mqtt_host: str = "",
        mqtt_port: int = 1883,
        mqtt_user: str = "",
        mqtt_password: str = "",
        mqtt_topic_prefix: str | None = None,
        mqtt_publish_all: bool = False,
        use_ha_mqtt: bool = False,
    ) -> None:
        """Update connection settings. Full signature restored to support positional arguments."""
        if self.updating_settings:
            return
        self.updating_settings = True
        try:
            # host/port are not applied here: a change of either reloads the
            # config entry in async_update_options, so they arrive unchanged.

            # Restart cache-cleanup timer so it fires relative to the new config change,
            # not from whenever the integration was first set up.
            if self._cache_cleanup_unsub:
                self._cache_cleanup_unsub()
            self._cache_cleanup_unsub = async_track_time_interval(
                self.hass,
                self._async_cleanup_cache,
                timedelta(seconds=300),
            )

            # FAILSAFE: If prefix argument is None (because __init__.py didn't pass it),
            # retrieve it from the ConfigEntry options/data directly.
            if mqtt_topic_prefix is None:
                mqtt_topic_prefix = self._config_entry.options.get(
                    CONF_MQTT_TOPIC_PREFIX,
                    self._config_entry.data.get(CONF_MQTT_TOPIC_PREFIX, "saj"),
                )

            # Update MQTT: pass explicit values from args (or recovered value)
            await self.mqtt.update_config(
                mqtt_host,
                mqtt_port,
                mqtt_user,
                mqtt_password,
                mqtt_topic_prefix,
                mqtt_publish_all,
                ultra_fast_enabled,
                use_ha_mqtt,
            )

            # Update Hub State
            new_interval = timedelta(seconds=int(scan_interval))
            if self.update_interval != new_interval:
                old_seconds = None
                try:
                    old_seconds = (
                        int(self.update_interval.total_seconds())
                        if self.update_interval
                        else None
                    )
                except Exception:
                    old_seconds = None

                self.update_interval = new_interval
                _LOGGER.info(
                    "Updating scan interval: %s -> %ss", old_seconds, int(scan_interval)
                )

                # DataUpdateCoordinator's update_interval setter does not reschedule the
                # running timer, so a changed interval would otherwise only take effect
                # after the next ordinary cycle. Reschedule explicitly to apply it now.
                #
                # _schedule_refresh() cancels the existing timer itself, so we must NOT
                # cancel it beforehand: if the call below then failed, polling would be
                # left with no timer at all and the integration would simply go quiet
                # until reloaded, with nothing in the log explaining why.
                try:
                    schedule = getattr(self, "_schedule_refresh", None)
                    if callable(schedule):
                        schedule()
                    else:
                        _LOGGER.error(
                            "Coordinator has no _schedule_refresh(); the new scan "
                            "interval only takes effect after the next cycle."
                        )
                except Exception as e:
                    _LOGGER.error(
                        "Failed to reschedule coordinator after interval change: %s. "
                        "The new scan interval takes effect after the next cycle.",
                        e,
                    )

            self.fast_enabled = fast_enabled
            self.ultra_fast_enabled = ultra_fast_enabled
            self.use_ha_mqtt = use_ha_mqtt

            # Restart Fast Loop (Stop everything first, then restart based on flags)
            self._cleanup_fast_update_callbacks()

            # Start loops independently based on flags
            if self.fast_enabled or self.ultra_fast_enabled:
                await self.start_fast_updates()

            # Apply config changes immediately (and prime next refresh scheduling)
            await self.async_request_refresh()

        finally:
            self.updating_settings = False

    def _cleanup_fast_update_callbacks(self) -> None:
        """Clean up all fast update callbacks."""
        if self._cancel_fast_update:
            self._cancel_fast_update()
        if self._cancel_ultra_fast_update:
            self._cancel_ultra_fast_update()
        if self._pending_fast_start_cancel:
            self._pending_fast_start_cancel()
        if self._pending_ultra_fast_start_cancel:
            self._pending_ultra_fast_start_cancel()

        # Clear references completely
        self._cancel_fast_update = None
        self._cancel_ultra_fast_update = None
        self._pending_fast_start_cancel = None
        self._pending_ultra_fast_start_cancel = None

        # No fast loop is publishing any more, so the slow loop has to take
        # these keys over again on its next MQTT cycle.
        self._fast_published_keys = set()

    async def async_unload_entry(self) -> None:
        # Every step is guarded so a failing one cannot skip the socket close
        # at the end (it would leave a Modbus TCP connection open).
        try:
            self._cleanup_fast_update_callbacks()
        except Exception as e:
            _LOGGER.debug("Error during fast update callback cleanup: %s", e)
        if self._cache_cleanup_unsub:
            try:
                self._cache_cleanup_unsub()
            except Exception as e:
                _LOGGER.debug("Error during cache cleanup unsub: %s", e)
            finally:
                self._cache_cleanup_unsub = None
        try:
            await self.mqtt.stop()
        except Exception as e:
            _LOGGER.debug("Error during MQTT stop: %s", e)
        try:
            await self._setting_handler.shutdown()
        except Exception as e:
            _LOGGER.debug("Error during setting handler shutdown: %s", e)
        try:
            await self.connection.close()
        except Exception as e:
            _LOGGER.debug("Error during Modbus connection close: %s", e)
        self._fast_listeners.clear()

    async def _async_cleanup_cache(self, now=None) -> None:
        """Periodically clean up stale connection cache entries and reset daily exclusions."""
        await self.connection.cleanup_cache()

        now_time = time.monotonic()

        # Remind once an hour which register blocks are currently excluded. Without
        # this the only trace is a single warning at the moment of exclusion, so a
        # partially degraded device looks perfectly healthy in the log while whole
        # groups of sensors silently never update.
        if (
            self._permanently_failed_blocks
            and now_time - self._last_exclusion_report_time > 3600
        ):
            self._last_exclusion_report_time = now_time
            _LOGGER.info(
                "%d register block(s) currently disabled and not being polled: %s. "
                "Their sensors will not update. The list is retried once every 24 h.",
                len(self._permanently_failed_blocks),
                ", ".join(
                    sorted(m.__name__ for m in self._permanently_failed_blocks)
                ),
            )

        # Reset exclusion-liste every 24 hours to allow firmware updates to take effect
        # without requiring an HA restart. If a block is still unsupported, it will
        # be re-excluded after failing again.
        if now_time - self._last_exclusion_reset_time > 86400:  # 24 hours in seconds
            if self._permanently_failed_blocks:
                excluded_count = len(self._permanently_failed_blocks)
                excluded_names = ", ".join(m.__name__ for m in self._permanently_failed_blocks)
                _LOGGER.info(
                    "Daily exclusion-list reset: re-enabling %d previously failed register blocks "
                    "(%s). These will be retested and re-excluded if unsupported.",
                    excluded_count,
                    excluded_names,
                )
                self._permanently_failed_blocks.clear()
                self._block_failure_counts.clear()
            if self._fast_meter_a_unsupported:
                _LOGGER.info("Daily exclusion-list reset: retrying Meter A on the fast poll")
                self._fast_meter_a_unsupported = False
            if self._fast_meter_b_unsupported:
                _LOGGER.info("Daily exclusion-list reset: retrying Meter B on the fast poll")
                self._fast_meter_b_unsupported = False
            self._last_exclusion_reset_time = now_time

    @asynccontextmanager
    async def _lock_order_guard(self, name: str):
        """Track lock ordering to detect potential deadlocks in nested paths."""
        stack = _LOCK_STACK.get()
        if stack:
            prev = stack[-1]
            if _LOCK_ORDER.get(name, 99) < _LOCK_ORDER.get(prev, 99):
                _LOGGER.warning(
                    "Lock order warning: acquiring %s after %s (stack=%s)",
                    name,
                    prev,
                    "->".join(stack),
                )
        token = _LOCK_STACK.set((*stack, name))
        try:
            yield
        finally:
            _LOCK_STACK.reset(token)

    # --- HELPERS ---

    async def _write_register(
        self, address: int, value: int, *, allow_merge_locked: bool = False
    ) -> bool:
        """
        Helper for charge_control.py to write via connection service.

        Uses dedicated write lock with priority over read operations.
        """
        if not allow_merge_locked and (
            address in self._merge_locks or address in RMW_REGISTER_ADDRESSES
        ):
            raise ValueError(
                f"Direct write to read-modify-write register 0x{address:04x} is not allowed; use merge_write_register()."
            )

        # Track pending writes with a counter so _write_done is only set once
        # ALL concurrently in-flight writes have completed (a plain clear/set
        # pair would let a second write's completion prematurely mark
        # _write_done while an earlier write is still in flight).
        async with self._write_lock:
            self._pending_writes += 1
            self._write_done.clear()
            self._ultra_fast_pending = True

        try:
            async with self._lock_order_guard("write"):
                client = await self.connection.get_client()
                return await try_write_registers(
                    client, self._write_lock, 1, address, value
                )
        finally:
            async with self._write_lock:
                self._pending_writes = max(0, self._pending_writes - 1)
                if self._pending_writes == 0:
                    self._write_done.set()
            if self.ultra_fast_enabled and self._ultra_fast_pending:
                self._ultra_fast_pending = False
                create_logged_task(
                    self.hass, self._async_update_fast(ultra=True), logger=_LOGGER
                )

    async def _wait_for_write_done(self) -> None:
        """
        Wait for any pending write operation to finish – bounded to prevent
        infinite hang if _write_done is accidentally never set (defensive timeout).
        """
        try:
            await asyncio.wait_for(self._write_done.wait(), timeout=15.0)
        except asyncio.TimeoutError:
            _LOGGER.error(
                "_wait_for_write_done: _write_done not set after 15 s – "
                "write operation appears stuck. Resetting write state to prevent deadlock."
            )
            async with self._write_lock:
                self._pending_writes = 0
                self._write_done.set()
            raise RuntimeError(
                "_wait_for_write_done: _write_done not set after 15 s – "
                "write operation appears stuck"
            )

    async def _read_registers(self, address: int, count: int) -> list[int]:
        """
        Helper for charge_control.py to read via connection service.

        Waits for any pending write operation before reading.
        """
        await self._wait_for_write_done()

        async with self._lock_order_guard("slow"):
            client = await self.connection.get_client()
            cb_token = _CIRCUIT_BREAKER_CTX.set(self.connection.circuit_breaker)
            try:
                return await try_read_registers(
                    client, self._read_lock, 1, address, count
                )
            finally:
                try:
                    _CIRCUIT_BREAKER_CTX.reset(cb_token)
                except LookupError:
                    _LOGGER.debug(
                        "Circuit breaker context reset skipped in _read_registers "
                        "(task cancelled?)"
                    )

    async def merge_write_register(
        self,
        address: int,
        modifier: Callable[[int], int],
        label: str = "merge write",
    ) -> tuple[bool, int]:
        """Read-modify-write with per-register lock to preserve shared bits."""
        async with self._lock_order_guard("merge"):
            lock = self._merge_locks.get(address)
            if lock is None:
                async with self._rmw_dict_lock:
                    lock = self._rmw_locks.setdefault(address, asyncio.Lock())

            # Wait for any in-flight write to finish BEFORE acquiring the
            # per-address RMW lock, so the lock isn't held for up to 15s
            # while merely waiting on an unrelated pending write.
            await self._wait_for_write_done()

            async with lock:
                current_regs = await self._read_registers(address, 1)
                if not current_regs:
                    return False, 0
                current = current_regs[0]
                new_val = modifier(current)
                if new_val == current:
                    return True, current
                ok = await self._write_register(
                    address, new_val, allow_merge_locked=True
                )
                if ok:
                    _LOGGER.debug(
                        "%s: wrote merged value %s to 0x%04x", label, new_val, address
                    )
                    return True, new_val
                return False, current


# Typed config entry: runtime_data carries the hub instance.
type SAJConfigEntry = ConfigEntry[SAJModbusHub]
