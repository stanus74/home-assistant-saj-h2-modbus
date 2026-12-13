from __future__ import annotations
import asyncio
import logging
import time
from typing import Any
import importlib
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant
from homeassistant.components import mqtt
from pymodbus.client import AsyncModbusTcpClient as ModbusTcpClient

from .modbus_utils import (
    _connect_client_inplace,
    ConnectionCache,
    CircuitBreaker,
    ModbusCircuitBreaker,
)
from .utils import create_logged_task

# paho-mqtt is imported lazily in an executor to avoid blocking the event loop
PAHO_AVAILABLE = None  # None=unknown, True/False once attempted

_LOGGER = logging.getLogger(__name__)

# Minimum interval between two publishes of the same key. Must stay below the
# active poll interval (1 s ultra-fast / 10 s fast / 60 s slow) or updates are
# dropped instead of merely throttled.
_ULTRA_FAST_PUBLISH_INTERVAL = 0.5
_DEFAULT_PUBLISH_INTERVAL = 2.0


class ModbusConnectionManager:
    """
    Manages the Modbus TCP connection, locking, and reconnection logic.

    PERFORMANCE OPTIMIZATION: Uses connection caching to reduce redundant
    connection checks and lock acquisitions.
    """

    def __init__(self, hass: HomeAssistant, host: str, port: int):
        self.hass = hass
        self._host = host
        self._port = port
        self._connection_lock = asyncio.Lock()
        self._reconnecting = False

        # Single socket lock guarding ALL access to the one client socket:
        # reads, writes and reconnect. Because pymodbus' AsyncModbusTcpClient
        # cannot handle concurrent operations on the same TCP connection, every
        # read/write serialises on this lock, and reconnect holds it exclusively
        # so the socket is never closed under an in-flight operation.
        # Lives here (with the client) so both reconnect paths can hold it.
        self._socket_lock = asyncio.Lock()

        # ONE client object, created once and reused for the entire lifetime.
        # Reconnect = close() + connect() on this same object – never replaced.
        # This guarantees that all polling loops always reference the same socket.
        self._client: ModbusTcpClient = ModbusTcpClient(host=host, port=port, timeout=5)
        self._client._saj_host = host
        self._client._saj_port = port
        # Set for good by close() at unload. A poll or write of this hub that is
        # still running must not open the socket again – a new hub has its own
        # manager, and a revived socket here would never be closed.
        # Mirrored on the client for the retry path in modbus_utils, which only
        # sees the client.
        self._closed = False
        self._client._saj_closed = False

        # Connection cache to avoid repeated connection-state checks
        self._connection_cache = ConnectionCache(cache_ttl=30.0)

        # Per-instance circuit breaker – isolates this inverter's failure state
        # from any other configured inverter (multi-inverter setups).
        self._circuit_breaker = ModbusCircuitBreaker()

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def connected(self) -> bool:
        return self._client.connected

    @property
    def circuit_breaker(self) -> ModbusCircuitBreaker:
        """Per-instance circuit breaker for this inverter connection."""
        return self._circuit_breaker

    @property
    def socket_lock(self) -> asyncio.Lock:
        """Per-instance lock serialising all socket access (read/write/reconnect)."""
        return self._socket_lock

    async def get_client(self) -> ModbusTcpClient:
        """
        Returns the single connected client, connecting it if needed.

        Always returns the same ModbusTcpClient instance. Never creates a second one.
        """
        async with self._connection_lock:
            if self._closed:
                raise ConnectionError("Modbus connection closed (entry unloaded)")
            cached_client = await self._connection_cache.get_cached_client()
            if cached_client is not None and cached_client.connected:
                return cached_client

            async def _connect_and_cache() -> ModbusTcpClient:
                await _connect_client_inplace(self._client, self._host, self._port)
                await self._connection_cache.set_cached_client(self._client)
                return self._client

            return await self._circuit_breaker.call(
                _connect_and_cache,
                should_trip=lambda e: isinstance(e, (ConnectionError, OSError)),
            )

    async def reconnect(self) -> bool:
        """
        Forces a reconnection by closing and re-opening the single client socket.
        Never creates a new ModbusTcpClient – always reuses the same object.
        """
        if self._reconnecting or self._closed:
            return False

        async with self._connection_lock:
            if self._reconnecting or self._closed:
                return False

            self._reconnecting = True
            try:
                await self._connection_cache.invalidate()
                # Hold the socket lock so no read/write is touching the socket
                # while we close and re-open it. Lock order is always
                # _connection_lock -> _socket_lock (reads take socket_lock alone
                # after get_client() has released _connection_lock), so this
                # nesting cannot deadlock.
                async with self._socket_lock:
                    await self._close_socket()
                    await _connect_client_inplace(
                        self._client, self._host, self._port
                    )
                await self._connection_cache.set_cached_client(self._client)
                return True
            except Exception as e:
                _LOGGER.error("Reconnection failed: %s", e)
                return False
            finally:
                self._reconnecting = False

    async def _close_socket(self) -> None:
        """Close the socket on the single client without destroying the client object.

        Callers must hold ``_socket_lock``. ``AsyncModbusTcpClient.close()`` is
        synchronous and non-blocking (pymodbus 3.6.9 - 3.16) and closes the
        asyncio transport, which is only safe on the event loop thread – so it
        is called directly, not through the executor.
        """
        try:
            self._client.close()
            _LOGGER.debug("Modbus socket closed")
        except Exception as e:
            _LOGGER.warning("Error closing Modbus socket: %s", e)

    async def close(self) -> None:
        """Close the socket for good (unload); no path may reconnect it afterwards."""
        # Set before waiting for the lock, so an operation that is still
        # queued on it cannot reconnect in between.
        self._closed = True
        self._client._saj_closed = True
        await self._connection_cache.invalidate()
        # The fast loops are already stopped at unload, but a slow poll or a
        # queued write may still be on the socket; wait for its frame.
        async with self._socket_lock:
            await self._close_socket()

    async def notify_error(self) -> None:
        """Mark connection cache as immediately expired after a read/write error.

        Call this as soon as a ReconnectionNeededError is caught so that no
        concurrent task receives the now-stale cached client before reconnect()
        has finished.
        """
        await self._connection_cache.notify_error()

    async def cleanup_cache(self) -> None:
        """Clean up stale cache entries and close socket if disconnected."""
        async with self._connection_lock:
            invalidated = await self._connection_cache.cleanup_stale()
            if invalidated and not self._client.connected:
                # Same lock order as reconnect(): _connection_lock -> _socket_lock.
                async with self._socket_lock:
                    await self._close_socket()
                _LOGGER.debug("Modbus socket closed after cache cleanup")

    # No update_config(host, port): pymodbus fixes the target address when the
    # client is created, so changing it here had no effect. A host or port
    # change reloads the config entry instead (async_update_options).


