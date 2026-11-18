"""The only planned abstraction: a channel adapter. WhatsApp/Instagram/email come in phase C."""

from __future__ import annotations

from typing import Protocol


class Channel(Protocol):
    name: str

    async def send(self, guest_id: str, text: str) -> None: ...

    async def send_typing(self, guest_id: str) -> None:
        """Typing indicator where the channel supports it (no-op elsewhere)."""
        ...
