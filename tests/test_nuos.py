"""Tests for the entities of the Nuos Split."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from ariston_net_api.ariston_api import ConnectionException
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ariston_net.const import ATTR_RAW_HP_STATE

from .conftest import GATEWAY, runtime_data, setup_integration

CYCLE = "binary_sensor.velis_anti_legionella_cycle"
HP_STATE = "sensor.velis_heat_pump_state"
POWER = "sensor.velis_power_consumption_raw"

pytestmark = pytest.mark.parametrize("device_type", ["nuos"])

# The heat pump state codes of the Ariston web app.
CODES = [
    pytest.param(0, "lockout", id="lockout"),
    pytest.param(1, "idle", id="idle"),
    pytest.param(2, "heating", id="heating"),
    pytest.param(3, "antilegionella", id="antilegionella"),
    pytest.param(4, "antifreeze", id="antifreeze"),
]


@pytest.mark.parametrize(
    ("code", "expected_state"),
    [
        (0, STATE_OFF),
        (1, STATE_OFF),
        (2, STATE_OFF),
        (3, STATE_ON),
        (4, STATE_OFF),
        (99, STATE_UNKNOWN),
    ],
    ids=["lockout", "idle", "heating", "antilegionella", "antifreeze", "unknown_code"],
)
async def test_cycle_sensor_is_on_for_anti_legionella_code(
    hass: HomeAssistant,
    device_data: dict[str, Any],
    mock_ariston: MagicMock,
    config_entry: MockConfigEntry,
    code: int,
    expected_state: str,
) -> None:
    """Test the cycle sensor is on only for the anti-legionella code."""
    device_data["plant_data"]["hpState"] = code

    await setup_integration(hass, config_entry)

    assert hass.states.get(CYCLE).state == expected_state


@pytest.mark.parametrize(("code", "expected_state"), [*CODES, (99, STATE_UNKNOWN)])
async def test_state_sensor_shows_heat_pump_state(
    hass: HomeAssistant,
    device_data: dict[str, Any],
    mock_ariston: MagicMock,
    config_entry: MockConfigEntry,
    code: int,
    expected_state: str,
) -> None:
    """Test the state sensor shows the code name, and keeps the raw code."""
    device_data["plant_data"]["hpState"] = code

    await setup_integration(hass, config_entry)

    state = hass.states.get(HP_STATE)
    assert state.state == expected_state
    assert state.attributes[ATTR_RAW_HP_STATE] == code


@pytest.mark.parametrize("entity_id", [CYCLE, HP_STATE], ids=["cycle", "state"])
async def test_entities_missing_without_heat_pump_state(
    hass: HomeAssistant,
    device_data: dict[str, Any],
    mock_ariston: MagicMock,
    config_entry: MockConfigEntry,
    entity_id: str,
) -> None:
    """Test a device that sends no heat pump state gets no entity for it."""
    del device_data["plant_data"]["hpState"]

    await setup_integration(hass, config_entry)

    assert hass.states.get(entity_id) is None


async def test_entities_follow_polls_with_one_read_each(
    hass: HomeAssistant,
    api: MagicMock,
    device_data: dict[str, Any],
    init_integration: MockConfigEntry,
) -> None:
    """Test a cycle shows on the next poll, and ends on the one after."""
    api.async_get_velis_plant_data.reset_mock()
    states = []

    for code in (3, 1):
        api.async_get_velis_plant_data.return_value = device_data["plant_data"] | {
            "hpState": code
        }
        await runtime_data(hass).coordinator.async_refresh()
        await hass.async_block_till_done()
        states.append((hass.states.get(CYCLE).state, hass.states.get(HP_STATE).state))

    assert states == [(STATE_ON, "antilegionella"), (STATE_OFF, "idle")]
    assert api.async_get_velis_plant_data.await_count == 2


def power_items(value: float) -> list[dict[str, Any]]:
    """Return menu item 358 as a Nuos Plus S2 sends it."""
    return [{"id": 358, "value": value, "unit": "", "error": False}]


async def poll(hass: HomeAssistant) -> None:
    """Poll the device state once."""
    await runtime_data(hass).coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_power_sensor_is_disabled_and_reads_nothing(
    hass: HomeAssistant,
    api: MagicMock,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test a new install has no power sensor and sends no request for it."""
    await poll(hass)

    entry = entity_registry.async_get(POWER)
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(POWER) is None
    api.async_get_menu_items.assert_not_awaited()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_sensor_shows_value_from_next_poll(
    hass: HomeAssistant, api: MagicMock, init_integration: MockConfigEntry
) -> None:
    """Test the enabled sensor reads item 358 on each poll, not at setup."""
    assert hass.states.get(POWER).state == STATE_UNKNOWN
    api.async_get_menu_items.assert_not_awaited()
    states = []

    for value in (500.0, 1800.0, 0.0):
        api.async_get_menu_items.return_value = power_items(value)
        await poll(hass)
        states.append(hass.states.get(POWER).state)

    assert states == ["500", "1800", "0"]
    assert api.async_get_menu_items.await_args_list == [((GATEWAY, [358]),)] * 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_sensor_disabled_by_user_stops_the_request(
    hass: HomeAssistant,
    api: MagicMock,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
) -> None:
    """Test no more requests are sent once the sensor is disabled."""
    await poll(hass)
    entity_registry.async_update_entity(
        POWER, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await poll(hass)

    assert api.async_get_menu_items.await_count == 1


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "error",
    [ConnectionException(500), TimeoutError()],
    ids=["server_error", "timeout"],
)
async def test_power_read_error_clears_only_the_power_sensor(
    hass: HomeAssistant,
    api: MagicMock,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test a failed read warns once and leaves the other entities working."""
    api.async_get_menu_items.return_value = power_items(500.0)
    await poll(hass)
    states = []

    for side_effect in (error, error, None, error):
        api.async_get_menu_items.side_effect = side_effect
        await poll(hass)
        states.append((hass.states.get(POWER).state, hass.states.get(HP_STATE).state))

    assert states == [
        (STATE_UNKNOWN, "idle"),
        (STATE_UNKNOWN, "idle"),
        ("500", "idle"),
        (STATE_UNKNOWN, "idle"),
    ]
    assert caplog.text.count("Could not read the menu items") == 2


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_power_read_rate_limit_slows_the_polls(
    hass: HomeAssistant, api: MagicMock, init_integration: MockConfigEntry
) -> None:
    """Test a 429 on the power read backs off like one on the state read."""
    coordinator = runtime_data(hass).coordinator
    interval = coordinator.update_interval
    api.async_get_menu_items.side_effect = ConnectionException(429)

    await poll(hass)

    assert hass.states.get(HP_STATE).state == STATE_UNAVAILABLE
    assert coordinator.update_interval == interval * 2
