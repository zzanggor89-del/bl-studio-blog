from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable
import shutil


@dataclass(frozen=True)
class PlatformPaths:
    storage: Path
    cache: Path


class PlatformAdapter(ABC):
    """Platform contract shared by the desktop shell.

    Adapters own URLs, persistent sessions, labels, and lifecycle dispatch.
    Editor-specific DOM operations remain isolated behind the named host
    method until they can be moved without risking a live publishing session.
    """

    kind: str
    label: str
    tab_title: str
    prepare_method: str

    def __init__(self, data_dir: Path, config_reader: Callable[[], dict[str, Any]]):
        self.data_dir = Path(data_dir)
        self.config_reader = config_reader

    def account_identity(self) -> str:
        """Return the active account identity without exposing a raw credential.

        Subclasses choose a stable public blog identifier.  The value is used only
        to derive a local Chromium storage folder; passwords and cookies are left
        to Chromium's encrypted profile store.
        """
        return "default"

    @property
    def profile_key(self) -> str:
        identity = self.account_identity().strip().lower() or "default"
        digest = sha256(f"{self.kind}:{identity}".encode("utf-8")).hexdigest()[:12]
        return f"{self.kind}-{digest}"

    @property
    def profile_label(self) -> str:
        return f"{self.label} · {self.profile_key.rsplit('-', 1)[-1]}"

    def _legacy_paths(self) -> PlatformPaths:
        return PlatformPaths(
            storage=self.data_dir / f"{self.kind}-profile",
            cache=self.data_dir / f"{self.kind}-cache",
        )

    @property
    def paths(self) -> PlatformPaths:
        root = self.data_dir / "browser-profiles" / self.kind / self.profile_key
        return PlatformPaths(
            storage=root / "storage",
            cache=root / "cache",
        )

    def ensure_profile_paths(self) -> PlatformPaths:
        """Create an account-isolated browser profile and migrate the old one once.

        Versions before 0.8 used one storage directory per platform.  A one-time
        copy preserves the user's existing Naver/Tistory login after upgrading
        without deleting the legacy profile, while later account changes receive
        fully separate folders.
        """
        paths = self.paths
        legacy = self._legacy_paths()
        for source, target in ((legacy.storage, paths.storage), (legacy.cache, paths.cache)):
            if source.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copytree(source, target)
                except OSError:
                    # A locked profile is left untouched; Chromium will use a new
                    # profile and the next clean launch can finish the migration.
                    pass
        paths.storage.mkdir(parents=True, exist_ok=True)
        paths.cache.mkdir(parents=True, exist_ok=True)
        return paths

    def profile_metadata(self) -> dict[str, str]:
        paths = self.paths
        return {
            "platform": self.kind,
            "label": self.label,
            "profileKey": self.profile_key,
            "profileLabel": self.profile_label,
            "storageReady": str(paths.storage.exists()).lower(),
            "passwordStorage": "none",
        }

    @abstractmethod
    def editor_url(self) -> str:
        raise NotImplementedError

    def prepare(self, shell: Any, view: Any) -> None:
        getattr(shell, self.prepare_method)(view)

    def accepts_transfer(self, transfer: dict[str, Any]) -> bool:
        return str(transfer.get("platform") or "naver").lower() == self.kind
