"""SAJ H2 Modbus number entities."""

from __future__ import annotations
import logging
from typing import Any, TYPE_CHECKING
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.helpers.entity import EntityCategory
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from .const import DOMAIN
from .entity import SajBaseEntity
from .utils import generate_slot_definitions

if TYPE_CHECKING:
    from .hub import SAJModbusHub

_LOGGER = logging.getLogger(__name__)

# Every number shows the raw register value, the same unit its setter writes.
# Where the reader stores the register under a different key, "source" names it.
NUMBER_DEFINITIONS = [
    {
        "key": "charge_time_enable",
        "name": "Charge Time Enable",
        "min": 0,
        "max": 127,  # Changed from 1 to 127 - bitmask for 7 slots (bit 0-6)
        "step": 1,
        "default": 0,
        "unit": None,
        "setter": "set_charge_time_enable",
    },
    {
        "key": "app_mode",
        "name": "App Mode",
        "min": 0,
        "max": 12,
        "step": 1,
        "default": 0,
        "unit": None,
        "setter": "set_app_mode",
        "source": "AppMode",
        "allowed_values": [0, 1, 2, 3, 10, 12],
    },
    {
        "key": "export_limit",
        "name": "Export Limit",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 0,
        "unit": None,
        "setter": "set_export_limit",
        "source": "AntiRefluxPowerLimit",
    },
    {
        "key": "tou_outside_mode",
        "name": "TOU Outside Mode",
        "min": 0,
        "max": 1,
        "step": 1,
        "default": 0,
        "unit": None,
        "setter": "set_tou_outside_mode",
        "allowed_values": [0, 1],
    },
    {
        "key": "time_bat_dis",
        "name": "Time-Sharing Battery Discharge Allow",
        "min": 0,
        "max": 1,
        "step": 1,
        "default": 0,
        "unit": None,
        "setter": "set_time_bat_dis",
        "allowed_values": [0, 1],
    },
    {
        "key": "discharge_time_enable",
        "name": "Discharge Time Enable",
        "min": 0,
        "max": 127,
        "step": 1,
        "default": 0,
        "unit": None,
        "setter": "set_discharge_time_enable",
    },
    {
        "key": "battery_on_grid_discharge_depth",
        "name": "Battery On Grid Discharge Depth",
        "min": 5,  # protocol minimum (0x3644)
        "max": 100,
        "step": 1,
        "default": 20,
        "unit": "%",
        "setter": "set_battery_on_grid_discharge_depth",
        "source": "BatOnGridDisDepth",
    },
    {
        "key": "battery_off_grid_discharge_depth",
        "name": "Battery Off Grid Discharge Depth",
        "min": 5,  # protocol minimum (0x3645)
        "max": 100,
        "step": 1,
        "default": 20,
        "unit": "%",
        "setter": "set_battery_off_grid_discharge_depth",
        "source": "BatOffGridDisDepth",
    },
    {
        "key": "battery_capacity_charge_upper_limit",
        "name": "Battery Capacity Charge Upper Limit",
        "min": 20,  # protocol minimum (0x3646)
        "max": 100,
        "step": 1,
        "default": 100,
        "unit": "%",
        "setter": "set_battery_capacity_charge_upper_limit",
        "source": "BatcharDepth",
    },
    {
        "key": "battery_charge_power_limit",
        "name": "Battery Charge Power Limit",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 1100,
        "unit": None,
        "setter": "set_battery_charge_power_limit",
        "source": "BatChargePower",
    },
    {
        "key": "battery_discharge_power_limit",
        "name": "Battery Discharge Power Limit",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 1100,
        "unit": None,
        "setter": "set_battery_discharge_power_limit",
        "source": "BatDischargePower",
    },
    {
        "key": "grid_max_charge_power",
        "name": "Grid Max Charge Power",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 1100,
        "unit": None,
        "setter": "set_grid_max_charge_power",
        "source": "GridChargePower",
    },
    {
        "key": "grid_max_discharge_power",
        "name": "Grid Max Discharge Power",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 1100,
        "unit": None,
        "setter": "set_grid_max_discharge_power",
        "source": "GridDischargePower",
    },
    {
        "key": "passive_charge_enable",
        "name": "Passive Charge Enable",
        "min": 0,
        "max": 2,
        "step": 1,
        "default": 0,
        "unit": None,
        "setter": "set_passive_charge_enable",
    },
    {
        "key": "passive_grid_charge_power",
        "name": "Passive Grid Charge Power",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 0,
        "unit": None,
        "setter": "set_passive_grid_charge_power",
    },
    {
        "key": "passive_grid_discharge_power",
        "name": "Passive Grid Discharge Power",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 0,
        "unit": None,
        "setter": "set_passive_grid_discharge_power",
    },
    {
        "key": "passive_bat_charge_power",
        "name": "Passive Battery Charge Power",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 0,
        "unit": None,
        "setter": "set_passive_bat_charge_power",
    },
    {
        "key": "passive_bat_discharge_power",
        "name": "Passive Battery Discharge Power",
        "min": 0,
        "max": 1100,
        "step": 10,
        "default": 0,
        "unit": None,
        "setter": "set_passive_bat_discharge_power",
    },
]


