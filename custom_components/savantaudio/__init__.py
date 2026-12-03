"""Support for Savant Audio Switches (SSA-3220)."""
import asyncio
import datetime
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ENABLED, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
import homeassistant.helpers.config_validation as cv
import savantaudio.client as sa

from .const import (
    CONF_NUMBER,
    CONF_SERIAL_URL,
    CONF_SOURCES,
    CONF_ZONES,
    DEFAULT_PORT,
    DOMAIN,
    PLATFORMS,
    STARTUP_MESSAGE,
)
from .coordinator import SavantAudioCoordinator

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> bool:
    """Set up platform from a ConfigEntry."""
    _LOGGER.info(f'async_setup_entry: {DOMAIN}')
    if hass.data.get(DOMAIN) is None:
        hass.data.setdefault(DOMAIN, {})
        _LOGGER.info(STARTUP_MESSAGE)

    config = dict(entry.data)
    # Update our config to include new repos and remove those that have been removed.
    if entry.options:
        config.update(entry.options)

    outputs = sorted(
        int(zone[CONF_NUMBER])
        for zone in config.get(CONF_ZONES, {}).values()
        if zone.get(CONF_ENABLED, True)
    )
    switch = sa.Switch(
        host=config[CONF_HOST],
        port=config.get(CONF_PORT, DEFAULT_PORT),
        # A serial line to the switch, if any; TCP stays the fallback.
        serial_url=config.get(CONF_SERIAL_URL) or None,
    )
    coordinator = SavantAudioCoordinator(hass, entry, switch, outputs)
    # Raises ConfigEntryNotReady if the switch isn't answering, so Home Assistant
    # keeps retrying instead of leaving the zones gone until a manual reload.
    try:
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        # A serial line stays open between reads; don't leave this one behind.
        await switch.close()
        raise
    entry.runtime_data = coordinator

    hass.data[DOMAIN][entry.entry_id] = config
    entry.async_on_unload(entry.add_update_listener(update_listener))

    # Forward the setup to the media_player platform.
    for platform in PLATFORMS:
        await hass.config_entries.async_forward_entry_setups(entry, [platform])
    return True

async def async_unload_entry(
    hass: HomeAssistant, 
    entry: ConfigEntry
) -> bool:
    """Unload a config entry."""
    _LOGGER.info(f'async_unload_entry: {DOMAIN}')
    unload_ok = all(
        await asyncio.gather(
            *[hass.config_entries.async_forward_entry_unload(entry, platform)
              for platform in PLATFORMS]
        )
    )

    # Remove config entry from domain.
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
        await entry.runtime_data.switch.close()

    return unload_ok

async def update_listener(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """Update listener."""
    _LOGGER.info(f'update_listener: {DOMAIN}')
    await hass.config_entries.async_reload(config_entry.entry_id)

async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Savant component from yaml configuration."""
    _LOGGER.info(f'async_setup: {DOMAIN}')
    hass.data.setdefault(DOMAIN, {})
    return True

async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)
