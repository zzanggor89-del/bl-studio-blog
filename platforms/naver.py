from __future__ import annotations

import re
from urllib.parse import urlparse

from .base import PlatformAdapter


class NaverPlatformAdapter(PlatformAdapter):
    kind = "naver"
    label = "네이버"
    tab_title = "네이버 에디터"
    prepare_method = "prepare_naver_editor"

    def blog_id(self) -> str:
        """Return the public blog URL slug, not the Naver login username."""
        account = self.config_reader().get("account") or {}
        raw = str(account.get("blogId") or account.get("blogUrl") or "").strip()
        if re.match(r"^https?://", raw, re.IGNORECASE):
            parsed = urlparse(raw)
            raw = next((part for part in parsed.path.split("/") if part), "")
        elif "/" in raw:
            raw = raw.split("/", 1)[0]
        return "".join(char for char in raw if char.isalnum() or char in "_-")

    def account_identity(self) -> str:
        account = self.config_reader().get("account") or {}
        return str(
            account.get("loginId")
            or account.get("blogId")
            or account.get("displayName")
            or "default"
        )

    def editor_url(self) -> str:
        blog_id = self.blog_id()
        if blog_id:
            return f"https://blog.naver.com/PostWriteForm.naver?blogId={blog_id}"
        return "https://blog.naver.com/PostWriteForm.naver"
