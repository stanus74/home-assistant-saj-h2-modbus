from __future__ import annotations

import logging
import time
from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .entity import SajBaseEntity
from .hub import SAJModbusHub

_LOGGER = logging.getLogger(__name__)

PASSIVE_SWITCH_KEYS = {"passive_charge", "passive_discharge"}
PASSIVE_MODE_TARGETS = {
    "passive_charge": 2,
    "passive_discharge": 1,
}
PASSIVE_MODE_PENDING_ATTR = "_pending_passive_mode_state"

SWITCH_DEFINITIONS = [
    {
        "key": "charging",
        "name": "Charging Control",
        "unique_id_suffix": "_control",
    },
    {
        "key": "discharging",
        "name": "Discharging Control",
        "unique_id_suffix": "_control",
    },
    {
        "key": "passive_charge",
        "name": "Passive Charge Control",
        "unique_id_suffix": "_passive_charge_control",
    },
    {
        "key": "passive_discharge",
        "name": "Passive Discharge Control",
        "unique_id_suffix": "_passive_discharge_control",
    },
]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up SAJ switches."""
    hub = entry.runtime_data
    device_info = hub.device_info

    entities = []
    for desc in SWITCH_DEFINITIONS:
        entity = BaseSajSwitch(
            hub=hub,
            device_info=device_info,
            description=desc,
        )
        entities.append(entity)

    async_add_entities(entities)

    _LOGGER.info("Added SAJ switches")


class BaseSajSwitch(CoordinatorEntity, SwitchEntity, SajBaseEntity):
    def __init__(self, hub: SAJModbusHub, device_info, description: dict):
        super().__init__(hub)
        SajBaseEntity.__init__(self, hub, device_info)
        self._definition = description
        self._switch_type = description["key"]
        self._pending_attr = (
            PASSIVE_MODE_PENDING_ATTR
            if self._switch_type in PASSIVE_SWITCH_KEYS
            else f"_pending_{self._switch_type}_state"
        )
        # Prefix from entry.data via device_info, like the sensors: hub.name
        # is the entry title, which changes when the user renames the entry.
        self._attr_unique_id = (
            f"{device_info['name']}_{self._switch_type}"
            f"{description['unique_id_suffix']}"
        )
        # has_entity_name lets HA prefix the device name itself. Without it the
        # name was built as "<device> <label>" and HA prefixed the device again,
        # so the UI showed "SAJ H2 SAJ H2 Charging Control". unique_id is
        # deliberately left untouched: display names may change, entity_ids are
        # registry-persisted and keep working.
        self._attr_has_entity_name = True
        self._attr_name = description["name"]
        self._attr_entity_registry_enabled_default = True
        self._attr_assumed_state = True
        self._attr_should_poll = False
        self._last_switch_time = 0
        self._switch_timeout = 2

    @property
    def is_on(self) -> bool:
        """Return true if switch is on.

        Charging/Discharging require AppMode=1 in addition to their bitmasks.
        Passive switches retain the legacy register-only behavior.
        """
        try:
            data = self._hub.inverter_data

            if self._switch_type == "charging":
                return self._is_power_state_active("charging_enabled")

            elif self._switch_type == "discharging":
                return self._is_power_state_active("discharging_enabled")

            elif self._switch_type in PASSIVE_SWITCH_KEYS:
                passive_state = data.get("passive_charge_enable")
                if passive_state is None:
                    return False
                return passive_state == PASSIVE_MODE_TARGETS[self._switch_type]

        except Exception as e:
            _LOGGER.warning("Error getting %s state: %s", self._switch_type, e)
            return False

        # Fallback (should never reach here with current switch types)
        return False

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def extra_state_attributes(self):
        pending = getattr(self._hub, self._pending_attr, None)
        attrs = {"pending_write": pending is not None}
        if self._switch_type in PASSIVE_SWITCH_KEYS:
            attrs["passive_mode_value"] = self._hub.inverter_data.get(
                "passive_charge_enable"
            )
        return attrs

    async def _set_state(self, desired_state: bool) -> None:
        """Set the switch state with shared logic.

        Sets pending state and triggers processing in next update cycle.
        Does NOT apply optimistic updates to avoid conflicts with card slot configurations.
        """
        # A charging/discharging switch shows OFF whenever AppMode != 1, even
        # with its time-enable bitmask still set – and the inverter keeps
        # running those slots. Turning it OFF must then still clear the mask,
        # so only skip when the mask is already clear as well.
        mask_still_set = (
            not desired_state
            and self._switch_type in ("charging", "discharging")
            and bool(self._hub.inverter_data.get(f"{self._switch_type}_enabled"))
        )
        if self.is_on == desired_state and not mask_still_set:
            _LOGGER.debug(
                "%s already %s",
                self._switch_type.capitalize(),
                "on" if desired_state else "off",
            )
            return

        self._ensure_switch_allowed()

        try:
            _LOGGER.debug(
                "%s turned %s",
                self._switch_type.capitalize(),
                "ON" if desired_state else "OFF",
            )
            if self._switch_type in PASSIVE_SWITCH_KEYS:
                if not await self._handle_passive_mode_state(desired_state):
                    return
            else:
                setter = getattr(self._hub, f"set_{self._switch_type}", None)
                if setter is None:
                    _LOGGER.error("Hub missing setter for %s", self._switch_type)
                    return
                await setter(desired_state)

            self._last_switch_time = time.monotonic()
            pending_value = getattr(self._hub, self._pending_attr, None)
            _LOGGER.debug("Pending %s set to: %s", self._pending_attr, pending_value)

            # UI will show pending status via extra_state_attributes
            self.async_write_ha_state()
            _LOGGER.debug(
                "Pending %s setting will be processed in next update cycle",
                self._switch_type,
            )
        except Exception as e:
            _LOGGER.error("Failed to set %s state: %s", self._switch_type, e)
            raise

    async def _handle_passive_mode_state(self, desired_state: bool) -> bool:
        hub_method = getattr(self._hub, "set_passive_mode", None)
        if hub_method is None:
            _LOGGER.error("Passive mode control not supported by hub")
            return False
        target_value = PASSIVE_MODE_TARGETS[self._switch_type] if desired_state else 0
        await hub_method(target_value)
        return True

    async def async_turn_on(self, **kwargs) -> None:
        await self._set_state(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set_state(False)

    def _is_power_state_active(self, state_key: str) -> bool:
        """Check cached bitmask + AppMode for charging/discharging switches."""
        data = self._hub.inverter_data
        state_value = bool(data.get(state_key))
        app_mode_value = int(data.get("AppMode", 0))
        return state_value and app_mode_value == 1

    def _ensure_switch_allowed(self) -> None:
        """Reject a toggle inside the cooldown with a visible error.

        Logging and returning made the action report success while nothing
        was switched, so an automation toggling quickly lost the command.
        """
        elapsed = time.monotonic() - self._last_switch_time
        if elapsed < self._switch_timeout:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="switch_cooldown",
                translation_placeholders={
                    "entity": str(self._attr_name),
                    "seconds": f"{self._switch_timeout - elapsed:.1f}",
                },
            )
