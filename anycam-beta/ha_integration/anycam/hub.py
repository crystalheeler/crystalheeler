"""The link to the AnyCam add-on: its state, its events and its commands."""
from __future__ import annotations

import asyncio
import logging

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import INTEGRATION_HEADER, VERSION, signal_event, signal_state

_LOGGER = logging.getLogger(__name__)
TIMEOUT = aiohttp.ClientTimeout(total=15)
RECONNECT_MAX_S = 60


class AnyCamHub:
    """AnyCam's state, kept current over one WebSocket."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        data = entry.data
        self.base = f"http://{data['host']}:{data['port']}"
        self.headers = {"Authorization": f"Bearer {data['token']}", INTEGRATION_HEADER: VERSION}
        self.session = async_get_clientsession(hass)
        self.state: dict = {"cameras": []}
        self.connected = False

    # ── state ────────────────────────────────────────────────────────────────
    def cameras(self) -> dict[str, dict]:
        return {c["key"]: c for c in self.state.get("cameras", [])}

    def camera(self, key: str) -> dict | None:
        return self.cameras().get(key)

    async def async_fetch_state(self) -> None:
        async with self.session.get(f"{self.base}/api/ha/state", headers=self.headers,
                                    timeout=TIMEOUT) as resp:
            resp.raise_for_status()
            self.state = await resp.json()
        self.connected = True

    def start(self) -> None:
        self.entry.async_create_background_task(self.hass, self._listen(), "anycam-websocket")

    async def _listen(self) -> None:
        delay = 2
        while True:
            try:
                async with self.session.ws_connect(f"{self.base}/api/ha/ws", headers=self.headers,
                                                   heartbeat=30) as ws:
                    delay = 2
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            break
                        self._message(msg.json())
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as ex:
                _LOGGER.debug("AnyCam connection lost: %s", ex)
            if self.connected:
                self.connected = False
                async_dispatcher_send(self.hass, signal_state(self.entry.entry_id))
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_S)

    def _message(self, data: dict) -> None:
        if data.get("type") == "state":
            self.state = data
            self.connected = True
            async_dispatcher_send(self.hass, signal_state(self.entry.entry_id))
        elif data.get("type") == "event":
            async_dispatcher_send(self.hass, signal_event(self.entry.entry_id), data)

    # ── commands ─────────────────────────────────────────────────────────────
    async def stream_url(self, camera_id: str) -> str | None:
        try:
            async with self.session.get(f"{self.base}/api/ha/stream/{camera_id}",
                                        headers=self.headers, timeout=TIMEOUT) as resp:
                if resp.status != 200:
                    return None
                return (await resp.json()).get("url")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def snapshot(self, camera_id: str) -> bytes | None:
        try:
            async with self.session.get(f"{self.base}/api/ha/snapshot/{camera_id}",
                                        headers=self.headers, timeout=TIMEOUT) as resp:
                return await resp.read() if resp.status == 200 else None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def _post(self, path: str, body: dict) -> dict | None:
        try:
            async with self.session.post(f"{self.base}{path}", json=body, headers=self.headers,
                                         timeout=TIMEOUT) as resp:
                return await resp.json() if resp.status == 200 else None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def rename(self, camera_id: str, name: str) -> bool:
        return await self._post(f"/api/ha/rename/{camera_id}", {"name": name}) is not None

    async def arm(self, camera_id: str, enabled: bool) -> bool:
        return await self._post(f"/api/ha/arm/{camera_id}", {"enabled": enabled}) is not None
