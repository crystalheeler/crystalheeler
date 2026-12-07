"""D10: one camera entity for each AnyCam card, fed by AnyCam's own relay."""
from __future__ import annotations

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import AnyCamEntity, setup_entities
from .hub import AnyCamHub


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    setup_entities(hass, entry, async_add_entities,
                   lambda hub, cam: [AnyCamCamera(hub, cam)])


class AnyCamCamera(AnyCamEntity, Camera):
    """The card's video. Its name is the card's name (the device's)."""

    _attr_name = None

    def __init__(self, hub: AnyCamHub, cam: dict) -> None:
        AnyCamEntity.__init__(self, hub, cam, "camera")
        Camera.__init__(self)
        self._has_stream = bool(cam.get("has_stream"))

    @property
    def supported_features(self) -> CameraEntityFeature:
        return CameraEntityFeature.STREAM if self.cam.get("has_stream") else CameraEntityFeature(0)

    @property
    def is_recording(self) -> bool:
        return bool(self.cam.get("recording"))

    @property
    def motion_detection_enabled(self) -> bool:
        return bool(self.cam.get("armed"))

    @property
    def extra_state_attributes(self) -> dict:
        cam = self.cam
        return {"anycam_id": cam.get("id"), "logged_in": bool(cam.get("logged_in")),
                "ingress_path": self.hub.state.get("ingress_path") or None}

    async def stream_source(self) -> str | None:
        return await self.hub.stream_url(self.cam.get("id", "")) if self.cam.get("has_stream") else None

    async def async_camera_image(self, width: int | None = None,
                                 height: int | None = None) -> bytes | None:
        return await self.hub.snapshot(self.cam.get("id", ""))

    async def async_enable_motion_detection(self) -> None:
        await self.hub.arm(self.cam.get("id", ""), True)

    async def async_disable_motion_detection(self) -> None:
        await self.hub.arm(self.cam.get("id", ""), False)

    @callback
    def _state_changed(self) -> None:
        has = bool(self.cam.get("has_stream"))
        if has != self._has_stream:
            self._has_stream = has
            # Home Assistant keeps the camera's stream choices; ask again after a login
            refresh = getattr(self, "async_refresh_providers", None)
            if refresh is not None:
                self.hass.async_create_task(refresh())
        super()._state_changed()
