"""Tests for the heat pump state entities of the Nuos Split."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ariston_net.const import ATTR_RAW_HP_STATE

from .conftest import runtime_data, setup_integration

CYCLE = "binary_sensor.velis_anti_legionella_cycle"
HP_STATE = "sensor.velis_heat_pump_state"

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