class SajNumberEntity(NumberEntity, SajBaseEntity):
    """Base class for SAJ writable number entities."""

    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    # No async_update: the value is written on setup and on every change, so
    # HA's 30 s entity polling would only rewrite the unchanged state.
    _attr_should_poll = False

    def __init__(
        self,
        hub: SAJModbusHub,
        name: str,
        unique_id: str,
        min_val: float,
        max_val: float,
        step: float,
        default: float,
        device_info: dict[str, Any],
        unit: str | None = None,
    ) -> None:
        SajBaseEntity.__init__(self, hub, device_info)
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._attr_native_min_value = min_val
        self._attr_native_max_value = max_val
        self._attr_native_step = step
        self._attr_native_value = default
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self) -> float | None:
        return self._attr_native_value


class SajGenericNumberEntity(SajNumberEntity):
    """Generic class for SAJ number entities."""

    def __init__(
        self,
        hub: SAJModbusHub,
        key: str,
        name: str,
        unique_id: str,
        min_val: float,
        max_val: float,
        step: float,
        default: float,
        device_info: dict[str, Any],
        unit: str | None = None,
        set_method_name: str | None = None,
        allowed_values: list[int] | None = None,
        source: str | None = None,
    ) -> None:
        super().__init__(
            hub, name, unique_id, min_val, max_val, step, default, device_info, unit
        )
        self._key = key
        self._source = source or key
        self.set_method = getattr(hub, set_method_name) if set_method_name else None
        self._allowed_values = allowed_values

    async def async_added_to_hass(self) -> None:
        """Restore the raw register value from the hub cache if available."""
        await super().async_added_to_hass()
        current = self._hub.inverter_data.get(self._source)
        if current is not None:
            self._attr_native_value = current
            self.async_write_ha_state()

    async def async_set_native_value(self, value: float) -> None:
        # HA's number.set_value already rejects values outside min/max, so
        # only the gaps in allowed_values (e.g. app_mode 4-9) need checking.
        # Raise instead of logging: the action must fail visibly, otherwise
        # the UI and automations treat a discarded value as written.
        val = int(value)
        if self._allowed_values is not None and val not in self._allowed_values:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="value_not_allowed",
                translation_placeholders={
                    "entity": str(self._attr_name),
                    "value": str(val),
                    "allowed": ", ".join(str(v) for v in self._allowed_values),
                },
            )
        if self.set_method:
            await self.set_method(val)
        # Only after the setter accepted it, so a value the setter rejects is
        # not displayed. The setter only queues the write: if the
        # inverter later refuses it, this input keeps showing the new value
        # until it is set again (inputs are not coordinator-driven), while the
        # matching sensor keeps the real register value. The failure is logged.
        self._attr_native_value = val
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up SAJ number entities."""
    hub = entry.runtime_data
    device_info = hub.device_info

    all_definitions = (
        NUMBER_DEFINITIONS
        + generate_slot_definitions("charge")["number"]
        + generate_slot_definitions("discharge")["number"]
    )

    entities = [
        SajGenericNumberEntity(
            hub=hub,
            key=desc["key"],
            name=f"SAJ {desc['name']} (Input)",
            # Prefix from entry.data via device_info, like the sensors: hub.name
            # is the entry title, which changes when the user renames the entry.
            unique_id=f"{device_info['name']}_{desc['key']}_input",
            min_val=desc["min"],
            max_val=desc["max"],
            step=desc["step"],
            default=desc["default"],
            unit=desc["unit"],
            set_method_name=desc["setter"],
            device_info=device_info,
            allowed_values=desc.get("allowed_values"),
            source=desc.get("source"),
        )
        for desc in all_definitions
    ]

    async_add_entities(entities)
