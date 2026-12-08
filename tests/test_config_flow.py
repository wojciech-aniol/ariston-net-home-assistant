"""Tests for the Ariston NET config flow."""

from __future__ import annotations

from collections.abc import Generator
import copy
from datetime import timedelta
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from ariston_net_api.ariston_api import ConnectionException
from ariston_net_api.const import ARISTON_API_URL, ARISTON_USER_AGENT
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import (
    CONF_DEVICE,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ariston_net.config_flow import INTERVAL_LIMITS
from custom_components.ariston_net.const import (
    API_URL_SETTING,
    API_USER_AGENT,
    BUS_ERRORS_SCAN_INTERVAL,
    DOMAIN,
    ENABLE_BUS_ERRORS,
    ENABLE_ENERGY,
    ENERGY_SCAN_INTERVAL,
)

from .conftest import CLOUD_DEVICE, GATEWAY, tracebacks

INTEGRATION_DIR = Path(__file__).parents[1] / "custom_components" / DOMAIN

USER_INPUT: dict[str, Any] = {
    CONF_USERNAME: "new@example.com",
    CONF_PASSWORD: "new-password",
    "advanced": {
        API_URL_SETTING: "https://cloud.example.com/api/v2/",
        API_USER_AGENT: "TestAgent/1.0",
    },
}

ENTRY_DATA: dict[str, Any] = {
    CONF_USERNAME: "new@example.com",
    CONF_PASSWORD: "new-password",
    API_URL_SETTING: "https://cloud.example.com/api/v2/",
    API_USER_AGENT: "TestAgent/1.0",
}

RECONFIGURE_INPUT: dict[str, Any] = {
    API_URL_SETTING: "https://new.example.com/api/v2/",
    API_USER_AGENT: "NewAgent/2.0",
}

# RECONFIGURE_INPUT as typed with spaces and no "/" at the end.
UNCLEAN_API_SETTINGS: dict[str, Any] = {
    API_URL_SETTING: " https://new.example.com/api/v2 ",
    API_USER_AGENT: " NewAgent/2.0 ",
}

OTHER_DEVICE: dict[str, Any] = {
    "gw": "F0AD4E000002",
    "sys": 3,
    "name": "Garage",
    "sn": "SN0002",
}

OPTIONS: dict[str, Any] = {
    CONF_SCAN_INTERVAL: 300,
    ENABLE_ENERGY: False,
    ENERGY_SCAN_INTERVAL: 1440,
    ENABLE_BUS_ERRORS: False,
    BUS_ERRORS_SCAN_INTERVAL: 900,
}


@pytest.fixture
def flow_ariston() -> Generator[MagicMock]:
    """Patch the Ariston client used by the config flow."""
    with patch(
        "custom_components.ariston_net.config_flow.Ariston", autospec=True
    ) as ariston:
        client = ariston.return_value
        client.async_connect.return_value = True
        client.async_discover.return_value = [copy.deepcopy(CLOUD_DEVICE)]
        yield client


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Skip the entry setup that follows the flow."""
    with patch(
        "custom_components.ariston_net.async_setup_entry", return_value=True
    ) as setup_entry:
        yield setup_entry


async def start_user_flow(
    hass: HomeAssistant, user_input: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Start the user flow and send the login form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=copy.deepcopy(USER_INPUT if user_input is None else user_input),
    )


def schema_defaults(result: dict[str, Any]) -> dict[str, Any]:
    """Return the default value of each field in a form."""
    return {str(key): key.default() for key in result["data_schema"].schema}


def form_fields(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the fields of a form as the frontend gets them."""
    return probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )


def suggested_values(fields: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the suggested value of each field, with sections nested."""
    return {
        field["name"]: suggested_values(field["schema"])
        if field.get("type") == "expandable"
        else field.get("description", {}).get("suggested_value")
        for field in fields
    }


async def test_user_step_shows_form(hass: HomeAssistant) -> None:
    """Test the flow starts with the login form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]
    assert result["data_schema"].schema["advanced"].options["collapsed"]


