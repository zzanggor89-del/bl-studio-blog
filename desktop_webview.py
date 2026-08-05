from __future__ import annotations

import json
import msvcrt
import os
import base64
import ctypes
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import webview


ROOT = Path(os.environ.get("BLOGFLOW_ROOT") or (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent))
DATA = ROOT / "data"
SERVER_URL = os.environ.get("BLOGFLOW_SERVER_URL", "http://127.0.0.1:8777/")
os.environ.setdefault("BLOGFLOW_PORT", str(urlparse(SERVER_URL).port or 8777))
EDITOR_LAUNCH_FILE = DATA / "editor-launch.json"
INSTANCE_LOCK_FILE = DATA / "desktop.instance"


def server_ready() -> bool:
    try:
        with urlopen(f"{SERVER_URL.rstrip('/')}/api/health", timeout=1.2):
            return True
    except (OSError, URLError):
        return False


def hidden_creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def unprotect_windows_secret(value: str) -> str:
    encrypted = base64.b64decode(value)
    buffer = ctypes.create_string_buffer(encrypted)
    source = DataBlob(len(encrypted), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.pbData, result.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(result.pbData)


def load_local_secrets() -> None:
    """Load the existing CurrentUser DPAPI store without PowerShell."""
    secret_file = DATA / "local-secrets.json"
    try:
        stored = json.loads(secret_file.read_text(encoding="utf-8-sig"))
        if not os.environ.get("DEEPSEEK_API_KEY") and stored.get("deepseek"):
            os.environ["DEEPSEEK_API_KEY"] = unprotect_windows_secret(str(stored["deepseek"]))
        if not os.environ.get("REPLICATE_API_TOKEN") and stored.get("replicate"):
            os.environ["REPLICATE_API_TOKEN"] = unprotect_windows_secret(str(stored["replicate"]))
        if not os.environ.get("LAOZHANG_API_KEY") and stored.get("laozhang"):
            os.environ["LAOZHANG_API_KEY"] = unprotect_windows_secret(str(stored["laozhang"]))
        if not os.environ.get("DATA_GO_KR_SERVICE_KEY") and stored.get("dataGoKrServiceKey"):
            os.environ["DATA_GO_KR_SERVICE_KEY"] = unprotect_windows_secret(str(stored["dataGoKrServiceKey"]))
    except (OSError, ValueError, json.JSONDecodeError):
        # The settings screen will report missing credentials without exposing
        # encrypted values or crashing the desktop.
        return


class SingleInstance:
    """Windows process lock that is released automatically after a crash."""

    def __init__(self) -> None:
        self.stream = None

    def acquire(self) -> bool:
        DATA.mkdir(parents=True, exist_ok=True)
        self.stream = INSTANCE_LOCK_FILE.open("a+b")
        self.stream.seek(0, os.SEEK_END)
        if self.stream.tell() == 0:
            self.stream.write(b"0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            self.stream.close()
            self.stream = None
            return False

    def release(self) -> None:
        if not self.stream:
            return
        try:
            self.stream.seek(0)
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.stream.close()
        self.stream = None


class DesktopRuntime:
    """Own the local API server and the isolated platform editor process."""

    def __init__(self) -> None:
        DATA.mkdir(parents=True, exist_ok=True)
        self.server_process: subprocess.Popen | None = None
        self.editor_process: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.watchdog_stop = threading.Event()
        self.watchdog_thread: threading.Thread | None = None

    def start(self) -> None:
        load_local_secrets()
        env = os.environ.copy()
        env["BLOGFLOW_ROOT"] = str(ROOT)
        env["BLOGFLOW_NO_BROWSER"] = "1"
        if not server_ready():
            server_command = [sys.executable, "--server"] if getattr(sys, "frozen", False) else [sys.executable, str(ROOT / "app.py")]
            self.server_process = subprocess.Popen(
                server_command,
                cwd=ROOT,
                env=env,
                creationflags=hidden_creation_flags(),
            )
        deadline = time.time() + 25
        while time.time() < deadline and not server_ready():
            if self.server_process and self.server_process.poll() is not None:
                raise RuntimeError("BL Studio 로컬 서버가 시작 중 종료되었습니다.")
            time.sleep(0.2)
        if not server_ready():
            raise RuntimeError("BL Studio 로컬 서버 연결 시간이 초과되었습니다.")
        # Never replay a request left by an earlier crashed desktop session.
        EDITOR_LAUNCH_FILE.unlink(missing_ok=True)

    def start_editor_watchdog(self) -> None:
        if self.watchdog_thread and self.watchdog_thread.is_alive():
            return
        self.watchdog_stop.clear()
        self.watchdog_thread = threading.Thread(target=self.watch_editor_host, name="BLStudioEditorWatchdog", daemon=True)
        self.watchdog_thread.start()

    def watch_editor_host(self) -> None:
        while not self.watchdog_stop.wait(3.0):
            try:
                # The editor host is lazy: writing/retrying a platform variant
                # must not start Qt/WebEngine. Only restart a host that was
                # previously requested and then exited.
                if self.editor_process is None or self.editor_process.poll() is None:
                    continue
                if server_ready():
                    request = Request(
                        f"{SERVER_URL.rstrip('/')}/api/scheduler/recover-orphaned",
                        data=json.dumps({"error": "에디터 호스트 종료 후 자동 복구"}, ensure_ascii=False).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(request, timeout=1.5):
                        pass
                    request = Request(
                        f"{SERVER_URL.rstrip('/')}/api/engage/recover",
                        data=json.dumps({"reason": "에디터 호스트가 재시작되어 현재 소통 작업을 재시도합니다."}, ensure_ascii=False).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(request, timeout=1.5):
                        pass
                self.ensure_editor_host()
            except Exception as exc:
                try:
                    with (DATA / "editor-watchdog.log").open("a", encoding="utf-8") as handle:
                        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
                except OSError:
                    pass

    def ensure_editor_host(self) -> None:
        with self.lock:
            if self.editor_process and self.editor_process.poll() is None:
                return
            env = os.environ.copy()
            env["BLOGFLOW_ROOT"] = str(ROOT)
            env["BLOGFLOW_NO_BROWSER"] = "1"
            env.setdefault("QT_OPENGL", "software")
            env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --disable-gpu-compositing --disable-features=Vulkan,WebGPU")
            if getattr(sys, "frozen", False):
                editor_command = [sys.executable, "--editor-host"]
            else:
                # The workspace launcher intentionally uses pythonw.exe. Qt
                # WebEngine's isolated editor host is more reliable when
                # started by python.exe; CREATE_NO_WINDOW still keeps it from
                # opening a console window.
                editor_python = Path(sys.executable)
                console_python = editor_python.with_name("python.exe")
                if editor_python.name.lower() == "pythonw.exe" and console_python.exists():
                    editor_python = console_python
                editor_command = [
                    str(editor_python),
                    "-X",
                    "faulthandler",
                    str(ROOT / "desktop_shell.py"),
                    "--editor-host",
                ]
            self.editor_process = subprocess.Popen(
                editor_command,
                cwd=ROOT,
                env=env,
                creationflags=hidden_creation_flags(),
            )

    def request_editor(self, platform: str) -> dict:
        kind = "tistory" if str(platform).lower() == "tistory" else "naver"
        request = {
            "id": uuid.uuid4().hex,
            "platform": kind,
            "createdAt": time.time(),
        }
        temporary = EDITOR_LAUNCH_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        temporary.replace(EDITOR_LAUNCH_FILE)
        # Persist the command before starting the consumer. If process startup
        # fails, the watchdog's replacement host can still replay this fresh
        # request instead of leaving the UI at "준비 중…".
        self.ensure_editor_host()
        self.start_editor_watchdog()
        return {"ok": True, "platform": kind, "requestId": request["id"]}

    def stop(self) -> None:
        self.watchdog_stop.set()
        if self.watchdog_thread and self.watchdog_thread.is_alive():
            self.watchdog_thread.join(timeout=1.0)
        for process in (self.editor_process, self.server_process):
            if not process or process.poll() is not None:
                continue
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()


class NativeBridge:
    def __init__(self, runtime: DesktopRuntime) -> None:
        self.runtime = runtime

    def open_platform_editor(self, platform: str) -> dict:
        try:
            return self.runtime.request_editor(platform)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def runtime_info(self) -> dict:
        return {
            "ok": True,
            "engine": "WebView2",
            "editorHost": bool(self.runtime.editor_process and self.runtime.editor_process.poll() is None),
        }


def main() -> int:
    os.environ.setdefault("BLOGFLOW_ROOT", str(ROOT))
    if "--server" in sys.argv:
        load_local_secrets()
        import app

        app.main()
        return 0
    if "--editor-host" in sys.argv:
        import desktop_shell

        return desktop_shell.main()
    if "--check" in sys.argv:
        print(json.dumps({"pywebview": True, "engine": "edgechromium", "serverUrl": SERVER_URL}, ensure_ascii=False))
        return 0
    instance = SingleInstance()
    if not instance.acquire():
        # A launcher watchdog or a second double-click may race with the
        # existing desktop. Treat it as success so no retry loop is created.
        return 0
    runtime = DesktopRuntime()
    try:
        try:
            runtime.start()
            requested_editor = next(
                (
                    argument.split("=", 1)[1]
                    for argument in sys.argv[1:]
                    if argument.startswith("--open-editor=")
                ),
                "",
            )
            if requested_editor:
                runtime.request_editor(requested_editor)
            bridge = NativeBridge(runtime)
            webview.create_window(
                "BL Studio",
                SERVER_URL,
                js_api=bridge,
                width=1480,
                height=960,
                min_size=(1080, 720),
                background_color="#07070d",
                text_select=True,
            )
            webview.start(
                gui="edgechromium",
                debug=False,
                private_mode=False,
                storage_path=str(DATA / "workspace-webview2"),
            )
            return 0
        except Exception as exc:
            with (DATA / "exe-startup.log").open("a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
            return 1
    finally:
        runtime.stop()
        instance.release()


if __name__ == "__main__":
    raise SystemExit(main())