class MqttCircuitBreaker(CircuitBreaker):
    """Circuit breaker pattern for MQTT publishing."""

    def __init__(self, failure_threshold: int = 5, timeout: int = 60) -> None:
        super().__init__(failure_threshold, timeout, "MQTT")


class MqttPublisher:
    """Manages MQTT publishing via HA or internal Paho client."""

    STRATEGY_HA = "HA"
    STRATEGY_PAHO = "PAHO"
    STRATEGY_NONE = "NONE"

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        user: str,
        password: str,
        topic_prefix: str,
        publish_all: bool,
        ultra_fast_enabled: bool,
        use_ha_mqtt: bool = False,
    ):
        self.hass = hass
        self._circuit_breaker = MqttCircuitBreaker(
            failure_threshold=3 if ultra_fast_enabled else 5,
            timeout=30 if ultra_fast_enabled else 60,
        )

        # Config
        self.host = host
        try:
            self.port = int(port)
        except (ValueError, TypeError):
            self.port = 1883

        self.user = user
        self.password = password
        self.publish_all = publish_all
        self.topic_prefix = (topic_prefix or "saj").strip().rstrip("/")
        self.use_ha_mqtt = use_ha_mqtt

        self.strategy = self.STRATEGY_NONE
        self._strategy_cache_key = None

        # Internal Client
        self._paho_client = None
        self._paho_started = False
        self._paho_module = None
        self._paho_available: bool | None = None
        # paho-mqtt >= 2 runs the v2 callback API (v1 is deprecated there and
        # warns even when requested explicitly); paho 1.x only has v1.
        self._paho_cb_v2 = False
        self._last_strategy_log = 0.0

        # Publish rate-limiting tracking. The interval has to stay below the
        # poll interval, otherwise it silently drops updates: with the default
        # 2 s and ultra-fast polling at 1 s, every second tick was discarded
        # and MQTT never delivered the 1 s resolution the mode promises.
        self._publish_timestamps: dict[str, float] = {}
        self._min_publish_interval: float = (
            _ULTRA_FAST_PUBLISH_INTERVAL if ultra_fast_enabled else _DEFAULT_PUBLISH_INTERVAL
        )
        self._publish_timestamps_ttl: float = 3600.0  # Prune entries idle > 1h
        self._last_publish_timestamps_cleanup: float = 0.0

        # Log throttling
        self._last_no_connection_log = 0.0

        # Re-evaluate strategy when a new HA component loads (e.g., MQTT added later)
        self._unsub_component_loaded = self.hass.bus.async_listen(
            EVENT_COMPONENT_LOADED, self._on_component_loaded
        )

        # Determine strategy immediately
        self._determine_strategy(force=True)

        # Init Paho if selected
        if self.strategy == self.STRATEGY_PAHO:
            create_logged_task(
                self.hass, self._async_init_paho_client(), logger=_LOGGER
            )

    def _strategy_key(self) -> tuple:
        """Compute strategy cache key based on relevant inputs."""
        clean_host = (self.host or "").strip().lower()
        ha_mqtt_loaded = "mqtt" in self.hass.config.components
        return (
            clean_host,
            bool(self.use_ha_mqtt),
            bool(ha_mqtt_loaded),
            bool(self._paho_available is not False),
        )

    def _is_ha_mqtt_available(self) -> bool:
        """Return True if the HA MQTT integration is loaded and available."""
        return "mqtt" in self.hass.config.components

    def _select_strategy(self, clean_host: str) -> str:
        """Derive the correct MQTT strategy from the current configuration.

        Priority order:
        1. Forced HA MQTT (use_ha_mqtt flag)
        2. Paho (explicit host, paho installed)
        3. HA MQTT (auto-detected)
        4. None (disabled)
        """
        # Priority 1: forced HA MQTT
        if self.use_ha_mqtt:
            if self._is_ha_mqtt_available():
                return self.STRATEGY_HA
            _LOGGER.warning(
                "MQTT strategy fallback: use_ha_mqtt is enabled, but HA MQTT integration is not loaded"
            )
            return self.STRATEGY_NONE

        # Priority 2: Paho with explicit host
        if clean_host:
            if self._paho_available is False:
                _LOGGER.warning(
                    "MQTT strategy fallback: host configured (%s) but paho-mqtt is not installed. "
                    "Falling back to HA MQTT (if available) or disabling MQTT.",
                    self.host,
                )
            else:
                return self.STRATEGY_PAHO

        # Priority 3: HA MQTT auto-detected
        if self._is_ha_mqtt_available():
            return self.STRATEGY_HA

        # Priority 4: disabled
        return self.STRATEGY_NONE

    def _determine_strategy(self, force: bool = False):
        """Decide once which MQTT strategy to use with minimal logging."""
        cache_key = self._strategy_key()
        if not force and cache_key == self._strategy_cache_key:
            return
        self._strategy_cache_key = cache_key

        # Normalise and sanitise host input
        clean_host = (self.host or "").strip().lower()
        if clean_host in {"disable", "disabled", "off", "none", "false"}:
            clean_host = ""
        if not clean_host:
            self.host = ""

        # When use_ha_mqtt is active, never fall back to Paho
        if self.use_ha_mqtt:
            self.host = ""
            clean_host = ""

        new_strategy = self._select_strategy(clean_host)

        if new_strategy == self.STRATEGY_PAHO:
            self._log_strategy(
                new_strategy,
                f"MQTT Strategy Selected: Internal Paho Client (Custom Host configured: {self.host}:{self.port})",
                f"MQTT Strategy remains Paho (Host: {self.host}:{self.port})",
            )
        elif new_strategy == self.STRATEGY_HA:
            self._log_strategy(
                new_strategy,
                "MQTT Strategy Selected: Home Assistant Native Integration"
                if not self.use_ha_mqtt
                else "MQTT Strategy Selected: Forced Home Assistant MQTT (use_ha_mqtt enabled)",
                "MQTT Strategy remains HA"
                if not self.use_ha_mqtt
                else "MQTT Strategy remains HA (use_ha_mqtt enabled)",
            )
            if (
                new_strategy == self.STRATEGY_HA
                and not self.use_ha_mqtt
                and (self.user or self.password)
            ):
                _LOGGER.warning(
                    "CONFIG WARNING: MQTT User/Pass are set in SAJ config, but ignored because HOST IP is missing/disabled. "
                    "Using HA Integration instead. If you want direct connection, enter the IP. If not, ignore this."
                )
        else:
            self._log_strategy(
                new_strategy,
                "MQTT Strategy Selected: Disabled (No config, no HA MQTT found)",
                "MQTT Strategy remains disabled",
            )

        self.strategy = new_strategy

    def _log_strategy(self, new_strategy: str, info_msg: str, debug_msg: str):
        now = time.monotonic()
        if new_strategy != self.strategy:
            # Only escalate to INFO if last strategy log is older than 2s; otherwise DEBUG to avoid bursts
            if now - self._last_strategy_log > 2:
                _LOGGER.info(info_msg)
            else:
                _LOGGER.debug(info_msg)
            self._last_strategy_log = now
        else:
            _LOGGER.debug(debug_msg)

    async def _async_load_paho_module(self) -> bool:
        """Load paho.mqtt.client in executor to avoid blocking the event loop."""
        if self._paho_available is not None:
            return bool(self._paho_available)

        def _import_paho():
            return importlib.import_module("paho.mqtt.client")

        try:
            self._paho_module = await self.hass.async_add_executor_job(_import_paho)
            self._paho_available = True
            return True
        except ImportError:
            self._paho_available = False
            return False

    async def _async_init_paho_client(self) -> None:
        """Initialize Paho client if configured."""
        if not self.host:
            return

        if not await self._async_load_paho_module():
            _LOGGER.warning(
                "MQTT strategy fallback: host configured (%s) but paho-mqtt is not installed. "
                "Falling back to HA MQTT (if available) or disabling MQTT.",
                self.host,
            )
            prev_strategy = self.strategy
            self._determine_strategy(force=True)
            if self.strategy != prev_strategy:
                await self.stop_paho()
            return

        try:
            # Basic init. paho >= 2 has CallbackAPIVersion; ask for v2, the only
            # version without a DeprecationWarning. paho 1.x: plain Client().
            cb_api = getattr(self._paho_module, "CallbackAPIVersion", None)
            if cb_api is not None:
                self._paho_client = self._paho_module.Client(
                    callback_api_version=cb_api.VERSION2
                )
                self._paho_cb_v2 = True
            else:
                self._paho_client = self._paho_module.Client()
                self._paho_cb_v2 = False

            # Setup Callbacks for Debugging
            self._paho_client.on_connect = self._on_paho_connect
            self._paho_client.on_disconnect = self._on_paho_disconnect

            # Auth
            auth_status = "without Auth"
            if self.user:
                self._paho_client.username_pw_set(self.user, self.password)
                auth_status = f"with Auth (User: {self.user})"

            _LOGGER.debug(
                "Internal MQTT client initialized %s (waiting for connect)", auth_status
            )
        except Exception as e:
            _LOGGER.error("Failed to init internal MQTT: %s", e)

    async def _publish_paho(self, topic: str, payload: str) -> None:
        """Publish via Paho client in executor."""
        if not self._paho_client:
            return
        await self.hass.async_add_executor_job(
            self._paho_client.publish, topic, payload, 0, True
        )

    def _on_paho_connect(self, client, userdata, flags, rc, *args):
        """Callback for Paho connection result.

        Same position in both callback APIs: v1 passes an int rc, v2 a
        ReasonCode (compares equal to its int value).
        """
        # v1 rc: 0=Success, 1=Protocol wrong, 2=ID rejected, 3=Server unavailable,
        # 4=Bad user/pass, 5=Not authorized. v2 maps 4/5 to the MQTT 5 reason
        # codes 134 (bad user name or password) / 135 (not authorized).
        if rc == 0:
            _LOGGER.info(
                "Paho MQTT: Connected successfully to %s:%s", self.host, self.port
            )
        elif rc in (4, 5, 134, 135):
            _LOGGER.error(
                "Paho MQTT: Auth failed (rc=%s). Check Username/Password in SAJ Config!",
                rc,
            )
        else:
            _LOGGER.error("Paho MQTT: Connection failed with return code %s", rc)

    def _on_paho_disconnect(self, client, userdata, *args):
        """Callback for Paho disconnect.

        v1: (client, userdata, rc[, properties]);
        v2: (client, userdata, disconnect_flags, reason_code, properties).
        """
        rc = args[1] if self._paho_cb_v2 else args[0]
        if rc != 0:
            _LOGGER.warning("Paho MQTT: Disconnected unexpectedly (rc=%s)", rc)

    async def update_config(
        self,
        host,
        port,
        user,
        password,
        topic_prefix,
        publish_all,
        ultra_fast_enabled,
        use_ha_mqtt=False,
    ):
        """Updates MQTT configuration and re-inits client if needed (logs only on change)."""
        try:
            new_port = int(port)
        except (ValueError, TypeError):
            new_port = 1883

        # If HA MQTT is forced, ignore provided host to prevent Paho fallback
        incoming_host = "" if use_ha_mqtt else host

        # Check if critical connection params changed
        connection_changed = (
            incoming_host != self.host
            or new_port != self.port
            or user != self.user
            or password != self.password
            or topic_prefix != self.topic_prefix
            or publish_all != self.publish_all
            or use_ha_mqtt != self.use_ha_mqtt
        )

        self.host = incoming_host
        self.port = new_port
        self.user = user
        self.password = password
        self.topic_prefix = (topic_prefix or "saj").strip().rstrip("/")
        self.publish_all = publish_all
        self.use_ha_mqtt = use_ha_mqtt

        if connection_changed:
            _LOGGER.debug("MQTT Config updated. Prefix: '%s'", self.topic_prefix)

        # Update CB
        self._circuit_breaker.failure_threshold = 3 if ultra_fast_enabled else 5
        self._circuit_breaker.timeout = 30 if ultra_fast_enabled else 60

        # Keep the publish rate limit in sync with the poll mode (see __init__)
        self._min_publish_interval = (
            _ULTRA_FAST_PUBLISH_INTERVAL if ultra_fast_enabled else _DEFAULT_PUBLISH_INTERVAL
        )

        # Re-evaluate strategy only when strategy inputs change
        prev_strategy = self.strategy
        self._determine_strategy(force=False)
        strategy_changed = self.strategy != prev_strategy

        # Handle Strategy Switch or Config Change
        if self.strategy == self.STRATEGY_PAHO:
            if connection_changed or strategy_changed or not self._paho_client:
                await self.stop_paho()
                create_logged_task(
                    self.hass, self._async_init_paho_client(), logger=_LOGGER
                )
        else:
            # If we switched away from Paho, stop it
            if prev_strategy == self.STRATEGY_PAHO:
                await self.stop_paho()

    async def publish_data(self, data: dict[str, Any], force: bool = False) -> None:
        """Publishes dictionary data to MQTT based on selected strategy."""
        if not data or self.strategy == self.STRATEGY_NONE:
            return

        messages = []
        now = time.monotonic()

        # Opportunistically prune stale entries so the dict doesn't grow
        # unbounded if sensor keys change over the integration's lifetime.
        if now - self._last_publish_timestamps_cleanup > self._publish_timestamps_ttl:
            self._last_publish_timestamps_cleanup = now
            stale_keys = [
                key
                for key, ts in self._publish_timestamps.items()
                if now - ts > self._publish_timestamps_ttl
            ]
            for key in stale_keys:
                del self._publish_timestamps[key]

        for key, value in data.items():
            if value is None:
                # No current reading (e.g. Meter B off wire) – don't send "None".
                continue
            safe_key = key.split("/")[-1] if "/" in key else key

            # Skip if value interval has not elapsed
            prev_ts = self._publish_timestamps.get(safe_key, 0.0)
            if not force and now - prev_ts < self._min_publish_interval:
                continue

            messages.append((safe_key, str(value)))

        if not messages:
            return

        for key, _ in messages:
            self._publish_timestamps[key] = time.monotonic()

        # STRATEGY 1: HA MQTT
        if self.strategy == self.STRATEGY_HA:
            try:
                is_connected = False
                try:
                    is_connected = mqtt.is_connected(self.hass)
                except Exception:
                    is_connected = False

                if is_connected:
                    for key, payload in messages:
                        topic = f"{self.topic_prefix}/{key}"
                        await self._circuit_breaker.call(
                            mqtt.async_publish, self.hass, topic, payload, 0, True
                        )
                else:
                    # Log throttling
                    now = time.monotonic()
                    if now - self._last_no_connection_log > 60:
                        msg = (
                            "MQTT ERROR: Strategy is 'Home Assistant', but HA MQTT is NOT CONNECTED.\n"
                            "Action required:\n"
                            "1. Go to Settings -> Devices -> MQTT in Home Assistant and fix the connection there."
                        )
                        # Specific hint if user credentials exist in SAJ config
                        if self.user or self.password:
                            msg += (
                                "\n2. OR: You entered User/Password in SAJ Config but disabled the Host IP.\n"
                                "   -> If you wanted to use the Internal Client, put the Broker IP back into the 'MQTT Host' field."
                            )

                        _LOGGER.error(msg)
                        self._last_no_connection_log = now
            except Exception as e:
                _LOGGER.debug("HA MQTT publish failed: %s", e)
            return

        # STRATEGY 2: PAHO (Internal)
        if self.strategy == self.STRATEGY_PAHO and self._paho_client:
            try:
                if not self._paho_started:
                    _LOGGER.info(
                        "Paho MQTT: Starting connection loop to %s:%s",
                        self.host,
                        self.port,
                    )
                    self._paho_client.connect_async(self.host, self.port)
                    self._paho_client.loop_start()
                    self._paho_started = True

                # Check connection status
                if not self._paho_client.is_connected():
                    return

                for key, payload in messages:
                    await self._circuit_breaker.call(
                        self._publish_paho,
                        f"{self.topic_prefix}/{key}",
                        payload,
                    )
            except Exception as e:
                _LOGGER.warning("Internal MQTT publish failed: %s", e)

    def _on_component_loaded(self, event: Any) -> None:
        """Re-evaluate MQTT strategy when a new HA component is loaded."""
        if event.data.get("component") == "mqtt":
            _LOGGER.debug("HA MQTT component loaded – re-evaluating MQTT strategy")
            self._determine_strategy(force=True)

    async def stop_paho(self):
        """Stops only the internal Paho client (keeps event subscriptions).

        Used on strategy/config switches, where the component-loaded listener
        must survive so a later HA MQTT load can still re-evaluate the strategy.
        """
        if self._paho_client and self._paho_started:
            _LOGGER.info("Paho MQTT: Stopping client")
            self._paho_started = False
            client = self._paho_client
            # loop_stop() joins the Paho network thread and can block briefly;
            # run both calls in the executor so the event loop isn't blocked.
            await self.hass.async_add_executor_job(client.loop_stop)
            await self.hass.async_add_executor_job(client.disconnect)

    async def stop(self):
        """Full teardown: stops the Paho client and cleans up subscriptions.

        Only call this on final unload – it detaches the component-loaded
        listener permanently.
        """
        if self._unsub_component_loaded:
            self._unsub_component_loaded()
            self._unsub_component_loaded = None
        await self.stop_paho()
