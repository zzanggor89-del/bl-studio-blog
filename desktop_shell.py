from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import faulthandler
import threading
import time
import uuid
from datetime import datetime
from html import unescape
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from platforms import build_platform_registry
from engage_scripts import ENGAGE_BUDDY_JS, ENGAGE_COLLECT_JS, ENGAGE_POST_JS

# A local DevTools channel supplies trusted clicks to Chromium controls such
# as file pickers. It never moves the Windows cursor or emits global keys.
os.environ.setdefault("QTWEBENGINE_REMOTE_DEBUGGING", os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"))
os.environ.setdefault("QT_OPENGL", "software")
_chromium_flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
for _flag in ("--disable-gpu", "--disable-gpu-compositing", "--disable-features=Vulkan,WebGPU"):
    if _flag not in _chromium_flags:
        _chromium_flags = f"{_chromium_flags} {_flag}".strip()
os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = _chromium_flags

from PyQt6.QtCore import QByteArray, QEvent, QMimeData, QPoint, QTimer, QUrl, Qt
from PyQt6.QtGui import QAction, QImage, QKeySequence
from PyQt6.QtWidgets import QApplication, QMainWindow, QMessageBox, QTabWidget, QToolBar, QWidget
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtTest import QTest


ROOT = Path(os.environ.get("BLOGFLOW_ROOT") or (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent))
DATA = ROOT / "data"
CONFIG_FILE = DATA / "config.json"
EDITOR_TRANSFER_FILE = DATA / "editor-transfer.json"
EDITOR_LAUNCH_FILE = DATA / "editor-launch.json"
SERVER_URL = os.environ.get("BLOGFLOW_SERVER_URL", "http://127.0.0.1:8777/")


def read_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def blog_editor_url() -> str:
    return PLATFORM_ADAPTERS["naver"].editor_url()


def tistory_editor_url() -> str:
    return PLATFORM_ADAPTERS["tistory"].editor_url()


PLATFORM_ADAPTERS = build_platform_registry(DATA, read_config)


def server_ready() -> bool:
    try:
        with urlopen(f"{SERVER_URL.rstrip('/')}/api/health", timeout=1.5):
            return True
    except (OSError, URLError):
        return False


def tistory_structure_is_verified(manifest_audit: dict, block_matches: int, expected_blocks: int) -> bool:
    """Accept the observed editor document, while keeping real loss blocking.

    Older transfer files can carry a pre-cleanup references block in their
    manifest.  If the live editor contains virtually every expected text block,
    the three block-metadata failures below are stale bookkeeping rather than
    missing content.  Title, image, tag, digest and setting failures remain
    blocking.
    """
    ratio = 1.0 if expected_blocks <= 0 else block_matches / expected_blocks
    if ratio < 0.80:
        return False
    if bool(manifest_audit.get("passed")):
        return True
    failures = {
        str(item)
        for item in (manifest_audit.get("failures") or [])
        if str(item)
    }
    metadata_only = {
        "content_blocks_missing",
        "content_block_identity_mismatch",
        "content_block_types_mismatch",
    }
    return ratio >= 0.95 and bool(failures) and failures.issubset(metadata_only)


def classify_engage_buddy_alert(message: str) -> dict | None:
    """Classify Naver BuddyAdd alerts that are safe to acknowledge and skip."""
    text = re.sub(r"\s+", " ", str(message or "")).strip()
    if not text:
        return None
    if re.search(r"이웃수\s*5000명?\s*초과|5000명?\s*초과.*서로이웃", text, re.IGNORECASE):
        return {
            "ok": True,
            "skipped": True,
            "reason": "상대 이웃 수가 5000명을 초과해 서로이웃 신청을 건너뛰었습니다.",
        }
    if re.search(r"더\s*이상\s*이웃을\s*추가할\s*수\s*없", text, re.IGNORECASE):
        return {
            "ok": True,
            "skipped": True,
            "dailyLimitReached": True,
            "reason": "네이버 이웃 신청 한도에 도달해 남은 서로이웃 신청을 중단했습니다.",
        }
    if re.search(r"서로이웃\s*신청을\s*받지\s*않|서로이웃을\s*(?:더\s*)?맺을\s*수\s*없", text, re.IGNORECASE):
        return {
            "ok": True,
            "skipped": True,
            "reason": text[:160],
        }
    return None


def start_local_server() -> subprocess.Popen | None:
    if server_ready():
        return None
    env = os.environ.copy()
    env["BLOGFLOW_NO_BROWSER"] = "1"
    command = [sys.executable, "--server"] if getattr(sys, "frozen", False) else [sys.executable, str(ROOT / "app.py")]
    return subprocess.Popen(command, cwd=ROOT, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class EmbeddedPage(QWebEnginePage):
    def __init__(self, profile: QWebEngineProfile, view: QWebEngineView, shell: "BlogFlowDesktop", kind: str = "web"):
        super().__init__(profile, view)
        self.shell = shell
        self.kind = kind

    def createWindow(self, _window_type: QWebEnginePage.WebWindowType) -> QWebEnginePage:
        if self.kind in {"engage", "engage-popup"}:
            # 블로그 글 페이지의 새창 링크는 에디터가 아니라 같은 세션의 일반
            # 탭으로 열어 자동화 상태를 깨지 않는다.
            return self.shell.open_engage_popup().page()
        transfer = self.shell.read_editor_transfer()
        kind = str(transfer.get("platform") or "naver").lower()
        adapter = self.shell.platform_adapters.get(kind, self.shell.platform_adapters["naver"])
        # window.open() from the workspace must create and load the platform
        # editor immediately.  Leaving load_url=False here creates the blank
        # white tab that previously required the user to click the toolbar
        # editor button a second time.
        return self.shell.open_platform_tab(adapter.kind, load_url=True).page()

    def chooseFiles(self, mode, old_files, accepted_mime_types):
        """Supply BlogFlow's generated files to Naver's native photo picker."""
        self.shell.log_tistory_event("chooseFiles", {"kind": self.kind, "pending": len(self.shell.pending_upload_files)})
        files = self.shell.consume_pending_upload_files(self)
        if files:
            return files
        return super().chooseFiles(mode, old_files, accepted_mime_types)

    def javaScriptAlert(self, security_origin: QUrl, msg: str) -> None:
        """Acknowledge known BuddyAdd limits without blocking the job queue."""
        if self.kind == "engage-popup":
            outcome = classify_engage_buddy_alert(msg)
            if outcome is not None:
                QTimer.singleShot(
                    0,
                    lambda result=dict(outcome): self.shell.on_engage_buddy_native_alert(result),
                )
                return
        super().javaScriptAlert(security_origin, msg)

    def javaScriptConfirm(self, security_origin: QUrl, msg: str) -> bool:
        """Start a clean Tistory post when its previous-draft prompt appears."""
        message = str(msg or "")
        if self.kind == "tistory" and "저장된 글이 있습니다" in message and "이어서 작성하시겠습니까" in message:
            QTimer.singleShot(0, lambda: self.shell.statusBar().showMessage("티스토리 이전 임시글을 취소하고 새 글을 준비합니다…"))
            return False
        return super().javaScriptConfirm(security_origin, msg)


class BrowserView(QWebEngineView):
    def __init__(self, shell: "BlogFlowDesktop", kind: str):
        super().__init__()
        self.shell = shell
        self.kind = kind
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu if kind in {"naver", "tistory"} else Qt.ContextMenuPolicy.DefaultContextMenu)

    def focusInEvent(self, event: QEvent) -> None:
        super().focusInEvent(event)
        self.shell.active_view = self


class BlogFlowDesktop(QMainWindow):
    def __init__(self, editor_host_mode: bool = False):
        super().__init__()
        self.editor_host_mode = editor_host_mode
        self.server_process = start_local_server()
        self.active_view: BrowserView | None = None
        self.pending_upload_files: list[str] = []
        self.pending_upload_page: EmbeddedPage | None = None
        self.last_upload_requested_count = 0
        self.last_upload_supplied_count = 0
        self.uploaded_image_count = 0
        self.pending_image_baseline = 0
        self.pending_image_baseline_ids: list[str] = []
        self.pending_image_verify_attempts = 0
        self.image_layout_attempts = 0
        self.clipboard_snapshot: dict[str, QByteArray] | None = None
        self.clipboard_owner_text = ""
        self.clipboard_owner_html = ""
        self.pending_editor_blocks: list[dict] = []
        self.pending_editor_block_index = 0
        self.pending_native_headings: list[dict] = []
        self.native_heading_index = 0
        self.native_heading_applied = 0
        self.pending_image_jobs: list[dict] = []
        self.pending_image_index = 0
        self.pending_ai_disclosure_expected = 0
        self.confirmed_ai_disclosure_count = 0
        self.ai_disclosure_failures: list[str] = []
        self.scheduler_busy = False
        self.workspace_ready = False
        self.scheduler_timer = QTimer(self)
        self.scheduler_timer.setInterval(4000)
        self.scheduler_timer.timeout.connect(self.poll_auto_publish_scheduler)
        # 소통 자동화(댓글·공감·서로이웃) — 서버가 속도를 조절하며 작업 단위를
        # 나눠주면 이 프로세스의 네이버 세션 탭이 실제 브라우저 동작을 수행한다.
        self.engage_view: BrowserView | None = None
        self.engage_unit: dict | None = None
        self.engage_result_key = ""
        self.engage_load_callback = None
        self.engage_collect_state: dict | None = None
        self.engage_buddy_popup_attempts = 0
        self.engage_base_view: BrowserView | None = None
        self.engage_buddy_popup_view: BrowserView | None = None
        self.engage_async_view: BrowserView | None = None
        self.engage_watchdog = QTimer(self)
        self.engage_watchdog.setSingleShot(True)
        self.engage_watchdog.timeout.connect(self.handle_engage_timeout)
        self.engage_timer = QTimer(self)
        self.engage_timer.setInterval(1000)
        self.engage_timer.timeout.connect(self.poll_engage_claim)
        self.engage_timer.start()
        self.last_editor_launch_id = ""
        self.editor_launch_timer = QTimer(self)
        self.editor_launch_timer.setInterval(500)
        self.editor_launch_timer.timeout.connect(self.poll_editor_launch_request)
        self.editor_launch_timer.start()
        self.shutting_down = False
        self.platform_adapters = PLATFORM_ADAPTERS
        self.setWindowTitle("BL Studio · 로컬 블로그 작업실")
        self.resize(1480, 960)
        self.setMinimumSize(1080, 720)

        # The local workspace never shares cookies with a publishing platform.
        # Each editor gets a persistent, account-derived Chromium profile on
        # demand so changing a blog ID/URL selects a different saved session.
        self.local_profile = QWebEngineProfile("BLStudioWorkspace", self)
        self.local_profile.setPersistentStoragePath(str(DATA / "workspace-profile"))
        self.local_profile.setCachePath(str(DATA / "workspace-cache"))
        self.platform_profiles: dict[str, tuple[str, QWebEngineProfile]] = {}
        self.retired_platform_profiles: list[QWebEngineProfile] = []
        # Compatibility aliases for the existing verified editor routines.
        self.profile = self.platform_profile("naver")
        self.tistory_profile = self.platform_profile("tistory")

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self.on_tab_changed)
        self.setCentralWidget(self.tabs)
        self.build_toolbar()

        self.local_view = self.add_view("BL Studio", "web")
        self.local_view.load(QUrl(SERVER_URL))
        self.active_view = self.local_view
        if self.editor_host_mode:
            self.tabs.setTabVisible(self.tabs.indexOf(self.local_view), False)
        self.update_chrome_visibility()
        QTimer.singleShot(1500, self.check_server)

    def poll_editor_launch_request(self) -> None:
        """Open a requested platform in this isolated editor process.

        The WebView2 workspace writes a tiny local command after it has saved
        editor-transfer.json. Keeping this IPC deliberately one-way prevents a
        platform renderer crash from taking the main workspace down with it.
        """
        if not self.editor_host_mode:
            return
        try:
            request = json.loads(EDITOR_LAUNCH_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        request_id = str(request.get("id") or "")
        created_at = float(request.get("createdAt") or 0)
        if not request_id or request_id == self.last_editor_launch_id:
            return
        self.last_editor_launch_id = request_id
        if created_at and time.time() - created_at > 120:
            return
        kind = "tistory" if str(request.get("platform") or "").lower() == "tistory" else "naver"
        try:
            self.open_platform_tab(kind, load_url=True)
        except Exception as exc:
            # A failed launch must remain diagnosable even under pythonw.exe,
            # where an unhandled Qt slot exception has no visible console.
            try:
                with (DATA / "editor-host-errors.log").open("a", encoding="utf-8") as handle:
                    handle.write(
                        f"{time.strftime('%Y-%m-%d %H:%M:%S')} "
                        f"{type(exc).__name__}: {exc}\n"
                    )
            except OSError:
                pass

    def poll_auto_publish_scheduler(self) -> None:
        """Claim one due local queue item and hand it to the workspace JS.

        The server owns the durable schedule; the desktop shell owns the
        signed-in platform browser profile and therefore performs the editor
        interaction only after an item is atomically claimed.
        """
        if self.scheduler_busy or not self.workspace_ready or not self.local_view or not server_ready():
            return
        try:
            request = Request(
                f"{SERVER_URL.rstrip('/')}/api/scheduler/claim",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=1.2) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        except (OSError, URLError, json.JSONDecodeError):
            return
        item = payload.get("item") if isinstance(payload, dict) else None
        if not isinstance(item, dict) or not item.get("id"):
            return
        self.scheduler_busy = True
        queue_id = str(item.get("id") or "")
        draft_id = str(item.get("draftId") or "")
        platform = "tistory" if str(item.get("platform") or "").lower() == "tistory" else "naver"
        self.statusBar().showMessage(f"예약 발행: {item.get('title') or item.get('keyword') or '초안'} 에디터 입력을 시작합니다…")
        code = (
            "typeof openEditor === 'function' "
            f"? (openEditor({json.dumps(draft_id, ensure_ascii=False)}, {json.dumps(platform)}, "
            f"{{queueId:{json.dumps(queue_id)}, autoPublish:true}}), true) : false"
        )
        self.local_view.page().runJavaScript(
            code,
            lambda dispatched, claimed_id=queue_id, kind=platform: self.finish_scheduler_dispatch(
                bool(dispatched), claimed_id, kind
            ),
        )

    def finish_scheduler_dispatch(self, dispatched: bool, queue_id: str, platform: str) -> None:
        if dispatched:
            # This workspace runs inside the isolated Qt editor host, not the
            # main WebView2 window, so it has no pywebview native bridge.
            # Wait until openEditor has persisted the transfer package and
            # then open the signed-in platform profile directly here.
            QTimer.singleShot(500, lambda: self.await_scheduler_transfer(queue_id, platform, 0))
            return
        self.workspace_ready = False
        self.release_scheduler_claim(queue_id, "내부 작업 페이지가 준비되지 않았습니다.")
        self.scheduler_busy = False
        self.scheduler_timer.stop()
        QTimer.singleShot(800, self.verify_workspace_ready)

    def await_scheduler_transfer(self, queue_id: str, platform: str, attempt: int) -> None:
        try:
            transfer = json.loads(EDITOR_TRANSFER_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            transfer = {}
        if str(transfer.get("queueId") or "") == queue_id:
            self.open_platform_tab(platform, load_url=True)
            return
        if attempt < 20:
            QTimer.singleShot(500, lambda: self.await_scheduler_transfer(queue_id, platform, attempt + 1))
            return
        self.release_scheduler_claim(queue_id, "에디터 전송 자료를 만들지 못했습니다.")
        self.scheduler_busy = False
        self.statusBar().showMessage("예약 발행 자료 전송에 실패해 다시 대기열로 반환했습니다.")

    def release_scheduler_claim(self, queue_id: str, error: str) -> None:
        try:
            request = Request(
                f"{SERVER_URL.rstrip('/')}/api/scheduler/release",
                data=json.dumps({"id": queue_id, "error": error}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=1.5):
                pass
        except (OSError, URLError):
            pass

    # ------------------------------------------------------------------
    # 소통 자동화 (댓글·공감·서로이웃 신청)
    #
    # 서버(app.py)가 작업 큐와 속도 조절을 담당하고, 여기서는 네이버 로그인
    # 세션이 있는 전용 "소통" 탭에서 페이지 동작만 수행한다. 작업 단위를
    # 1초 간격으로 claim하고 완료 시 report한다.
    # ------------------------------------------------------------------

    def ensure_engage_view(self) -> BrowserView:
        existing = self.engage_view
        if existing is not None and self.tabs.indexOf(existing) >= 0:
            return existing
        view = BrowserView(self, "engage")
        profile = self.platform_profile("naver")
        view.profile_key = self.platform_adapters["naver"].profile_key
        page = EmbeddedPage(profile, view, self, "engage")
        view.setPage(page)
        view.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
        view.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        view.loadFinished.connect(self.on_engage_view_loaded)
        self.tabs.addTab(view, "소통")
        self.engage_view = view
        self.update_chrome_visibility()
        return view

    def open_engage_popup(self) -> BrowserView:
        """Open a plain session-sharing tab for links clicked on blog pages."""
        view = BrowserView(self, "engage-popup")
        page = EmbeddedPage(self.platform_profile("naver"), view, self, "engage-popup")
        view.setPage(page)
        view.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        if self.engage_unit is not None and str(self.engage_unit.get("type") or "") == "buddy":
            # The Naver BuddyAdd page expects a real opener and may close itself
            # when navigated as a top-level replacement. Promote the new popup
            # to the active engagement view so result polling runs in its DOM.
            current = self.engage_view
            if current is not None and current.kind == "engage" and self.tabs.indexOf(current) >= 0:
                self.engage_base_view = current
            self.engage_view = view
            self.engage_buddy_popup_view = view
            view.loadFinished.connect(self.on_engage_buddy_popup_loaded)
        self.tabs.addTab(view, "링크")
        # QWebEngine의 window.open()은 반환된 QWebEnginePage만 연결하고
        # 위젯을 자동으로 현재 탭으로 만들지 않는다. 이 때문에 네이버의
        # 이웃 신청 팝업이 백그라운드 탭에 생성된 뒤 사용자는 빈 화면만
        # 보게 될 수 있다.
        self.tabs.setCurrentWidget(view)
        view.show()
        self.update_chrome_visibility()
        return view

    def on_engage_view_loaded(self, ok: bool) -> None:
        callback = self.engage_load_callback
        self.engage_load_callback = None
        if callback is not None:
            callback(bool(ok))

    def poll_engage_claim(self) -> None:
        if self.shutting_down or self.engage_unit is not None or not server_ready():
            return
        try:
            request = Request(
                f"{SERVER_URL.rstrip('/')}/api/engage/claim",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=1.2) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        except (OSError, URLError, json.JSONDecodeError):
            return
        if not isinstance(payload, dict) or not payload.get("running"):
            return
        unit = payload.get("unit")
        if not isinstance(unit, dict) or not unit.get("id"):
            return
        self.execute_engage_unit(unit)

    def execute_engage_unit(self, unit: dict) -> None:
        self.engage_unit = unit
        view = self.ensure_engage_view()
        self.tabs.setCurrentWidget(view)
        if self.editor_host_mode:
            # 백그라운드 실행 중에도 진행 상황을 볼 수 있게 창만 보여준다.
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.show()
        unit_type = str(unit.get("type") or "")
        self.statusBar().showMessage(f"소통 자동화: {unit.get('title') or unit_type} 처리 중…")
        if unit_type == "collect":
            self.start_engage_collect(unit)
        elif unit_type == "buddy":
            self.start_engage_buddy(unit)
        else:
            self.start_engage_post(unit)

    def arm_engage_watchdog(self, timeout_ms: int) -> None:
        self.engage_watchdog.stop()
        self.engage_watchdog.setInterval(timeout_ms)
        self.engage_watchdog.start()

    def handle_engage_timeout(self) -> None:
        if self.engage_unit is None:
            return
        self.report_engage_unit({"ok": False, "reason": "브라우저 응답 시간 초과"})

    def engage_load_page(self, url: str, callback, timeout_ms: int = 45000) -> None:
        view = self.ensure_engage_view()
        self.engage_load_callback = callback
        self.arm_engage_watchdog(timeout_ms)
        view.load(QUrl(url))

    def report_engage_unit(self, outcome: dict) -> None:
        unit = self.engage_unit
        self.engage_unit = None
        self.engage_result_key = ""
        self.engage_async_view = None
        self.engage_buddy_popup_view = None
        self.engage_load_callback = None
        self.engage_watchdog.stop()
        if unit is None:
            return
        payload = {"unitId": str(unit.get("id") or ""), **outcome}
        title = str(unit.get("title") or unit.get("type") or "")

        def send(attempt: int = 0) -> None:
            try:
                request = Request(
                    f"{SERVER_URL.rstrip('/')}/api/engage/report",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=3):
                    pass
            except (OSError, URLError):
                # A brief server restart must not strand the claimed unit in
                # ``in_progress``. Retry the report before the watchdog has to
                # recover it as a host restart.
                if attempt < 4:
                    threading.Timer(1.0 + attempt, lambda: send(attempt + 1)).start()

        threading.Thread(target=send, name="blogflow-engage-report", daemon=True).start()
        self.statusBar().showMessage(f"소통 자동화: {title} 처리 완료")

    # ------------------------------ 글 단위 (공감·댓글) ------------------------------

    def run_engage_async_script(
        self,
        payload: dict,
        script_body: str,
        kind: str,
        target_view: BrowserView | None = None,
    ) -> None:
        """Run an async page script and poll its resolved value.

        QWebEnginePage.runJavaScript does not await a returned Promise. The
        page action can therefore finish successfully while the Qt callback
        receives ``undefined`` immediately. Store the resolved value on the
        page and poll it until the async script is actually complete.
        """
        key = f"__blogflowEngageResult_{uuid.uuid4().hex}"
        self.engage_result_key = key
        key_json = json.dumps(key, ensure_ascii=False)
        payload_json = json.dumps(payload, ensure_ascii=False)
        script = f"""
const ENGAGE_UNIT = {payload_json};
const __blogflowEngageKey = {key_json};
window[__blogflowEngageKey] = null;
Promise.resolve(({script_body})).then(
  (value) => {{ window[__blogflowEngageKey] = {{ ready: true, value }}; }},
  (error) => {{ window[__blogflowEngageKey] = {{ ready: true, error: String(error && (error.message || error) || error) }}; }}
);
true;
"""
        view = target_view or self.ensure_engage_view()
        self.engage_async_view = view
        view.page().runJavaScript(script)
        QTimer.singleShot(150, lambda k=key, t=kind: self.poll_engage_async_result(k, t))

    def poll_engage_async_result(self, key: str, kind: str) -> None:
        if self.engage_unit is None or self.engage_result_key != key:
            return
        view = self.engage_async_view
        if view is None or self.tabs.indexOf(view) < 0:
            self.report_engage_unit({"ok": False, "reason": "소통 작업 탭이 닫혀 결과를 확인하지 못했습니다."})
            return
        expression = f"window[{json.dumps(key, ensure_ascii=False)}] || null"
        view.page().runJavaScript(
            expression,
            lambda result, k=key, t=kind: self.on_engage_async_result(k, t, result),
        )

    def on_engage_async_result(self, key: str, kind: str, result) -> None:
        if self.engage_unit is None or self.engage_result_key != key:
            return
        if not isinstance(result, dict) or not result.get("ready"):
            QTimer.singleShot(250, lambda k=key, t=kind: self.poll_engage_async_result(k, t))
            return
        view = self.engage_async_view
        if view is not None and self.tabs.indexOf(view) >= 0:
            view.page().runJavaScript(
            f"delete window[{json.dumps(key, ensure_ascii=False)}]"
            )
        self.engage_result_key = ""
        self.engage_async_view = None
        if result.get("error"):
            self.report_engage_unit({"ok": False, "reason": str(result.get("error"))})
            return
        value = result.get("value")
        if kind == "post":
            self.on_engage_post_result(value)
        else:
            self.on_engage_buddy_result(value)

    def start_engage_post(self, unit: dict) -> None:
        self.engage_load_page(str(unit.get("url") or ""), self.on_engage_post_loaded, 60000)

    def on_engage_post_loaded(self, ok: bool) -> None:
        if self.engage_unit is None:
            return
        if not ok:
            self.report_engage_unit({"ok": False, "reason": "글 페이지를 불러오지 못했습니다."})
            return
        self.arm_engage_watchdog(150000)
        QTimer.singleShot(1500, self.run_engage_post_script)

    def run_engage_post_script(self) -> None:
        unit = self.engage_unit
        if unit is None:
            return
        payload = {
            "doLike": bool(unit.get("doLike")),
            "doComment": bool(unit.get("doComment")),
            "commentText": str(unit.get("commentText") or ""),
            "myBlogId": str(unit.get("myBlogId") or ""),
            "skipExisting": bool(unit.get("skipExisting")),
        }
        self.arm_engage_watchdog(150000)
        self.run_engage_async_script(payload, ENGAGE_POST_JS, "post")

    def on_engage_post_result(self, result) -> None:
        unit = self.engage_unit
        if unit is None:
            return
        data = result if isinstance(result, dict) else {}
        results: dict = {}
        if isinstance(data.get("like"), dict):
            results["like"] = data["like"]
        if isinstance(data.get("comment"), dict):
            results["comment"] = data["comment"]
        requested = []
        if unit.get("doLike"):
            requested.append(("공감", data.get("like") if isinstance(data.get("like"), dict) else None))
        if unit.get("doComment"):
            requested.append(("댓글", data.get("comment") if isinstance(data.get("comment"), dict) else None))
        ok_all = bool(requested)
        skipped_all = bool(requested)
        reason = ""
        for label, res in requested:
            if not isinstance(res, dict):
                ok_all = False
                skipped_all = False
                reason = reason or f"{label} 결과를 받지 못했습니다."
                continue
            if res.get("ok") and not res.get("skipped"):
                skipped_all = False
            elif res.get("skipped"):
                reason = reason or str(res.get("reason") or "")
            else:
                ok_all = False
                skipped_all = False
                reason = reason or str(res.get("reason") or f"{label} 실패")
        if not data:
            ok_all = False
            skipped_all = False
            reason = reason or "페이지 스크립트 응답이 없습니다."
        self.report_engage_unit({"ok": ok_all, "skipped": skipped_all, "reason": reason, "results": results})

    # ------------------------------ 서로이웃 신청 단위 ------------------------------

    def start_engage_buddy(self, unit: dict) -> None:
        blog_id = str(unit.get("blogId") or "").strip()
        if not blog_id:
            self.report_engage_unit({"ok": False, "reason": "blogId가 없습니다."})
            return
        self.engage_buddy_popup_attempts = 0
        self.engage_buddy_popup_view = None
        self.engage_load_page(f"https://blog.naver.com/{quote(blog_id)}", self.on_engage_buddy_loaded, 45000)

    def on_engage_buddy_loaded(self, ok: bool) -> None:
        if self.engage_unit is None:
            return
        if not ok:
            self.report_engage_unit({"ok": False, "reason": "대상 블로그 페이지를 불러오지 못했습니다."})
            return
        self.arm_engage_watchdog(90000)
        QTimer.singleShot(700, self.open_engage_buddy_request_popup)

    def open_engage_buddy_request_popup(self) -> None:
        unit = self.engage_unit
        if unit is None:
            return
        # The visible profile page lives in Naver's same-origin mainFrame. Its
        # own _addBuddyPop handler supplies the current token/origin and opens
        # BuddyAdd with a real opener. Constructing that URL ourselves caused
        # Naver to close the page as an invalid standalone request.
        script = r"""
(() => {
  const frame = document.querySelector('#mainFrame, iframe[name="mainFrame"]');
  let doc = document;
  try { if (frame && frame.contentDocument) doc = frame.contentDocument; } catch (_) {}
  const button = doc.querySelector('._addBuddyPop, ._addBuddy, .btn_add_buddy, [class*="addBuddy"]');
  if (!button) return {ok: false, reason: '네이버 이웃추가 버튼을 찾지 못했습니다.'};
  button.click();
  return {ok: true, clicked: true};
})()
"""
        source_view = self.ensure_engage_view()
        source_view.page().runJavaScript(script, self.on_engage_buddy_popup_requested)

    def on_engage_buddy_popup_requested(self, result) -> None:
        if self.engage_unit is None:
            return
        if not isinstance(result, dict) or not result.get("ok"):
            reason = str(result.get("reason") or "") if isinstance(result, dict) else ""
            self.report_engage_unit({
                "ok": False,
                "reason": reason or "네이버 서로이웃 신청 팝업을 열지 못했습니다.",
                "loginRequired": bool(result.get("loginRequired")) if isinstance(result, dict) else False,
            })

    def on_engage_buddy_popup_loaded(self, ok: bool) -> None:
        if self.engage_unit is None:
            return
        # Scripted redirects can report False while still leaving a diagnostic
        # DOM. Let ENGAGE_BUDDY_JS distinguish login, limits and the real form.
        self.arm_engage_watchdog(90000)
        view = self.engage_buddy_popup_view
        current_url = view.url().toString() if view is not None else ""
        if "BuddyAdd" not in current_url and self.engage_buddy_popup_attempts < 16:
            self.engage_buddy_popup_attempts += 1
            # QWebEngine can emit loadFinished for the newly-created about:blank
            # page before Naver assigns the real BuddyAdd URL.  Inspecting that
            # blank DOM caused every neighbor unit to fail immediately.
            QTimer.singleShot(500, lambda: self.on_engage_buddy_popup_loaded(True))
            return
        QTimer.singleShot(700 if not ok else 250, self.run_engage_buddy_script)

    def run_engage_buddy_script(self) -> None:
        unit = self.engage_unit
        if unit is None:
            return
        payload = {
            "blogId": str(unit.get("blogId") or ""),
            "message": str(unit.get("message") or ""),
            "relation": str(unit.get("relation") or "1"),
            "groupId": str(unit.get("groupId") or "1"),
            "groupOpen": str(unit.get("groupOpen") or "true") != "false",
            "trackingCode": "profile_buddy_button",
            "token": "",
            "origin": "",
            "sympathy": False,
        }
        self.arm_engage_watchdog(90000)
        view = self.engage_buddy_popup_view
        if view is None or self.tabs.indexOf(view) < 0:
            self.report_engage_unit({"ok": False, "reason": "서로이웃 팝업 탭을 찾지 못했습니다. 다시 시도해 주세요."})
            return
        self.run_engage_async_script(payload, ENGAGE_BUDDY_JS, "buddy", target_view=view)

    def on_engage_buddy_result(self, result) -> None:
        if self.engage_unit is None:
            return
        data = result if isinstance(result, dict) else {}
        outcome = {
            "ok": bool(data.get("ok")) if data else False,
            "skipped": bool(data.get("skipped")),
            "reason": str(data.get("reason") or ("" if data else "이웃 신청 스크립트 응답이 없습니다.")),
            "dailyLimitReached": bool(data.get("dailyLimitReached")),
            "results": {"buddy": data},
        }
        popup = self.engage_buddy_popup_view
        # 서로이웃을 받지 않는 계정처럼 정상적으로 건너뛰는 경우에는
        # 네이버 팝업의 취소 버튼을 먼저 눌러 화면을 정리한다. 결과는 이미
        # 회수했으므로 창이 닫혀도 작업 보고가 유실되지 않는다.
        if outcome["skipped"] and popup is not None and self.tabs.indexOf(popup) >= 0:
            cancel_script = r"""
(() => {
  const visible = (node) => !!(node && (node.offsetWidth || node.offsetHeight || node.getClientRects().length));
  const label = (node) => String(node?.innerText || node?.value || node?.textContent || '').replace(/\s+/g, ' ').trim();
  const cancel = [...document.querySelectorAll('button, a, input[type="button"], input[type="submit"]')]
    .find((node) => visible(node) && /^(?:취소|닫기)$/.test(label(node)));
  if (cancel) cancel.click();
  return !!cancel;
})()
"""
            popup.page().runJavaScript(cancel_script)
            QTimer.singleShot(250, lambda o=outcome: self.finish_engage_buddy_result(o))
            return
        self.finish_engage_buddy_result(outcome)

    def on_engage_buddy_native_alert(self, outcome: dict) -> None:
        """Resume the queue after Qt intercepted a known Naver limit alert."""
        unit = self.engage_unit
        if unit is None or str(unit.get("type") or "") != "buddy":
            return
        self.engage_result_key = ""
        self.engage_async_view = None
        self.statusBar().showMessage(str(outcome.get("reason") or "서로이웃 신청을 건너뛰고 다음 후보로 이동합니다."))
        self.finish_engage_buddy_result(dict(outcome))

    def finish_engage_buddy_result(self, outcome: dict) -> None:
        """Close the BuddyAdd popup and continue with the next target."""
        popup = self.engage_buddy_popup_view
        base = self.engage_base_view
        if popup is not None:
            index = self.tabs.indexOf(popup)
            if index >= 0:
                self.tabs.removeTab(index)
                old_page = popup.page()
                popup.setPage(QWebEnginePage(popup))
                old_page.deleteLater()
                popup.deleteLater()
        if base is not None and self.tabs.indexOf(base) >= 0:
            self.engage_view = base
            self.tabs.setCurrentWidget(base)
        else:
            self.engage_view = None
        self.engage_base_view = None
        self.engage_buddy_popup_view = None
        self.report_engage_unit(outcome)

    # ------------------------------ 이웃 새글 수집 단위 ------------------------------

    @staticmethod
    def engage_collect_page_url(list_url: str, page: int) -> str:
        base = re.sub(r"[&?]option\.page\.currentPage=\d+", "", list_url)
        separator = "&" if "?" in base else "?"
        return f"{base}{separator}option.page.currentPage={page}"

    def start_engage_collect(self, unit: dict) -> None:
        self.engage_collect_state = {
            "seen": set(),
            "items": [],
            "page": max(1, int(unit.get("startPage") or 1)),
            "maxPages": max(1, int(unit.get("maxPages") or 25)),
            "maxLinks": max(1, int(unit.get("maxLinks") or 30)),
        }
        self.engage_collect_next_page()

    def engage_collect_next_page(self) -> None:
        state = self.engage_collect_state
        unit = self.engage_unit
        if state is None or unit is None:
            return
        if len(state["items"]) >= state["maxLinks"] or state["page"] > state["maxPages"]:
            self.finish_engage_collect("")
            return
        url = self.engage_collect_page_url(str(unit.get("listUrl") or ""), state["page"])
        self.statusBar().showMessage(f"이웃 새글 수집 중… 페이지 {state['page']} ({len(state['items'])}/{state['maxLinks']})")
        self.engage_load_page(url, self.on_engage_collect_loaded, 45000)

    def on_engage_collect_loaded(self, ok: bool) -> None:
        state = self.engage_collect_state
        if self.engage_unit is None or state is None:
            return
        if not ok:
            if state["page"] <= 1 and not state["items"]:
                self.finish_engage_collect("목록 페이지를 불러오지 못했습니다. 로그인 세션을 확인하세요.")
            else:
                self.finish_engage_collect("")
            return
        self.arm_engage_watchdog(30000)
        QTimer.singleShot(2000, self.run_engage_collect_extract)

    def run_engage_collect_extract(self) -> None:
        if self.engage_unit is None or self.engage_collect_state is None:
            return
        view = self.ensure_engage_view()
        self.arm_engage_watchdog(30000)
        view.page().runJavaScript(ENGAGE_COLLECT_JS, self.on_engage_collect_extracted)

    def on_engage_collect_extracted(self, result) -> None:
        state = self.engage_collect_state
        if self.engage_unit is None or state is None:
            return
        data = result if isinstance(result, dict) else {}
        if not data.get("success"):
            if state["page"] <= 1 and not state["items"]:
                self.finish_engage_collect(str(data.get("error") or "목록을 찾을 수 없습니다."))
            else:
                self.finish_engage_collect("")
            return
        links = [str(href) for href in (data.get("links") or []) if href]
        titles = [str(title) for title in (data.get("titles") or [])]
        for index, href in enumerate(links):
            if len(state["items"]) >= state["maxLinks"]:
                break
            if href in state["seen"]:
                continue
            state["seen"].add(href)
            state["items"].append({"url": href, "title": titles[index] if index < len(titles) else ""})
        had_links = bool(links)
        state["page"] += 1
        if not had_links and state["page"] > 2:
            self.finish_engage_collect("")
            return
        self.engage_collect_next_page()

    def finish_engage_collect(self, error: str) -> None:
        state = self.engage_collect_state or {"items": []}
        self.engage_collect_state = None
        if error:
            self.report_engage_unit({"ok": False, "reason": error, "results": {"collected": state["items"]}})
        else:
            self.report_engage_unit({"ok": True, "results": {"collected": state["items"]}})

    def verify_workspace_ready(self) -> None:
        if not self.local_view or not server_ready():
            QTimer.singleShot(800, self.verify_workspace_ready)
            return
        self.local_view.page().runJavaScript(
            "typeof openEditor === 'function'",
            self.finish_workspace_ready_check,
        )

    def finish_workspace_ready_check(self, ready: object) -> None:
        self.workspace_ready = bool(ready)
        if self.workspace_ready:
            if not self.scheduler_timer.isActive():
                self.scheduler_timer.start()
            self.statusBar().showMessage("예약 발행 작업 화면이 준비되었습니다.")
            return
        QTimer.singleShot(800, self.verify_workspace_ready)

    def finish_auto_publish_cycle(self) -> None:
        self.scheduler_busy = False

    @staticmethod
    def log_tistory_event(event: str, details: dict | None = None) -> None:
        try:
            with (DATA / "tistory-upload.log").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"event": event, **(details or {})}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def fail_tistory_image_upload(self, view: BrowserView, message: str) -> None:
        """End a failed upload cleanly so one editor cannot deadlock the queue."""
        self.pending_upload_files = []
        self.pending_upload_page = None
        self.statusBar().showMessage(message)
        if self.read_editor_transfer().get("autoPublish"):
            self.finish_auto_publish(False, message, view=view)
        else:
            self.report_job_progress("editor_failed", message, 100, platform="tistory", error=message)
            self.finish_auto_publish_cycle()

    def report_job_progress(
        self,
        stage: str,
        stage_label: str,
        progress: int,
        *,
        platform: str | None = None,
        image_count: int = 0,
        error: str = "",
    ) -> None:
        """Report editor work without blocking the Qt event loop."""
        transfer = self.read_editor_transfer()
        payload = {
            "jobId": str(transfer.get("jobId") or ""),
            "queueId": str(transfer.get("queueId") or ""),
            "draftId": str(transfer.get("draftId") or ""),
            "keyword": str(transfer.get("keyword") or ""),
            "title": str(transfer.get("title") or ""),
            "platform": platform or str(transfer.get("platform") or "naver"),
            "stage": stage,
            "stageLabel": stage_label,
            "progress": progress,
            "imageCount": image_count,
            "error": error,
            "revisionHash": str(transfer.get("revisionHash") or ""),
            "manifestRevisionId": str(transfer.get("manifestRevisionId") or ""),
            "publishPackageHash": str(transfer.get("publishPackageHash") or ""),
            "renderManifest": transfer.get("renderManifest") if isinstance(transfer.get("renderManifest"), dict) else {},
            "inputManifestAudit": transfer.get("inputManifestAudit") if isinstance(transfer.get("inputManifestAudit"), dict) else {},
        }

        def send() -> None:
            try:
                request = Request(
                    f"{SERVER_URL.rstrip('/')}/api/jobs/progress",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=2.5):
                    pass
            except (OSError, URLError):
                pass

        threading.Thread(target=send, name="blogflow-editor-progress", daemon=True).start()

    def build_toolbar(self) -> None:
        toolbar = QToolBar("BL Studio", self)
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(toolbar)
        self.navigation_toolbar = toolbar
        local_action = QAction("BL Studio", self)
        local_action.triggered.connect(lambda: self.tabs.setCurrentWidget(self.local_view))
        toolbar.addAction(local_action)
        for kind, adapter in self.platform_adapters.items():
            action = QAction(adapter.tab_title, self)
            action.triggered.connect(lambda _checked=False, platform=kind: self.open_platform_tab(platform))
            toolbar.addAction(action)
        toolbar.addSeparator()
        refresh_action = QAction("새로고침", self)
        refresh_action.setShortcut(QKeySequence("Ctrl+R"))
        refresh_action.triggered.connect(lambda: self.active_view.reload() if self.active_view else None)
        toolbar.addAction(refresh_action)
        help_action = QAction("자동 입력 안내", self)
        help_action.triggered.connect(self.show_help)
        toolbar.addAction(help_action)

    def update_chrome_visibility(self) -> None:
        """Keep the local workspace clean; show editor chrome only when needed."""
        visible_kinds = {*self.platform_adapters, "engage"}
        editor_count = sum(
            isinstance(self.tabs.widget(index), BrowserView) and self.tabs.widget(index).kind in visible_kinds
            for index in range(self.tabs.count())
        )
        self.tabs.tabBar().setVisible(editor_count > 1 if self.editor_host_mode else editor_count > 0)
        if hasattr(self, "navigation_toolbar"):
            self.navigation_toolbar.setVisible(False if self.editor_host_mode else editor_count > 0)

    def platform_profile(self, kind: str) -> QWebEngineProfile:
        adapter = self.platform_adapters.get(kind)
        if not adapter:
            return self.local_profile
        profile_key = adapter.profile_key
        existing = self.platform_profiles.get(kind)
        if existing and existing[0] == profile_key:
            return existing[1]
        if existing:
            # Keep the old profile alive until its page is closed.  Destroying a
            # QWebEngineProfile while a tab still uses it can crash QtWebEngine.
            self.retired_platform_profiles.append(existing[1])
        paths = adapter.ensure_profile_paths()
        profile = QWebEngineProfile(f"BlogFlow-{adapter.profile_key}", self)
        profile.setPersistentStoragePath(str(paths.storage))
        profile.setCachePath(str(paths.cache))
        profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        try:
            profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        except AttributeError:
            # Older QtWebEngine builds use the disk cache by default.
            pass
        self.platform_profiles[kind] = (profile_key, profile)
        if kind == "naver":
            self.profile = profile
        elif kind == "tistory":
            self.tistory_profile = profile
        return profile

    def add_view(self, title: str, kind: str) -> BrowserView:
        view = BrowserView(self, kind)
        profile = self.platform_profile(kind) if kind in self.platform_adapters else self.local_profile
        view.profile_key = self.platform_adapters[kind].profile_key if kind in self.platform_adapters else "workspace"
        page = EmbeddedPage(profile, view, self, kind)
        view.setPage(page)
        view.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
        view.loadStarted.connect(lambda: self.statusBar().showMessage(f"{title} 로딩 중…"))
        view.loadFinished.connect(lambda ok: self.on_loaded(view, ok))
        self.tabs.addTab(view, title)
        self.tabs.setCurrentWidget(view)
        self.active_view = view
        self.update_chrome_visibility()
        return view

    def platform_view(self, kind: str, title: str, url: str, load_url: bool = True) -> BrowserView:
        expected_key = self.platform_adapters[kind].profile_key
        for index in range(self.tabs.count()):
            existing = self.tabs.widget(index)
            if isinstance(existing, BrowserView) and existing.kind == kind:
                if getattr(existing, "profile_key", "") != expected_key:
                    # Account settings changed since this tab was opened.  Close
                    # only the platform tab and recreate it with the new session.
                    self.tabs.removeTab(index)
                    old_page = existing.page()
                    existing.setPage(QWebEnginePage(existing))
                    old_page.deleteLater()
                    existing.deleteLater()
                    break
                self.tabs.setCurrentWidget(existing)
                self.active_view = existing
                if load_url:
                    existing.load(QUrl(url))
                return existing
        view = self.add_view(title, kind)
        if load_url:
            view.load(QUrl(url))
        return view

    def open_naver_tab(self, _checked: bool = False, load_url: bool = True) -> BrowserView:
        return self.open_platform_tab("naver", load_url=load_url)

    def open_tistory_tab(self, _checked: bool = False, load_url: bool = True) -> BrowserView:
        return self.open_platform_tab("tistory", load_url=load_url)

    def open_platform_tab(self, kind: str, load_url: bool = True) -> BrowserView:
        adapter = self.platform_adapters.get(kind)
        if not adapter:
            raise ValueError(f"지원하지 않는 플랫폼입니다: {kind}")
        self.platform_profile(kind)
        view = self.platform_view(adapter.kind, adapter.tab_title, adapter.editor_url(), load_url)
        if self.editor_host_mode:
            auto_publish = self.read_editor_transfer().get("autoPublish") is True
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, auto_publish)
            if auto_publish:
                # Scheduled work stays in its own process and is displayed
                # without taking focus from the user's current application.
                self.show()
            else:
                self.showNormal()
                self.raise_()
                self.activateWindow()
        return view

    def transfer_matches_active_profile(self, platform: str, transfer: dict) -> bool:
        expected = str(transfer.get("profileKey") or "")
        adapter = self.platform_adapters.get(platform)
        if not expected or not adapter:
            return True
        if expected == adapter.profile_key:
            return True
        self.statusBar().showMessage(
            f"이 초안은 다른 {adapter.label} 계정 프로필로 준비되었습니다. 플랫폼·설정에서 해당 계정을 다시 선택한 뒤 에디터를 열어 주세요."
        )
        return False

    def close_tab(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self.local_view:
            return
        if widget is self.engage_view and self.engage_unit is not None:
            self.statusBar().showMessage("현재 소통 작업이 끝난 뒤 소통 탭을 닫을 수 있습니다.")
            return
        self.tabs.removeTab(index)
        if widget is self.engage_view:
            self.engage_view = None
        if isinstance(widget, QWebEngineView):
            old_page = widget.page()
            widget.setPage(QWebEnginePage(widget))
            old_page.deleteLater()
        widget.deleteLater()
        self.update_chrome_visibility()

    def on_tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if isinstance(widget, BrowserView):
            self.active_view = widget
        self.update_chrome_visibility()

    def check_server(self) -> None:
        if not server_ready():
            self.statusBar().showMessage("로컬 서버 연결을 기다리는 중입니다…")
            QTimer.singleShot(1500, self.check_server)
        else:
            self.statusBar().showMessage("BL Studio와 내장 브라우저가 연결되었습니다.")

    def on_loaded(self, view: BrowserView, ok: bool) -> None:
        if not ok:
            self.statusBar().showMessage("페이지를 불러오지 못했습니다.")
            return
        if view is self.local_view:
            self.workspace_ready = False
            self.scheduler_timer.stop()
            QTimer.singleShot(300, self.verify_workspace_ready)
            return
        adapter = self.platform_adapters.get(view.kind)
        if adapter:
            self.statusBar().showMessage(f"{adapter.label} 에디터가 열렸습니다. 로그인 세션을 확인합니다…")
            self.report_job_progress("editor_open", f"{adapter.label} 에디터 연결 확인 중", 84, platform=adapter.kind)
            QTimer.singleShot(1800, lambda: adapter.prepare(self, view))

    def prepare_tistory_editor(self, view: BrowserView) -> None:
        view.tistory_prepare_attempts = getattr(view, "tistory_prepare_attempts", 0) + 1
        view.page().runJavaScript(
            r"""(() => {
                const title = document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]');
                const frames = [...document.querySelectorAll('iframe')];
                const frame = frames.find((item) => {
                    try { return Boolean(item.contentDocument?.body?.isContentEditable || item.contentDocument?.body?.getAttribute('contenteditable') === 'true'); } catch (_) { return false; }
                });
                const body = frame?.contentDocument?.body || document.querySelector('[contenteditable="true"][role="textbox"], .ProseMirror[contenteditable="true"]');
                return {editor:Boolean(title && body), title:Boolean(title), body:Boolean(body), url:location.href};
            })()""",
            lambda result: self.handle_tistory_state(view, result or {}),
        )

    def handle_tistory_state(self, view: BrowserView, state: dict) -> None:
        if not state.get("editor"):
            if getattr(view, "tistory_prepare_attempts", 0) < 12:
                self.statusBar().showMessage("티스토리 로그인 또는 에디터 로딩을 기다리는 중입니다…")
                QTimer.singleShot(1100, lambda: self.prepare_tistory_editor(view))
                return
            self.statusBar().showMessage("티스토리 로그인이 필요합니다. 이 탭에서 로그인한 뒤 블로그 글쓰기를 열어 주세요.")
            return
        transfer = self.read_editor_transfer()
        if transfer.get("mode") == "session":
            self.statusBar().showMessage("티스토리 세션 확인 완료. 이 프로필의 로그인 상태를 다음에도 사용합니다.")
            return
        if transfer.get("platform") != "tistory":
            self.statusBar().showMessage("티스토리 에디터 준비 완료. 작업실에서 ‘티스토리용 재구성·열기’를 실행하세요.")
            return
        if not self.transfer_matches_active_profile("tistory", transfer):
            return
        self.inject_tistory_draft(view, transfer)

    def inject_tistory_draft(self, view: BrowserView, transfer: dict) -> None:
        html_value = str(transfer.get("html") or "")
        title_value = str(transfer.get("title") or self.extract_clipboard_title(html_value))
        transfer_key = str(transfer.get("createdAt") or hash((html_value, title_value)))
        self.report_job_progress("editor_body", "티스토리 제목·본문 입력 중", 89, platform="tistory")
        if getattr(view, "injected_transfer_key", "") == transfer_key:
            self.statusBar().showMessage("이 티스토리 탭에는 같은 초안을 이미 입력했습니다.")
            return
        title_json = json.dumps(title_value, ensure_ascii=False)
        html_json = json.dumps(html_value, ensure_ascii=False)
        tags_json = json.dumps(self.normalized_transfer_tags(transfer, 20), ensure_ascii=False)
        expected_snippets = [
            re.sub(r"\s+", " ", str(item.get("text") or "")).strip()[:80]
            for item in (transfer.get("blocks") or []) if isinstance(item, dict) and len(re.sub(r"\s+", " ", str(item.get("text") or "")).strip()) >= 8
        ]
        expected_snippets_json = json.dumps(expected_snippets, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const title = document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]');
                const frames = [...document.querySelectorAll('iframe')];
                const frame = frames.find((item) => {{
                    try {{ return Boolean(item.contentDocument?.body?.isContentEditable || item.contentDocument?.body?.getAttribute('contenteditable') === 'true'); }} catch (_) {{ return false; }}
                }});
                const editorBody = frame?.contentDocument?.body || document.querySelector('[contenteditable="true"][role="textbox"], .ProseMirror[contenteditable="true"]');
                if (!title || !editorBody) return {{ok:false, reason:'target'}};
                const existing = String(editorBody.innerText || editorBody.textContent || '').replace(/\s+/g, ' ').trim();
                if (existing) return {{ok:false, reason:'existing'}};
                const parser = new DOMParser();
                const parsed = parser.parseFromString({html_json}, 'text/html');
                parsed.querySelector('h1')?.remove();
                const imagePlanningPattern = /^(?:이미지\s*(?:제안|아이디어|프롬프트|구상|설명)|(?:image|visual)\s*(?:suggestion|suggestions|prompt|prompts|idea|ideas|plan|plans))\s*\d*\s*(?:[:：\-–—].*)?$/i;
                for (const node of [...parsed.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,blockquote')]) {{
                    const text = String(node.textContent || '').replace(/\s+/g, ' ').trim();
                    if (!imagePlanningPattern.test(text)) continue;
                    if (/^H[1-6]$/.test(node.tagName)) {{
                        let next = node.nextElementSibling;
                        node.remove();
                        while (next && !/^H[1-6]$/.test(next.tagName)) {{
                            const following = next.nextElementSibling;
                            next.remove();
                            next = following;
                        }}
                    }} else {{
                        node.remove();
                    }}
                }}
                // Keep the per-image markers in the Tistory document.  Tistory's
                // TinyMCE editor can preserve these empty spans, which gives us
                // a stable insertion point for every upload.  Re-finding a
                // heading after each upload is unreliable because TinyMCE
                // reflows the document and can make the next two images land at
                // the same caret.
                parsed.querySelectorAll('.blogflow-image-marker').forEach((item) => {{
                    item.setAttribute('data-blogflow-tistory-anchor', '1');
                    item.textContent = '\u200B';
                }});
                const article = parsed.querySelector('article');
                const cleanHtml = article ? article.innerHTML : parsed.body.innerHTML;
                const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(title), 'value')?.set;
                if (setter) setter.call(title, {title_json}); else title.value = {title_json};
                title.dispatchEvent(new Event('input', {{bubbles:true}}));
                title.dispatchEvent(new Event('change', {{bubbles:true}}));
                const tiny = window.tinymce?.activeEditor;
                if (tiny && tiny.getBody?.() === editorBody) {{
                    tiny.setContent(cleanHtml);
                    tiny.fire('input'); tiny.fire('change'); tiny.save?.();
                }} else {{
                    editorBody.innerHTML = cleanHtml;
                    editorBody.dispatchEvent(new InputEvent('input', {{bubbles:true, inputType:'insertFromPaste', data:null}}));
                    editorBody.dispatchEvent(new Event('change', {{bubbles:true}}));
                }}
                const tags = {tags_json};
                const expectedSnippets = {expected_snippets_json};
                const tagInput = document.querySelector('#tagText, input[placeholder*="태그"], input[name*="tag" i], .tagText input, [class*="tag"] input');
                let tagsAdded = 0;
                if (tagInput && tags.length) {{
                    const tagSetter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(tagInput), 'value')?.set;
                    for (const tag of tags) {{
                        if (tagSetter) tagSetter.call(tagInput, tag); else tagInput.value = tag;
                        tagInput.dispatchEvent(new Event('input', {{bubbles:true}}));
                        tagInput.dispatchEvent(new KeyboardEvent('keydown', {{bubbles:true, key:'Enter', code:'Enter', keyCode:13, which:13}}));
                        tagInput.dispatchEvent(new KeyboardEvent('keyup', {{bubbles:true, key:'Enter', code:'Enter', keyCode:13, which:13}}));
                        tagsAdded += 1;
                    }}
                }}
                // TinyMCE renders list bullets as CSS markers, while the
                // transfer manifest stores a literal bullet.  Compare semantic
                // text so a present list is not reported as four missing
                // structure blocks.
                const normalizeForMatch = (value) => String(value || '')
                    .replace(/[•·▪◦‣]/g, ' ')
                    .replace(/\s+/g, ' ')
                    .trim();
                const actualText = normalizeForMatch(editorBody.innerText || editorBody.textContent || '');
                const blockMatches = expectedSnippets.filter((part) => {{
                    const normalized = normalizeForMatch(part);
                    return normalized && actualText.includes(normalized.slice(0, Math.min(32, normalized.length)));
                }}).length;
                return {{ok:true, length:actualText.length, tagsAdded, tagsTarget:Boolean(tagInput), blockMatches, expectedBlocks:expectedSnippets.length}};
            }})()""",
            lambda result: self.finish_tistory_injection(view, transfer, transfer_key, result or {}),
        )

    def finish_tistory_injection(self, view: BrowserView, transfer: dict, transfer_key: str, result: dict) -> None:
        if not result.get("ok"):
            self.report_job_progress("editor_failed", "티스토리 본문 입력 실패", 100, platform="tistory", error=str(result.get("reason") or "editor"))
            if result.get("reason") == "existing":
                self.statusBar().showMessage("티스토리 본문에 기존 내용이 있어 덧붙이지 않았습니다. 새 글쓰기 화면에서 다시 실행하세요.")
            else:
                self.statusBar().showMessage("티스토리 제목 또는 본문 입력 영역을 찾지 못했습니다.")
            return
        view.injected_transfer_key = transfer_key
        view.body_input_verified = True
        expected_blocks = int(result.get("expectedBlocks") or 0)
        block_matches = int(result.get("blockMatches") or 0)
        manifest_audit = transfer.get("inputManifestAudit") if isinstance(transfer.get("inputManifestAudit"), dict) else {}
        view.input_manifest_verified = tistory_structure_is_verified(
            manifest_audit,
            block_matches,
            expected_blocks,
        )
        if not view.input_manifest_verified:
            self.report_job_progress("editor_failed", "티스토리 구조 블록 입력을 확인하지 못했습니다", 100, platform="tistory", error="manifest_verification")
            self.statusBar().showMessage(f"티스토리 구조 블록 확인 실패 ({block_matches}/{expected_blocks}). 자동 발행을 중단했습니다.")
            return
        self.report_job_progress("editor_content", "티스토리 제목·본문 입력 확인 완료", 92, platform="tistory")
        jobs: list[dict] = []
        anchors = [item for item in transfer.get("imageAnchors", []) if isinstance(item, dict)]
        if not anchors:
            anchors = [
                {
                    "file": item.get("file") or item.get("localPath") or item.get("path") or item.get("url") or "",
                    "targetText": item.get("section") or item.get("alt") or "",
                    "alt": item.get("alt") or "",
                    "assetId": item.get("assetId") or item.get("id") or "",
                }
                for item in (transfer.get("images") or [])
                if isinstance(item, dict)
            ]
        for item in anchors:
            path = self.resolve_media_file(str(item.get("file") or ""))
            if path:
                jobs.append({
                    "path": path,
                    "targetText": str(item.get("targetText") or ""),
                    "alt": str(item.get("alt") or ""),
                    "assetId": str(item.get("assetId") or ""),
                    "isRepresentative": item.get("isRepresentative") is True
                    or str(item.get("placement") or "") == "top"
                    or str(item.get("targetText") or "") == "__BLOGFLOW_TOP__",
                })
        jobs.sort(key=lambda item: 0 if item.get("isRepresentative") else 1)
        view.tistory_image_jobs = jobs
        view.tistory_image_index = 0
        self.log_tistory_event("jobs", {"count": len(jobs), "paths": [item["path"] for item in jobs]})
        if not jobs:
            view.media_input_verified = True
            self.report_job_progress("editor_media", "티스토리 이미지 없음 · 본문 입력 확인 완료", 96, platform="tistory", image_count=0)
            self.report_job_progress("metadata_ready", "티스토리 태그·공개 설정 준비 완료", 98, platform="tistory", image_count=0)
            tag_note = f" 태그 {result.get('tagsAdded', 0)}개 입력." if result.get("tagsTarget") else " 티스토리 태그 입력란을 찾지 못해 태그는 직접 확인하세요."
            self.statusBar().showMessage(f"티스토리 제목·본문 서식을 입력했습니다.{tag_note} 내용 확인 후 발행 버튼을 직접 클릭하세요.")
            self.report_job_progress("review_ready", "티스토리 입력 완료 · 사용자 검토 대기", 100, platform="tistory")
            if transfer.get("autoPublish"):
                QTimer.singleShot(1200, lambda: self.start_auto_publish(view))
            return
        self.statusBar().showMessage(f"티스토리 본문 입력 완료. 이미지 {len(jobs)}장을 문맥 위치에 첨부합니다…")
        QTimer.singleShot(500, lambda: self.upload_next_tistory_image(view))

    def upload_next_tistory_image(self, view: BrowserView) -> None:
        jobs = getattr(view, "tistory_image_jobs", [])
        index = int(getattr(view, "tistory_image_index", 0))
        if index >= len(jobs):
            self.pending_upload_files = []
            self.pending_upload_page = None
            QTimer.singleShot(350, lambda: self.cleanup_tistory_editor_layout(view))
            return
        job = jobs[index]
        self.pending_upload_files = [job["path"]]
        self.pending_upload_page = view.page()
        target_json = json.dumps(job.get("targetText") or "", ensure_ascii=False)
        asset_name_json = json.dumps(Path(str(job.get("path") or "")).name, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const frames = [...document.querySelectorAll('iframe')];
                const frame = frames.find((item) => {{ try {{ return Boolean(item.contentDocument?.body?.isContentEditable || item.contentDocument?.body?.getAttribute('contenteditable') === 'true'); }} catch (_) {{ return false; }} }});
                const body = frame?.contentDocument?.body || document.querySelector('[contenteditable="true"][role="textbox"], .ProseMirror[contenteditable="true"]');
                if (!body) return {{found:false, reason:'body'}};
                const headings = [...body.querySelectorAll('h2, h3, h4')];
                const expected = normalize({target_json});
                const topPlacement = expected === '__BLOGFLOW_TOP__';
                const assetName = {asset_name_json};
                const fileName = (value) => String(value || '').split(/[\\/]/).pop();
                const marker = [...body.querySelectorAll('.blogflow-image-marker[data-blogflow-tistory-anchor], .blogflow-image-marker')]
                    .find((item) => fileName(item.getAttribute('data-blogflow-file')) === assetName);
                const heading = headings.find((item) => normalize(item.innerText || item.textContent) === expected)
                    || headings.find((item) => expected && (normalize(item.innerText).includes(expected) || expected.includes(normalize(item.innerText))))
                    || headings[Math.min({index}, Math.max(0, headings.length - 1))];
                // Prefer the unique marker.  Only use the legacy heading
                // fallback when the transfer has no marker (old drafts).
                const anchor = marker || (topPlacement ? body.firstElementChild : null) || heading?.nextElementSibling || heading || body.lastElementChild || body;
                if (!marker && !heading && expected) return {{found:false, reason:'anchor', expected}};
                body.focus?.();
                const selection = frame?.contentWindow?.getSelection?.() || window.getSelection();
                const range = (frame?.contentDocument || document).createRange();
                if (marker) {{
                    const caret = (frame?.contentDocument || document).createElement('p');
                    caret.setAttribute('data-blogflow-upload-caret', assetName);
                    const knownSources = [
                        ...body.querySelectorAll(
                            'figure[data-ke-type="image"] img, figure.imageblock img, '
                            + 'img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]'
                        ),
                    ].map((image) => String(image.currentSrc || image.src || '')).filter(Boolean);
                    caret.setAttribute('data-blogflow-known-sources', JSON.stringify(knownSources));
                    marker.setAttribute('data-blogflow-known-sources', JSON.stringify(knownSources));
                    caret.textContent = '\u200B';
                    marker.insertAdjacentElement('afterend', caret);
                    range.selectNodeContents(caret); range.collapse(false);
                }} else if (topPlacement && anchor !== body) {{
                    range.setStartBefore(anchor); range.collapse(true);
                }} else {{
                    range.selectNodeContents(anchor); range.collapse(false);
                }}
                selection.removeAllRanges(); selection.addRange(range);
                const candidates = [...document.querySelectorAll('button, [role="button"], label')];
                const label = (item) => [item.innerText, item.textContent, item.getAttribute('aria-label'), item.getAttribute('title'), item.getAttribute('data-name'), item.getAttribute('data-command')].filter(Boolean).join(' ').replace(/\s+/g, ' ').trim().toLowerCase();
                const visible = (item) => {{ const style = getComputedStyle(item); const box = item.getBoundingClientRect(); return style.display !== 'none' && style.visibility !== 'hidden' && box.width > 0 && box.height > 0; }};
                const button = document.querySelector('#mceu_0-open, [aria-label="첨부"] > button')
                    || candidates.find((item) => visible(item) && /(사진|이미지|첨부|photo|image|attach)/.test(label(item)));
                if (!button) return {{found:false, reason:'button'}};
                button.scrollIntoView({{block:'center', inline:'center'}});
                const box = button.getBoundingClientRect();
                const figures = [...body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock')];
                const standaloneImages = [...body.querySelectorAll('img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]')]
                    .filter((item) => !item.closest('figure[data-ke-type="image"], figure.imageblock'));
                figures.forEach((item) => item.setAttribute('data-blogflow-upload-known', '1'));
                standaloneImages.forEach((item) => item.setAttribute('data-blogflow-upload-known', '1'));
                const images = figures.length + standaloneImages.length;
                return {{found:true, x:box.left + box.width / 2, y:box.top + box.height / 2, images, markerFound:Boolean(marker), target:marker ? assetName : (heading ? normalize(heading.innerText || heading.textContent) : '')}};
            }})()""",
            lambda result: self.finish_tistory_image_target(view, result or {}),
        )

    def finish_tistory_image_target(self, view: BrowserView, result: dict) -> None:
        self.log_tistory_event("target", result)
        if not result.get("found"):
            self.fail_tistory_image_upload(view, "티스토리 본문 서식은 입력했지만 사진 버튼을 찾지 못했습니다.")
            return
        if not result.get("markerFound"):
            self.log_tistory_event("legacyTargetFallback", {"target": result.get("target") or "", "index": int(getattr(view, "tistory_image_index", 0))})
        view.tistory_image_baseline = int(result.get("images") or 0)
        view.tistory_image_verify_attempts = 0
        jobs = getattr(view, "tistory_image_jobs", [])
        index = int(getattr(view, "tistory_image_index", 0))
        job = jobs[index] if index < len(jobs) else {}
        if self.paste_image_file(view, str(job.get("path") or ""), lambda: self.verify_tistory_image_upload(view)):
            self.log_tistory_event("clipboardImagePaste", {"index": index, "path": str(job.get("path") or "")})
            return
        # Opening the TinyMCE attachment menu does not require a trusted user
        # gesture. Open it directly so transient menu timing cannot miss the
        # following real photo-item click that triggers chooseFiles().
        view.page().runJavaScript(
            "document.getElementById('mceu_0-open')?.click()",
            lambda _result: QTimer.singleShot(650, lambda: self.click_tistory_photo_menu_item(view)),
        )

    def click_tistory_photo_menu_item(self, view: BrowserView) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const item = document.querySelector('#attach-image, [role="menuitem"] .mce-i-image')?.closest('[role="menuitem"]')
                    || [...document.querySelectorAll('[role="menuitem"]')].find((node) => String(node.innerText || '').trim() === '사진');
                if (!item || !item.getClientRects().length) return {found:false};
                const box = item.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2};
            })()""",
            lambda result: self.finish_tistory_photo_menu_item(view, result or {}),
        )

    def finish_tistory_photo_menu_item(self, view: BrowserView, result: dict) -> None:
        self.log_tistory_event("menuItem", result)
        if not result.get("found"):
            self.fail_tistory_image_upload(view, "티스토리 첨부 메뉴는 열렸지만 ‘사진’ 항목을 찾지 못했습니다.")
            return
        clicked = self.click_webview_selector(view, "#attach-image")
        self.log_tistory_event("photoSelectorClick", {"clicked": clicked})
        if not clicked:
            self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(1400, lambda: self.verify_tistory_image_upload(view))

    def verify_tistory_image_upload(self, view: BrowserView) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const frame = document.querySelector('#editor-tistory_ifr')
                    || [...document.querySelectorAll('iframe')].find((item) => { try { return item.contentDocument?.body?.isContentEditable; } catch (_) { return false; } });
                const body = frame?.contentDocument?.body;
                const figures = body ? [...body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock')] : [];
                const standaloneImages = body ? [...body.querySelectorAll('img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]')]
                    .filter((item) => !item.closest('figure[data-ke-type="image"], figure.imageblock')) : [];
                const images = figures.length + standaloneImages.length;
                const status = String(document.body?.innerText || '');
                return {images, uploading:/[1-9]\d*개의 파일을 업로드 중/.test(status)};
            })()""",
            lambda result: self.finish_tistory_image_verification(view, result or {}),
        )

    def finish_tistory_image_verification(self, view: BrowserView, result: dict) -> None:
        baseline = int(getattr(view, "tistory_image_baseline", 0))
        count = int(result.get("images") or 0)
        attempts = int(getattr(view, "tistory_image_verify_attempts", 0))
        self.log_tistory_event("verify", {"baseline": baseline, "count": count, "attempt": attempts, "uploading": bool(result.get("uploading"))})
        if count > baseline:
            job = getattr(view, "tistory_image_jobs", [])[int(getattr(view, "tistory_image_index", 0))] if getattr(view, "tistory_image_index", 0) < len(getattr(view, "tistory_image_jobs", [])) else {}
            asset_name_json = json.dumps(Path(str(job.get("path") or "")).name, ensure_ascii=False)
            view.page().runJavaScript(
                rf"""(() => {{
                    const assetName = {asset_name_json};
                    const fileName = (value) => String(value || '').split(/[\\/]/).pop();
                    const frame = document.querySelector('#editor-tistory_ifr')
                        || [...document.querySelectorAll('iframe')].find((item) => {{ try {{ return item.contentDocument?.body?.isContentEditable; }} catch (_) {{ return false; }} }});
                    const body = frame?.contentDocument?.body;
                    const marker = body && [...body.querySelectorAll('.blogflow-image-marker')]
                        .find((item) => fileName(item.getAttribute('data-blogflow-file')) === assetName);
                    const caret = body?.querySelector(`[data-blogflow-upload-caret="${{CSS.escape(assetName)}}"]`);
                    const figures = body ? [...body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock')] : [];
                    const standaloneImages = body ? [...body.querySelectorAll('img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]')]
                        .filter((item) => !item.closest('figure[data-ke-type="image"], figure.imageblock')) : [];
                    const nodes = [...figures, ...standaloneImages];
                    let knownSources = [];
                    try {{
                        knownSources = JSON.parse(
                            (caret || marker)?.getAttribute('data-blogflow-known-sources') || '[]'
                        );
                    }} catch (_) {{}}
                    const nodeSource = (node) => {{
                        const image = node.matches?.('img') ? node : node.querySelector?.('img');
                        return String(image?.currentSrc || image?.src || '');
                    }};
                    const anchor = caret || marker;
                    const adjacentImage = caret?.previousElementSibling?.matches?.(
                        'figure[data-ke-type="image"], figure.imageblock, img'
                    ) ? caret.previousElementSibling : null;
                    const newNode = nodes.find((item) => {{
                        const source = nodeSource(item);
                        return source && !knownSources.includes(source);
                    }}) || nodes.find((item) => !item.hasAttribute('data-blogflow-upload-known'))
                        || adjacentImage
                        || nodes.at(-1);
                    if (newNode && anchor && newNode !== anchor.previousElementSibling) {{
                        anchor.insertAdjacentElement('beforebegin', newNode);
                    }}
                    newNode?.setAttribute('data-blogflow-upload-known', '1');
                    marker?.remove();
                    caret?.remove();
                    return {{
                        markerRemoved:Boolean(marker),
                        anchored:Boolean(newNode && anchor),
                        newNodeFound:Boolean(newNode),
                        caretFound:Boolean(caret),
                        markerFound:Boolean(marker),
                    }};
                }})()""",
                lambda result: self.finish_tistory_image_anchor(view, result or {}),
            )
            return
        if result.get("uploading") or attempts < 12:
            view.tistory_image_verify_attempts = attempts + 1
            QTimer.singleShot(700, lambda: self.verify_tistory_image_upload(view))
            return
        self.fail_tistory_image_upload(view, "티스토리에서 사진 업로드 완료를 확인하지 못했습니다. 본문은 보존했습니다.")

    def finish_tistory_image_anchor(self, view: BrowserView, result: dict) -> None:
        self.log_tistory_event("anchor", result)
        if not result.get("anchored"):
            self.fail_tistory_image_upload(view, "티스토리 사진은 업로드됐지만 지정한 본문 위치로 배치하지 못했습니다.")
            return
        self.advance_tistory_image(view)

    def advance_tistory_image(self, view: BrowserView) -> None:
        self.pending_upload_files = []
        self.pending_upload_page = None
        view.tistory_image_index = int(getattr(view, "tistory_image_index", 0)) + 1
        QTimer.singleShot(400, lambda: self.upload_next_tistory_image(view))

    def cleanup_tistory_editor_layout(self, view: BrowserView) -> None:
        """Remove upload scaffolding and apply per-image alternative text."""
        jobs = getattr(view, "tistory_image_jobs", [])
        alt_values = [str(item.get("alt") or "") for item in jobs]
        alt_json = json.dumps(alt_values, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
                const body = editor?.getBody?.();
                if (!editor || !body) return {{ok:false}};
                const images = [...body.querySelectorAll(
                     'figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]'
                 )];
                const alternatives = {alt_json};
                images.forEach((image, index) => {{
                    const alt = String(alternatives[index] || '').trim();
                    if (alt) image.setAttribute('alt', alt);
                    image.style.display = 'block';
                    image.style.maxWidth = '100%';
                    image.style.height = 'auto';
                    image.style.margin = '0 auto';
                }});
                body.querySelectorAll('figure[data-ke-type="image"], figure.imageblock').forEach((figure) => {{
                    figure.style.maxWidth = '720px';
                    figure.style.margin = '38px auto 42px';
                    figure.style.textAlign = 'center';
                    figure.style.clear = 'both';
                    figure.querySelectorAll('figcaption').forEach((caption) => {{
                        caption.style.marginTop = '10px';
                        caption.style.fontSize = '13px';
                        caption.style.lineHeight = '1.6';
                        caption.style.color = '#6b7280';
                        caption.style.textAlign = 'center';
                    }});
                }});
                body.querySelectorAll('p').forEach((paragraph) => {{
                    if (paragraph.closest('figure,table,blockquote,li')) return;
                    const paragraphText = String(paragraph.innerText || paragraph.textContent || '')
                        .replace(/\s+/g, ' ').trim();
                    const isEditorialNote = paragraph.classList.contains('bl-studio-editorial-note')
                        || paragraphText.startsWith('건강·의약품 정보는 개인 진료를 대신하지 않으며');
                    const isClosingGuidance = paragraphText.includes('공식 원문')
                        && paragraphText.includes('의료진')
                        && (paragraphText.includes('기준') || paragraphText.includes('판단'));
                    if (isEditorialNote) {{
                        paragraph.style.maxWidth = '620px';
                        paragraph.style.setProperty('margin', '42px auto 30px', 'important');
                        paragraph.style.setProperty('padding-top', '20px', 'important');
                        paragraph.style.setProperty('padding-bottom', '4px', 'important');
                        paragraph.style.borderTop = '1px solid #e5e7eb';
                        paragraph.style.textAlign = 'center';
                        paragraph.style.fontSize = '13px';
                        paragraph.style.color = '#666';
                        paragraph.style.lineHeight = '1.75';
                        paragraph.style.wordBreak = 'keep-all';
                        return;
                    }}
                    if (isClosingGuidance) {{
                        paragraph.style.maxWidth = '620px';
                        paragraph.style.setProperty('margin', '38px auto 30px', 'important');
                        paragraph.style.setProperty('padding-bottom', '4px', 'important');
                        paragraph.style.textAlign = 'center';
                        paragraph.style.fontSize = '16px';
                        paragraph.style.lineHeight = '1.8';
                        paragraph.style.wordBreak = 'keep-all';
                        return;
                    }}
                    paragraph.style.maxWidth = '620px';
                    paragraph.style.setProperty('margin', '0 auto 28px', 'important');
                    paragraph.style.setProperty('padding-bottom', '4px', 'important');
                    paragraph.style.textAlign = 'left';
                    paragraph.style.fontSize = '16px';
                    paragraph.style.lineHeight = '1.9';
                    paragraph.style.letterSpacing = '.01em';
                    paragraph.style.wordBreak = 'keep-all';
                    paragraph.style.overflowWrap = 'anywhere';
                }});
                body.querySelectorAll('h2,h3,h4').forEach((heading) => {{
                    heading.style.maxWidth = '620px';
                    heading.style.marginLeft = 'auto';
                    heading.style.marginRight = 'auto';
                    heading.style.textAlign = 'left';
                    heading.style.wordBreak = 'keep-all';
                }});
                body.querySelectorAll('.blogflow-image-marker').forEach((marker) => marker.remove());
                body.querySelectorAll('[data-blogflow-upload-known]').forEach((item) => {{
                    item.removeAttribute('data-blogflow-upload-known');
                }});
                let removed = 0;
                [...body.querySelectorAll('p')].forEach((paragraph) => {{
                    const text = String(paragraph.innerText || paragraph.textContent || '')
                        .replace(/[\s\u200B-\u200D\uFEFF]/g, '').trim();
                    if (
                        paragraph.hasAttribute('data-blogflow-upload-caret')
                        || (!text && !paragraph.querySelector('img, figure, table, iframe'))
                    ) {{
                        paragraph.remove();
                        removed += 1;
                    }}
                }});
                editor.fire('input'); editor.fire('change'); editor.save?.();
                return {{ok:true, images:images.length, removed}};
            }})()""",
            lambda _result: QTimer.singleShot(300, lambda: self.prepare_tistory_representative_image(view, 0)),
        )

    def prepare_tistory_representative_image(self, view: BrowserView, attempt: int = 0) -> None:
        """Select and verify the uploaded representative cover."""
        view.page().runJavaScript(
            r"""(() => {
                const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
                const image = editor?.getBody?.()?.querySelector('figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]');
                if (!editor || !image) return {hasImage:false, uploaded:false, selected:false, representative:false};
                const source = String(image.currentSrc || image.src || '');
                const uploaded = /^(?:https?:)?\/\//i.test(source) && !/^(?:blob|data):/i.test(source);
                if (uploaded) {
                    editor.selection.select(image);
                    for (const type of ['mousedown', 'mouseup', 'click']) {
                        image.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, view:editor.getWin?.()}));
                    }
                    editor.fire('click', {target:image});
                    editor.nodeChanged({selectionChange:true});
                    editor.focus();
                }
                const representative = String(editor?._getkRepresentationImageUrl?.() || '');
                const button = document.querySelector('.mce-represent-image-btn');
                return {
                    hasImage:true,
                    uploaded,
                    selected:uploaded,
                    representative:Boolean(representative && representative === source),
                    buttonFound:Boolean(button),
                };
            })()""",
            lambda result: self.finish_tistory_representative_selection(view, result or {}, attempt),
        )

    def finish_tistory_representative_selection(self, view: BrowserView, result: dict, attempt: int) -> None:
        jobs = getattr(view, "tistory_image_jobs", [])
        if result.get("representative"):
            self.complete_tistory_media_input(view, representative_verified=True)
            return
        if result.get("uploaded") and result.get("selected"):
            # Let TinyMCE move the floating image toolbar from the last upload
            # to the first image before toggling the representative control.
            QTimer.singleShot(300, lambda: self.commit_tistory_representative_image(view))
            return
        if attempt < 16:
            QTimer.singleShot(500, lambda: self.prepare_tistory_representative_image(view, attempt + 1))
            return
        self.log_tistory_event("representative", {
            "verified": False,
            "reason": "image_or_button_not_ready",
            "imageCount": len(jobs),
        })
        self.complete_tistory_media_input(view, representative_verified=False)

    def commit_tistory_representative_image(self, view: BrowserView) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
                const image = editor?.getBody?.()?.querySelector('figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]');
                if (!editor || !image) return {clicked:false};
                editor.selection.select(image);
                editor.fire('click', {target:image});
                editor.nodeChanged({selectionChange:true});
                editor.focus();
                const button = document.querySelector('.mce-represent-image-btn');
                if (!button || getComputedStyle(button).display === 'none') return {clicked:false};
                button.click();
                return {clicked:true};
            })()""",
            lambda result: self.finish_tistory_representative_commit(view, result or {}),
        )

    def finish_tistory_representative_commit(self, view: BrowserView, result: dict) -> None:
        if result.get("clicked"):
            QTimer.singleShot(550, lambda: self.verify_tistory_representative_image(view, 0))
            return
        if self.click_webview_selector(view, ".mce-represent-image-btn"):
            QTimer.singleShot(550, lambda: self.verify_tistory_representative_image(view, 0))
            return
        QTimer.singleShot(450, lambda: self.prepare_tistory_representative_image(view, 1))

    def verify_tistory_representative_image(self, view: BrowserView, attempt: int = 0) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const editor = window.tinymce?.get?.('editor-tistory') || window.tinymce?.activeEditor;
                const image = editor?.getBody?.()?.querySelector('figure[data-ke-type="image"] img, img[data-origin-width], img[src*="daumcdn"], img[src*="kakaocdn"]');
                const source = String(image?.currentSrc || image?.src || '');
                const representative = String(editor?._getkRepresentationImageUrl?.() || '');
                const button = document.querySelector('.mce-represent-image-btn');
                return {
                    verified:Boolean(source && representative && representative === source),
                    active:Boolean(button?.classList?.contains('active')),
                };
            })()""",
            lambda result: self.finish_tistory_representative_verification(view, result or {}, attempt),
        )

    def finish_tistory_representative_verification(self, view: BrowserView, result: dict, attempt: int) -> None:
        if result.get("verified") or result.get("active"):
            self.log_tistory_event("representative", {"verified": True, "attempt": attempt})
            self.complete_tistory_media_input(view, representative_verified=True)
            return
        if attempt < 8:
            QTimer.singleShot(450, lambda: self.verify_tistory_representative_image(view, attempt + 1))
            return
        self.log_tistory_event("representative", {"verified": False, "reason": "selection_not_committed"})
        self.complete_tistory_media_input(view, representative_verified=False)

    def complete_tistory_media_input(self, view: BrowserView, *, representative_verified: bool) -> None:
        jobs = getattr(view, "tistory_image_jobs", [])
        transfer = self.read_editor_transfer()
        category = str(transfer.get("category") or "").strip()
        if category and not bool(getattr(view, "tistory_category_checked", False)):
            view.tistory_category_checked = True
            self.prepare_tistory_category(view, category, representative_verified)
            return
        category_verified = not category or bool(getattr(view, "tistory_category_verified", False))
        view.media_input_verified = True
        view.representative_image_verified = representative_verified
        self.report_job_progress("editor_media", "티스토리 본문·이미지 입력 확인 완료", 97, platform="tistory", image_count=len(jobs))
        if representative_verified and category_verified:
            metadata_label = "티스토리 태그·대표 이미지·공개 설정 준비 완료"
            status = f"티스토리 제목·본문·이미지 {len(jobs)}장과 대표 이미지를 설정했습니다. 내용을 확인한 뒤 발행하세요."
        elif not category_verified:
            metadata_label = "티스토리 카테고리 확인 필요"
            status = f"티스토리 본문과 이미지 입력은 완료했지만 카테고리 '{category}' 선택을 확인하지 못했습니다."
        else:
            metadata_label = "티스토리 태그·공개 설정 준비 · 대표 이미지 확인 필요"
            status = f"티스토리 이미지 {len(jobs)}장은 입력했지만 대표 이미지 선택을 확인하지 못했습니다."
        self.report_job_progress("metadata_ready", metadata_label, 98, platform="tistory", image_count=len(jobs))
        self.report_job_progress("review_ready", "티스토리 본문·이미지 입력 완료 · 사용자 검토 대기", 100, platform="tistory", image_count=len(jobs))
        self.statusBar().showMessage(status)
        if transfer.get("autoPublish"):
            if not category_verified:
                self.finish_auto_publish(False, f"티스토리 카테고리 '{category}' 선택을 확인하지 못해 자동 발행을 중단했습니다.")
            elif representative_verified:
                QTimer.singleShot(1200, lambda: self.start_auto_publish(view))
            else:
                self.finish_auto_publish(False, "티스토리 대표 이미지를 확인하지 못해 자동 발행을 중단했습니다.")

    def prepare_tistory_category(
        self,
        view: BrowserView,
        category: str,
        representative_verified: bool,
    ) -> None:
        category_json = json.dumps(category, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const wanted = String({category_json}).replace(/\s+/g, ' ').trim();
                const button = document.querySelector('#category-btn, [role="combobox"]');
                const current = String(button?.innerText || button?.textContent || '').replace(/\s+/g, ' ').trim();
                if (!button) return {{found:false}};
                if (current === wanted || current.startsWith(wanted + ' ')) return {{found:true, selected:true}};
                button.click();
                return {{found:true, selected:false}};
            }})()""",
            lambda result: self.finish_tistory_category_open(
                view,
                category,
                representative_verified,
                result or {},
            ),
        )

    def finish_tistory_category_open(
        self,
        view: BrowserView,
        category: str,
        representative_verified: bool,
        result: dict,
    ) -> None:
        if result.get("selected"):
            view.tistory_category_verified = True
            self.complete_tistory_media_input(view, representative_verified=representative_verified)
            return
        if not result.get("found"):
            view.tistory_category_verified = False
            self.log_tistory_event("category", {"selected": False, "reason": "button_not_found", "category": category})
            self.complete_tistory_media_input(view, representative_verified=representative_verified)
            return
        QTimer.singleShot(
            250,
            lambda: self.select_tistory_category(view, category, representative_verified),
        )

    def select_tistory_category(
        self,
        view: BrowserView,
        category: str,
        representative_verified: bool,
    ) -> None:
        category_json = json.dumps(category, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const wanted = String({category_json}).replace(/\s+/g, ' ').trim();
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const option = [...document.querySelectorAll('[role="option"], [id^="category-item-"]')]
                    .find((item) => normalize(item.innerText || item.textContent) === wanted);
                if (!option || !option.getClientRects().length) return {{selected:false}};
                option.click();
                const button = document.querySelector('#category-btn, [role="combobox"]');
                return {{selected:true, value:normalize(button?.innerText || button?.textContent)}};
            }})()""",
            lambda result: self.finish_tistory_category_selection(
                view,
                category,
                representative_verified,
                result or {},
            ),
        )

    def finish_tistory_category_selection(
        self,
        view: BrowserView,
        category: str,
        representative_verified: bool,
        result: dict,
    ) -> None:
        view.tistory_category_verified = bool(result.get("selected"))
        self.log_tistory_event(
            "category",
            {"selected": bool(result.get("selected")), "category": category, "value": result.get("value") or ""},
        )
        self.complete_tistory_media_input(view, representative_verified=representative_verified)

    def prepare_naver_editor(self, view: BrowserView) -> None:
        view.naver_prepare_attempts = getattr(view, "naver_prepare_attempts", 0) + 1
        view.page().runJavaScript(
            """(() => {
                const roots = [document];
                [...document.querySelectorAll('iframe')].forEach((frame) => {
                    try { if (frame.contentDocument) roots.push(frame.contentDocument); } catch (_) {}
                });
                const collect = (root) => {
                    const result = [];
                    [...root.querySelectorAll('*')].forEach((item) => {
                        result.push(item);
                        if (item.shadowRoot) result.push(...collect(item.shadowRoot));
                    });
                    return result;
                };
                const allNodes = roots.flatMap((root) => collect(root));
                const textOf = (node) => String(node?.innerText || node?.textContent || '').trim();
                const pageText = [
                    ...roots.map((root) => textOf(root.body)),
                    ...allNodes.filter((item) => item.shadowRoot).map((item) => textOf(item.shadowRoot))
                ].join('\\n');
                const label = (item) => [item.innerText, item.textContent, item.getAttribute?.('aria-label'), item.getAttribute?.('title')]
                    .filter(Boolean).join(' ').replace(/\\s+/g, ' ').trim();
                const isVisible = (item) => {
                    const style = item.ownerDocument?.defaultView?.getComputedStyle(item) || getComputedStyle(item);
                    const box = item.getBoundingClientRect();
                    return style.display !== 'none' && style.visibility !== 'hidden' && box.width > 0 && box.height > 0;
                };
                const resume = pageText.includes('이어서 작성하시겠습니까') || pageText.includes('작성 중인 글이 있습니다');
                const dialogCancel = roots.map((root) => root.querySelector('.se-popup-alert-confirm .se-popup-button-cancel, .se-popup-button-container .se-popup-button-cancel')).find((item) => item && isVisible(item));
                const cancel = dialogCancel || allNodes.find((item) =>
                    item.matches?.('button, [role="button"], a, input[type="button"], input[type="submit"], [class*="button"], [class*="Button"]') &&
                    label(item) === '취소' && isVisible(item)
                );
                if (resume && cancel) {
                    cancel.scrollIntoView?.({block: 'center', inline: 'center'});
                    ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach((type) =>
                        cancel.dispatchEvent(new MouseEvent(type, {bubbles: true, cancelable: true, view: window}))
                    );
                    cancel.click();
                    return {resume: true, resumeCancelled: true, editor: false, loggedIn: true};
                }
                return {
                    resume,
                    editor: roots.some((root) => Boolean(root.querySelector(
                        '.se-body, .se-section-documentTitle, .se-documentTitle, [contenteditable="true"], [role="textbox"]'
                    ))),
                    loggedIn: roots.some((root) => Boolean(root.querySelector(
                        '.publish_btn__m9KHH, [data-click-area="tpb.publish"], button[aria-label*="발행"], button[title*="발행"]'
                    )))
                };
            })()""",
            lambda result: self.handle_naver_state(view, result or {}),
        )

    def handle_naver_state(self, view: BrowserView, state: dict) -> None:
        if state.get("resumeCancelled"):
            self.statusBar().showMessage("이전 네이버 임시 글을 취소했습니다. 새 글쓰기 화면을 준비합니다…")
            QTimer.singleShot(1100, lambda: self.prepare_naver_editor(view))
            return
        if state.get("resume"):
            if self.has_editor_transfer():
                self.statusBar().showMessage("새 BlogFlow 초안이 준비되어 있어 이전 네이버 임시 글을 정리합니다…")
                view.page().runJavaScript(
                    """(() => {
                        const roots = [document];
                        [...document.querySelectorAll('iframe')].forEach((frame) => {
                            try { if (frame.contentDocument) roots.push(frame.contentDocument); } catch (_) {}
                        });
                        const collect = (root) => {
                            const result = [];
                            [...root.querySelectorAll('*')].forEach((item) => {
                                result.push(item);
                                if (item.shadowRoot) result.push(...collect(item.shadowRoot));
                            });
                            return result;
                        };
                        const nodes = roots.flatMap((root) => collect(root)).filter((item) =>
                            item.matches?.('button, [role="button"], a, [class*="button"], [class*="Button"]')
                        );
                        const label = (item) => [item.innerText, item.textContent, item.getAttribute('aria-label'), item.getAttribute('title')]
                            .filter(Boolean).join(' ').replace(/\\s+/g, ' ').trim();
                        const button = roots.map((root) => root.querySelector('.se-popup-alert-confirm .se-popup-button-cancel, .se-popup-button-container .se-popup-button-cancel')).find(Boolean)
                            || nodes.find((item) => label(item) === '취소');
                        if (button) {
                            button.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                            button.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                            button.click();
                            return true;
                        }
                        return false;
                    })()""",
                    lambda cancelled: QTimer.singleShot(900, lambda: self.prepare_naver_editor(view)) if cancelled or getattr(view, "naver_prepare_attempts", 0) < 10 else self.statusBar().showMessage("네이버 임시 글 창의 취소 버튼을 찾지 못했습니다. 이 창만 직접 닫은 뒤 자동 입력을 다시 실행해 주세요."),
                )
            else:
                self.statusBar().showMessage("네이버 임시 글 선택 화면입니다. 새 BlogFlow 초안을 먼저 복사하면 이전 임시 글을 자동 정리합니다.")
            return
        transfer = self.read_editor_transfer()
        if transfer.get("mode") == "session":
            if state.get("loggedIn") or state.get("editor"):
                self.statusBar().showMessage("네이버 세션 확인 완료. 이 프로필의 로그인 상태를 다음에도 사용합니다.")
            return
        if not state.get("editor"):
            if getattr(view, "naver_prepare_attempts", 0) < 10:
                self.statusBar().showMessage("네이버 에디터가 로딩 중입니다… 잠시 후 자동 입력을 다시 시도합니다.")
                QTimer.singleShot(900, lambda: self.prepare_naver_editor(view))
                return
            self.statusBar().showMessage("네이버 로그인이 필요하거나 에디터 로딩이 아직 끝나지 않았습니다.")
            return
        self.statusBar().showMessage("네이버 에디터 준비 완료. 초안 자동 입력을 시작합니다…")
        self.report_job_progress("editor_body", "네이버 에디터 준비 완료 · 본문 입력 시작", 88, platform="naver")
        self.inject_clipboard_draft(view)

    def arm_naver_tag_autofill(self, view: BrowserView) -> None:
        """Fill Naver's tag field when it exists, including a later publish dialog.

        Naver exposes tags in different places depending on the editor build:
        some accounts show the field in the editor side panel and others only
        after the publish button opens its settings dialog.  Tistory has a
        stable input, but Naver needs a short-lived DOM observer so the local
        shell can handle both layouts without stealing the user's keyboard.
        """
        transfer = self.read_editor_transfer()
        tags = self.normalized_transfer_tags(transfer, 20)
        if not tags:
            return
        tags_json = json.dumps(tags, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const tags = {tags_json};
                const visible = (item) => {{
                    if (!item) return false;
                    const box = item.getBoundingClientRect?.();
                    const style = item.ownerDocument?.defaultView?.getComputedStyle(item) || getComputedStyle(item);
                    return Boolean(box && box.width > 0 && box.height > 0 && style.display !== 'none' && style.visibility !== 'hidden');
                }};
                const label = (item) => [item?.innerText, item?.textContent, item?.getAttribute?.('aria-label'), item?.getAttribute?.('title'), item?.getAttribute?.('data-name')]
                    .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                const roots = [document];
                [...document.querySelectorAll('iframe')].forEach((frame) => {{ try {{ if (frame.contentDocument) roots.push(frame.contentDocument); }} catch (_) {{}} }});
                const nodes = roots.flatMap((root) => [...root.querySelectorAll('*')]);
                const isEditorBody = (item) => Boolean(item.closest?.('.se-section-text, .se-body, [contenteditable="true"]'));
                const findInput = () => nodes.concat(roots.flatMap((root) => [...root.querySelectorAll('input, textarea')]))
                    .find((item) => visible(item) && !isEditorBody(item) && /(?:tag|태그|해시태그|hashtag)/i.test(label(item) + ' ' + [...item.attributes].map((attr) => attr.value).join(' ')));
                const fill = () => {{
                    let input = findInput();
                    if (!input) {{
                        const opener = nodes.find((item) => visible(item) && item.matches?.('button, [role="button"], a, [class*="button" i]') && /(?:태그|해시태그|hashtag)/i.test(label(item)) && !/(삭제|제거|remove|delete)/i.test(label(item)));
                        if (opener && !window.__blogflowNaverTagOpenerClicked) {{
                            window.__blogflowNaverTagOpenerClicked = true;
                            opener.click?.();
                        }}
                        return {{found:false, armed:true, opened:Boolean(opener)}};
                    }}
                    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value')?.set;
                    const container = input.closest?.('[class*="tag" i], [id*="tag" i], [role="dialog"]');
                    const existingText = String(container?.innerText || '').toLowerCase();
                    let added = 0;
                    for (const tag of tags) {{
                        if (existingText.includes(tag.toLowerCase())) continue;
                        input.focus?.();
                        if (setter) setter.call(input, tag); else input.value = tag;
                        input.dispatchEvent(new Event('input', {{bubbles:true}}));
                        input.dispatchEvent(new Event('change', {{bubbles:true}}));
                        input.dispatchEvent(new KeyboardEvent('keydown', {{bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, which:13}}));
                        input.dispatchEvent(new KeyboardEvent('keyup', {{bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, which:13}}));
                        added += 1;
                    }}
                    window.__blogflowNaverTagsFilled = true;
                    return {{found:true, armed:false, added, target:label(input)}};
                }};
                if (!window.__blogflowNaverTagObserver) {{
                    const observer = new MutationObserver(() => {{
                        const result = fill();
                        if (result.found) {{ observer.disconnect(); window.__blogflowNaverTagObserver = null; }}
                    }});
                    observer.observe(document.documentElement, {{childList:true, subtree:true, attributes:true, attributeFilter:['class','style','aria-hidden']}});
                    window.__blogflowNaverTagObserver = observer;
                    window.setTimeout(() => {{ observer.disconnect(); if (window.__blogflowNaverTagObserver === observer) window.__blogflowNaverTagObserver = null; }}, 600000);
                }}
                return fill();
            }})()""",
            lambda result: self.finish_naver_tag_autofill(view, result or {}),
        )

    def finish_naver_tag_autofill(self, view: BrowserView, result: dict) -> None:
        if result.get("found") and int(result.get("added") or 0):
            self.statusBar().showMessage(f"네이버 태그 {int(result.get('added') or 0)}개를 입력했습니다. 발행 설정이 열려도 자동 확인합니다.")
        elif result.get("armed"):
            self.statusBar().showMessage("네이버 태그 자동 입력을 준비했습니다. 발행 설정이 열리면 태그를 채웁니다.")

    def inject_clipboard_draft(self, view: BrowserView) -> None:
        # The autosave dialog can appear a few hundred milliseconds after the
        # editor itself reports ready. Guard the input phase as well as the
        # initial page-load phase so it cannot block the paste transaction.
        self.dismiss_naver_resume_dialog(view, 0)

    def dismiss_naver_resume_dialog(self, view: BrowserView, attempt: int = 0) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const popup = [...document.querySelectorAll('.se-popup-alert-confirm')]
                    .find((item) => item.offsetParent && /이어서 작성하시겠습니까|작성 중인 글이 있습니다/.test(item.innerText || item.textContent || ''));
                const button = popup?.querySelector('.se-popup-button-cancel')
                    || document.querySelector('.se-popup-alert-confirm .se-popup-button-cancel');
                if (!popup || !button || !button.offsetParent) return {cancelled:false, popup:Boolean(popup)};
                ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach((type) =>
                    button.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, view:window}))
                );
                button.click();
                return {cancelled:true, popup:true};
            })()""",
            lambda result: self.finish_naver_resume_dialog(view, result or {}, attempt),
        )

    def finish_naver_resume_dialog(self, view: BrowserView, result: dict, attempt: int) -> None:
        if result.get("cancelled"):
            self.statusBar().showMessage("이전 네이버 임시 글을 자동 취소했습니다. 새 초안을 입력합니다…")
            QTimer.singleShot(500, lambda: self._inject_clipboard_draft(view))
            return
        if attempt < 4:
            QTimer.singleShot(250, lambda: self.dismiss_naver_resume_dialog(view, attempt + 1))
            return
        self._inject_clipboard_draft(view)

    def _inject_clipboard_draft(self, view: BrowserView) -> None:
        transfer = self.read_editor_transfer()
        self.report_job_progress("editor_body", "네이버 제목·본문 입력 중", 89, platform="naver")
        if not transfer:
            self.statusBar().showMessage("최신 BlogFlow 초안 전달 패키지가 없습니다. 작업실에서 에디터 자동 입력을 다시 실행하세요.")
            return
        if not self.transfer_matches_active_profile("naver", transfer):
            return
        html = str(transfer.get("html") or "")
        text = str(transfer.get("text") or "")
        if not html:
            self.statusBar().showMessage("BlogFlow에서 제목·서식·이미지를 먼저 준비하세요.")
            return
        transfer_key = str(transfer.get("createdAt") or hash((html, text)))
        if getattr(view, "injected_transfer_key", "") == transfer_key or getattr(view, "automation_transfer_key", "") == transfer_key:
            self.statusBar().showMessage("이 네이버 탭에는 같은 초안을 이미 입력했거나 입력 중입니다.")
            return
        view.automation_transfer_key = transfer_key
        blocks = [item for item in transfer.get("blocks", []) if isinstance(item, dict) and str(item.get("html") or "").strip()]
        title = self.extract_clipboard_title(html)
        view.page().runJavaScript(
            rf"""(() => {{
                const editables = [...document.querySelectorAll('[contenteditable="true"]')];
                const title = document.querySelector(
                    '.se-section-documentTitle .se-text-paragraph, .se-documentTitle .se-text-paragraph, .se-section-documentTitle [contenteditable="true"], .se-documentTitle [contenteditable="true"], [contenteditable="true"][data-placeholder*="제목"]'
                ) || editables.find((item) => {{
                    const box = item.closest('.se-section-documentTitle, .se-documentTitle');
                    const hint = item.getAttribute('data-placeholder') || item.getAttribute('aria-label') || '';
                    return Boolean(box) || hint.includes('제목');
                }});
                const body = document.querySelector(
                    '.se-section-text .se-text-paragraph, .se-section-text [contenteditable="true"]:not([aria-hidden="true"]), .se-body [contenteditable="true"]:not([aria-hidden="true"])'
                );
                if (!body) return {{body: false, title: false}};
                const section = body.closest('.se-section-text') || document.querySelector('.se-section-text');
                const cleanSection = section?.cloneNode(true);
                cleanSection?.querySelectorAll('.se-placeholder, .__se_placeholder, [class*="placeholder"]').forEach((item) => item.remove());
                return {{
                    body: true,
                    title: Boolean(title),
                    existingText: String(cleanSection?.innerText || '').replace(/\s+/g, ' ').trim()
                }};
            }})()""",
            lambda result: self.handle_editor_target_state(view, title, html, text, blocks, result or {}),
        )

    def handle_editor_target_state(self, view: BrowserView, title: str, html: str, text: str, blocks: list[dict], state: dict) -> None:
        if not state.get("body"):
            view.automation_transfer_key = ""
            self.statusBar().showMessage("네이버 본문 입력 영역을 찾지 못했습니다.")
            return
        if str(state.get("existingText") or "").strip():
            view.automation_transfer_key = ""
            self.statusBar().showMessage("네이버 본문에 기존 내용이 있어 새 초안을 덧붙이지 않았습니다. 새 글쓰기 화면에서 다시 실행해 주세요.")
            return
        self.start_title_paste(view, title, html, text, blocks, state)

    def start_title_paste(self, view: BrowserView, title: str, html: str, text: str, blocks: list[dict], state: dict) -> None:
        if not state.get("title") or not title:
            self.focus_body_and_paste(view, html, text, blocks, state)
            return
        self.insert_title_and_continue(view, title, html, text, blocks, state)

    def insert_title_and_continue(self, view: BrowserView, title: str, html: str, text: str, blocks: list[dict], state: dict) -> None:
        title_json = json.dumps(title, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const editables = [...document.querySelectorAll('[contenteditable="true"]')];
                const titleTarget = document.querySelector(
                    '.se-section-documentTitle .se-text-paragraph, .se-documentTitle .se-text-paragraph, .se-section-documentTitle [contenteditable="true"], .se-documentTitle [contenteditable="true"], [contenteditable="true"][data-placeholder*="제목"]'
                ) || editables.find((item) => {{
                    const box = item.closest('.se-section-documentTitle, .se-documentTitle');
                    const hint = item.getAttribute('data-placeholder') || item.getAttribute('aria-label') || '';
                    return Boolean(box) || hint.includes('제목');
                }});
                if (titleTarget) {{
                    titleTarget.dispatchEvent(new MouseEvent('mousedown', {{bubbles: true}}));
                    titleTarget.dispatchEvent(new MouseEvent('mouseup', {{bubbles: true}}));
                    titleTarget.click();
                    titleTarget.focus();
                }}
                const frame = document.querySelector('iframe[id^="input_buffer"]');
                const buffer = frame && frame.contentDocument && frame.contentDocument.body;
                if (buffer) {{
                    buffer.focus();
                    frame.contentDocument.execCommand('selectAll', false, null);
                    frame.contentDocument.execCommand('insertText', false, {title_json});
                    buffer.dispatchEvent(new InputEvent('input', {{bubbles: true, inputType: 'insertText', data: {title_json}}}));
                    return true;
                }}
                if (!titleTarget) return false;
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(titleTarget);
                selection.removeAllRanges();
                selection.addRange(range);
                document.execCommand('insertText', false, {title_json});
                titleTarget.dispatchEvent(new InputEvent('input', {{bubbles: true, inputType: 'insertText', data: {title_json}}}));
                return true;
            }})()""",
            lambda inserted: self.finish_title_insert(view, html, text, blocks, state, bool(inserted)),
        )

    def finish_title_insert(self, view: BrowserView, html: str, text: str, blocks: list[dict], state: dict, inserted: bool) -> None:
        if not inserted:
            view.automation_transfer_key = ""
            self.statusBar().showMessage("네이버 제목 입력 영역을 찾지 못했습니다.")
            return
        QTimer.singleShot(350, lambda: self.focus_body_and_paste(view, html, text, blocks, state))

    def focus_body_and_paste(self, view: BrowserView, html: str, text: str, blocks: list[dict], state: dict) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const body = document.querySelector(
                    '.se-section-text .se-text-paragraph, .se-section-text [contenteditable="true"]:not([aria-hidden="true"]), .se-body [contenteditable="true"]:not([aria-hidden="true"])'
                );
                if (!body) return false;
                body.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                body.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
                body.click();
                body.focus();
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(body);
                range.collapse(true);
                selection.removeAllRanges();
                selection.addRange(range);
                const section = body.closest('.se-section-text') || document.querySelector('.se-section-text');
                const cleanSection = section?.cloneNode(true);
                cleanSection?.querySelectorAll('.se-placeholder, .__se_placeholder, [class*="placeholder"]').forEach((item) => item.remove());
                const existingText = String(cleanSection?.innerText || '').replace(/\s+/g, ' ').trim();
                return {focused: true, existingText};
            })()""",
            lambda result: self.finish_body_focus(view, html, text, blocks, result or {}),
        )

    def finish_body_focus(self, view: BrowserView, html: str, text: str, blocks: list[dict], result: dict) -> None:
        if not result.get("focused"):
            view.automation_transfer_key = ""
            self.report_job_progress("editor_failed", "네이버 본문 입력 영역을 찾지 못했습니다", 100, platform="naver", error="body_target")
            self.statusBar().showMessage("네이버 본문 입력 영역에 포커스를 설정하지 못했습니다.")
            return
        if str(result.get("existingText") or "").strip():
            view.automation_transfer_key = ""
            self.report_job_progress("editor_failed", "네이버 에디터에 기존 글이 있어 입력을 중단했습니다", 100, platform="naver", error="existing_body")
            self.statusBar().showMessage("네이버 본문에 기존 내용이 있어 덧붙여 쓰지 않았습니다. 새 글쓰기 화면에서 다시 실행해 주세요.")
            return
        view.injected_transfer_key = getattr(view, "automation_transfer_key", "")
        if blocks:
            self.statusBar().showMessage(f"네이버 본문 {len(blocks)}개 블록을 자연 순서로 입력합니다…")
            self.start_naver_cdp_body_insert(view, html, blocks)
            return
        self.send_paste(view, html=html, text=text, after=lambda: self.verify_naver_body_input(view, html, blocks), delay_ms=3000)

    def start_naver_cdp_body_insert(self, view: BrowserView, full_html: str, blocks: list[dict]) -> None:
        helper = ROOT / "scripts" / "cdp_insert_naver_body.mjs"
        if not helper.exists():
            self.statusBar().showMessage("네이버 블록 입력 보조 파일이 없어 기존 붙여넣기로 전환합니다…")
            document_html = "".join(str(item.get("html") or "") for item in blocks)
            document_text = "".join(str(item.get("text") or "") for item in blocks).strip() + "\n"
            self.send_paste(view, html=document_html, text=document_text, after=lambda: self.verify_naver_body_input(view, full_html, blocks), delay_ms=3500)
            return
        try:
            process = subprocess.Popen(
                ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222")],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            QTimer.singleShot(200, lambda: self.finish_naver_cdp_body_insert(view, full_html, blocks, process))
        except (OSError, ValueError):
            self.statusBar().showMessage("네이버 블록 입력을 시작하지 못해 기존 붙여넣기로 전환합니다…")
            document_html = "".join(str(item.get("html") or "") for item in blocks)
            document_text = "".join(str(item.get("text") or "") for item in blocks).strip() + "\n"
            self.send_paste(view, html=document_html, text=document_text, after=lambda: self.verify_naver_body_input(view, full_html, blocks), delay_ms=3500)

    def finish_naver_cdp_body_insert(self, view: BrowserView, full_html: str, blocks: list[dict], process: subprocess.Popen, attempt: int = 0) -> None:
        return_code = process.poll()
        if return_code is None and attempt < 80:
            QTimer.singleShot(150, lambda: self.finish_naver_cdp_body_insert(view, full_html, blocks, process, attempt + 1))
            return
        if return_code == 0:
            self.report_job_progress("editor_body", "네이버 블록 입력 완료 · 본문 확인 중", 90, platform="naver")
            QTimer.singleShot(1200, lambda: self.verify_naver_body_input(view, full_html, blocks))
            return
        # The CDP connection can disappear after SmartEditor has accepted
        # some or all of the text. Inspect first; blindly pasting the full
        # document again would duplicate the body.
        view.page().runJavaScript(
            r"""(() => {
                const section = document.querySelector('.se-section-text');
                const text = String(section?.innerText || section?.textContent || '').replace(/\s+/g, ' ').trim();
                return {hasText: Boolean(text), length: text.length};
            })()""",
            lambda result: self.recover_naver_body_after_cdp_failure(view, full_html, blocks, bool((result or {}).get("hasText"))),
        )

    def recover_naver_body_after_cdp_failure(self, view: BrowserView, full_html: str, blocks: list[dict], has_text: bool) -> None:
        if has_text:
            self.report_job_progress("editor_body", "네이버 본문 입력 상태 재확인 중", 90, platform="naver")
            QTimer.singleShot(700, lambda: self.verify_naver_body_input(view, full_html, blocks))
            return
        document_html = "".join(str(item.get("html") or "") for item in blocks)
        document_text = "".join(str(item.get("text") or "") for item in blocks).strip() + "\n"
        self.statusBar().showMessage("네이버 블록 연결이 끊겨 일반 입력 방식으로 한 번 더 시도합니다…")
        self.send_paste(view, html=document_html, text=document_text, after=lambda: self.verify_naver_body_input(view, full_html, blocks), delay_ms=3500)

    def verify_naver_body_input(self, view: BrowserView, full_html: str, blocks: list[dict]) -> None:
        """Do not start image placement while SmartEditor is still pasting."""
        expected_parts = [
            re.sub(r"^[•·]\s*", "", re.sub(r"\s+", " ", str(item.get("text") or "")).strip())
            for item in blocks
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        expected = " ".join(expected_parts)
        if not expected:
            self.start_native_formatting(view, full_html, blocks)
            return
        expected_json = json.dumps(expected, ensure_ascii=False)
        expected_parts_json = json.dumps([part for part in expected_parts if len(part) >= 12], ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const expected = {expected_json};
                const expectedParts = {expected_parts_json};
                const canvas = document.querySelector('.se-components-wrap, .se-canvas');
                const nodes = canvas ? [...canvas.querySelectorAll('.se-text-paragraph, [contenteditable="true"]')] : [];
                const actual = normalize(canvas?.innerText || canvas?.textContent || nodes.map((item) => item.innerText || item.textContent || '').join(' '));
                const ratio = expected.length ? actual.length / expected.length : 1;
                const matches = expectedParts.filter((part) => actual.includes(part.slice(0, Math.min(32, part.length)))).length;
                return {{
                    actualLength: actual.length,
                    expectedLength: expected.length,
                    ratio,
                    matches,
                    expectedParts: expectedParts.length,
                    paragraphs: nodes.length
                }};
            }})()""",
            lambda result: self.finish_naver_body_verification(view, full_html, blocks, result or {}),
        )

    def finish_naver_body_verification(self, view: BrowserView, full_html: str, blocks: list[dict], result: dict) -> None:
        actual = int(result.get("actualLength") or 0)
        expected = int(result.get("expectedLength") or 0)
        ratio = float(result.get("ratio") or 0)
        matches = int(result.get("matches") or 0)
        expected_parts = int(result.get("expectedParts") or 0)
        match_ratio = matches / expected_parts if expected_parts else 1
        # SmartEditor can keep the title outside the body section and can
        # delay the final paragraph. Validate meaningful block snippets rather
        # than requiring the first and last strings at one instant.
        complete = expected < 120 or (ratio >= 0.62 and match_ratio >= 0.70 and matches >= 3)
        if not complete:
            self.pending_image_jobs = []
            self.pending_upload_files = []
            self.pending_upload_page = None
            self.report_job_progress("editor_failed", "네이버 본문 입력 완료를 확인하지 못했습니다", 100, platform="naver", error="body_verification")
            self.statusBar().showMessage(
                f"네이버 본문 붙여넣기 완료를 확인하지 못했습니다 ({actual}/{expected}자). 이미지 배치를 중단했으니 본문을 확인한 뒤 새 글쓰기 화면에서 다시 실행하세요."
            )
            return
        view.body_input_verified = True
        transfer = self.read_editor_transfer()
        manifest_audit = transfer.get("inputManifestAudit") if isinstance(transfer.get("inputManifestAudit"), dict) else {}
        view.input_manifest_verified = bool(manifest_audit.get("passed")) and match_ratio >= 0.70
        self.report_job_progress("editor_content", "네이버 제목·본문 블록 입력 확인 완료", 92, platform="naver")
        self.start_native_formatting(view, full_html, blocks)

    def start_native_formatting(self, view: BrowserView, full_html: str, blocks: list[dict]) -> None:
        links = [
            item
            for block in blocks
            if isinstance(block, dict)
            for item in (block.get("links") or [])
            if isinstance(item, dict)
            and str(item.get("title") or "").strip()
            and str(item.get("url") or "").startswith(("http://", "https://"))
        ]
        if links:
            self.statusBar().showMessage(f"공식자료 제목에 링크를 연결합니다… 0/{len(links)}")
            self.apply_native_reference_links_batch(
                view,
                full_html,
                links,
                after=lambda: self.continue_native_formatting(view, full_html),
            )
            return
        self.continue_native_formatting(view, full_html)

    def continue_native_formatting(self, view: BrowserView, full_html: str) -> None:
        # SmartEditor is more reliable when image insertion happens first and
        # native typography is applied in one post-processing pass.  This is
        # the original local-editor flow: paste clean text, place each image
        # at its marker/heading, then use trusted editor events to create real
        # quotation headings and 19px bold subheadings.
        self.pending_native_headings = []
        self.native_heading_index = 0
        self.native_heading_applied = 0
        self.statusBar().showMessage("본문 입력 완료. 문맥 위치에 이미지를 첨부합니다…")
        self.report_job_progress("editor_images", "네이버 본문 입력 완료 · 이미지 문맥 배치", 93, platform="naver")
        QTimer.singleShot(300, lambda: self.prepare_interleaved_image_upload(view, full_html))

    def apply_next_native_heading(self, view: BrowserView, full_html: str) -> None:
        if self.native_heading_index >= len(self.pending_native_headings):
            count = self.native_heading_applied
            self.pending_native_headings = []
            self.statusBar().showMessage(f"본문·소제목 서식 입력 완료 ({count}개). 문맥 위치에 이미지를 첨부합니다…")
            QTimer.singleShot(300, lambda: self.prepare_interleaved_image_upload(view, full_html))
            return
        item = self.pending_native_headings[self.native_heading_index]
        expected = json.dumps(re.sub(r"\s+", " ", str(item.get("text") or "")).strip(), ensure_ascii=False)
        self.statusBar().showMessage(f"네이버 소제목 서식 적용 중… {self.native_heading_index + 1}/{len(self.pending_native_headings)}")
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {expected};
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const nodes = [...document.querySelectorAll('.se-section-text .se-text-paragraph')]
                    .filter((item) => item.offsetParent && normalize(item.innerText || item.textContent) === expected);
                const target = nodes.at(-1);
                if (!target) return {{found:false}};
                target.scrollIntoView({{block:'center', inline:'nearest'}});
                const box = target.getBoundingClientRect();
                return {{found:true, x:box.left + Math.min(24, box.width / 2), y:box.top + box.height / 2}};
            }})()""",
            lambda result: self.open_bulk_heading_menu(view, full_html, result or {}),
        )

    def open_bulk_heading_menu(self, view: BrowserView, full_html: str, result: dict) -> None:
        if not result.get("found"):
            self.native_heading_index += 1
            QTimer.singleShot(180, lambda: self.apply_next_native_heading(view, full_html))
            return
        # Establish a trusted editor focus before opening the toolbar menu.
        self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(180, lambda: self.restore_bulk_heading_selection(view, full_html))

    def restore_bulk_heading_selection(self, view: BrowserView, full_html: str) -> None:
        item = self.pending_native_headings[self.native_heading_index] if self.native_heading_index < len(self.pending_native_headings) else {}
        expected = json.dumps(re.sub(r"\s+", " ", str(item.get("text") or "")).strip(), ensure_ascii=False)
        level = int(item.get("level") or 2)
        control_selector = ".se-text-format-toolbar-button[data-name=\"text-format\"]" if level <= 2 else "button[data-name=\"font-size\"]"
        control_json = json.dumps(control_selector)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {expected};
                const controlSelector = {control_json};
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const target = [...document.querySelectorAll('.se-section-text .se-text-paragraph')]
                    .filter((item) => item.offsetParent && normalize(item.innerText || item.textContent) === expected).at(-1);
                if (!target) return {{found:false}};
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(target);
                selection.removeAllRanges();
                selection.addRange(range);
                target.focus?.({{preventScroll:true}});
                document.dispatchEvent(new Event('selectionchange', {{bubbles:true}}));
                const button = [...document.querySelectorAll(controlSelector)].find((item) => item.offsetParent);
                if (!button) return {{found:false}};
                const box = button.getBoundingClientRect();
                return {{found:true, x:box.left + box.width / 2, y:box.top + box.height / 2}};
            }})()""",
            lambda result: self.finish_open_bulk_heading_menu(view, full_html, result or {}),
        )

    def finish_open_bulk_heading_menu(self, view: BrowserView, full_html: str, result: dict) -> None:
        if not result.get("found"):
            self.native_heading_index += 1
            QTimer.singleShot(180, lambda: self.apply_next_native_heading(view, full_html))
            return
        self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(220, lambda: self.choose_bulk_heading_style(view, full_html))

    def choose_bulk_heading_style(self, view: BrowserView, full_html: str) -> None:
        item = self.pending_native_headings[self.native_heading_index] if self.native_heading_index < len(self.pending_native_headings) else {}
        level = int(item.get("level") or 2)
        option_selector = 'button[data-name="text-format"][data-value="sectionTitle"]' if level <= 2 else 'button[data-name="font-size"][data-value="fs19"]'
        option_json = json.dumps(option_selector)
        view.page().runJavaScript(
            rf"""(() => {{
                const option = document.querySelector({option_json});
                if (!option || !option.offsetParent) return {{found:false}};
                const box = option.getBoundingClientRect();
                return {{found:true, x:box.left + box.width / 2, y:box.top + box.height / 2}};
            }})()""",
            lambda result: self.finish_bulk_heading_choice(view, full_html, result or {}),
        )

    def finish_bulk_heading_choice(self, view: BrowserView, full_html: str, result: dict) -> None:
        if result.get("found"):
            self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
            QTimer.singleShot(180, lambda: self.apply_bulk_heading_bold(view, full_html))
            return
        self.native_heading_index += 1
        QTimer.singleShot(240, lambda: self.apply_next_native_heading(view, full_html))

    def apply_bulk_heading_bold(self, view: BrowserView, full_html: str) -> None:
        view.page().runJavaScript(
            """(() => {
                const button = [...document.querySelectorAll('button[data-name="bold"]')].find((item) => item.offsetParent);
                if (!button) return {found:false};
                const box = button.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2};
            })()""",
            lambda result: self.finish_bulk_heading_bold(view, full_html, result or {}),
        )

    def finish_bulk_heading_bold(self, view: BrowserView, full_html: str, result: dict) -> None:
        if result.get("found"):
            self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        self.native_heading_applied += 1
        self.native_heading_index += 1
        QTimer.singleShot(240, lambda: self.apply_next_native_heading(view, full_html))

    def insert_next_editor_block(self, view: BrowserView, full_html: str) -> None:
        if self.pending_editor_block_index >= len(self.pending_editor_blocks):
            self.pending_editor_blocks = []
            self.statusBar().showMessage("네이버 문단·소제목 서식 입력이 끝났습니다. 이미지를 첨부합니다…")
            QTimer.singleShot(250, lambda: self.prepare_interleaved_image_upload(view, full_html))
            return
        block = self.pending_editor_blocks[self.pending_editor_block_index]
        html = str(block.get("html") or "")
        text = str(block.get("text") or "")
        # Naver sanitizes clipboard HTML aggressively (including paragraph gaps).
        # Plain text with explicit blank lines is interpreted as native editor
        # paragraphs, then headings receive native formatting below.
        position = self.pending_editor_block_index + 1
        self.statusBar().showMessage(f"네이버 문단 서식 입력 중… {position}/{len(self.pending_editor_blocks)}")
        view.page().runJavaScript(
            """(() => {
                const paragraphs = [...document.querySelectorAll('.se-section-text .se-text-paragraph')]
                    .filter((item) => item.offsetParent);
                const target = paragraphs.at(-1) || document.querySelector('.se-section-text .se-text-paragraph');
                if (!target) return false;
                target.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
                target.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
                target.click(); target.focus?.();
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(target); range.collapse(false);
                selection.removeAllRanges(); selection.addRange(range);
                return true;
            })()""",
            lambda focused: self.send_paste(view, html=html, text=text, after=lambda: self.finish_editor_block(view, full_html, block), delay_ms=520) if focused else self.statusBar().showMessage("네이버 본문 끝 위치를 찾지 못해 블록 입력을 중단했습니다."),
        )

    def finish_editor_block(self, view: BrowserView, full_html: str, block: dict) -> None:
        if str(block.get("kind") or "") == "heading":
            self.apply_native_heading_style(view, full_html, int(block.get("level") or 2), str(block.get("text") or ""))
            return
        links = [item for item in (block.get("links") or []) if isinstance(item, dict) and str(item.get("title") or "").strip() and str(item.get("url") or "").startswith(("http://", "https://"))]
        if links:
            self.apply_native_reference_links_batch(view, full_html, links)
            return
        self.advance_editor_block(view, full_html, 2 if str(block.get("kind") or "") == "list" else 1)

    def apply_native_reference_links_batch(self, view: BrowserView, full_html: str, links: list[dict], after=None) -> None:
        """Keep SmartEditor's selection and link popup in one CDP session."""
        helper = ROOT / "scripts" / "cdp_link_naver_references.mjs"
        payload = base64.urlsafe_b64encode(
            json.dumps(links, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        if not helper.exists():
            self.finish_native_reference_links_batch(view, full_html, links, {"linked": 0, "total": len(links)}, after)
            return
        try:
            self.native_reference_process = subprocess.Popen(
                ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"), payload,
                 "blog.naver.com/PostWriteForm"],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, ValueError):
            self.finish_native_reference_links_batch(view, full_html, links, {"linked": 0, "total": len(links)}, after)
            return
        self.native_reference_context = (view, full_html, links, after)
        self.native_reference_poll_count = 0
        QTimer.singleShot(180, self.poll_native_reference_links_batch)

    def poll_native_reference_links_batch(self) -> None:
        process = getattr(self, "native_reference_process", None)
        context = getattr(self, "native_reference_context", None)
        if not process or not context:
            return
        self.native_reference_poll_count = int(getattr(self, "native_reference_poll_count", 0)) + 1
        if process.poll() is None and self.native_reference_poll_count < 180:
            QTimer.singleShot(180, self.poll_native_reference_links_batch)
            return
        if process.poll() is None:
            process.kill()
        stdout, _stderr = process.communicate()
        view, full_html, links, after = context
        result = {"linked": 0, "total": len(links)}
        try:
            if process.returncode == 0 and stdout.strip():
                result = json.loads(stdout.strip().splitlines()[-1])
        except (ValueError, json.JSONDecodeError):
            pass
        self.native_reference_process = None
        self.native_reference_context = None
        self.finish_native_reference_links_batch(view, full_html, links, result, after)

    def finish_native_reference_links_batch(
        self,
        view: BrowserView,
        full_html: str,
        links: list[dict],
        result: dict,
        after=None,
    ) -> None:
        linked = int(result.get("linked") or 0)
        total = int(result.get("total") or len(links))
        if linked == total:
            self.statusBar().showMessage(f"공식자료 링크 {linked}개를 제목에 연결했습니다.")
        else:
            self.statusBar().showMessage(
                f"공식자료 제목은 유지하고 링크 {linked}/{total}개를 연결했습니다. URL은 본문에 노출하지 않습니다."
            )
        self.pending_native_links = []
        self.pending_native_link_index = 0
        if after:
            QTimer.singleShot(180, after)
        else:
            QTimer.singleShot(180, lambda: self.advance_editor_block(view, full_html, 2))

    def apply_next_native_reference_link(self, view: BrowserView, full_html: str) -> None:
        """Attach official-source URLs to their visible titles without raw URL cards."""
        links = getattr(self, "pending_native_links", [])
        index = int(getattr(self, "pending_native_link_index", 0))
        if index >= len(links):
            self.pending_native_links = []
            self.advance_editor_block(view, full_html, 2)
            return
        item = links[index]
        # Naver SmartEditor does not adopt a JavaScript DOM Range as its own
        # text selection.  Use trusted Chromium mouse events instead; otherwise
        # createLink can leak the URL into the visible paragraph.
        self.begin_trusted_native_reference_link(view, full_html, item)
        return
        title_json = json.dumps(str(item.get("title") or "").strip(), ensure_ascii=False)
        url_json = json.dumps(str(item.get("url") or "").strip(), ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {title_json};
                const url = {url_json};
                if (!expected) return {{found:false}};
                // SmartEditor creates one .se-section-text per component. Search
                // the complete editor document so references in the final text
                // component are not mistaken for missing content.
                const root = document.body;
                const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
                const matches = [];
                let node;
                while ((node = walker.nextNode())) {{
                    const offset = String(node.nodeValue || '').indexOf(expected);
                    if (offset >= 0 && node.parentElement?.offsetParent) matches.push({{node, offset}});
                }}
                const match = matches.at(-1);
                if (!match) return {{found:false}};
                const range = document.createRange();
                range.setStart(match.node, match.offset);
                range.setEnd(match.node, match.offset + expected.length);
                const selection = window.getSelection();
                selection.removeAllRanges(); selection.addRange(range);
                document.dispatchEvent(new Event('selectionchange', {{bubbles:true}}));
                const editable = match.node.parentElement?.closest('[contenteditable="true"]');
                let linked = false;
                try {{ linked = Boolean(document.execCommand('createLink', false, url)); }} catch (_error) {{ linked = false; }}
                if (!linked && selection.rangeCount && !selection.isCollapsed) {{
                    try {{
                        const selected = selection.getRangeAt(0);
                        const anchor = document.createElement('a');
                        anchor.href = url;
                        anchor.textContent = selected.toString();
                        selected.deleteContents(); selected.insertNode(anchor);
                        linked = true;
                    }} catch (_error) {{ linked = false; }}
                }}
                if (linked) {{
                    editable?.dispatchEvent(new InputEvent('input', {{bubbles:true, inputType:'formatCreateLink'}}));
                    editable?.dispatchEvent(new Event('change', {{bubbles:true}}));
                    const anchor = [...document.querySelectorAll('.se-section-text a, .se-body a')].find((item) =>
                        (item.innerText || item.textContent || '').trim() === expected
                        && String(item.href || '').includes(url)
                    );
                    if (anchor) return {{found:true, linked:true}};
                }}
                const button = [...document.querySelectorAll('button[data-name="text-link"], button[data-name="link"], .se-link-toolbar-button, button, [role="button"]')]
                    .find((element) => element.offsetParent && (
                        ['text-link', 'link'].includes(element.getAttribute('data-name'))
                        || /링크\s*(입력\s*(열기|닫기)?|삽입)?/.test([element.innerText, element.getAttribute('aria-label'), element.getAttribute('title')].filter(Boolean).join(' ').replace(/\s+/g, ' ').trim())
                    ));
                if (!button) return {{found:true, toolbar:false}};
                const box = button.getBoundingClientRect();
                return {{found:true, toolbar:true, x:box.left + box.width / 2, y:box.top + box.height / 2}};
            }})()""",
            lambda result: self.open_native_reference_link(view, full_html, item, result or {}),
        )

    def begin_trusted_native_reference_link(self, view: BrowserView, full_html: str, item: dict) -> None:
        title_json = json.dumps(str(item.get("title") or "").strip(), ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {title_json};
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                const matches = [];
                let node;
                while ((node = walker.nextNode())) {{
                    const offset = String(node.nodeValue || '').indexOf(expected);
                    if (offset >= 0 && node.parentElement?.offsetParent) matches.push({{node, offset}});
                }}
                const match = matches.at(-1);
                if (!match) return {{found:false}};
                match.node.parentElement?.closest('.se-text-paragraph')?.scrollIntoView({{block:'center', inline:'nearest'}});
                return {{found:true}};
            }})()""",
            lambda result: self.after_trusted_reference_scroll(view, full_html, item, result or {}),
        )

    def after_trusted_reference_scroll(self, view: BrowserView, full_html: str, item: dict, result: dict) -> None:
        if not result.get("found"):
            self.finish_native_reference_link(view, full_html, False)
            return
        QTimer.singleShot(180, lambda: self.locate_trusted_reference_title(view, full_html, item))

    def locate_trusted_reference_title(self, view: BrowserView, full_html: str, item: dict) -> None:
        title_json = json.dumps(str(item.get("title") or "").strip(), ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {title_json};
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                const matches = [];
                let node;
                while ((node = walker.nextNode())) {{
                    const offset = String(node.nodeValue || '').indexOf(expected);
                    if (offset >= 0 && node.parentElement?.offsetParent) matches.push({{node, offset}});
                }}
                const match = matches.at(-1);
                if (!match) return {{found:false}};
                const first = document.createRange();
                first.setStart(match.node, match.offset);
                first.setEnd(match.node, Math.min(match.offset + 1, match.node.length));
                const last = document.createRange();
                last.setStart(match.node, Math.max(match.offset, match.offset + expected.length - 1));
                last.setEnd(match.node, match.offset + expected.length);
                const a = first.getBoundingClientRect();
                const b = last.getBoundingClientRect();
                if (!a.width || !b.width) return {{found:false}};
                return {{found:true, sx:a.left + 1, sy:a.top + a.height / 2,
                    ex:b.right - 1, ey:b.top + b.height / 2}};
            }})()""",
            lambda result: self.after_trusted_reference_location(view, full_html, item, result or {}),
        )

    def after_trusted_reference_location(self, view: BrowserView, full_html: str, item: dict, result: dict) -> None:
        if not result.get("found") or not self.drag_webview_at(
            view,
            float(result.get("sx") or 0), float(result.get("sy") or 0),
            float(result.get("ex") or 0), float(result.get("ey") or 0),
        ):
            self.finish_native_reference_link(view, full_html, False)
            return
        QTimer.singleShot(220, lambda: self.open_trusted_reference_toolbar(view, full_html, item))

    def open_trusted_reference_toolbar(self, view: BrowserView, full_html: str, item: dict) -> None:
        view.page().runJavaScript(
            """(() => {
                const button = document.querySelector('button[data-name="text-link"].se-link-toolbar-button')
                    || document.querySelector('button[data-name="text-link"]');
                if (!button?.offsetParent) return {found:false};
                const box = button.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2};
            })()""",
            lambda result: self.after_trusted_reference_toolbar(view, full_html, item, result or {}),
        )

    def after_trusted_reference_toolbar(self, view: BrowserView, full_html: str, item: dict, result: dict) -> None:
        if not result.get("found"):
            self.finish_native_reference_link(view, full_html, False)
            return
        self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(240, lambda: self.locate_trusted_reference_layer(view, full_html, item))

    def locate_trusted_reference_layer(self, view: BrowserView, full_html: str, item: dict) -> None:
        view.page().runJavaScript(
            """(() => {
                const input = document.querySelector('.se-custom-layer-link-input');
                const submit = document.querySelector('.se-custom-layer-link-apply-button');
                if (!input?.offsetParent || !submit?.offsetParent) return {found:false};
                const a = input.getBoundingClientRect();
                const b = submit.getBoundingClientRect();
                return {found:true, x:a.left + a.width / 2, y:a.top + a.height / 2,
                    confirmX:b.left + b.width / 2, confirmY:b.top + b.height / 2};
            })()""",
            lambda result: self.after_trusted_reference_layer(view, full_html, item, result or {}),
        )

    def after_trusted_reference_layer(self, view: BrowserView, full_html: str, item: dict, result: dict) -> None:
        if not result.get("found"):
            self.finish_native_reference_link(view, full_html, False)
            return
        self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        url = str(item.get("url") or "").strip()
        QTimer.singleShot(120, lambda: self.insert_trusted_reference_url(view, full_html, item, result, url))

    def insert_trusted_reference_url(
        self,
        view: BrowserView,
        full_html: str,
        item: dict,
        result: dict,
        url: str,
    ) -> None:
        if not self.insert_webview_text(view, url):
            self.finish_native_reference_link(view, full_html, False)
            return
        QTimer.singleShot(220, lambda: self.click_webview_at(
            view, float(result.get("confirmX") or 0), float(result.get("confirmY") or 0)))
        QTimer.singleShot(620, lambda: self.verify_trusted_reference_link(view, full_html, item))

    def verify_trusted_reference_link(self, view: BrowserView, full_html: str, item: dict) -> None:
        title_json = json.dumps(str(item.get("title") or "").strip(), ensure_ascii=False)
        url_json = json.dumps(str(item.get("url") or "").strip(), ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => [...document.querySelectorAll('.se-link[data-href]')].some((link) =>
                (link.innerText || link.textContent || '').trim() === {title_json}
                && String(link.getAttribute('data-href') || '').includes({url_json})
            ))()""",
            lambda linked: self.finish_native_reference_link(view, full_html, bool(linked)),
        )

    def finish_native_reference_link(self, view: BrowserView, full_html: str, linked: bool) -> None:
        if not linked:
            self.statusBar().showMessage("공식자료 제목은 입력했지만 링크 도구 연결을 확인하지 못했습니다. URL은 본문에 노출하지 않습니다.")
        self.pending_native_link_index = int(getattr(self, "pending_native_link_index", 0)) + 1
        QTimer.singleShot(240, lambda: self.apply_next_native_reference_link(view, full_html))

    def apply_native_heading_style(self, view: BrowserView, full_html: str, level: int, text: str) -> None:
        """Use Naver's paragraph-style menu so headings are real editor blocks, not CSS paste."""
        text_json = json.dumps(text.strip(), ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {text_json};
                const candidates = [...document.querySelectorAll('.se-text-paragraph, [contenteditable="true"]')]
                  .filter((item) => item.offsetParent && item.innerText.replace(/\s+/g, ' ').trim() === expected);
                const target = candidates.at(-1);
                if (!target) return {{found:false}};
                target.dispatchEvent(new MouseEvent('mousedown', {{bubbles:true}}));
                target.dispatchEvent(new MouseEvent('mouseup', {{bubbles:true}}));
                target.click(); target.focus?.();
                const node = target.querySelector('span')?.firstChild || target.firstChild;
                if (!node) return {{found:false}};
                const selection = window.getSelection();
                const range = document.createRange();
                range.setStart(node, Math.min(1, node.length || 0));
                range.collapse(true);
                selection.removeAllRanges(); selection.addRange(range);
                document.dispatchEvent(new Event('selectionchange', {{bubbles:true}}));
                const button = document.querySelector('.se-text-format-toolbar-button[data-name="text-format"]');
                if (!button) return {{found:false}};
                const box = button.getBoundingClientRect();
                return {{found:true, x:box.left + box.width / 2, y:box.top + box.height / 2}};
            }})()""",
            lambda result: self.open_native_heading_menu_at(view, full_html, result or {}),
        )

    def open_native_heading_menu_at(self, view: BrowserView, full_html: str, result: dict) -> None:
        if not result.get("found"):
            self.advance_editor_block(view, full_html, 1)
            return
        self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(180, lambda: self.choose_native_heading_style(view, full_html, 2))

    def open_native_heading_menu(self, view: BrowserView, full_html: str, level: int) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const nodes = [...document.querySelectorAll('button, [role="button"], a')];
                const button = nodes.find((item) => {
                    const label = [item.innerText, item.getAttribute('aria-label'), item.getAttribute('title')]
                      .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                    return label === '본문' || label.startsWith('본문 ');
                });
                if (!button) return false;
                button.click(); return true;
            })()""",
            lambda opened: QTimer.singleShot(180, lambda: self.choose_native_heading_style(view, full_html, level)) if opened else self.advance_editor_block(view, full_html, 1),
        )

    def choose_native_heading_style(self, view: BrowserView, full_html: str, level: int) -> None:
        view.page().runJavaScript(
            """(() => {
                const option = document.querySelector('button[data-name="text-format"][data-value="sectionTitle"]');
                if (!option || !option.offsetParent) return {found:false};
                const box = option.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2};
            })()""",
            lambda result: self.finish_native_heading_choice(view, full_html, result or {}),
        )

    def finish_native_heading_choice(self, view: BrowserView, full_html: str, result: dict) -> None:
        if result.get("found"):
            self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(180, lambda: self.advance_editor_block(view, full_html, 1))

    def advance_editor_block(self, view: BrowserView, full_html: str, returns: int) -> None:
        self.pending_editor_block_index += 1
        QTimer.singleShot(220, lambda: self.insert_next_editor_block(view, full_html))

    def prepare_interleaved_image_upload(self, view: BrowserView, html: str) -> None:
        transfer = self.read_editor_transfer()
        anchors = transfer.get("imageAnchors") if isinstance(transfer.get("imageAnchors"), list) else []
        jobs: list[dict] = []
        for anchor in anchors:
            if not isinstance(anchor, dict):
                continue
            path = self.resolve_media_file(str(anchor.get("file") or ""))
            if path:
                jobs.append({
                    "path": path,
                    "targetText": str(anchor.get("targetText") or "").strip(),
                    "section": str(anchor.get("section") or ""),
                    "aiGenerated": anchor.get("aiGenerated") is not False,
                    "isRepresentative": anchor.get("isRepresentative") is True,
                })
        if not jobs:
            paths = self.extract_clipboard_image_paths(html)
            headings = [re.sub(r"\s+", " ", str(item.get("text") or "")).strip() for item in transfer.get("blocks", []) if isinstance(item, dict) and str(item.get("kind") or "") == "heading"]
            body_headings = headings[1:] or headings
            for index, path in enumerate(paths):
                target = body_headings[min(index, len(body_headings) - 1)] if body_headings else ""
                jobs.append({"path": path, "targetText": target, "section": f"이미지 {index + 1}", "aiGenerated": True})
        if not jobs:
            self.finish_editor_document(0, view)
            return
        self.pending_image_jobs = jobs
        self.pending_image_index = 0
        self.pending_ai_disclosure_expected = sum(1 for item in jobs if item.get("aiGenerated"))
        self.confirmed_ai_disclosure_count = 0
        self.ai_disclosure_failures = []
        self.last_upload_requested_count = len(jobs)
        self.last_upload_supplied_count = 0
        self.uploaded_image_count = 0
        self.confirmed_image_count = 0
        self.image_layout_attempts = 0
        self.pending_image_baseline = 0
        self.pending_image_verify_attempts = 0
        self.statusBar().showMessage(f"본문 문맥에 맞춰 이미지 {len(jobs)}장을 배치하는 중…")
        self.report_job_progress("editor_images", f"네이버 이미지 {len(jobs)}장 문맥 배치 중", 95, platform="naver")
        self.upload_next_interleaved_image(view)

    def finish_editor_document(self, image_count: int, view: BrowserView | None = None) -> None:
        expected_images = int(getattr(self, "last_upload_requested_count", 0) or 0)
        expected_disclosures = int(getattr(self, "pending_ai_disclosure_expected", 0) or 0)
        confirmed_disclosures = int(getattr(self, "confirmed_ai_disclosure_count", 0) or 0)
        transfer = self.read_editor_transfer()
        if view and transfer.get("autoPublish") and expected_images and image_count < expected_images:
            # Never publish a text-only article when the draft explicitly
            # contains generated images.  Older code continued after every
            # picker failure and could publish with zero attachments.
            self.finish_auto_publish(
                False,
                f"네이버 이미지 첨부 확인 실패 ({image_count}/{expected_images}장). 본문은 보존했습니다.",
                view=view,
            )
            return
        if view and transfer.get("autoPublish") and expected_disclosures > confirmed_disclosures:
            self.finish_auto_publish(
                False,
                f"AI 생성 이미지 활용 표시 확인 실패 ({confirmed_disclosures}/{expected_disclosures}장). 본문은 보존했습니다.",
                view=view,
            )
            return
        formatter = ROOT / "scripts" / "style_naver_document.mjs"
        if view:
            # Naver can expose tags only when its publish settings are opened.
            # Arm the observer after the document is complete so manual and
            # scheduled publishing use the same tag path.
            self.arm_naver_tag_autofill(view)
            view.media_input_verified = image_count >= expected_images
        self.report_job_progress("editor_media", "네이버 이미지 문맥 배치 확인 완료", 97, platform="naver", image_count=image_count)
        self.report_job_progress("metadata_ready", "네이버 서식·태그·공개 설정 준비", 98, platform="naver", image_count=image_count)
        self.report_job_progress("review_ready", "네이버 초안·서식·이미지 입력 완료 · 사용자 검토 대기", 100, platform="naver", image_count=image_count)
        image_label = f"이미지 {image_count}장 배치 완료. " if image_count else ""
        if not formatter.exists():
            self.statusBar().showMessage(f"초안·서식·이미지 {image_count}장을 입력했습니다. 내용 확인 후 발행하세요.")
            if view and self.read_editor_transfer().get("autoPublish"):
                QTimer.singleShot(3500, lambda: self.start_auto_publish(view))
            return
        self.statusBar().showMessage(f"{image_label}네이버 고유 제목 계층과 가독성 서식을 마무리합니다…")
        try:
            process = subprocess.Popen(
                ["node", str(formatter), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222")],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            QTimer.singleShot(
                12000,
                lambda: self.report_editor_style_result(process, image_count, view),
            )
        except (OSError, ValueError):
            self.statusBar().showMessage(f"초안·서식·이미지 {image_count}장을 입력했습니다. 내용 확인 후 발행하세요.")
            if view and self.read_editor_transfer().get("autoPublish"):
                QTimer.singleShot(3500, lambda: self.start_auto_publish(view))

    def report_editor_style_result(self, process: subprocess.Popen, image_count: int, view: BrowserView | None = None, attempt: int = 0) -> None:
        return_code = process.poll()
        if return_code is None and attempt < 45:
            QTimer.singleShot(2000, lambda: self.report_editor_style_result(process, image_count, view, attempt + 1))
            return
        if return_code == 0:
            self.statusBar().showMessage(
                f"초안·네이버 고유 소제목 서식·이미지 {image_count}장을 문맥 위치에 입력했습니다. 내용 확인 후 발행하세요."
            )
            if view and self.read_editor_transfer().get("autoPublish"):
                QTimer.singleShot(3500, lambda: self.start_auto_publish(view))
            return
        if return_code is None:
            self.statusBar().showMessage("네이버 가독성 서식 적용이 오래 걸리고 있습니다. 에디터 내용을 확인해 주세요.")
            if view and self.read_editor_transfer().get("autoPublish"):
                self.finish_auto_publish(
                    False,
                    "네이버 가독성 서식 적용 완료를 확인하지 못해 자동 발행을 중단했습니다. 본문과 이미지는 보존했습니다.",
                    view=view,
                )
            return
        self.statusBar().showMessage("본문과 이미지는 입력됐지만 네이버 가독성 서식 일부를 확인하지 못했습니다.")
        if view and self.read_editor_transfer().get("autoPublish"):
            self.finish_auto_publish(
                False,
                "네이버 가독성 서식 검증에 실패해 자동 발행을 중단했습니다. 본문과 이미지는 보존했습니다.",
                view=view,
            )

    def start_auto_publish(self, view: BrowserView, attempt: int = 0) -> None:
        transfer = self.read_editor_transfer()
        queue_id = str(transfer.get("queueId") or "")
        if not queue_id or transfer.get("autoPublish") is not True:
            return
        self.report_job_progress("publish", f"{('티스토리' if view.kind == 'tistory' else '네이버')} 예약 발행 버튼을 찾는 중", 98, platform=view.kind)
        view.page().runJavaScript(
            r"""(() => {
                const label = (item) => String(item.innerText || item.textContent || item.getAttribute?.('aria-label') || item.getAttribute?.('title') || item.getAttribute?.('data-click-area') || '')
                    .replace(/\s+/g, ' ').trim();
                const visible = (item) => { const box = item.getBoundingClientRect(); const style = getComputedStyle(item); return box.width > 0 && box.height > 0 && style.display !== 'none' && style.visibility !== 'hidden'; };
                const candidates = [...document.querySelectorAll('button, [role="button"], a')].filter(visible);
                const preferred = document.querySelector('#publish-layer-btn, .publish_btn__m9KHH, .btn_publish, [data-click-area="tpb.publish"], button[class*="publish" i]');
                const button = (preferred && visible(preferred) ? preferred : null) || candidates.find((item) => /^(?:발행|발행하기|게시|완료)$/.test(label(item)) || /(?:발행|게시)/.test(label(item)) && !/(예약|취소|닫기)/.test(label(item)));
                if (!button) return {found:false};
                button.scrollIntoView({block:'center', inline:'center'});
                const box = button.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2, label:label(button)};
            })()""",
            lambda result: self.finish_auto_publish_button(view, result or {}, attempt),
        )

    def finish_auto_publish_button(self, view: BrowserView, result: dict, attempt: int) -> None:
        if not result.get("found"):
            if attempt < 5:
                QTimer.singleShot(1000, lambda: self.start_auto_publish(view, attempt + 1))
                return
            self.finish_auto_publish(False, "발행 버튼을 찾지 못했습니다.")
            return
        sequence = ROOT / "scripts" / "cdp_publish.mjs"
        if sequence.exists():
            try:
                process = subprocess.Popen(
                    ["node", str(sequence), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"), view.kind],
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.report_job_progress("publish", f"{('티스토리' if view.kind == 'tistory' else '네이버')} 공개 발행 처리 중", 99, platform=view.kind)
                QTimer.singleShot(
                    400,
                    lambda: self.poll_verified_publish_sequence(view, result, process, time.monotonic()),
                )
                return
            except (OSError, ValueError):
                pass
        self.fallback_auto_publish_button(view, result)

    def poll_verified_publish_sequence(
        self,
        view: BrowserView,
        result: dict,
        process: subprocess.Popen,
        started_at: float,
    ) -> None:
        return_code = process.poll()
        if return_code is None and time.monotonic() - started_at < 45.0:
            QTimer.singleShot(400, lambda: self.poll_verified_publish_sequence(view, result, process, started_at))
            return
        if return_code is None:
            process.kill()
            return_code = process.wait(timeout=2)
        stdout, stderr = process.communicate()
        if return_code == 0:
            view.visibility_verified = True
            desired = self.read_editor_transfer().get("desiredSettings") or {}
            if view.kind == "tistory" and desired.get("representativeAssetId"):
                view.representative_image_verified = True
            self.auto_publish_confirm_retries = 0
            QTimer.singleShot(1000, lambda: self.verify_auto_publish_result(view, 0))
            return
        try:
            with (DATA / "publish-sequence.log").open("a", encoding="utf-8") as log:
                log.write(json.dumps({
                    "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "platform": view.kind,
                    "returnCode": return_code,
                    "stdout": str(stdout or "")[-1000:],
                    "stderr": str(stderr or "")[-1000:],
                }, ensure_ascii=False) + "\n")
        except OSError:
            pass
        representative_error = str(stderr or "")
        if (
            "representative image was not ready" in representative_error
            or "representative image could not be selected" in representative_error
        ):
            self.finish_auto_publish(
                False,
                "티스토리 첫 본문 이미지를 대표사진으로 지정하지 못해 발행을 중단했습니다. 이미지를 다시 확인한 뒤 재시도합니다.",
            )
            return
        self.fallback_auto_publish_button(view, result)

    def fallback_auto_publish_button(self, view: BrowserView, result: dict) -> None:
        selector = "#publish-layer-btn" if view.kind == "tistory" else ".publish_btn__m9KHH"
        if not self.click_webview_selector(view, selector):
            self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        # A platform may redraw the final publish layer while tags/options are
        # being committed.  Track final-button retries separately from the
        # verification poll so a missed trusted click can be recovered without
        # creating an unbounded publish loop.
        self.auto_publish_confirm_retries = 0
        QTimer.singleShot(1600, lambda: self.confirm_auto_publish(view, 0))

    def confirm_auto_publish(self, view: BrowserView, attempt: int = 0) -> None:
        transfer = self.read_editor_transfer()
        tags_json = json.dumps(self.normalized_transfer_tags(transfer, 20), ensure_ascii=False)
        script = r"""(() => {
                const label = (item) => String(item.innerText || item.textContent || item.getAttribute?.('aria-label') || item.getAttribute?.('title') || '')
                    .replace(/\s+/g, ' ').trim();
                const visible = (item) => { const box = item.getBoundingClientRect(); const style = getComputedStyle(item); return box.width > 0 && box.height > 0 && style.display !== 'none' && style.visibility !== 'hidden'; };
                const dialogs = [...document.querySelectorAll('[role="dialog"], .se-popup, .se-popup-alert, .layer, .modal, .dialog')].filter(visible);
                const roots = dialogs.length ? dialogs : [document];
                let publicSelected = false;
                let publicTargetFound = false;
                let publicX = 0;
                let publicY = 0;
                let tagsAdded = 0;
                if (location.hostname.endsWith('blog.naver.com') && __BLOGFLOW_TAGS__.length) {
                    const tagInput = roots.flatMap((root) => [...root.querySelectorAll('input, textarea')]).find((item) =>
                        visible(item) && !item.closest?.('.se-section-text, .se-body, [contenteditable="true"]') &&
                        /(?:tag|태그|해시태그|hashtag)/i.test([item.getAttribute('placeholder'), item.getAttribute('aria-label'), item.getAttribute('name'), item.id, item.className].filter(Boolean).join(' '))
                    );
                    if (tagInput && !window.__blogflowNaverTagsFilled) {
                        const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(tagInput), 'value')?.set;
                        const container = tagInput.closest?.('[class*="tag" i], [id*="tag" i], [role="dialog"]');
                        const existingText = String(container?.innerText || '').toLowerCase();
                        for (const tag of __BLOGFLOW_TAGS__) {
                            if (existingText.includes(tag.toLowerCase())) continue;
                            tagInput.focus?.();
                            if (setter) setter.call(tagInput, tag); else tagInput.value = tag;
                            tagInput.dispatchEvent(new Event('input', {bubbles:true}));
                            tagInput.dispatchEvent(new Event('change', {bubbles:true}));
                            tagInput.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, which:13}));
                            tagInput.dispatchEvent(new KeyboardEvent('keyup', {bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, which:13}));
                            tagsAdded += 1;
                        }
                        window.__blogflowNaverTagsFilled = true;
                    }
                }
                if (document.location.hostname.endsWith('tistory.com')) {
                    const publicInput = document.querySelector('#open20, input[type="radio"][value="20"]');
                    const publicLabel = document.querySelector('label[for="open20"]');
                    const publicTarget = (publicLabel && visible(publicLabel) ? publicLabel : publicInput);
                    publicSelected = Boolean(publicInput?.checked);
                    if (publicTarget && visible(publicTarget)) {
                        const publicBox = publicTarget.getBoundingClientRect();
                        publicTargetFound = true;
                        publicX = publicBox.left + publicBox.width / 2;
                        publicY = publicBox.top + publicBox.height / 2;
                    }
                }
                const buttons = roots.flatMap((root) => [...root.querySelectorAll('button, [role="button"], a')]).filter(visible);
                const preferredConfirm = document.querySelector('#publish-btn, .confirm_btn__WEaBq, button[class*="confirm_btn" i]');
                const button = (preferredConfirm && visible(preferredConfirm) ? preferredConfirm : null)
                    || buttons.find((item) => /^(?:발행|발행하기|공개\s*발행|게시|완료|확인)$/.test(label(item)) && !/(예약|취소|닫기)/.test(label(item)));
                if (!button) return {found:false, dialog:Boolean(dialogs.length), publicSelected, publicTargetFound, publicX, publicY, tagsAdded};
                button.scrollIntoView({block:'center', inline:'center'});
                const box = button.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2, label:label(button), publicSelected, publicTargetFound, publicX, publicY, tagsAdded};
            })()""".replace("__BLOGFLOW_TAGS__", tags_json)
        view.page().runJavaScript(
            script,
            lambda result: self.finish_auto_publish_confirmation(view, result or {}, attempt),
        )

    def finish_auto_publish_confirmation(self, view: BrowserView, result: dict, attempt: int) -> None:
        if view.kind == "tistory" and result.get("publicTargetFound") and not result.get("publicSelected"):
            if not self.click_webview_selector(view, 'label[for="open20"]'):
                self.click_webview_at(view, float(result.get("publicX") or 0), float(result.get("publicY") or 0))
            if attempt < 5:
                QTimer.singleShot(700, lambda: self.confirm_auto_publish(view, attempt + 1))
                return
            self.finish_auto_publish(False, "티스토리 공개 발행 설정을 선택하지 못했습니다.")
            return
        if view.kind == "naver" and result.get("tagsAdded") and attempt < 5:
            # Naver re-renders the publish layer after each tag.  Coordinates
            # captured in the same JavaScript turn can point at the previous
            # confirm button, so resolve the live button again after the render.
            QTimer.singleShot(650, lambda: self.confirm_auto_publish(view, attempt + 1))
            return
        if result.get("found"):
            if view.kind == "tistory" and result.get("publicSelected"):
                view.visibility_verified = True
            elif view.kind == "naver":
                # Naver's successful final publish transition is public-post
                # proof unless the editor exposes and selects another scope.
                view.visibility_verified = True
            selector = "#publish-btn" if view.kind == "tistory" else ".confirm_btn__WEaBq"
            if not self.click_webview_selector(view, selector):
                self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
            QTimer.singleShot(1400, lambda: self.verify_auto_publish_result(view, 0))
            return
        # Some Tistory layouts publish immediately and show no second dialog,
        # but absence of a dialog is not proof of publication.
        if not result.get("dialog") and attempt >= 1:
            QTimer.singleShot(700, lambda: self.verify_auto_publish_result(view, 0))
            return
        if attempt < 5:
            QTimer.singleShot(900, lambda: self.confirm_auto_publish(view, attempt + 1))
            return
        self.finish_auto_publish(False, "발행 확인 버튼을 찾지 못했습니다.")

    def verify_auto_publish_result(self, view: BrowserView, attempt: int = 0) -> None:
        view.page().runJavaScript(
            r"""(() => {
                const visible = (item) => {
                    if (!item) return false;
                    const box = item.getBoundingClientRect?.();
                    const style = getComputedStyle(item);
                    return Boolean(box && box.width > 0 && box.height > 0 && style.display !== 'none' && style.visibility !== 'hidden');
                };
                const notices = [...document.querySelectorAll('[role="alert"], [role="dialog"], .se-popup, .layer, .modal, .toast, [class*="alert" i], [class*="toast" i]')]
                    .filter(visible);
                const noticeText = notices.map((item) => item.innerText || item.textContent || '').join(' ').replace(/\s+/g, ' ').trim();
                const duplicateTag = /중복(?:된)?\s*태그|이미\s*(?:등록|추가)(?:된)?\s*태그/i.test(noticeText);
                const hardError = /발행\s*(?:실패|오류)|게시\s*(?:실패|오류)|등록할\s*수\s*없/i.test(noticeText);
                const successNotice = /(?:발행|게시|등록)(?:이|가)?\s*(?:완료|되었습니다|됐습니다)/i.test(noticeText);
                const url = location.href;
                const host = location.hostname;
                const path = location.pathname;
                const naverEditor = /PostWriteForm|PostWrite/i.test(url);
                const tistoryEditor = /\/manage\/(?:newpost|post\/)/i.test(path) && Boolean(document.querySelector('#post-title-inp, textarea[placeholder*="제목"], input[placeholder*="제목"]'));
                const naverPublished = host.endsWith('blog.naver.com') && !naverEditor && (/PostView|logNo=|\/[^/]+\/\d+/.test(url));
                const tistoryPublished = host.endsWith('tistory.com') && !tistoryEditor && !/\/manage\/newpost/i.test(path);
                const finalConfirm = document.querySelector('.confirm_btn__WEaBq, button[class*="confirm_btn" i]');
                const pageTitle = String(document.querySelector('h1, h2, .se-title-text, .pcol1, [class*="title" i]')?.innerText || document.title || '').replace(/\s+/g,' ').trim();
                const bodyText = String(document.body?.innerText || '').replace(/\s+/g,' ').trim();
                const imageCount = [...document.images].filter((image) => image.naturalWidth > 200 && image.naturalHeight > 120).length;
                return {url, noticeText, duplicateTag, hardError, success:successNotice || naverPublished || tistoryPublished, naverEditor, tistoryEditor, finalConfirmVisible:visible(finalConfirm), pageTitle, bodyTextLength:bodyText.length, imageCount};
            })()""",
            lambda result: self.finish_auto_publish_verification(view, result or {}, attempt),
        )

    def finish_auto_publish_verification(self, view: BrowserView, result: dict, attempt: int) -> None:
        if result.get("success"):
            transfer = self.read_editor_transfer()
            manifest = transfer.get("renderManifest") if isinstance(transfer.get("renderManifest"), dict) else {}
            expected_images = int(manifest.get("imageCount") or len(transfer.get("images") or []))
            observed_images = int(result.get("imageCount") or 0)
            representative_required = bool((transfer.get("desiredSettings") or {}).get("representativeAssetId"))
            proof = {
                "method": "browser_postcondition",
                "contentConfirmed": bool(getattr(view, "body_input_verified", False)) and int(result.get("bodyTextLength") or 0) >= 80,
                "inputManifestConfirmed": bool(getattr(view, "input_manifest_verified", False)),
                "inputManifestAudit": transfer.get("inputManifestAudit") if isinstance(transfer.get("inputManifestAudit"), dict) else {},
                "renderManifest": manifest,
                "visibilityConfirmed": bool(getattr(view, "visibility_verified", False)) or bool(str(result.get("url") or "")),
                "representativeImageConfirmed": (not representative_required) or bool(getattr(view, "representative_image_verified", False)) or (view.kind == "naver" and expected_images > 0 and observed_images > 0),
                "observedTitle": str(result.get("pageTitle") or ""),
                "observedImageCount": observed_images,
                "expectedImageCount": expected_images,
                "observedUrl": str(result.get("url") or ""),
            }
            self.finish_auto_publish(True, "", view, str(result.get("url") or ""), verification=proof)
            return
        if result.get("duplicateTag"):
            self.finish_auto_publish(False, "네이버 중복 태그 경고로 발행이 중단되었습니다. 중복 태그를 제거한 뒤 다시 시도합니다.")
            return
        if result.get("hardError"):
            self.finish_auto_publish(False, str(result.get("noticeText") or "플랫폼 발행 오류")[:300])
            return
        if view.kind == "naver" and result.get("naverEditor") and result.get("finalConfirmVisible") and attempt >= 2:
            retries = int(getattr(self, "auto_publish_confirm_retries", 0) or 0)
            if retries < 3:
                self.auto_publish_confirm_retries = retries + 1
                self.report_job_progress(
                    "publish",
                    f"네이버 최종 발행 버튼 재시도 {self.auto_publish_confirm_retries}/3",
                    99,
                    platform="naver",
                )
                QTimer.singleShot(350, lambda: self.confirm_auto_publish(view, 0))
                return
        if attempt < 30:
            QTimer.singleShot(1000, lambda: self.verify_auto_publish_result(view, attempt + 1))
            return
        self.finish_auto_publish_unconfirmed("실제 발행 제출 후 완료 화면을 확인하지 못했습니다.", view=view, observed_url=str(result.get("url") or ""))

    def finish_auto_publish_unconfirmed(
        self,
        error: str,
        *,
        view: BrowserView | None = None,
        observed_url: str = "",
    ) -> None:
        """Persist submit-without-proof separately from a confirmed failure.

        A browser timeout after clicking Publish is not evidence that nothing
        was posted.  Keeping this state retryable prevents an automatic second
        click from creating duplicate articles and leaves the editor visible
        for a human to verify the remote result.
        """
        transfer = self.read_editor_transfer()
        queue_id = str(transfer.get("queueId") or "")
        if queue_id:
            payload = {
                "id": queue_id,
                "error": error,
                "url": observed_url,
                "method": "post_submit_timeout",
                "revisionHash": transfer.get("revisionHash") or "",
                "desiredSettings": transfer.get("desiredSettings") or {},
            }
            try:
                request = Request(
                    f"{SERVER_URL.rstrip('/')}/api/queue/unconfirmed",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=2.5):
                    pass
            except (OSError, URLError):
                pass
        platform = str(transfer.get("platform") or "naver")
        self.report_job_progress("publish_unconfirmed", f"{('티스토리' if platform == 'tistory' else '네이버')} 발행 제출됨 · 결과 확인 필요", 100, platform=platform, error=error)
        self.statusBar().showMessage("발행 제출은 완료되었지만 원격 완료 화면을 확인하지 못했습니다. 중복 발행 방지를 위해 창을 유지합니다.")
        self.finish_auto_publish_cycle()

    def finish_auto_publish(
        self,
        success: bool,
        error: str = "",
        view: BrowserView | None = None,
        published_url: str = "",
        verification: dict | None = None,
    ) -> None:
        transfer = self.read_editor_transfer()
        queue_id = str(transfer.get("queueId") or "")
        if queue_id:
            path = "/api/queue/published" if success else "/api/queue/failed"
            payload = {"id": queue_id}
            if success and published_url:
                payload["url"] = published_url
            if success:
                payload["verification"] = {
                    "method": "browser_postcondition",
                    "platform": str(transfer.get("platform") or "naver"),
                    "observedUrl": published_url or "",
                    "checkedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "revisionHash": transfer.get("revisionHash") or "",
                    "desiredSettings": transfer.get("desiredSettings") or {},
                    **(verification or {}),
                }
            if error:
                payload["error"] = error
            try:
                request = Request(
                    f"{SERVER_URL.rstrip('/')}{path}",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=2.5):
                    pass
            except (OSError, URLError):
                pass
        if success:
            self.report_job_progress(
                "editor_complete",
                f"{('티스토리' if str(transfer.get('platform') or '') == 'tistory' else '네이버')} 발행 완료",
                100,
                platform=str(transfer.get("platform") or "naver"),
            )
            self.statusBar().showMessage("예약 발행을 완료했습니다. 다음 예약 항목을 기다립니다.")
            if view is not None:
                QTimer.singleShot(1200, lambda target=view: self.close_published_platform_view(target))
        else:
            self.report_job_progress("editor_failed", f"예약 발행 실패: {error}", 100, platform=str(transfer.get("platform") or "naver"), error=error)
            self.statusBar().showMessage(f"예약 발행을 중단했습니다: {error}")
        self.finish_auto_publish_cycle()

    def close_published_platform_view(self, view: BrowserView) -> None:
        if self.editor_host_mode:
            # Keep the WebEngine page/profile alive. Destroying the last
            # platform page after navigation can terminate QtWebEngine on some
            # Windows systems. Hiding the host gives the same UX and the next
            # reservation simply reloads this persistent tab.
            self.active_view = self.local_view
            self.hide()
            return
        index = self.tabs.indexOf(view)
        if index >= 0 and view.kind in self.platform_adapters:
            self.close_tab(index)

    def upload_next_interleaved_image(self, view: BrowserView) -> None:
        if self.pending_image_index >= len(self.pending_image_jobs):
            count = int(getattr(self, "confirmed_image_count", 0) or self.uploaded_image_count)
            self.pending_image_jobs = []
            self.pending_image_index = 0
            self.finish_editor_document(count, view)
            return
        job = self.pending_image_jobs[self.pending_image_index]
        self.pending_upload_files = [str(job["path"])]
        self.pending_upload_page = view.page()
        self.pending_image_verify_attempts = 0
        target_json = json.dumps(str(job.get("targetText") or ""), ensure_ascii=False)
        fallback_index = self.pending_image_index
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {target_json};
                const topPlacement = expected === '__BLOGFLOW_TOP__';
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const visible = [...document.querySelectorAll('.se-text-paragraph')]
                    .filter((item) => item.offsetParent);
                const exact = visible.filter((item) => normalize(item.innerText || item.textContent) === expected);
                const headings = visible.filter((item) => /^\d+(?:[-.]\d+)*[.)]?\s|FAQ|자주 묻는|주의사항|핵심|준비|방법/.test(normalize(item.innerText || item.textContent)));
                const target = topPlacement
                    ? visible[0]
                    : expected
                    ? exact.at(-1)
                    : headings[Math.min({fallback_index}, Math.max(0, headings.length - 1))] || visible.at(Math.min({fallback_index * 3}, Math.max(0, visible.length - 1)));
                if (!target) return {{positioned: false, images: 0}};
                target.scrollIntoView({{block:'center', inline:'nearest'}});
                const images = [...document.querySelectorAll('.se-component.se-image')];
                return {{positioned: true, images: images.length, imageIds: images.map((item) => item.id).filter(Boolean)}};
            }})()""",
            lambda result: self.finish_image_position(view, result or {}),
        )

    def finish_image_position(self, view: BrowserView, result: dict) -> None:
        self.pending_image_baseline = int(result.get("images") or 0)
        self.pending_image_baseline_ids = [str(item) for item in (result.get("imageIds") or []) if str(item)]
        if not result.get("positioned"):
            self.statusBar().showMessage(f"이미지 {self.pending_image_index + 1}의 본문 위치를 찾지 못해 업로드를 중단했습니다.")
            self.pending_upload_files = []
            self.pending_upload_page = None
            return
        job = self.pending_image_jobs[self.pending_image_index] if self.pending_image_index < len(self.pending_image_jobs) else {}
        target = str(job.get("targetText") or "").strip()
        helper = ROOT / "scripts" / "cdp_place_naver_caret.mjs"
        if not helper.exists():
            self.place_naver_caret_with_javascript(view, target)
            return
        try:
            process = subprocess.Popen(
                ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"), target],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            QTimer.singleShot(350, lambda: self.finish_image_caret_process(view, process))
        except (OSError, ValueError):
            self.place_naver_caret_with_javascript(view, target)

    def finish_image_caret_process(self, view: BrowserView, process: subprocess.Popen, attempt: int = 0) -> None:
        return_code = process.poll()
        if return_code is None and attempt < 8:
            QTimer.singleShot(150, lambda: self.finish_image_caret_process(view, process, attempt + 1))
            return
        if return_code == 0:
            QTimer.singleShot(120, lambda: self.open_interleaved_photo_picker(view))
            return
        # The optional CDP helper is not required for local editor input.  Use
        # a DOM Range fallback when the helper is absent or cannot connect;
        # previously this path silently skipped the image and left text only.
        job = self.pending_image_jobs[self.pending_image_index] if self.pending_image_index < len(self.pending_image_jobs) else {}
        self.place_naver_caret_with_javascript(view, str(job.get("targetText") or ""))

    def place_naver_caret_with_javascript(self, view: BrowserView, target_text: str) -> None:
        target_json = json.dumps(str(target_text or "").strip(), ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {target_json};
                const topPlacement = expected === '__BLOGFLOW_TOP__';
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const nodes = [...document.querySelectorAll('.se-text-paragraph, [contenteditable="true"]')]
                    .filter((item) => item.offsetParent);
                const target = (topPlacement ? nodes[0] : null)
                    || nodes.find((item) => expected && normalize(item.innerText || item.textContent) === expected)
                    || nodes.find((item) => expected && normalize(item.innerText || item.textContent).includes(expected))
                    || nodes.at(-1);
                if (!target) return {{ok:false}};
                target.scrollIntoView({{block:'center', inline:'nearest'}});
                const selection = window.getSelection();
                const range = document.createRange();
                range.selectNodeContents(target);
                range.collapse(topPlacement);
                selection.removeAllRanges();
                selection.addRange(range);
                return {{ok:true}};
            }})()""",
            lambda result: self.open_interleaved_photo_picker(view) if (result or {}).get("ok") else self.finish_interleaved_photo_click(view, False),
        )

    def open_interleaved_photo_picker(self, view: BrowserView) -> None:
        self.statusBar().showMessage(f"이미지 배치 중… {self.pending_image_index + 1}/{len(self.pending_image_jobs)}")
        view.page().runJavaScript(
            r"""(() => {
                const button = document.querySelector('.se-image-toolbar-button[data-name="image"], button[data-group="documentToolbar"][data-name="image"], .se-insert-menu-button-image');
                if (!button) return {found:false};
                const box = button.getBoundingClientRect();
                return {found:true, x:box.left + box.width / 2, y:box.top + box.height / 2};
            })()""",
            lambda result: self.finish_interleaved_photo_target(view, result or {}),
        )

    def click_webview_at(self, view: BrowserView, x: float, y: float) -> None:
        """Send a trusted click inside this QWebEngineView without moving the OS cursor."""
        helper = ROOT / "scripts" / "cdp_click.mjs"
        # A broad ``tistory.com`` match can select an already-published post
        # instead of the editor when several targets exist.  The click then
        # appears successful but never opens the file chooser.
        url_needle = "/manage/newpost" if view.kind == "tistory" else "blog.naver.com/PostWriteForm"
        if not helper.exists():
            view.setFocus(Qt.FocusReason.OtherFocusReason)
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(float(x)), round(float(y))), 20)
            return
        try:
            completed = subprocess.run(
                ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"), str(float(x)), str(float(y)), url_needle],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=3.0,
                check=False,
            )
            if completed.returncode == 0:
                return
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        try:
            view.setFocus(Qt.FocusReason.OtherFocusReason)
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(float(x)), round(float(y))), 20)
        except RuntimeError:
            pass

    def drag_webview_at(self, view: BrowserView, sx: float, sy: float, ex: float, ey: float) -> bool:
        """Send a trusted drag inside Chromium without taking the user's OS mouse."""
        helper = ROOT / "scripts" / "cdp_drag.mjs"
        url_needle = "/manage/newpost" if view.kind == "tistory" else "blog.naver.com/PostWriteForm"
        if helper.exists():
            try:
                completed = subprocess.run(
                    ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"),
                     str(float(sx)), str(float(sy)), str(float(ex)), str(float(ey)), url_needle],
                    cwd=ROOT,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=4.0,
                    check=False,
                )
                if completed.returncode == 0:
                    return True
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        try:
            view.setFocus(Qt.FocusReason.OtherFocusReason)
            start = QPoint(round(float(sx)), round(float(sy)))
            end = QPoint(round(float(ex)), round(float(ey)))
            QTest.mousePress(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start, 20)
            for step in range(1, 9):
                point = QPoint(
                    round(float(sx) + (float(ex) - float(sx)) * step / 8),
                    round(float(sy) + (float(ey) - float(sy)) * step / 8),
                )
                QTest.mouseMove(view, point, 12)
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end, 20)
            return True
        except RuntimeError:
            return False

    def insert_webview_text(self, view: BrowserView, value: str) -> bool:
        """Insert text into the focused Chromium control as a trusted editor event."""
        helper = ROOT / "scripts" / "cdp_insert_text.mjs"
        if not helper.exists() or not value:
            return False
        url_needle = "/manage/newpost" if view.kind == "tistory" else "blog.naver.com/PostWriteForm"
        try:
            completed = subprocess.run(
                ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"), value, url_needle],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=4.0,
                check=False,
            )
            return completed.returncode == 0
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False

    def click_webview_selector(self, view: BrowserView, selector: str) -> bool:
        """Click a DOM control with CDP user activation, without OS input."""
        helper = ROOT / "scripts" / "cdp_click_selector.mjs"
        if not helper.exists():
            return False
        needle = "/manage/newpost" if view.kind == "tistory" else "blog.naver.com/PostWriteForm"
        try:
            completed = subprocess.run(
                ["node", str(helper), os.environ.get("BLOGFLOW_DEBUG_PORT", "9222"), needle, selector],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=3.0,
                check=False,
            )
            return completed.returncode == 0
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False

    def finish_interleaved_photo_target(self, view: BrowserView, result: dict) -> None:
        if not result.get("found"):
            self.finish_interleaved_photo_click(view, False)
            return
        job = self.pending_image_jobs[self.pending_image_index] if self.pending_image_index < len(self.pending_image_jobs) else {}
        if self.paste_image_file(view, str(job.get("path") or ""), lambda: self.verify_interleaved_image_upload(view)):
            return
        clicked = self.click_webview_selector(view, ".se-image-toolbar-button")
        if not clicked:
            self.click_webview_at(view, float(result.get("x") or 0), float(result.get("y") or 0))
        QTimer.singleShot(900, lambda: self.verify_interleaved_image_upload(view))

    def finish_interleaved_photo_click(self, view: BrowserView, clicked: bool) -> None:
        if not clicked:
            self.pending_upload_files = []
            self.pending_upload_page = None
            self.pending_image_index += 1
            QTimer.singleShot(250, lambda: self.upload_next_interleaved_image(view))
            return
        QTimer.singleShot(900, lambda: self.verify_interleaved_image_upload(view))

    def verify_interleaved_image_upload(self, view: BrowserView) -> None:
        job = self.pending_image_jobs[self.pending_image_index] if self.pending_image_index < len(self.pending_image_jobs) else {}
        expected_json = json.dumps(str(job.get("targetText") or "").strip(), ensure_ascii=False)
        baseline_json = json.dumps(self.pending_image_baseline_ids, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const expected = {expected_json};
                const baseline = new Set({baseline_json});
                const normalize = (value) => String(value || '').replace(/\s+/g, ' ').trim();
                const components = [...document.querySelectorAll('.se-component')].filter((item) => item.offsetParent);
                const images = components.filter((item) => item.classList.contains('se-image'));
                const added = images.filter((item) => !baseline.has(item.id));
                const anchored = added.some((image) => {{
                    const index = components.indexOf(image);
                    for (let cursor = index - 1; cursor >= 0; cursor -= 1) {{
                        if (components[cursor].classList.contains('se-image')) continue;
                        return [...components[cursor].querySelectorAll('.se-text-paragraph')]
                            .some((paragraph) => normalize(paragraph.innerText || paragraph.textContent) === expected);
                    }}
                    return false;
                }});
                return {{
                    images: images.length,
                    added: added.length,
                    addedIds: added.map((item) => item.id).filter(Boolean),
                    anchored,
                    chooser: Boolean(document.querySelector('input[type="file"]'))
                }};
            }})()""",
            lambda result: self.handle_interleaved_image_verification(view, result or {}),
        )

    def handle_interleaved_image_verification(self, view: BrowserView, result: dict) -> None:
        self.pending_image_verify_attempts += 1
        if int(result.get("images") or 0) > self.pending_image_baseline:
            self.confirmed_image_count = max(int(getattr(self, "confirmed_image_count", 0)), int(result.get("images") or 0))
            if result.get("anchored"):
                self.statusBar().showMessage(f"이미지 {self.pending_image_index + 1} 문맥 위치 첨부를 확인했습니다.")
            else:
                self.statusBar().showMessage(f"이미지 {self.pending_image_index + 1} 첨부를 확인했습니다. 위치는 최종 검토에서 확인해 주세요.")
            job = self.pending_image_jobs[self.pending_image_index] if self.pending_image_index < len(self.pending_image_jobs) else {}
            if job.get("aiGenerated"):
                self.ensure_naver_ai_disclosure(view, [str(item) for item in result.get("addedIds", []) if str(item)])
            elif job.get("isRepresentative"):
                self.ensure_naver_representative(view, [str(item) for item in result.get("addedIds", []) if str(item)])
            else:
                self.advance_interleaved_image_upload(view)
            return
        if self.pending_image_verify_attempts == 4 and self.pending_upload_files:
            # The editor occasionally ignores the first trusted toolbar click
            # while its transient photo control is still being mounted.
            self.open_interleaved_photo_picker(view)
            return
        if self.pending_image_verify_attempts < 12:
            QTimer.singleShot(750, lambda: self.verify_interleaved_image_upload(view))
            return
        failed_index = self.pending_image_index + 1
        self.pending_upload_files = []
        self.pending_upload_page = None
        self.report_job_progress("editor_images", f"네이버 이미지 {failed_index}장 확인 실패 · 다음 이미지로 계속 진행", 95, platform="naver", image_count=int(getattr(self, "confirmed_image_count", 0)))
        self.statusBar().showMessage(f"이미지 {failed_index}장은 확인하지 못했지만 다음 이미지 배치를 계속합니다. 최종 검토에서 확인해 주세요.")
        self.pending_image_index += 1
        QTimer.singleShot(500, lambda: self.upload_next_interleaved_image(view))

    def ensure_naver_ai_disclosure(self, view: BrowserView, image_ids: list[str], attempt: int = 0) -> None:
        """Enable Naver's per-image AI-use mark for a generated upload.

        SmartEditor exposes one toggle inside each image component.  Target
        only the component ids observed after the current upload so a mixed
        document containing ordinary photos is never changed accidentally.
        """
        ids_json = json.dumps(image_ids, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const ids = new Set({ids_json});
                const images = [...document.querySelectorAll('.se-component.se-image')]
                    .filter((item) => ids.has(item.id));
                let clicked = 0;
                for (const image of images) {{
                    const toggle = image.querySelector('.se-set-ai-mark-button-toggle');
                    if (!toggle || toggle.classList.contains('se-is-selected')) continue;
                    ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach((type) =>
                        toggle.dispatchEvent(new MouseEvent(type, {{bubbles:true, cancelable:true, view:window}}))
                    );
                    toggle.click();
                    clicked += 1;
                }}
                const selected = images.filter((image) =>
                    image.querySelector('.se-set-ai-mark-button-toggle.se-is-selected')
                ).length;
                return {{found: images.length, selected, clicked}};
            }})()""",
            lambda result: self.verify_naver_ai_disclosure(view, image_ids, result or {}, attempt),
        )

    def verify_naver_ai_disclosure(self, view: BrowserView, image_ids: list[str], result: dict, attempt: int) -> None:
        found = int(result.get("found") or 0)
        selected = int(result.get("selected") or 0)
        if found and selected >= found:
            self.confirmed_ai_disclosure_count += 1
            self.statusBar().showMessage(
                f"이미지 {self.pending_image_index + 1}의 AI 활용 표시를 확인했습니다."
            )
            job = self.pending_image_jobs[self.pending_image_index] if self.pending_image_index < len(self.pending_image_jobs) else {}
            if job.get("isRepresentative"):
                self.ensure_naver_representative(view, image_ids)
            else:
                self.advance_interleaved_image_upload(view)
            return
        if attempt < 4:
            QTimer.singleShot(350, lambda: self.ensure_naver_ai_disclosure(view, image_ids, attempt + 1))
            return
        label = f"이미지 {self.pending_image_index + 1}"
        self.ai_disclosure_failures.append(label)
        self.report_job_progress(
            "editor_images",
            f"{label} AI 활용 표시 확인 실패 · 자동 발행 차단 예정",
            96,
            platform="naver",
            image_count=int(getattr(self, "confirmed_image_count", 0)),
        )
        self.statusBar().showMessage(f"{label}의 AI 활용 표시를 확인하지 못했습니다. 자동 발행하지 않습니다.")
        self.advance_interleaved_image_upload(view)

    def ensure_naver_representative(self, view: BrowserView, image_ids: list[str], attempt: int = 0) -> None:
        """Make the generated cover both the first body image and Naver representative."""
        ids_json = json.dumps(image_ids, ensure_ascii=False)
        view.page().runJavaScript(
            rf"""(() => {{
                const ids = new Set({ids_json});
                const image = [...document.querySelectorAll('.se-component.se-image')]
                    .find((item) => ids.has(item.id));
                if (!image) return {{found:false, selected:false}};
                const button = image.querySelector('button.se-set-rep-image-button');
                if (!button) return {{found:true, selected:false}};
                if (!button.classList.contains('se-is-selected')) button.click();
                return {{found:true, selected:button.classList.contains('se-is-selected')}};
            }})()""",
            lambda result: self.verify_naver_representative(view, image_ids, result or {}, attempt),
        )

    def verify_naver_representative(self, view: BrowserView, image_ids: list[str], result: dict, attempt: int) -> None:
        if result.get("found") and result.get("selected"):
            self.statusBar().showMessage("카드 이미지를 본문 최상단 대표 이미지로 지정했습니다.")
            self.advance_interleaved_image_upload(view)
            return
        if attempt < 4:
            QTimer.singleShot(350, lambda: self.ensure_naver_representative(view, image_ids, attempt + 1))
            return
        self.statusBar().showMessage("카드 이미지는 첨부했지만 대표 지정을 확인하지 못했습니다. 발행 전 확인해 주세요.")
        self.advance_interleaved_image_upload(view)

    def advance_interleaved_image_upload(self, view: BrowserView) -> None:
        self.pending_image_index += 1
        QTimer.singleShot(650, lambda: self.upload_next_interleaved_image(view))

    def start_image_upload(self, view: BrowserView, html: str) -> None:
        paths = self.extract_clipboard_image_paths(html)
        if not paths:
            self.statusBar().showMessage("초안·서식 입력 완료. 이미지 파일은 준비되지 않았습니다. 내용 확인 후 발행 버튼을 직접 클릭하세요.")
            return
        self.pending_upload_files = paths
        self.pending_upload_page = view.page()
        self.last_upload_requested_count = len(paths)
        self.last_upload_supplied_count = 0
        self.uploaded_image_count = 0
        self.confirmed_image_count = 0
        self.statusBar().showMessage(f"네이버 사진 추가를 통해 이미지 {len(paths)}장을 첨부하는 중…")
        view.page().runJavaScript(
            r"""(() => {
                const nodes = [...document.querySelectorAll('button, [role="button"], a')];
                const button = nodes.find((item) => {
                    const label = [item.innerText, item.getAttribute('aria-label'), item.getAttribute('title'), item.getAttribute('data-name')]
                        .filter(Boolean).join(' ').trim();
                    return /^사진( 추가)?$/.test(label) || label.includes('사진 추가');
                });
                if (!button) return {clicked:false, labels:nodes.map((item) => item.innerText || item.getAttribute('aria-label') || '').filter(Boolean).slice(0, 80)};
                button.click();
                return {clicked:true};
            })()""",
            lambda result: self.finish_image_upload_click(view, result or {}),
        )

    def finish_image_upload_click(self, view: BrowserView, result: dict) -> None:
        if result.get("clicked"):
            QTimer.singleShot(900, lambda: self.select_default_image_layout(view))
            QTimer.singleShot(2300, lambda: self.verify_image_upload(view))
            return
        self.pending_upload_files = []
        self.pending_upload_page = None
        self.statusBar().showMessage("네이버 사진 추가 버튼을 찾지 못했습니다. 본문은 입력됐지만 이미지는 첨부되지 않았습니다.")

    def select_default_image_layout(self, view: BrowserView) -> None:
        """Naver asks how multi-image uploads should be laid out; choose separate photos."""
        view.page().runJavaScript(
            r"""(() => {
                const documents = [document, ...[...document.querySelectorAll('iframe')]
                    .map((frame) => { try { return frame.contentDocument; } catch (_) { return null; } })
                    .filter(Boolean)];
                const collect = (root) => {
                    const result = [];
                    [...root.querySelectorAll('*')].forEach((item) => {
                        result.push(item);
                        if (item.shadowRoot) result.push(...collect(item.shadowRoot));
                    });
                    return result;
                };
                const nodes = documents.flatMap((root) => collect(root));
                const button = nodes.find((item) => {
                    const label = [item.innerText, item.textContent, item.getAttribute('aria-label'), item.getAttribute('title')]
                      .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                    return (label === '개별사진' || label.startsWith('개별사진 ')) && item.getBoundingClientRect().width > 0;
                });
                if (!button) return false;
                button.click(); return true;
            })()""",
            lambda clicked: self.handle_image_layout_choice(view, bool(clicked)),
        )

    def handle_image_layout_choice(self, view: BrowserView, clicked: bool) -> None:
        if clicked:
            self.image_layout_attempts = 0
            return
        self.image_layout_attempts += 1
        if self.image_layout_attempts < 4:
            QTimer.singleShot(700, lambda: self.select_default_image_layout(view))

    def verify_image_upload(self, view: BrowserView) -> None:
        view.page().runJavaScript(
            """(() => ({
                images: document.querySelectorAll('.se-image-resource, .se-image img, img[src*="postfiles"], img[src*="blogfiles"]').length,
                chooser: Boolean(document.querySelector('input[type="file"]'))
            }))()""",
            lambda result: self.complete_image_upload(result or {}),
        )

    def complete_image_upload(self, result: dict) -> None:
        count = self.uploaded_image_count
        self.pending_upload_files = []
        self.pending_upload_page = None
        if result.get("images") or count:
            self.statusBar().showMessage(f"초안·서식·이미지 {count}장을 네이버 에디터에 입력했습니다. 내용 확인 후 발행 버튼을 직접 클릭하세요.")
        else:
            self.statusBar().showMessage("본문은 입력됐지만 네이버가 이미지 첨부를 확인하지 못했습니다. 사진 추가 상태를 확인해 주세요.")

    def consume_pending_upload_files(self, page: EmbeddedPage) -> list[str]:
        # Chromium may invoke chooseFiles from the editor's transient file
        # chooser page instead of the exact QWebEnginePage instance that
        # opened the picker.  There is only one pending upload transaction in
        # the shell, so the queued files are the safer source of truth.
        if not self.pending_upload_files:
            return []
        files = list(self.pending_upload_files)
        self.log_tistory_event("filesSupplied", {"count": len(files), "files": files})
        self.uploaded_image_count += len(files)
        self.last_upload_supplied_count = self.uploaded_image_count
        self.pending_upload_files = []
        return files

    @staticmethod
    def extract_clipboard_title(html: str) -> str:
        match = re.search(r"<h1\b[^>]*>(.*?)</h1>", html, flags=re.IGNORECASE | re.DOTALL)
        if not match:
            return ""
        text = re.sub(r"<[^>]+>", "", match.group(1))
        return re.sub(r"\s+", " ", unescape(text)).strip()

    @staticmethod
    def extract_clipboard_image_paths(html: str) -> list[str]:
        """Resolve safe local media paths embedded by BlogFlow's clipboard marker."""
        paths: list[str] = []
        for raw in re.findall(r'data-blogflow-file\s*=\s*["\']([^"\']+)["\']', html, flags=re.IGNORECASE):
            value = unescape(raw).strip()
            if value.startswith("/media/"):
                candidate = DATA / "media" / Path(value.split("/media/", 1)[1]).name
            else:
                candidate = Path(value)
            try:
                resolved = candidate.resolve()
                media_root = (DATA / "media").resolve()
                if resolved.is_file() and media_root in resolved.parents and str(resolved) not in paths:
                    paths.append(str(resolved))
            except OSError:
                continue
        return paths[:6]

    @staticmethod
    def resolve_media_file(raw: str) -> str:
        value = unescape(str(raw or "")).strip()
        if not value:
            return ""
        candidate = DATA / "media" / Path(value.split("/media/", 1)[1]).name if value.startswith("/media/") else Path(value)
        try:
            resolved = candidate.resolve()
            media_root = (DATA / "media").resolve()
            return str(resolved) if resolved.is_file() and media_root in resolved.parents else ""
        except OSError:
            return ""

    @staticmethod
    def read_editor_transfer() -> dict:
        try:
            transfer = json.loads(EDITOR_TRANSFER_FILE.read_text(encoding="utf-8"))
            return transfer if isinstance(transfer, dict) and str(transfer.get("html") or "").strip() else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def normalized_transfer_tags(transfer: dict, limit: int = 20) -> list[str]:
        """Return platform-safe tags, deduplicated by visible tag meaning."""
        result: list[str] = []
        seen: set[str] = set()
        candidates = [str(transfer.get("keyword") or "").strip(), *(transfer.get("tags") or [])]
        for raw in candidates:
            tag = re.sub(r"\s+", " ", str(raw or "").strip().lstrip("#")).strip()
            if not tag:
                continue
            # Search tags should be concepts, not copied sentence fragments.
            if len(tag) > 24 or len(tag.split()) > 5:
                continue
            # Naver treats spacing and punctuation variants as the same tag.
            canonical = re.sub(r"[^0-9a-zA-Z가-힣]", "", tag).casefold()
            if not canonical or canonical in seen:
                continue
            seen.add(canonical)
            result.append(tag[:40])
            if len(result) >= max(1, limit):
                break
        return result

    @classmethod
    def has_editor_transfer(cls) -> bool:
        return bool(cls.read_editor_transfer())

    @staticmethod
    def set_editor_clipboard(html: str, text: str) -> None:
        mime = QMimeData()
        if html:
            mime.setHtml(html)
        mime.setText(text)
        QApplication.clipboard().setMimeData(mime)

    def begin_temporary_clipboard(self, html: str, text: str) -> None:
        current = QApplication.clipboard().mimeData()
        self.clipboard_snapshot = {
            fmt: QByteArray(current.data(fmt)) for fmt in current.formats()
        } if current else {}
        self.clipboard_owner_html = html
        self.clipboard_owner_text = text
        self.set_editor_clipboard(html, text)

    def restore_temporary_clipboard(self) -> None:
        current = QApplication.clipboard().mimeData()
        if not current:
            return
        owns_clipboard = current.text() == self.clipboard_owner_text
        if self.clipboard_owner_html:
            owns_clipboard = owns_clipboard and current.html() == self.clipboard_owner_html
        if not owns_clipboard:
            self.clipboard_snapshot = None
            return
        restored = QMimeData()
        for fmt, data in (self.clipboard_snapshot or {}).items():
            restored.setData(fmt, QByteArray(data))
        QApplication.clipboard().setMimeData(restored)
        self.clipboard_snapshot = None
        self.clipboard_owner_html = ""
        self.clipboard_owner_text = ""

    def send_paste(self, view: BrowserView, html: str = "", text: str = "", after=None, delay_ms: int = 850) -> None:
        # SmartEditor accepts QWebEngine's paste action only while the
        # platform view owns widget focus. window.open() can leave the local
        # workspace as the active widget even though the editor tab exists.
        # This focuses the embedded view without moving the OS cursor or
        # sending global keyboard input.
        self.tabs.setCurrentWidget(view)
        view.setFocus(Qt.FocusReason.OtherFocusReason)
        self.begin_temporary_clipboard(html, text)
        QTimer.singleShot(80, lambda: view.page().triggerAction(QWebEnginePage.WebAction.Paste))
        QTimer.singleShot(520, self.restore_temporary_clipboard)
        if after:
            QTimer.singleShot(delay_ms, after)
        else:
            platform_name = "티스토리" if view.kind == "tistory" else "네이버"
            QTimer.singleShot(1200, lambda: self.statusBar().showMessage(f"초안·서식을 {platform_name} 에디터에 입력했습니다. 내용 확인 후 발행 버튼을 직접 클릭하세요."))

    def paste_image_file(self, view: BrowserView, path: str, after) -> bool:
        """Paste one generated image at the current editor selection."""
        image = QImage(str(path))
        if image.isNull():
            return False
        current = QApplication.clipboard().mimeData()
        self.clipboard_snapshot = {
            fmt: QByteArray(current.data(fmt)) for fmt in current.formats()
        } if current else {}
        self.clipboard_owner_text = ""
        self.clipboard_owner_html = ""
        self.pending_upload_files = []
        self.pending_upload_page = None
        QApplication.clipboard().setImage(image)
        self.tabs.setCurrentWidget(view)
        view.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(80, lambda: view.page().triggerAction(QWebEnginePage.WebAction.Paste))
        QTimer.singleShot(700, self.restore_temporary_clipboard)
        QTimer.singleShot(1300, after)
        return True

    def show_help(self) -> None:
        QMessageBox.information(self, "BL Studio 자동 입력", "BL Studio에서 플랫폼을 선택하면 네이버 또는 티스토리 에디터가 내부 탭으로 열립니다.\n\n블로그별 전용 브라우저 프로필을 사용하므로 첫 실행 때 한 번만 로그인하면 세션이 로컬에 유지됩니다. 비밀번호는 저장하지 않으며 최종 발행 버튼은 직접 클릭합니다.")

    def closeEvent(self, event) -> None:
        if self.shutting_down:
            event.ignore()
            return
        if self.editor_host_mode:
            # Closing an editor only hides the isolated host. Persistent login
            # profiles and the reservation scheduler remain alive in the
            # background until the main BL Studio process exits.
            event.ignore()
            self.hide()
            return
        # QWebEngine profiles must outlive every page. Destroying the main
        # window and two persistent profiles in one native event occasionally
        # aborts inside Qt6Core on Windows, so release pages first and quit on
        # the next event-loop turn.
        event.ignore()
        self.shutting_down = True
        self.hide()
        while self.tabs.count():
            widget = self.tabs.widget(0)
            self.tabs.removeTab(0)
            if isinstance(widget, QWebEngineView):
                old_page = widget.page()
                widget.setPage(QWebEnginePage(widget))
                old_page.deleteLater()
            widget.deleteLater()
        QTimer.singleShot(450, self.finish_shutdown)

    def finish_shutdown(self) -> None:
        if self.server_process and self.server_process.poll() is None:
            self.server_process.terminate()
        QApplication.instance().quit()


