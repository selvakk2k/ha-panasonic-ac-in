"""Test suite for Phase 2 Local UDP decoupled routing and fast IR verification."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from homeassistant.components.climate import HVACMode
from custom_components.miraie_in.coordinator import MirAIeDeviceCoordinator
from custom_components.miraie_in.climate import MirAIeClimate
from custom_components.miraie_in.utils import async_benchmark_transports


@pytest.mark.asyncio
async def test_decoupled_routing_udp_primary_ir_secondary_no_cloud_touch():
    """Verify that when Local UDP is primary and IR is secondary, Cloud MQTT is NEVER touched on UDP failure."""
    mock_device = MagicMock()
    mock_device.id = "test_ac_8c53"
    mock_device.supports_local_udp = True
    mock_device.udp_transport = MagicMock()
    mock_device.send_udp_command = AsyncMock(side_effect=RuntimeError("UDP Packet timeout"))
    mock_device.refresh = AsyncMock()

    mock_hass = MagicMock()
    mock_entry = MagicMock()
    mock_entry.entry_id = "entry_1"

    coord = MirAIeDeviceCoordinator(
        hass=mock_hass,
        entry_id="entry_1",
        device_id="test_ac_8c53",
        model_code="CS-HZ24XKE",
        has_wifi=True,
        blaster_entity_id="infrared.test_blaster",
        primary_backend="local_udp",
        secondary_backend="ir",
        tertiary_backend=None,
    )
    coord.device = mock_device
    coord.async_dispatch_ir_command = AsyncMock(return_value=True)

    climate = MirAIeClimate(device=mock_device, entry=mock_entry, coordinator=coord)

    # Cloud coro that should NEVER be awaited
    cloud_coro = AsyncMock()

    await climate._send_command_via_hybrid(
        mode="cool",
        temp=24,
        cloud_coro=cloud_coro,
    )

    # UDP should have been attempted
    mock_device.send_udp_command.assert_awaited_once()

    # IR Blaster should have been dispatched as secondary failover
    coord.async_dispatch_ir_command.assert_awaited_once_with(
        mode="cool",
        target_temp=24,
        fan=None,
        v_vane=None,
        h_vane=None,
        eco=None,
        nanoe=None,
        preset=None,
        origin="IR Failover (local_udp failed)",
    )

    # Crucial assertion: Cloud MQTT was NEVER touched
    cloud_coro.assert_not_awaited()
    mock_device.refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_fast_ir_verification_via_local_udp():
    """Verify that async_verify_physical_state_after_ir queries UDP directly for UDP-capable ACs."""
    mock_device = MagicMock()
    mock_device.id = "test_ac_8c53"
    mock_device.supports_local_udp = True
    mock_device.udp_transport = MagicMock()
    mock_device.send_udp_command = AsyncMock(return_value={"ps": "on", "actmp": "24"})
    mock_device.refresh = AsyncMock()

    coord = MirAIeDeviceCoordinator(
        hass=MagicMock(),
        entry_id="entry_1",
        device_id="test_ac_8c53",
        model_code="CS-HZ24XKE",
        has_wifi=True,
        blaster_entity_id="infrared.test_blaster",
        primary_backend="ir",
    )
    coord.device = mock_device

    with patch("asyncio.sleep", AsyncMock()):
        await coord.async_verify_physical_state_after_ir()

    # Fast ~20ms UDP probe query should be sent
    mock_device.send_udp_command.assert_awaited_once_with({"ps": "query"})
    # Cloud refresh should not be called when UDP succeeds
    mock_device.refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_async_benchmark_transports_udp_and_mqtt():
    """Verify async_benchmark_transports measures latency for UDP and Cloud."""
    mock_transport = MagicMock()
    mock_transport.is_running = True
    mock_transport.register_device = MagicMock()
    mock_transport.send_command = AsyncMock(return_value={"ps": "on"})

    mock_coord = MagicMock()
    mock_device = MagicMock()
    mock_broker = MagicMock()
    mock_broker.is_connected = True
    mock_device.broker = mock_broker
    mock_device.refresh = AsyncMock()
    mock_coord.device = mock_device

    with patch("miraie_ac.transport.udp.LocalUdpTransportManager.get_instance", return_value=mock_transport):
        bench = await async_benchmark_transports(
            device_id="test_ac_8c53",
            ip_address="192.168.0.167",
            key="0" * 32,
            iv="0" * 32,
            coordinator=mock_coord,
        )

        assert bench["device_id"] == "test_ac_8c53"
        assert bench["local_udp"]["available"] is True
        assert bench["local_udp"]["latency_ms"] is not None
        assert bench["cloud_mqtt"]["available"] is True
        assert bench["cloud_mqtt"]["latency_ms"] is not None


@pytest.mark.asyncio
async def test_issue6_climate_unavailable_after_power_loss_hybrid_and_offline():
    """Verify climate entity & active_transports go unavailable when AC loses mains power."""
    import time
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.miraie_in import _make_cloud_cb
    from custom_components.miraie_in.utils import is_device_available, get_transport_capabilities

    mock_transport = MagicMock()
    mock_transport.is_running = True
    mock_protocol = MagicMock()
    mock_protocol.ip_address = "192.168.0.50"
    mock_protocol.last_seen = time.time() - 10
    mock_transport._devices = {"ac_power_loss": mock_protocol}

    mock_device = MagicMock()
    mock_device.id = "ac_power_loss"
    mock_device.supports_local_udp = True
    mock_device.udp_transport = mock_transport
    mock_device.status = MagicMock(
        is_online=True,
        temperature=24,
        room_temperature=26,
        power_mode=MagicMock(value="off"),
        hvac_mode=MagicMock(value="cool"),
        fan_mode=MagicMock(value="auto"),
        v_swing_mode=MagicMock(value=0),
        h_swing_mode=MagicMock(value=0),
        display_mode=MagicMock(value="on"),
        preset_mode=MagicMock(value="none"),
        converti_mode=MagicMock(value=0),
        nanoe_mode="off",
        buzzer=False,
        error_code="",
        warning_code="",
        filter_clean_alert=False,
    )

    mock_broker = MagicMock()
    mock_broker.connected = MagicMock()
    mock_broker.connected.is_set = MagicMock(return_value=True)
    mock_hub = MagicMock(broker=mock_broker)

    coord = MirAIeDeviceCoordinator(
        hass=MagicMock(),
        entry_id="entry_1",
        device_id="ac_power_loss",
        model_code="CS-CU-NU18ZKY5W",
        has_wifi=True,
        primary_backend="local_udp",
        secondary_backend="cloud",
        setup_mode="hybrid",
        device=mock_device,
    )
    coord.hub = mock_hub

    # 1. Telemetry arrives -> online
    await coord.async_handle_cloud_update({"is_online": True, "pwr": "off", "md": "cool"})
    assert coord.device_online is True
    assert is_device_available(mock_device, coord) is True
    assert "local_udp" in get_transport_capabilities(mock_device, coord)["online"]

    # 2. Mains power cut: Cloud LWT goes offline (~1m), UDP last_seen expires (>300s)
    mock_device.status.is_online = False
    mock_protocol.last_seen = time.time() - 350

    # _make_cloud_cb runs dev.refresh() -> must reset device_online to False, not latch True
    scheduled = []
    mock_hass = MagicMock()
    mock_hass.async_create_task = lambda coro: scheduled.append(coro)
    cb = _make_cloud_cb(mock_hass, coord, mock_device)
    cb()
    for coro in scheduled:
        await coro

    assert coord.device_online is False
    assert is_device_available(mock_device, coord) is False
    assert get_transport_capabilities(mock_device, coord)["online"] == []

    # 3. Also verify confirmed heartbeat failure makes UDP unavailable even before 300s
    mock_protocol.last_seen = time.time() - 10
    assert is_device_available(mock_device, coord) is True
    coord._udp_unreachable_since = time.time()
    assert is_device_available(mock_device, coord) is False

    # 4. Command sent when all transports fail must roll back state and raise HomeAssistantError
    mock_device.send_udp_command = AsyncMock(side_effect=RuntimeError("UDP timeout"))
    climate = MirAIeClimate(device=mock_device, entry=MagicMock(), coordinator=coord)
    coord.state["power"] = "off"
    coord.state["mode"] = "cool"
    coord.state["temperature"] = 24

    with pytest.raises(HomeAssistantError):
        await climate.async_set_hvac_mode(HVACMode.COOL)
    assert coord.state["power"] == "off"

    with pytest.raises(HomeAssistantError):
        await climate.async_set_temperature(temperature=20.0)
    assert coord.state["temperature"] == 24


@pytest.mark.asyncio
async def test_issue6_sibling_rollback_and_cloud_offline_parity():
    """Verify switch, select, and button roll back coordinator state and respect is_cloud_offline."""
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.miraie_in.switch import MirAIeDisplaySwitch, MirAIeBuzzerSwitch, MirAIeNanoeSwitch
    from custom_components.miraie_in.select import MirAIeDisplayModeSelect
    from custom_components.miraie_in.button import MirAIeCoilCleanButton

    mock_device = MagicMock()
    mock_device.id = "ac_sibling_test"
    mock_device.supports_local_udp = True
    mock_device.udp_transport = MagicMock()
    mock_device.status = MagicMock(is_online=False)
    mock_device.set_display_mode = AsyncMock(side_effect=RuntimeError("UDP timeout"))
    mock_device.set_nanoe = AsyncMock(side_effect=RuntimeError("UDP timeout"))
    mock_device.set_buzzer = AsyncMock(side_effect=RuntimeError("UDP timeout"))
    mock_device.set_preset_mode = AsyncMock(side_effect=RuntimeError("UDP timeout"))

    mock_broker = MagicMock()
    mock_broker.connected = MagicMock()
    mock_broker.connected.is_set = MagicMock(return_value=True)

    coord = MirAIeDeviceCoordinator(
        hass=MagicMock(),
        entry_id="entry_1",
        device_id="ac_sibling_test",
        model_code="CS-CU-NU18ZKY5W",
        has_wifi=True,
        primary_backend="local_udp",
        secondary_backend="cloud",
        device=mock_device,
    )
    coord.hub = MagicMock(broker=mock_broker)
    coord.state["display"] = "on"
    coord.state["nanoe"] = False
    coord.state["buzzer"] = False
    coord.state["power"] = "off"
    coord.state["active_preset"] = "none"

    disp_sw = MirAIeDisplaySwitch(mock_device, coord)
    with pytest.raises(HomeAssistantError):
        await disp_sw.async_turn_off()
    assert coord.state["display"] == "on"

    nanoe_sw = MirAIeNanoeSwitch(mock_device, coord)
    with pytest.raises(HomeAssistantError):
        await nanoe_sw.async_turn_on()
    assert coord.state["nanoe"] is False

    disp_sel = MirAIeDisplayModeSelect(mock_device, coord)
    with pytest.raises(HomeAssistantError):
        await disp_sel.async_select_option("off")
    assert coord.state["display"] == "on"

    buzzer_sw = MirAIeBuzzerSwitch(mock_device, coord)
    with pytest.raises(RuntimeError):
        await buzzer_sw.async_turn_on()
    assert coord.state["buzzer"] is False

    clean_btn = MirAIeCoilCleanButton(mock_device, coord)
    with pytest.raises(RuntimeError):
        await clean_btn.async_press()
    assert coord.state["power"] == "off"
    assert coord.state["active_preset"] == "none"

