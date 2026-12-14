"""Platform adapters: how one platform's sidecar splits into neutral columns and joins back."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Metadata:
    """A post's text, neutral across platforms; whatever else the platform keeps sits in platform_meta."""
    title: str | None
    description: str | None
    tags: list[str] | None
    platform_meta: dict


class Platform(Protocol):
    NAME: str

    def split(self, sidecar: dict) -> Metadata: ...

    def join(self, meta: Metadata, post_id: str | None) -> dict: ...

    def status_of(self, post_id: str | None, platform_meta: dict, now: datetime) -> str: ...

    def url_of(self, post_id: str) -> str: ...

    def account(self, profile: str) -> tuple[str, str]:
        """The account's id and title."""

    def post_gone(self, post_id: str, profile: str) -> bool | None:
        """True when the platform says the post is gone, None when it could not tell."""


def get(name: str) -> Platform:
    if name == "youtube":
        from . import youtube
        return youtube  # type: ignore[return-value]
    raise ValueError(f"no adapter for platform {name}")
