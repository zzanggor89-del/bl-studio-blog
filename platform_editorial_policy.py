from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class PlatformEditorialPolicy:
    platform: str
    minimum_chars: int
    target_min_chars: int
    target_max_chars: int
    body_image_count: int = 3
    related_post_limit: int = 3
    related_post_min_score: int = 4
    require_category: bool = False

    def length_profile(self, mode: str = "long") -> dict[str, Any]:
        return {
            "mode": mode,
            "label": "장문",
            "minimum": self.minimum_chars,
            "targetMin": self.target_min_chars,
            "targetMax": self.target_max_chars,
            "platform": self.platform,
        }

    def metadata(self) -> dict[str, Any]:
        return asdict(self)


PLATFORM_EDITORIAL_POLICIES: dict[str, PlatformEditorialPolicy] = {
    "naver": PlatformEditorialPolicy(
        platform="naver",
        minimum_chars=1800,
        target_min_chars=2100,
        target_max_chars=2900,
    ),
    "tistory": PlatformEditorialPolicy(
        platform="tistory",
        minimum_chars=2600,
        target_min_chars=2800,
        target_max_chars=3800,
        require_category=True,
    ),
}

BASE_LENGTH_PROFILES: dict[str, dict[str, Any]] = {
    "medium": {"mode": "medium", "label": "중문", "minimum": 1000, "targetMin": 1200, "targetMax": 1800},
    "short": {"mode": "short", "label": "짧은 글", "minimum": 550, "targetMin": 700, "targetMax": 1000},
}


def normalize_platform(value: Any) -> str:
    return "tistory" if str(value or "").strip().lower() == "tistory" else "naver"


def normalize_platforms(values: Iterable[Any] | None) -> list[str]:
    platforms: list[str] = []
    for value in values or ["naver"]:
        platform = normalize_platform(value)
        if platform not in platforms:
            platforms.append(platform)
    return platforms or ["naver"]


def platform_policy(platform: Any) -> PlatformEditorialPolicy:
    return PLATFORM_EDITORIAL_POLICIES[normalize_platform(platform)]


def content_length_profile(value: Any = "long", platforms: Iterable[Any] | None = None) -> dict[str, Any]:
    mode = str(value or "long").strip().lower()
    if mode in BASE_LENGTH_PROFILES:
        return dict(BASE_LENGTH_PROFILES[mode])
    requested = normalize_platforms(platforms)
    # One factual Canonical IR feeds both renderers. When Tistory is requested,
    # generate the richer shared article instead of maintaining a second prose path.
    owner = "tistory" if "tistory" in requested else "naver"
    return platform_policy(owner).length_profile("long")


def resolve_platform_category(platform: Any, logical_category: Any, settings: dict[str, Any] | None) -> str:
    kind = normalize_platform(platform)
    config = settings or {}
    logical = str(logical_category or "").strip()
    section_name = "tistory" if kind == "tistory" else "account"
    section = config.get(section_name) if isinstance(config.get(section_name), dict) else {}
    category_map = section.get("categoryMap") if isinstance(section.get("categoryMap"), dict) else {}
    mapped = str(category_map.get(logical) or "").strip()
    # The article's reviewed logical category wins. A platform default is only
    # a fallback for uncategorized legacy drafts.
    return mapped or logical or str(section.get("defaultCategory") or "").strip()


def platform_package_issues(
    platform: Any,
    *,
    category: Any,
    representative_asset_id: Any,
    body_image_count: int,
) -> list[str]:
    policy = platform_policy(platform)
    issues: list[str] = []
    if policy.require_category and not str(category or "").strip():
        issues.append("platform_category_missing")
    if not str(representative_asset_id or "").strip():
        issues.append("representative_image_missing")
    if int(body_image_count or 0) < policy.body_image_count:
        issues.append(f"body_images_short:{int(body_image_count or 0)}/{policy.body_image_count}")
    return issues
