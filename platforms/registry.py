from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .base import PlatformAdapter
from .naver import NaverPlatformAdapter
from .tistory import TistoryPlatformAdapter


def build_platform_registry(
    data_dir: Path,
    config_reader: Callable[[], dict[str, Any]],
) -> dict[str, PlatformAdapter]:
    adapters: list[PlatformAdapter] = [
        NaverPlatformAdapter(data_dir, config_reader),
        TistoryPlatformAdapter(data_dir, config_reader),
    ]
    return {adapter.kind: adapter for adapter in adapters}