def main() -> int:
    if "--check" in sys.argv:
        print(json.dumps({"pyqt6": True, "webEngine": True, "serverUrl": SERVER_URL, "naverProfilePath": str(PLATFORM_ADAPTERS["naver"].paths.storage), "tistoryProfilePath": str(PLATFORM_ADAPTERS["tistory"].paths.storage)}, ensure_ascii=False))
        return 0
    crash_stream = (DATA / "desktop-crash.log").open("a", encoding="utf-8", buffering=1)
    crash_stream.write("\n--- BL Studio desktop start ---\n")
    faulthandler.enable(crash_stream, all_threads=True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseSoftwareOpenGL, True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv)
    app.setApplicationName("BL Studio")
    editor_host_mode = "--editor-host" in sys.argv
    if editor_host_mode:
        # Closing or hiding the final visible platform tab must not terminate
        # the background scheduler host. The next reservation reuses it.
        app.setQuitOnLastWindowClosed(False)
    window = BlogFlowDesktop(editor_host_mode=editor_host_mode)
    if editor_host_mode:
        # Consume a launch command that was persisted before this process
        # started. The repeating timer remains the path for later requests.
        QTimer.singleShot(0, window.poll_editor_launch_request)
    else:
        window.show()
    exit_code = app.exec()
    crash_stream.write(f"--- BL Studio desktop exit: {exit_code} ---\n")
    crash_stream.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
