from __future__ import annotations

import re

from .base import PlatformAdapter


class TistoryPlatformAdapter(PlatformAdapter):
    kind = "tistory"
    label = "티스토리"
    tab_title = "티스토리 에디터"
    prepare_method = "prepare_tistory_editor"

    def account_identity(self) -> str:
        settings = self.config_reader().get("tistory") or {}
        return str(
            settings.get("blogUrl")
            or settings.get("blogName")
            or settings.get("displayName")
            or "default"
        )

    def editor_url(self) -> str:
        settings = self.config_reader().get("tistory") or {}
        raw = str(settings.get("blogUrl") or settings.get("blogName") or "").strip()
        if not raw:
            return "https://www.tistory.com/"
        value = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE).split("/", 1)[0].lower().strip(".")
        if re.fullmatch(r"[a-z0-9-]+", value):
            value = f"{value}.tistory.com"
        if not re.fullmatch(r"[a-z0-9-]+\.tistory\.com", value):
            return "https://www.tistory.com/"
        return f"https://{value}/manage/newpost"
