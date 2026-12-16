"""The MirAIe climate platform."""

from __future__ import annotations
import asyncio
import time
from typing import Any
from miraie_ac import (
    Device as MirAIeDevice,
    MirAIeHub,
    HVACMode as MHVACMode,
    FanMode,
    SwingMode,
    PresetMode,
    ConvertiMode,
)

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
    PRESET_ECO,
    PRESET_BOOST,
    PRESET_NONE,
    FAN_AUTO,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_HIGH,
    FAN_OFF,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, PRECISION_WHOLE, PRECISION_HALVES, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    PRESET_CLEAN,
    V0,
    V1,
    V2,
    V3,
    V4,
    V5,
    H0,
    H1,
    H2,
    H3,
    H4,
    H5,
    SWING_AUTO,
    SWING_V_LIST,
    SWING_H_LIST,
    SWING_V_TO_CODE,
    SWING_CODE_TO_V_FRIENDLY,
    SWING_H_TO_CODE,
    SWING_CODE_TO_H_FRIENDLY,
    CONVERTI_8IN1_PRESET_MODES,
    CONVERTI_7IN1_PRESET_MODES,
    get_converti_preset_modes,
    supports_heat_mode,
)


from .logger import LOGGER
from .utils import (
    get_devices_for_entry,
    async_attach_blaster_listener,
    is_ir_only_entry,
    safe_async_write_ha_state,
    is_device_available,
    restore_coordinator_state,
    build_device_info,
)

PARALLEL_UPDATES = 0
_HAS_NATIVE_TEMPERATURE = hasattr(ClimateEntity, "native_temperature_unit")

async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:

    """Set up the MirAIe Climate Hub."""
    hub: MirAIeHub = entry.runtime_data
    coordinators = getattr(hub, "coordinators", {})
    devices = get_devices_for_entry(hub, entry)

    entities = [MirAIeClimate(device, entry, coordinators.get(device.id)) for device in devices]

    async_add_entities(entities)



