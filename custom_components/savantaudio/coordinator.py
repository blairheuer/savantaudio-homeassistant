"""Polling for Savant Audio Switches (SSA-3220)."""
from __future__ import annotations

import datetime
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
import savantaudio.client as sa

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

IDLE_INTERVAL = datetime.timedelta(minutes=1)
ROUTED_INTERVAL = datetime.timedelta(seconds=15)
# At the routed interval, this many lighter reads between full ones keeps every
# zone at most a minute old.
LIGHT_READS_PER_FULL_READ = 3
# Over a serial line nothing else shares the switch's port, so every route is
# read every few seconds and a room started from the Savant app shows up (and
# wakes its amp) about that fast. Twelve routes take about 0.4 s there, a zone's
# levels about 0.2 s. The Savant app only changes a room's level while it's
# routed, and the host sets one just before it starts a room and just after it
# stops one, so a read refreshes the levels of routed zones and of any zone whose
# route changed on this read or the last. Once a minute it also reads one idle
# zone's levels, in turn, in case something else changed them. Reading flat out
# didn't slow the switch's TCP replies (2026-12-02), so the interval is a
# choice, not a limit.
SERIAL_INTERVAL = datetime.timedelta(seconds=5)
SERIAL_READS_PER_IDLE_LEVEL_READ = round(IDLE_INTERVAL / SERIAL_INTERVAL)


class SavantAudioCoordinator(DataUpdateCoordinator[None]):
    """Read the zones in one short session, leaving the port free in between.

    A second controller on the TCP port stops the Savant host's own routing from
    taking effect, so one socket per cycle replaces a poll per zone. The state
    itself stays on the client's Switch and Output objects.

    Nothing tells us when the Savant host changes a level or route, so changes
    only show up on a read. Over TCP, reads are quicker while any zone is routed
    to an input, and lighter too: every route, but levels only for routed zones.
    Over a serial line, every route is read every few seconds.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        switch: sa.Switch,
        outputs: list[int],
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=IDLE_INTERVAL,
        )
        self.switch = switch
        self._outputs = outputs
        self._light_reads = 0
        self._levels_read = False
        # Over serial: zones whose route changed on the last read, reads since
        # an idle zone's levels were read, and where that rotation stands.
        self._route_changed: set[int] = set()
        self._serial_reads = 0
        self._turn = 0

    async def _async_setup(self) -> None:
        """Read the switch's identity, which the device registry needs."""
        try:
            async with self.switch.session():
                await self.switch.refresh_info()
        except sa.SavantError as err:
            raise UpdateFailed(str(err)) from err

    async def _async_update_data(self) -> None:
        """Read every zone's route, and the levels of those that need it."""
        try:
            async with self.switch.session():
                before = dict(self.switch.links)
                for number in self._outputs:
                    await self.switch.refresh_link(number)
                for number in self._levels_to_read(before):
                    await self.switch.output(number).refresh()
        except sa.SavantError as err:
            # Don't retry a switch that's down any faster than usual.
            self.update_interval = IDLE_INTERVAL
            raise UpdateFailed(str(err)) from err
        self._levels_read = True
        self.update_interval = self._interval_for_routes()

    def _levels_to_read(self, before: dict[int, int]) -> list[int]:
        """Pick the zones whose levels this read refreshes, once routes are read."""
        links = self.switch.links
        if not self._levels_read:
            # The first read fills in every level, whatever the line.
            return list(self._outputs)
        if self.switch.via_serial:
            changed = {n for n in self._outputs if links.get(n) != before.get(n)}
            wanted = {n for n in self._outputs if n in links} | changed | self._route_changed
            self._route_changed = changed
            self._serial_reads += 1
            if self._serial_reads >= SERIAL_READS_PER_IDLE_LEVEL_READ:
                self._serial_reads = 0
                wanted |= self._next_idle_zone(wanted)
            return [number for number in self._outputs if number in wanted]
        full = (
            self.update_interval != ROUTED_INTERVAL
            or self._light_reads >= LIGHT_READS_PER_FULL_READ
        )
        self._light_reads = 0 if full else self._light_reads + 1
        return [number for number in self._outputs if full or number in links]

    def _next_idle_zone(self, wanted: set[int]) -> set[int]:
        """The next zone in turn whose levels this read isn't already reading."""
        count = len(self._outputs)
        for step in range(count):
            number = self._outputs[(self._turn + step) % count]
            if number not in wanted:
                self._turn += step + 1
                return {number}
        return set()

    def _interval_for_routes(self) -> datetime.timedelta:
        """Read quicker over serial, or while a zone is routed, once startup is over.

        A busy startup already stretches a read to many seconds.
        """
        if self.hass.state is not CoreState.running:
            return IDLE_INTERVAL
        if self.switch.via_serial:
            return SERIAL_INTERVAL
        if any(number in self.switch.links for number in self._outputs):
            return ROUTED_INTERVAL
        return IDLE_INTERVAL

    @callback
    def async_routes_changed(self) -> None:
        """Change speed at once after a command, rather than on the next read."""
        interval = self._interval_for_routes()
        if interval != self.update_interval:
            self.update_interval = interval
            self._schedule_refresh()
