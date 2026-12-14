"""Store mode, decided once per command: a Walker source (series or single walker) with `store:` in Walker's
config.yaml. A plain folder, or no `store:`, is file mode, and this module then opens nothing."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from metatube_helper.store.settings import StoreError, StoreSettings, configured, load_settings
from metatube_helper.walker import detect


@dataclass
class StoreContext:
    store: object  # PgStore
    settings: StoreSettings
    channel: str
    profile: str
    titles: dict[str, str]
    warnings: list[str] = field(default_factory=list)  # added to the command's payload as `store_warnings`
    _blobs: object | None = field(default=None, repr=False)

    @property
    def blobs(self):
        """The container (opened on first use)."""
        if self._blobs is None:
            from metatube_helper.store.blobs import AzureBlobs

            self._blobs = AzureBlobs(self.settings)
        return self._blobs


def is_store_source(folder: Path) -> bool:
    """True when `folder` is a Walker series or single walker and a store is configured (reads YAML only)."""
    return Path(folder).is_dir() and detect(Path(folder)) in ("series", "single") and configured()


def open_context(profile: str, channel: str | None) -> StoreContext:
    """Open and check the configured store (StoreError when it cannot be used), promote the scheduled posts whose time
    has passed (a failed promotion is a warning: the command still runs, and the next one promotes), and settle the
    command's channel (RuntimeError when the profile's channel cannot be told)."""
    from metatube_helper.channel import default_channel
    from metatube_helper.store.publications import promote_due
    from metatube_helper.store.rows import PgStore

    settings = load_settings()
    if settings is None:
        raise StoreError("Walker's config.yaml has no `store:`")
    store = PgStore(settings.db_url)
    try:
        store.check()
        try:
            promote_due(store)
        except StoreError as e:
            warnings = [f"scheduled videos whose time has passed were not marked live: {e}"]
        else:
            warnings = []
        titles = store.channels()
        chosen = default_channel(profile, channel)
    except BaseException:
        store.close()
        raise
    return StoreContext(store=store, settings=settings, channel=chosen, profile=profile, titles=titles,
                        warnings=warnings)


def store_for(folder: Path, profile: str, channel: str | None) -> StoreContext | None:
    """The store context for a Walker source in store mode; None in file mode. Opens and checks the store: a
    StoreError when it cannot be used (unreachable, not migrated); a RuntimeError when the channel cannot be told."""
    if not is_store_source(folder):
        return None
    return open_context(profile, channel)
