"""Coordinator class for Ariston module."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import Any

from ariston_net_api.ariston_api import ConnectionException
from ariston_net_api.base_device import AristonBaseDevice
from ariston_net_api.const import NuosSplitMenuItem
from ariston_net_api.velis_base_device import AristonVelisBaseDevice
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .const import (
    BUS_ERRORS_COORDINATOR,
    BUS_ERRORS_SCAN_INTERVAL,
    COORDINATOR,
    DEFAULT_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
    DEFAULT_ENERGY_SCAN_INTERVAL_MINUTES,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    ENERGY_COORDINATOR,
    ENERGY_SCAN_INTERVAL,
    MAX_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
    MAX_ENERGY_SCAN_INTERVAL_MINUTES,
    MAX_SCAN_INTERVAL_SECONDS,
    METERING_COORDINATOR,
    MIN_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
    MIN_ENERGY_SCAN_INTERVAL_MINUTES,
    MIN_SCAN_INTERVAL_SECONDS,
    SETTINGS_EVERY_POLLS,
)
from .errors import CLOUD_ERRORS, CloudErrorKind, classify_error, describe_error

_LOGGER = logging.getLogger(__name__)

MAX_BACKOFF_FACTOR = 8

# Polled values older than this may have changed in the Ariston app.
RECENT_DATA = timedelta(seconds=60)

# Default, minimum and maximum of each interval option.
INTERVAL_OPTIONS: dict[str, tuple[int, int, int]] = {
    CONF_SCAN_INTERVAL: (
        DEFAULT_SCAN_INTERVAL_SECONDS,
        MIN_SCAN_INTERVAL_SECONDS,
        MAX_SCAN_INTERVAL_SECONDS,
    ),
    ENERGY_SCAN_INTERVAL: (
        DEFAULT_ENERGY_SCAN_INTERVAL_MINUTES,
        MIN_ENERGY_SCAN_INTERVAL_MINUTES,
        MAX_ENERGY_SCAN_INTERVAL_MINUTES,
    ),
    BUS_ERRORS_SCAN_INTERVAL: (
        DEFAULT_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
        MIN_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
        MAX_BUS_ERRORS_SCAN_INTERVAL_SECONDS,
    ),
}


def interval_option(options: Mapping[str, Any], key: str) -> int:
    """Return an interval option, within its limits.

    Entries saved before the limits may hold a value out of them.
    """
    default, minimum, maximum = INTERVAL_OPTIONS[key]
    return min(max(options.get(key, default), minimum), maximum)


def velis_update_state(
    device: AristonVelisBaseDevice,
    entity_contexts: Callable[[], Iterable[Any]],
) -> Callable[[], Awaitable[None]]:
    """Return a state update that also reads the settings every Nth poll.

    The settings come from a second request. Its failure keeps the old settings.
    The menu items of a Nuos Split are one more request on each poll, sent only
    while an enabled entity asks for them.
    """
    polls = 0
    menu_items_failed = False

    async def async_update_menu_items() -> None:
        nonlocal menu_items_failed
        try:
            await device.async_update_menu_items()
        except CLOUD_ERRORS as error:
            # Auth errors and 429 are for the coordinator.
            if isinstance(error, ConnectionException) and classify_error(error) in (
                CloudErrorKind.AUTH,
                CloudErrorKind.RATE_LIMIT,
            ):
                raise
            # An old value could show heating that has stopped.
            device.menu_items = []
            if not menu_items_failed:
                _LOGGER.warning(
                    "Could not read the menu items of %s: %s",
                    device.name,
                    describe_error(error),
                )
            menu_items_failed = True
        else:
            menu_items_failed = False

    async def async_update() -> None:
        nonlocal polls
        await device.async_update_state()
        if NuosSplitMenuItem.POWER_CONSUMPTION in entity_contexts():
            await async_update_menu_items()
        polls += 1
        if polls % SETTINGS_EVERY_POLLS:
            return
        old_settings = device.plant_settings
        try:
            await device.async_update_settings()
        except CLOUD_ERRORS as error:
            _LOGGER.warning(
                "Keeping old settings of %s: %s", device.name, describe_error(error)
            )
            return
        if not device.plant_settings:
            # The library gives {} for an empty answer.
            device.plant_settings = old_settings
            _LOGGER.warning("Keeping old settings of %s: empty answer", device.name)

    return async_update


class DeviceDataUpdateCoordinator(TimestampDataUpdateCoordinator[None]):
    """Manages polling for state changes from the device."""

    config_entry: AristonConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AristonConfigEntry,
        device: AristonBaseDevice,
        scan_interval_seconds: int,
        coordinator_name: str,
        async_update_state: Callable[[], Awaitable[Any]],
    ) -> None:
        """Initialize the data update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}-{device.name}-{coordinator_name}",
            update_interval=timedelta(seconds=scan_interval_seconds),
        )

        self.device = device
        self._async_update_state = async_update_state
        self._default_update_interval = timedelta(seconds=scan_interval_seconds)
        self._backoff_factor = 1

    async def _async_update_data(self) -> None:
        """Update the device and poll less often while the cloud rate limits us."""
        try:
            await self._async_update_state()
        except ConnectionException as error:
            kind = classify_error(error)
            placeholders = {"error": describe_error(error)}
            if kind is CloudErrorKind.AUTH:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="auth_failed",
                    translation_placeholders=placeholders,
                ) from error
            if kind is CloudErrorKind.RATE_LIMIT:
                self._backoff_factor = min(self._backoff_factor * 2, MAX_BACKOFF_FACTOR)
                self.update_interval = (
                    self._default_update_interval * self._backoff_factor
                )
                _LOGGER.warning(
                    "Rate limited (429) by Ariston cloud. Next update of %s in %s",
                    self.name,
                    self.update_interval,
                )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="rate_limited",
                ) from error
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders=placeholders,
            ) from error

        if self._backoff_factor > 1:
            self._backoff_factor = 1
            self.update_interval = self._default_update_interval
            _LOGGER.info(
                "Ariston cloud no longer rate limits %s. Update interval restored",
                self.name,
            )

    @property
    def data_is_recent(self) -> bool:
        """Return True if the last successful poll was recent."""
        return (
            self.last_update_success_time is not None
            and dt_util.utcnow() - self.last_update_success_time < RECENT_DATA
        )


@dataclass
class AristonData:
    """Coordinators of one config entry. A disabled one is None."""

    coordinator: DeviceDataUpdateCoordinator
    bus_errors_coordinator: DeviceDataUpdateCoordinator | None = None
    energy_coordinator: DeviceDataUpdateCoordinator | None = None
    metering_coordinator: DeviceDataUpdateCoordinator | None = None
    # Sends the writes of all platforms and services one at a time.
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def coordinators(self) -> dict[str, DeviceDataUpdateCoordinator | None]:
        """Return every coordinator by its name, None when disabled."""
        return {
            COORDINATOR: self.coordinator,
            BUS_ERRORS_COORDINATOR: self.bus_errors_coordinator,
            ENERGY_COORDINATOR: self.energy_coordinator,
            METERING_COORDINATOR: self.metering_coordinator,
        }

    def get_coordinator(self, name: str) -> DeviceDataUpdateCoordinator | None:
        """Return a coordinator by its name, for example a description's one."""
        return self.coordinators[name]


type AristonConfigEntry = ConfigEntry[AristonData]
