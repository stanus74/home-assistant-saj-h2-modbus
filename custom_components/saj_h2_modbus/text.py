"""Platform for writable SAJ Modbus time entities."""

from __future__ import annotations

import datetime
import re
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.components.text import TextEntity

from .const import DOMAIN
from .entity import SajBaseEntity
from .utils import generate_slot_definitions

_LOGGER = logging.getLogger(__name__)

# Removed old TEXT_DEFINITIONS - now handled dynamically


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the writable time entities for Charge and Discharge."""
    hub = entry.runtime_data
    device_info = hub.device_info

    slot_definitions = (
        generate_slot_definitions("charge")["text"]
        + generate_slot_definitions("discharge")["text"]
    )

    entities = [
        SajTimeTextEntity(
            hub=hub,
            key=desc["key"],
            source=desc.get("source"),
            name=f"SAJ {desc['name']} (Time)",
            # Prefix from entry.data via device_info, like the sensors: hub.name
            # is the entry title, which changes when the user renames the entry.
            unique_id=f"{device_info['name']}{desc['unique_id_suffix']}",
            set_method=getattr(hub, desc["setter"]),
            device_info=device_info,
        )
        for desc in slot_definitions
    ]

    async_add_entities(entities)


_DEFAULT_TIMES = {"charge": ("01:00", "01:10"), "discharge": ("02:00", "02:10")}


class SajTimeTextEntity(TextEntity, SajBaseEntity):
    """Base class for SAJ writable time entities."""

    def __init__(self, hub, key, name, unique_id, set_method, device_info, source=None):
        """Initialize the entity."""
        SajBaseEntity.__init__(self, hub, device_info)
        self._key = key
        self._source = source or key
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._attr_should_poll = False
        # Default times: charge slots start at 01:00/01:10, discharge slots at
        # 02:00/02:10; "start"/"end" pick which of the pair applies, anything
        # else (e.g. a future slot naming) falls back to the start time.
        name_lower = name.lower()
        start_default, end_default = _DEFAULT_TIMES[
            "discharge" if "discharge" in name_lower else "charge"
        ]
        self._attr_native_value = (
            end_default if "end" in name_lower else start_default
        )
        # Regex that enforces HH:MM: Hours from 00 to 23, minutes from 00 to 59
        self._attr_pattern = r"^(0[0-9]|1[0-9]|2[0-3]):([0-5][0-9])$"
        self._attr_mode = "text"
        self.set_method = set_method

    async def async_added_to_hass(self) -> None:
        """Restore the current time from the hub cache if available."""
        await super().async_added_to_hass()
        current = self._hub.inverter_data.get(self._source)
        if isinstance(current, int):
            self._attr_native_value = f"{(current >> 8) & 0xFF:02d}:{current & 0xFF:02d}"
            self.async_write_ha_state()
        elif isinstance(current, str) and re.match(self._attr_pattern, current):
            self._attr_native_value = current
            self.async_write_ha_state()

    async def async_set_value(self, value) -> None:
        """Set a new time value (Format 'HH:MM')."""
        # If value is a datetime.time object, convert it
        if isinstance(value, datetime.time):
            value = value.strftime("%H:%M")

        # HA's text.set_value service already enforces the pattern; this guard
        # only matters for callers that bypass it, and must not fail silently.
        if not isinstance(value, str) or not re.match(self._attr_pattern, value):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_time_format",
                translation_placeholders={
                    "entity": str(self._attr_name),
                    "value": str(value),
                },
            )

        await self.set_method(value)
        self._attr_native_value = value
        self.async_write_ha_state()