async def test_user_step_one_device_creates_entry(
    hass: HomeAssistant, flow_ariston: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    """Test one device on the account creates the entry at once."""
    result = await start_user_flow(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Nimbus"
    assert result["result"].unique_id == GATEWAY
    assert result["data"] == ENTRY_DATA | {CONF_DEVICE: CLOUD_DEVICE}
    flow_ariston.async_connect.assert_awaited_once_with(
        "new@example.com",
        "new-password",
        "https://cloud.example.com/api/v2/",
        "TestAgent/1.0",
    )
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    "section",
    [{"advanced": {}}, {}],
    ids=["empty-section", "no-section"],
)
async def test_user_step_untouched_section_uses_defaults(
    hass: HomeAssistant,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
    section: dict[str, Any],
) -> None:
    """Test the default API settings apply when the section is left alone."""
    login = {key: USER_INPUT[key] for key in (CONF_USERNAME, CONF_PASSWORD)}
    result = await start_user_flow(hass, login | section)

    assert result["data"][API_URL_SETTING] == ARISTON_API_URL
    assert result["data"][API_USER_AGENT] == ARISTON_USER_AGENT
    flow_ariston.async_connect.assert_awaited_once_with(
        "new@example.com", "new-password", ARISTON_API_URL, ARISTON_USER_AGENT
    )


async def test_user_step_cleans_api_settings(
    hass: HomeAssistant, flow_ariston: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    """Test the API settings are saved without spaces and with the URL ending in "/"."""
    result = await start_user_flow(
        hass, USER_INPUT | {"advanced": UNCLEAN_API_SETTINGS}
    )

    assert {key: result["data"][key] for key in RECONFIGURE_INPUT} == RECONFIGURE_INPUT


async def test_user_step_many_devices_creates_selected_entry(
    hass: HomeAssistant, flow_ariston: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    """Test several devices go to the select step and the chosen one is added."""
    flow_ariston.async_discover.return_value = [
        copy.deepcopy(CLOUD_DEVICE),
        copy.deepcopy(OTHER_DEVICE),
    ]

    result = await start_user_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select"
    assert result["data_schema"].schema["select_device"].container == [
        "Nimbus - SN0001",
        "Garage - SN0002",
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"select_device": "Garage - SN0002"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Garage"
    assert result["result"].unique_id == "F0AD4E000002"
    assert result["data"][CONF_DEVICE] == OTHER_DEVICE


async def test_user_step_refused_login_shows_invalid_auth(
    hass: HomeAssistant, flow_ariston: MagicMock
) -> None:
    """Test a refused login shows the invalid auth error."""
    flow_ariston.async_connect.return_value = False

    result = await start_user_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}
    flow_ariston.async_discover.assert_not_called()


async def test_user_step_error_keeps_entered_values(
    hass: HomeAssistant, flow_ariston: MagicMock
) -> None:
    """Test the form after a login error keeps the entered values, section too."""
    flow_ariston.async_connect.return_value = False

    result = await start_user_flow(hass)

    assert suggested_values(form_fields(result)) == USER_INPUT


def login_error(cause: Exception) -> ConnectionException:
    """Return the error a login raises: an empty one that wraps the cause."""
    error = ConnectionException()
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("method", "error", "key"),
    [
        ("async_connect", login_error(ConnectionException(401)), "invalid_auth"),
        ("async_connect", login_error(ConnectionException(500)), "cannot_connect"),
        ("async_connect", login_error(aiohttp.ClientError()), "cannot_connect"),
        ("async_discover", ConnectionException(500), "cannot_connect"),
        ("async_discover", TimeoutError(), "cannot_connect"),
        ("async_connect", ValueError(), "unknown"),
    ],
    ids=[
        "login-401",
        "login-500",
        "login-network",
        "discover-500",
        "discover-timeout",
        "unexpected",
    ],
)
async def test_user_step_error_shows_error(
    hass: HomeAssistant,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
    method: str,
    error: Exception,
    key: str,
) -> None:
    """Test each login error shows its error, and the flow can go on after it."""
    getattr(flow_ariston, method).side_effect = error

    result = await start_user_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": key}

    getattr(flow_ariston, method).side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_step_unexpected_error_is_logged(
    hass: HomeAssistant,
    flow_ariston: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test only an unexpected error is logged with a traceback."""
    flow_ariston.async_connect.side_effect = ValueError

    await start_user_flow(hass)

    assert tracebacks(caplog) == ["Unexpected error while logging in to Ariston"]


async def test_user_step_no_devices_aborts(
    hass: HomeAssistant, flow_ariston: MagicMock
) -> None:
    """Test an account with no devices ends the flow."""
    flow_ariston.async_discover.return_value = []

    result = await start_user_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_step_existing_entry_updated_and_aborts(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test adding a known device again saves the new login and reloads it."""
    await hass.config_entries.async_setup(config_entry.entry_id)

    result = await start_user_flow(hass)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert dict(config_entry.data) == ENTRY_DATA | {CONF_DEVICE: CLOUD_DEVICE}
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert mock_setup_entry.await_count == 2


SAVED_API_SETTINGS: dict[str, Any] = {
    API_URL_SETTING: "https://saved.example.com/api/v2/",
    API_USER_AGENT: "SavedAgent/1.0",
}


@pytest.mark.parametrize(
    ("section", "expected"),
    [
        ({}, SAVED_API_SETTINGS),
        (
            {API_URL_SETTING: "https://cloud.example.com/api/v2/"},
            SAVED_API_SETTINGS | {API_URL_SETTING: "https://cloud.example.com/api/v2/"},
        ),
    ],
    ids=["both-default", "url-changed"],
)
async def test_user_step_existing_entry_keeps_saved_api_settings(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
    section: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Test adding a known device again keeps each saved API setting left default."""
    hass.config_entries.async_update_entry(
        config_entry, data=config_entry.data | SAVED_API_SETTINGS
    )
    await hass.config_entries.async_setup(config_entry.entry_id)

    result = await start_user_flow(hass, USER_INPUT | {"advanced": section})

    assert result["reason"] == "already_configured"
    assert dict(config_entry.data) == ENTRY_DATA | expected | {
        CONF_DEVICE: CLOUD_DEVICE
    }


async def start_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, password: str = "new-password"
) -> dict[str, Any]:
    """Start the reauth flow and send a password."""
    result = await entry.start_reauth_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_PASSWORD: password}
    )


async def test_reauth_flow_asks_only_for_password(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the reauth form has only the password and names the account."""
    result = await config_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert list(result["data_schema"].schema) == [CONF_PASSWORD]
    assert result["description_placeholders"]["username"] == "user@example.com"


async def test_reauth_flow_saves_new_password(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reauth logs in with the saved account and saves the new password."""
    old_data = dict(config_entry.data)

    result = await start_reauth(hass, config_entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert dict(config_entry.data) == old_data | {CONF_PASSWORD: "new-password"}
    flow_ariston.async_connect.assert_awaited_once_with(
        "user@example.com", "new-password", ARISTON_API_URL, ARISTON_USER_AGENT
    )
    mock_setup_entry.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (login_error(ConnectionException(401)), "invalid_auth"),
        (login_error(ConnectionException(500)), "cannot_connect"),
    ],
    ids=["login-401", "login-500"],
)
async def test_reauth_flow_error_shows_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    error: ConnectionException,
    key: str,
) -> None:
    """Test a failed login keeps the reauth form with its error."""
    flow_ariston.async_connect.side_effect = error

    result = await start_reauth(hass, config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": key}
    assert config_entry.data[CONF_PASSWORD] == "test-password"


async def test_reauth_flow_other_account_aborts(
    hass: HomeAssistant, config_entry: MockConfigEntry, flow_ariston: MagicMock
) -> None:
    """Test reauth aborts when the account does not have the entry's device."""
    flow_ariston.async_discover.return_value = [copy.deepcopy(OTHER_DEVICE)]

    result = await start_reauth(hass, config_entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert config_entry.data[CONF_PASSWORD] == "test-password"


async def start_reconfigure(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    user_input: dict[str, Any] = RECONFIGURE_INPUT,
) -> dict[str, Any]:
    """Start the reconfigure flow and send new API settings."""
    result = await entry.start_reconfigure_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=dict(user_input)
    )


@pytest.mark.parametrize(
    ("saved", "shown"),
    [
        ({}, {API_URL_SETTING: ARISTON_API_URL, API_USER_AGENT: ARISTON_USER_AGENT}),
        (
            {API_URL_SETTING: SAVED_API_SETTINGS[API_URL_SETTING]},
            SAVED_API_SETTINGS | {API_USER_AGENT: ARISTON_USER_AGENT},
        ),
        (SAVED_API_SETTINGS, SAVED_API_SETTINGS),
    ],
    ids=["old-entry", "url-only", "saved"],
)
async def test_reconfigure_flow_shows_saved_api_settings(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    saved: dict[str, Any],
    shown: dict[str, Any],
) -> None:
    """Test the reconfigure form shows the saved API settings, or the defaults."""
    hass.config_entries.async_update_entry(config_entry, data=config_entry.data | saved)

    result = await config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert suggested_values(form_fields(result)) == shown


async def test_reconfigure_flow_saves_api_settings(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfigure checks the new API settings with the saved login and saves them."""
    old_data = dict(config_entry.data)

    result = await start_reconfigure(hass, config_entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert dict(config_entry.data) == old_data | RECONFIGURE_INPUT
    flow_ariston.async_connect.assert_awaited_once_with(
        "user@example.com", "test-password", *RECONFIGURE_INPUT.values()
    )


async def test_reconfigure_flow_cleans_api_settings(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test reconfigure saves the settings without spaces and with the URL ending in "/"."""
    await start_reconfigure(hass, config_entry, UNCLEAN_API_SETTINGS)

    assert {key: config_entry.data[key] for key in RECONFIGURE_INPUT} == (
        RECONFIGURE_INPUT
    )


async def test_reconfigure_of_loaded_entry_reloads_once(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_ariston: MagicMock,
    flow_ariston: MagicMock,
) -> None:
    """Test reconfigure of a loaded entry reloads it once with the new settings."""
    mock_ariston.async_connect.reset_mock()

    await start_reconfigure(hass, init_integration)
    await hass.async_block_till_done()

    assert init_integration.state is ConfigEntryState.LOADED
    mock_ariston.async_connect.assert_awaited_once_with(
        "user@example.com", "test-password", *RECONFIGURE_INPUT.values()
    )


@pytest.mark.parametrize(
    ("login", "key"),
    [
        (False, "invalid_api_settings"),
        (login_error(ConnectionException(401)), "invalid_api_settings"),
        (login_error(ConnectionException(500)), "cannot_connect"),
    ],
    ids=["login-refused", "login-401", "login-500"],
)
async def test_reconfigure_flow_error_shows_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    flow_ariston: MagicMock,
    login: bool | ConnectionException,
    key: str,
) -> None:
    """Test a failed login keeps the reconfigure form with its error and values."""
    old_data = dict(config_entry.data)
    flow_ariston.async_connect.side_effect = [login]

    result = await start_reconfigure(hass, config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": key}
    assert suggested_values(form_fields(result)) == RECONFIGURE_INPUT
    assert dict(config_entry.data) == old_data


async def test_reconfigure_flow_no_device_shows_error(
    hass: HomeAssistant, config_entry: MockConfigEntry, flow_ariston: MagicMock
) -> None:
    """Test reconfigure blames the settings when the cloud lists no device."""
    old_data = dict(config_entry.data)
    flow_ariston.async_discover.return_value = []

    result = await start_reconfigure(hass, config_entry)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_api_settings"}
    assert dict(config_entry.data) == old_data


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json"])
async def test_reconfigure_texts_use_sent_placeholders(
    hass: HomeAssistant, config_entry: MockConfigEntry, path: str
) -> None:
    """Test the reconfigure texts use only placeholders the form sends."""
    result = await config_entry.start_reconfigure_flow(hass)
    config = json.loads((INTEGRATION_DIR / path).read_text())["config"]
    used = set(re.findall(r"{(\w+)}", json.dumps(config["step"]["reconfigure"])))

    assert used
    assert used <= set(result["description_placeholders"])


async def test_reconfigure_flow_other_account_aborts(
    hass: HomeAssistant, config_entry: MockConfigEntry, flow_ariston: MagicMock
) -> None:
    """Test reconfigure aborts when the account does not have the entry's device."""
    old_data = dict(config_entry.data)
    flow_ariston.async_discover.return_value = [copy.deepcopy(OTHER_DEVICE)]

    result = await start_reconfigure(hass, config_entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert dict(config_entry.data) == old_data


async def test_options_flow_shows_defaults(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_setup_entry: AsyncMock
) -> None:
    """Test the options form shows the default of each option."""
    await hass.config_entries.async_setup(config_entry.entry_id)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert schema_defaults(result) == {
        CONF_SCAN_INTERVAL: 180,
        ENABLE_ENERGY: True,
        ENERGY_SCAN_INTERVAL: 60,
        ENABLE_BUS_ERRORS: True,
        BUS_ERRORS_SCAN_INTERVAL: 600,
    }


async def test_options_flow_shows_saved_options(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_setup_entry: AsyncMock
) -> None:
    """Test the options form keeps all five saved options."""
    hass.config_entries.async_update_entry(config_entry, options=OPTIONS)
    await hass.config_entries.async_setup(config_entry.entry_id)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert schema_defaults(result) == OPTIONS


async def test_options_flow_saves_options(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the options flow saves all five options and reloads the entry."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=OPTIONS
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert init_integration.options == OPTIONS
    data = init_integration.runtime_data
    assert data.coordinator.update_interval == timedelta(seconds=300)
    assert data.energy_coordinator is None
    assert data.bus_errors_coordinator is None


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (CONF_SCAN_INTERVAL, 60),
        (CONF_SCAN_INTERVAL, 86400),
        (ENERGY_SCAN_INTERVAL, 15),
        (ENERGY_SCAN_INTERVAL, 1440),
        (BUS_ERRORS_SCAN_INTERVAL, 60),
        (BUS_ERRORS_SCAN_INTERVAL, 86400),
    ],
)
async def test_options_flow_accepts_limits(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    option: str,
    value: int,
) -> None:
    """Test each interval option takes its minimum and maximum, saved as int."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=OPTIONS | {option: value}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options[option] == value
    assert type(config_entry.options[option]) is int


@pytest.mark.parametrize(
    ("option", "minimum", "maximum", "unit"),
    [
        (CONF_SCAN_INTERVAL, 60, 86400, UnitOfTime.SECONDS),
        (ENERGY_SCAN_INTERVAL, 15, 1440, UnitOfTime.MINUTES),
        (BUS_ERRORS_SCAN_INTERVAL, 60, 86400, UnitOfTime.SECONDS),
    ],
)
async def test_options_flow_shows_limits_and_unit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    option: str,
    minimum: int,
    maximum: int,
    unit: str,
) -> None:
    """Test the form sends each interval field and its texts the limits and unit."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    number = next(field for field in form_fields(result) if field["name"] == option)
    assert number["selector"]["number"] == {
        "min": minimum,
        "max": maximum,
        "step": 1,
        "mode": "box",
        "unit_of_measurement": unit,
    }
    placeholders = result["description_placeholders"]
    assert placeholders[f"{option}_min"] == str(minimum)
    assert placeholders[f"{option}_max"] == str(maximum)


@pytest.mark.parametrize(
    "path", ["strings.json", "translations/en.json", "translations/pl.json"]
)
def test_options_texts_use_sent_placeholders(path: str) -> None:
    """Test the options texts use only placeholders the form sends."""
    texts = json.loads((INTEGRATION_DIR / path).read_text())["options"]
    used = set(re.findall(r"{(\w+)}", json.dumps(texts)))

    assert used
    assert used <= set(INTERVAL_LIMITS)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (CONF_SCAN_INTERVAL, 59),
        (CONF_SCAN_INTERVAL, 86401),
        (CONF_SCAN_INTERVAL, 1e15),
        (CONF_SCAN_INTERVAL, 90.5),
        (ENERGY_SCAN_INTERVAL, 14),
        (ENERGY_SCAN_INTERVAL, 1441),
        (ENERGY_SCAN_INTERVAL, 20.5),
        (BUS_ERRORS_SCAN_INTERVAL, 59),
        (BUS_ERRORS_SCAN_INTERVAL, 86401),
        (BUS_ERRORS_SCAN_INTERVAL, 90.5),
    ],
)
async def test_options_flow_refuses_invalid_interval(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    option: str,
    value: float,
) -> None:
    """Test a bad interval shows a translated error on that field and keeps it."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=OPTIONS | {option: value}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {option: f"invalid_{option}"}
    assert suggested_values(form_fields(result))[option] == value
    assert config_entry.options == {}


async def test_user_step_reloads_entry_that_failed_on_old_login(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_ariston: MagicMock,
    flow_ariston: MagicMock,
) -> None:
    """Test adding the device again with a new login sets up the failed entry."""
    mock_ariston.async_connect.return_value = False
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    mock_ariston.async_connect.return_value = True
    result = await start_user_flow(hass)
    await hass.async_block_till_done()

    assert result["reason"] == "already_configured"
    assert config_entry.state is ConfigEntryState.LOADED


async def test_reauth_of_loaded_entry_reloads_once(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_ariston: MagicMock,
    flow_ariston: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test reauth of a loaded entry reloads it once, with no usage warning."""
    mock_ariston.async_connect.reset_mock()

    result = await start_reauth(hass, init_integration)
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert init_integration.state is ConfigEntryState.LOADED
    mock_ariston.async_connect.assert_awaited_once()
    assert "update listener" not in caplog.text


@pytest.mark.parametrize(("saved", "offered"), [(30, 60), (10**15, 86400)])
async def test_options_flow_moves_old_interval_into_limits(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    saved: int,
    offered: int,
) -> None:
    """Test the form offers the nearest limit when a saved interval is out of them."""
    hass.config_entries.async_update_entry(
        config_entry, options=OPTIONS | {CONF_SCAN_INTERVAL: saved}
    )
    await hass.config_entries.async_setup(config_entry.entry_id)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert schema_defaults(result)[CONF_SCAN_INTERVAL] == offered