class MirAIeClimate(ClimateEntity):
    """Representation of a MirAIe Climate."""

    def __init__(self, device: MirAIeDevice, entry: ConfigEntry | None = None, coordinator=None) -> None:
        self.device = device
        self.entry = entry
        self.coordinator = coordinator
        self._attr_should_poll: bool = False
        self._attr_has_entity_name: bool = True
        self._attr_name: str | None = None

        model_number = getattr(getattr(device, "details", None), "model_number", None)

        has_heat = supports_heat_mode(model_number)
        has_h_vane = True
        converti_presets = get_converti_preset_modes(model_number)

        if coordinator and hasattr(coordinator, "capabilities") and coordinator.capabilities and "h_vane_enabled" in coordinator.capabilities:
            has_h_vane = bool(coordinator.capabilities.get("h_vane_enabled"))
        elif getattr(device, "supports_horizontal_swing", None) is True:
            has_h_vane = True
        elif getattr(device, "supports_horizontal_swing", None) is False:
            has_h_vane = False

        if coordinator and hasattr(coordinator, "capabilities") and coordinator.capabilities and "converti_type" in coordinator.capabilities:
            caps = coordinator.capabilities
            c_tier = str(caps.get("converti_type"))
            if c_tier == "none":
                converti_presets = []
            elif c_tier == "8-in-1":
                converti_presets = list(CONVERTI_8IN1_PRESET_MODES)
            elif c_tier == "7-in-1":
                converti_presets = list(CONVERTI_7IN1_PRESET_MODES)
        elif getattr(device, "supports_convertible", None) is False:
            converti_presets = []
        elif getattr(device, "convertible_profile_name", None) == "Converti8":
            converti_presets = list(CONVERTI_8IN1_PRESET_MODES)
        elif getattr(device, "convertible_profile_name", None) in ("Converti7", "Converti4"):
            converti_presets = list(CONVERTI_7IN1_PRESET_MODES)

        if coordinator and hasattr(coordinator, "capabilities") and coordinator.capabilities:
            caps = coordinator.capabilities
            if "has_heat_mode" in caps:
                has_heat = bool(caps["has_heat_mode"])

        t_caps = coordinator.get_transport_caps() if coordinator and hasattr(coordinator, "get_transport_caps") else {}
        is_matter_only = isinstance(t_caps, dict) and t_caps.get("is_matter_only_configured") is True

        if is_matter_only:
            self._attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL]
            self._base_preset_modes = [PRESET_NONE]
            self._attr_fan_mode = "auto"
            self._attr_fan_modes = [FAN_AUTO, FAN_LOW, FAN_MEDIUM, FAN_HIGH, "quiet"]
            self._attr_swing_modes = []
            self._attr_swing_horizontal_modes = []
            self._attr_supported_features = (
                ClimateEntityFeature.TARGET_TEMPERATURE
                | ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.TURN_ON
            )
        else:
            self._attr_hvac_modes = [
                HVACMode.AUTO,
                HVACMode.COOL,
            ]
            if has_heat:
                self._attr_hvac_modes.append(HVACMode.HEAT)
            self._attr_hvac_modes += [
                HVACMode.OFF,
                HVACMode.DRY,
                HVACMode.FAN_ONLY,
            ]

            self._base_preset_modes = [
                PRESET_NONE,
                PRESET_ECO,
                PRESET_BOOST,
            ] + converti_presets

            self._attr_fan_mode = "auto"
            self._attr_fan_modes = [
                FAN_AUTO,
                FAN_LOW,
                FAN_MEDIUM,
                FAN_HIGH,
                "quiet",
            ]
            self._attr_swing_modes = list(SWING_V_LIST)

            features = (
                ClimateEntityFeature.TARGET_TEMPERATURE
                | ClimateEntityFeature.FAN_MODE
                | ClimateEntityFeature.PRESET_MODE
                | ClimateEntityFeature.SWING_MODE
                | ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.TURN_ON
            )

            if has_h_vane:
                self._attr_swing_horizontal_modes = list(SWING_H_LIST)
                features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE
            else:
                self._attr_swing_horizontal_modes = []

            self._attr_supported_features = features
        self._attr_max_temp = 30.0
        self._attr_min_temp = 16.0
        self._attr_target_temperature_step = getattr(device, "target_temperature_step", 1.0)
        self._enable_turn_on_off_backwards_compatibility = False
        if _HAS_NATIVE_TEMPERATURE:
            self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        else:
            self._attr_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_precision = PRECISION_WHOLE
        self._attr_unique_id = device.id
        self._auto_mode_switch_time: float = 0.0
        self._pending_auto_temp_task: asyncio.Task | None = None
        self._pending_auto_temp_prev_state: dict[str, Any] | None = None

    async def _send_command_via_hybrid(
        self,
        mode: str | None = None,
        temp: int | float | None = None,
        fan: str | None = None,
        v_vane: str | None = None,
        h_vane: str | None = None,
        eco: bool | None = None,
        nanoe: bool | None = None,
        preset: str | None = None,
        cloud_coro=None,
        udp_cmd_dict: dict | None = None,
        prev_state: dict[str, Any] | None = None,
    ) -> None:
        """Route command through Hybrid Coordinator based on decoupled transport priorities.

        Strictly respects Primary -> Secondary failover order. If UDP is primary
        and IR is secondary, Cloud MQTT is never touched upon failure.
        """
        coord = getattr(self, "coordinator", None)
        hub = getattr(coord, "hub", None) if coord else None
        broker = getattr(hub, "broker", None) if hub else None
        broker_connected = broker.connected.is_set() if (broker and hasattr(broker, "connected")) else True
        is_cloud_offline = (not getattr(getattr(self.device, "status", None), "is_online", True)) or (not broker_connected)

        primary = getattr(coord, "primary_backend", "cloud") if coord else "cloud"
        secondary = getattr(coord, "secondary_backend", None) if coord else None

        # Build candidate priority list (deduplicating while preserving order)
        order = []
        for b in [primary, secondary]:
            if b and b != "none" and b not in order:
                order.append(b)

        # Preserve legacy Cloud fallback for older IR-primary entries without explicit secondary backend
        if primary == "ir" and not secondary and getattr(coord, "has_wifi", False) and "cloud" not in order:
            order.append("cloud")

        if not order:
            order = ["cloud"]

        if prev_state is None and coord and isinstance(getattr(coord, "state", None), dict):
            prev_state = dict(coord.state)

        # Optimistic UI update
        if coord:
            origin_label = "Local UDP" if primary == "local_udp" else ("IR" if primary == "ir" else "Cloud")
            coord.async_optimistic_update(
                mode=mode,
                target_temp=int(temp) if temp is not None else None,
                fan=fan,
                v_vane=v_vane,
                h_vane=h_vane,
                eco=eco,
                nanoe=nanoe,
                preset=preset,
                origin=origin_label,
            )
            if hasattr(self, "async_write_ha_state"):
                try:
                    self.async_write_ha_state()
                except Exception:
                    pass

        async def _try_udp() -> bool:
            if not getattr(self.device, "supports_local_udp", False) or not getattr(self.device, "udp_transport", None):
                return False
            cmd = dict(udp_cmd_dict) if udp_cmd_dict else {}
            if not cmd:
                if mode is not None:
                    cmd["ps"] = "off" if mode == "off" else "on"
                    if mode != "off":
                        cmd["acmd"] = mode
                if temp is not None:
                    cmd["actmp"] = str(int(temp) if float(temp).is_integer() else temp)
                if fan is not None:
                    cmd["acfs"] = fan
                if v_vane is not None:
                    cmd["acvs"] = 0 if str(v_vane).lower() in ("v0", "auto") else int(str(v_vane).replace("V", ""))
                if h_vane is not None:
                    cmd["achs"] = 0 if str(h_vane).lower() in ("h0", "auto") else int(str(h_vane).replace("H", ""))
                if preset is not None:
                    p = str(preset).lower()
                    if p in ("eco",):
                        cmd.update({"acem": "on", "acpm": "off", "acec": "off"})
                    elif p in ("powerful", "boost"):
                        cmd.update({"acpm": "on", "acem": "off", "acec": "off"})
                    elif p in ("clean",):
                        cmd.update({"acec": "on", "acpm": "off", "acem": "off"})
                    elif p.startswith("converti_") or p.startswith("cv_"):
                        try:
                            c_val = int(p.split("_")[1])
                            cmd.update({"cnv": c_val, "acem": "off", "acpm": "off"})
                        except (IndexError, ValueError):
                            pass
                    elif p in ("none", "off", "0"):
                        cmd.update({"acpm": "off", "acem": "off", "acec": "off"})
                if eco is not None:
                    cmd.update({"acem": "on" if eco else "off"})
                if nanoe is not None:
                    cmd.update({"acng": "on" if nanoe else "off"})
            ctrl = getattr(coord, "controller_id", "ha") if coord else "ha"
            try:
                LOGGER.info("Device %s: Dispatching command via Local UDP: %s (cnt=%s)", self.device.id, cmd, ctrl)
                try:
                    res = await self.device.send_udp_command(cmd, controller=ctrl)
                except TypeError:
                    res = await self.device.send_udp_command(cmd)
                LOGGER.debug("Device %s: Local UDP command succeeded: %s", self.device.id, res)
                return True
            except Exception as err:
                LOGGER.warning("Device %s: Local UDP command failed: %s", self.device.id, err)
                return False

        async def _try_ir(origin: str) -> bool:
            if not coord or not getattr(coord, "blaster_entity_id", None):
                return False
            LOGGER.info("Device %s: Dispatching command via IR blaster (%s)", self.device.id, origin)
            return await coord.async_dispatch_ir_command(
                mode=mode,
                target_temp=int(temp) if temp is not None else None,
                fan=fan,
                v_vane=v_vane,
                h_vane=h_vane,
                eco=eco,
                nanoe=nanoe,
                preset=preset,
                origin=origin,
            )

        async def _try_matter() -> bool:
            if not coord or not getattr(coord, "matter_entity_id", None):
                return False
            # Delegate non-Matter modes/features to secondary transport
            if mode is not None and str(mode).lower() not in ("off", "cool"):
                return False
            if any(v is not None for v in (v_vane, h_vane, eco, nanoe, preset)):
                return False
            pwr = ("off" if mode == "off" else "on") if mode is not None else None
            return await coord.async_dispatch_matter_command(
                power=pwr,
                hvac_mode=mode,
                temperature=temp,
                fan_mode=fan,
            )

        async def _try_cloud() -> bool:
            if not cloud_coro or is_cloud_offline:
                return False
            try:
                LOGGER.info("Device %s: Dispatching command via Cloud MQTT", self.device.id)
                await cloud_coro
                return True
            except Exception as err:
                LOGGER.warning("Device %s: Cloud command failed: %s", self.device.id, err)
                return False

        # Attempt backends in strictly configured sequence
        cloud_coro_awaited = False
        try:
            for idx, backend in enumerate(order):
                is_fallback = (idx > 0)
                if is_cloud_offline and backend == "ir":
                    origin_name = "IR Failover (Offline)"
                elif is_fallback and backend == "ir":
                    origin_name = f"IR Failover ({order[idx-1]} failed)"
                else:
                    origin_name = "IR Blaster"

                if backend == "local_udp":
                    if await _try_udp():
                        if coord:
                            coord.state["last_controlled_by"] = "Local UDP"
                        return
                elif backend == "ir":
                    if await _try_ir(origin_name):
                        return
                elif backend == "matter":
                    if await _try_matter():
                        return
                elif backend == "cloud":
                    cloud_coro_awaited = True
                    if await _try_cloud():
                        if coord:
                            coord.state["last_controlled_by"] = "Cloud"
                        return
                    elif secondary != "none" and getattr(coord, "hybrid_submode", "auto") == "auto" and getattr(coord, "blaster_entity_id", None) and "ir" not in order[idx+1:]:
                        # Proactive offline failover to IR if Cloud fails/offline and IR is not explicitly ordered next
                        if await _try_ir("IR Failover (Offline)"):
                            return

            LOGGER.error("Device %s: All configured transports failed (%s)", self.device.id, order)
            restore_coordinator_state(coord, prev_state, self)
            raise HomeAssistantError(
                f"Failed to send command to {self.device.id} across configured transports ({order})"
            )
        finally:
            if not cloud_coro_awaited and cloud_coro is not None and hasattr(cloud_coro, "close"):
                try:
                    cloud_coro.close()
                except Exception:
                    pass

    @property
    def name(self) -> str | None:
        """Return None as primary climate entity so device name is used directly."""
        return None

    @property
    def translation_key(self) -> str:
        """Return the translation key."""
        return DOMAIN

    @property
    def icon(self) -> str | None:
        """Return the icon to use in the frontend, if any."""
        return "mdi:air-conditioner"

    @property
    def device_info(self) -> DeviceInfo:
        """Return the device info."""
        return build_device_info(self.device)

    @property
    def assumed_state(self) -> bool:
        """Return True if entity state is assumed (IR control mode)."""
        coord = getattr(self, "coordinator", None)
        if coord:
            if not coord.has_wifi or getattr(coord, "primary_backend", "cloud") == "ir":
                return True
        entry = getattr(self, "entry", None)
        return bool(entry) and is_ir_only_entry(entry)

    @property
    def available(self) -> bool:
        """Return True if entity is available across UDP, Cloud, and IR channels."""
        return is_device_available(self.device, getattr(self, "coordinator", None))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return device-specific attributes including transport status."""
        coord = getattr(self, "coordinator", None)
        attrs: dict[str, Any] = {}
        raw_mac = getattr(getattr(self.device, "details", None), "mac_address", None)
        if not raw_mac and coord and getattr(coord, "entry_id", None):
            entry = self.hass.config_entries.async_get_entry(coord.entry_id) if hasattr(self, "hass") and self.hass else None
            if entry:
                raw_mac = entry.data.get("device_mac")
        if raw_mac:
            clean_mac = str(raw_mac).strip().replace(":", "").replace("-", "").upper()
            if len(clean_mac) == 12:
                attrs["mac_address"] = ":".join(clean_mac[i:i+2] for i in range(0, 12, 2))

        if coord:
            attrs["primary_backend"] = getattr(coord, "primary_backend", "cloud")
            attrs["secondary_backend"] = getattr(coord, "secondary_backend", "none") or "none"
            attrs["hybrid_submode"] = getattr(coord, "hybrid_submode", "auto")
            attrs["last_controlled_by"] = coord.state.get("last_controlled_by")
            attrs["controller_id"] = getattr(coord, "controller_id", "ha")
            attrs["has_udp"] = bool(getattr(coord, "has_udp", False))
            attrs["cloud_mqtt_connected"] = bool(getattr(coord, "cloud_mqtt_connected", False))
            attrs["ir_blaster_available"] = bool(getattr(coord, "ir_blaster_available", False))
            attrs["matter_connected"] = bool(getattr(coord, "is_matter_available", False))
            if hasattr(coord, "get_transport_caps"):
                t_caps = coord.get_transport_caps()
                attrs["active_transports"] = t_caps.get("online", [])
                attrs["matter_only"] = bool(t_caps.get("is_matter_only_configured", False))
                attrs["non_matter_available"] = bool(t_caps.get("non_matter_available", True))
        else:
            entry = getattr(self, "entry", None)
            if entry:
                entry_data = getattr(entry, "data", {})
                attrs["primary_backend"] = entry_data.get("primary_backend", "cloud")
                attrs["secondary_backend"] = entry_data.get("secondary_backend", "none")
                attrs["hybrid_submode"] = entry_data.get("hybrid_submode", "auto")
                attrs["controller_id"] = entry_data.get("controller_id", "ha")
        return attrs

    @property
    def hvac_mode(self) -> HVACMode | None:
        coord = getattr(self, "coordinator", None)
        if coord and coord.state:
            power_mode = coord.state.get("power", "off")
            if power_mode == "off":
                return HVACMode.OFF
            mode = coord.state.get("mode", "cool")
            if mode in ("powerful", "boost", "clean", "display") or mode.startswith("converti_"):
                mode = "cool"
            if mode == "fan":
                return HVACMode.FAN_ONLY
            try:
                return HVACMode(mode)
            except ValueError:
                return HVACMode.COOL

        power_mode = getattr(getattr(self.device, "status", None), "power_mode", None)
        if power_mode and power_mode.value == "off":
            return HVACMode.OFF

        st = getattr(self.device, "status", None)
        mode = getattr(getattr(st, "hvac_mode", None), "value", "cool") if st else "cool"

        if mode == "fan":
            return HVACMode.FAN_ONLY

        try:
            return HVACMode(mode)
        except ValueError:
            return HVACMode.COOL

    @property
    def min_temp(self) -> float:
        return self._attr_min_temp

    @property
    def max_temp(self) -> float:
        return self._attr_max_temp

    @property
    def native_current_temperature(self) -> float | None:
        # 1. External temperature sensor override from coordinator / options
        coord = getattr(self, "coordinator", None)
        if coord and getattr(coord, "temperature_sensor_entity_id", None) and self.hass:
            state_obj = self.hass.states.get(coord.temperature_sensor_entity_id)
            if state_obj and state_obj.state.lower() not in ("unknown", "unavailable", "none", "null", ""):
                try:
                    return float(state_obj.state)
                except (ValueError, TypeError):
                    pass

        # 2. Coordinator state (set via external sensor listener or cloud telemetry)
        if coord and coord.state and coord.state.get("room_temperature") is not None:
            try:
                return float(coord.state["room_temperature"])
            except (ValueError, TypeError):
                pass

        # 3. Wi-Fi device built-in hardware room temperature
        if coord and not coord.has_wifi:
            return None
        return getattr(getattr(self, "device", None), "status", None) and getattr(self.device.status, "room_temperature", None)

    @property
    def target_temperature_step(self) -> float:
        """Return the supported target temperature step."""
        return getattr(self.device, "target_temperature_step", self._attr_target_temperature_step)

    @property
    def native_target_temperature(self) -> float | int | None:
        coord = getattr(self, "coordinator", None)
        if coord and coord.state and "temperature" in coord.state:
            return round(coord.state["temperature"])
        st = getattr(self.device, "status", None)
        temp = getattr(st, "temperature", None) if st else None
        if temp is None:
            return None
        return round(temp)

    if not _HAS_NATIVE_TEMPERATURE:

        @property
        def current_temperature(self) -> float | None:
            """Return current temperature for Home Assistant versions before 2026.11."""
            return self.native_current_temperature

        @property
        def target_temperature(self) -> float | int | None:
            """Return target temperature for Home Assistant versions before 2026.11."""
            return self.native_target_temperature

    @property
    def preset_modes(self) -> list[str]:
        return self._base_preset_modes

    @property
    def preset_mode(self) -> str | None:
        coord = getattr(self, "coordinator", None)
        if coord and coord.state:
            if coord.state.get("eco"):
                return PRESET_ECO
            active_p = coord.state.get("active_preset", "none")
            if active_p in ("powerful", "boost"):
                return PRESET_BOOST
            if active_p == "clean":
                return PRESET_CLEAN
            if isinstance(active_p, str):
                if active_p.startswith("converti_") or active_p.startswith("cv_"):
                    step = active_p.split("_")[1]
                    if step in ("0", "off"):
                        return PRESET_NONE
                    return f"cv_{step}"
                if "%" in active_p:
                    import re
                    m = re.search(r"\d+", active_p)
                    step = m.group(0) if m else "0"
                    if step == "0":
                        return PRESET_NONE
                    return f"cv_{step}"
                if active_p in ("off", "none", "NONE"):
                    return PRESET_NONE
                return active_p

        if hasattr(self, "device") and hasattr(self.device, "status") and self.device.status:
            c_mode = getattr(self.device.status, "converti_mode", None)
            c_val = getattr(c_mode, "value", 0) if c_mode else 0
            if c_val not in (0, "off", "ns", "OFF", "NS"):
                return f"cv_{c_val}"

            preset = getattr(self.device.status, "preset_mode", None)
            p_val = getattr(preset, "value", "none") if preset else "none"
            if p_val in ("off", "none", "CLEAN"):
                return PRESET_NONE
            return p_val

        return PRESET_NONE

    @property
    def fan_mode(self) -> str | None:
        coord = getattr(self, "coordinator", None)
        if coord and coord.state and "fan_speed" in coord.state:
            return coord.state["fan_speed"]

        st = getattr(self.device, "status", None)
        return getattr(getattr(st, "fan_mode", None), "value", "auto") if st else "auto"

    @property
    def swing_mode(self) -> str | None:
        coord = getattr(self, "coordinator", None)
        if coord and coord.state and "v_vane" in coord.state:
            v_val = coord.state["v_vane"]
            return SWING_CODE_TO_V_FRIENDLY.get(v_val, str(v_val))

        st = getattr(self.device, "status", None)
        mode = getattr(getattr(st, "v_swing_mode", None), "value", V0) if st else V0
        return SWING_CODE_TO_V_FRIENDLY.get(mode, SWING_CODE_TO_V_FRIENDLY.get(V0, SWING_AUTO))

    @property
    def swing_horizontal_mode(self) -> str | None:
        coord = getattr(self, "coordinator", None)
        if coord and coord.state and "h_vane" in coord.state:
            h_val = coord.state["h_vane"]
            return SWING_CODE_TO_H_FRIENDLY.get(h_val, str(h_val))

        st = getattr(self.device, "status", None)
        mode = getattr(getattr(st, "h_swing_mode", None), "value", H0) if st else H0
        return SWING_CODE_TO_H_FRIENDLY.get(mode, SWING_CODE_TO_H_FRIENDLY.get(H0, SWING_AUTO))


    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.COOL)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        raw_temp = kwargs.get("temperature")
        if raw_temp is None:
            return

        target_temp = int(round(raw_temp))
        LOGGER.debug(f"Set temperature to {target_temp}")

        # In Auto mode, physical AC firmware blinks the display for 13-15 seconds upon entering Auto mode.
        # If multiple temperature changes arrive during this window, cancel the previous pending command
        # and only dispatch the latest one once the delay finishes.
        if self._pending_auto_temp_task and not self._pending_auto_temp_task.done():
            self._pending_auto_temp_task.cancel()
            self._pending_auto_temp_task = None

        # If Eco mode is active, adjusting temperature automatically exits Eco mode
        is_eco_active = (self.preset_mode == PRESET_ECO) or bool(getattr(getattr(self, "coordinator", None), "state", {}).get("eco"))

        # Update optimistic UI state immediately for instant response
        coord = getattr(self, "coordinator", None)
        if self._pending_auto_temp_prev_state is not None:
            prev_state: dict[str, Any] | None = self._pending_auto_temp_prev_state
        elif coord and isinstance(getattr(coord, "state", None), dict):
            prev_state = dict(coord.state)
        else:
            prev_state = None
        if coord:
            primary = getattr(coord, "primary_backend", "cloud")
            origin_label = (
                "Local UDP" if primary == "local_udp"
                else ("Matter" if primary == "matter" else ("IR" if primary == "ir" else "Cloud"))
            )
            coord.async_optimistic_update(
                target_temp=target_temp,
                eco=False if is_eco_active else None,
                origin=origin_label,
            )
            if hasattr(self, "async_write_ha_state"):
                try:
                    self.async_write_ha_state()
                except Exception:
                    pass

        async def _delayed_send(wait_s: float) -> None:
            try:
                if wait_s > 0:
                    LOGGER.info("Device %s: Auto mode blinking transition active. Waiting %.1fs before setting temperature to %d", self.device.id, wait_s, target_temp)
                    await asyncio.sleep(wait_s)
                self._pending_auto_temp_prev_state = None
                await self._send_command_via_hybrid(
                    temp=target_temp,
                    eco=False if is_eco_active else None,
                    cloud_coro=self.device.set_temperature(target_temp),
                    prev_state=prev_state,
                )
            except asyncio.CancelledError:
                LOGGER.debug("Device %s: Superseded by newer temperature command to %d", self.device.id, target_temp)
                raise

        if self.hvac_mode == HVACMode.AUTO and hasattr(self, "_auto_mode_switch_time"):
            elapsed = time.monotonic() - self._auto_mode_switch_time
            if elapsed < 15.0:
                wait_time = 15.0 - elapsed
                self._pending_auto_temp_prev_state = prev_state
                # Run the delayed send as a task and await it so only the latest task executes
                task = asyncio.create_task(_delayed_send(wait_time))
                self._pending_auto_temp_task = task
                try:
                    await task
                except asyncio.CancelledError:
                    return
                return

        # Zero delay for non-Auto or when past the blinking transition window
        self._pending_auto_temp_prev_state = None
        await self._send_command_via_hybrid(
            temp=target_temp,
            eco=False if is_eco_active else None,
            cloud_coro=self.device.set_temperature(target_temp),
            prev_state=prev_state,
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:

        LOGGER.debug(f"Set hvac mode to {hvac_mode}")

        if hvac_mode == HVACMode.OFF:
            await self._send_command_via_hybrid(mode="off", cloud_coro=self.device.turn_off())
        else:
            async def _cloud_turn_on_and_mode():
                if self.device.status.power_mode.value == "off":
                    await self.device.turn_on()

                if hvac_mode == HVACMode.FAN_ONLY:
                    await self.device.set_hvac_mode(MHVACMode("fan"))
                else:
                    await self.device.set_hvac_mode(MHVACMode(hvac_mode.value))

            mode_str = hvac_mode.value if hvac_mode != HVACMode.FAN_ONLY else "fan"
            temp_param = None
            fan_param = None
            coord = getattr(self, "coordinator", None)

            prev_auto_time = getattr(self, "_auto_mode_switch_time", 0.0)
            if hvac_mode == HVACMode.AUTO:
                self._auto_mode_switch_time = time.monotonic()
                series = getattr(coord, "capabilities", {}).get("series", "EU") if coord else "EU"
                room_t = coord.state.get("room_temperature") if coord and coord.state else None
                if series in ("EZ", "KZ") and room_t is not None and isinstance(room_t, (int, float)) and room_t < 18:
                    temp_param = 21
                else:
                    temp_param = 24
            elif hvac_mode == HVACMode.DRY:
                fan_param = "low"

            try:
                await self._send_command_via_hybrid(
                    mode=mode_str,
                    temp=temp_param,
                    fan=fan_param,
                    cloud_coro=_cloud_turn_on_and_mode(),
                )
            except Exception:
                if hvac_mode == HVACMode.AUTO:
                    self._auto_mode_switch_time = prev_auto_time
                raise

    async def async_set_fan_mode(self, fan_mode: str) -> None:

        LOGGER.debug(f"Set fan mode to {fan_mode}")
        target_mode = "quiet" if fan_mode in ("off", "FAN_OFF", FAN_OFF) else fan_mode

        cloud_coro = self.device.set_fan_mode(FanMode(target_mode))
        await self._send_command_via_hybrid(fan=target_mode, cloud_coro=cloud_coro)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        LOGGER.debug(f"Set swing vertical mode to {swing_mode}")
        v_code = SWING_V_TO_CODE.get(swing_mode, V0)
        swing_num = 0
        if v_code == V1: swing_num = 1
        elif v_code == V2: swing_num = 2
        elif v_code == V3: swing_num = 3
        elif v_code == V4: swing_num = 4
        elif v_code == V5: swing_num = 5

        await self._send_command_via_hybrid(v_vane=v_code, cloud_coro=self.device.set_v_swing_mode(SwingMode(swing_num)))

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        LOGGER.debug(f"Set swing horizontal mode to {swing_horizontal_mode}")
        h_code = SWING_H_TO_CODE.get(swing_horizontal_mode, H0)
        swing_num = 0
        if h_code == H1: swing_num = 1
        elif h_code == H2: swing_num = 2
        elif h_code == H3: swing_num = 3
        elif h_code == H4: swing_num = 4
        elif h_code == H5: swing_num = 5

        await self._send_command_via_hybrid(h_vane=h_code, cloud_coro=self.device.set_h_swing_mode(SwingMode(swing_num)))

    async def async_set_preset_mode(self, preset_mode: str) -> None:

        LOGGER.debug(f"Set preset mode to {preset_mode}")

        eco_val = None
        mode_val = None
        target_temp_val = None
        preset_val = None
        cloud_coro = None

        if self.hvac_mode not in (HVACMode.COOL, HVACMode.OFF) and preset_mode not in (PRESET_NONE, "none", "None", None, "cv_0", "cv 0"):
            LOGGER.info("Preset '%s' requested while in %s mode; auto-switching to Cool mode", preset_mode, self.hvac_mode)
            mode_val = "cool"

        if preset_mode in (PRESET_NONE, "none", "None", None, "cv_0", "cv 0"):
            eco_val = False
            preset_val = "none"
            mode_val = "cool" if self.hvac_mode == HVACMode.COOL else (self.hvac_mode.value if isinstance(self.hvac_mode, HVACMode) else "cool")

            def _clear_converti_and_preset():
                return asyncio.gather(
                    self.device.set_converti_mode(ConvertiMode.OFF),
                    self.device.set_preset_mode(PresetMode.NONE),
                    return_exceptions=True,
                )

            cloud_coro = _clear_converti_and_preset()

        elif preset_mode == PRESET_ECO:
            eco_val = True
            preset_val = "eco"
            target_temp_val = 26
            cloud_coro = self.device.set_preset_mode(PresetMode.ECO)
        elif preset_mode in (PRESET_BOOST, "boost", "powerful", "Powerful"):
            eco_val = False
            preset_val = "powerful"
            mode_val = "powerful"
            cloud_coro = self.device.set_preset_mode(PresetMode.BOOST)
        else:
            import re
            match = re.search(r"\d+", preset_mode)
            if match and ("%" in preset_mode or "Converti" in preset_mode or preset_mode.startswith("cv_") or preset_mode.startswith("converti_")):
                perc_str = match.group(0)
                if perc_str == "0":
                    eco_val = False
                    preset_val = "none"
                    mode_val = "cool" if self.hvac_mode == HVACMode.COOL else (self.hvac_mode.value if isinstance(self.hvac_mode, HVACMode) else "cool")

                    def _clear_converti_and_preset():
                        return asyncio.gather(
                            self.device.set_converti_mode(ConvertiMode.OFF),
                            self.device.set_preset_mode(PresetMode.NONE),
                            return_exceptions=True,
                        )

                    cloud_coro = _clear_converti_and_preset()
                else:
                    eco_val = False
                    preset_val = f"cv_{perc_str}"
                    mode_val = f"converti_{perc_str}"
                    try:
                        c_enum = ConvertiMode(int(perc_str))
                        cloud_coro = self.device.set_converti_mode(c_enum)
                    except (ValueError, KeyError):
                        cloud_coro = None
            else:
                p_mode_map = {
                    PRESET_BOOST: PresetMode.BOOST,
                    PRESET_ECO: PresetMode.ECO,
                    PRESET_NONE: PresetMode.NONE,
                }
                target_preset = p_mode_map.get(preset_mode, PresetMode.NONE)
                preset_val = "none" if target_preset == PresetMode.NONE else preset_mode
                cloud_coro = self.device.set_preset_mode(target_preset)

        await self._send_command_via_hybrid(
            eco=eco_val,
            mode=mode_val,
            temp=target_temp_val,
            preset=preset_val,
            cloud_coro=cloud_coro,
        )


    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""

        LOGGER.debug("Successfully added to HA")

        if hasattr(self, "coordinator") and self.coordinator:
            self.async_on_remove(
                self.coordinator.async_add_listener(self.async_write_ha_state)
            )
            async_attach_blaster_listener(self, self.coordinator)

        def _safe_device_cb(*args, **kwargs) -> None:
            safe_async_write_ha_state(self)

        self._device_callback = _safe_device_cb
        self.device.register_callback(self._device_callback)

    async def async_will_remove_from_hass(self) -> None:
        """Entity being removed from hass."""

        LOGGER.debug("Successfully removed from HA")

        if hasattr(self, "_device_callback"):
            self.device.remove_callback(self._device_callback)


