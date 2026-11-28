import os
import subprocess
import time
from pathlib import Path

_WHATSAPP_PROC_NAMES = {
    "whatsapp.exe",
    "whatsapp.root.exe",
    "applicationframehost.exe",
}


def _powershell_escape(value: str) -> str:
    return value.replace("'", "''")


def _get_process_basename(pid: int) -> str:
    if os.name != "nt" or not pid:
        return ""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = ctypes.c_ulong(512)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _find_whatsapp_hwnd() -> int:
    """Return the top-level window handle for WhatsApp Desktop, or 0 if not open."""
    if os.name != "nt":
        return 0
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    matched: list[int] = []

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        if not (user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd)):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or "whatsapp" not in title.lower():
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = _get_process_basename(pid.value)
        if proc_name in _WHATSAPP_PROC_NAMES:
            matched.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(enum_proc(_callback), 0)
    return matched[0] if matched else 0


def _bring_window_to_front(hwnd: int) -> None:
    """Restore and focus the given window reliably over background-focus locks."""
    if os.name != "nt" or not hwnd:
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    SW_SHOW = 5
    SW_RESTORE = 9

    user32.ShowWindow(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOW)

    fg_hwnd = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = (
        user32.GetWindowThreadProcessId(fg_hwnd, None)
        if fg_hwnd
        else 0
    )
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached_fg = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
    attached_target = bool(target_tid and target_tid != cur_tid and user32.AttachThreadInput(cur_tid, target_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached_target:
            user32.AttachThreadInput(cur_tid, target_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)

    if user32.GetForegroundWindow() != hwnd:
        user32.SwitchToThisWindow(wintypes.HWND(hwnd), True)


def _find_store_whatsapp_appid() -> str:
    """Look up Microsoft Store WhatsApp AppUserModelID if installed."""
    try:
        res = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-StartApps | Where-Object { $_.Name -like '*WhatsApp*' } | Select-Object -First 1 -ExpandProperty AppID)",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (res.stdout or "").strip()
    except Exception:
        return ""


def _wait_for_whatsapp_hwnd(timeout_seconds: float) -> int:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        hwnd = _find_whatsapp_hwnd()
        if hwnd:
            return hwnd
        time.sleep(0.15)
    return 0


def put_file_on_windows_clipboard(file_path: str) -> None:
    """
    Put the PDF on the Windows clipboard as a file.

    After this, the user can:
        1. Select a WhatsApp chat
        2. Press Ctrl + V
        3. WhatsApp will attach the PDF
    """

    path = str(Path(file_path).resolve())

    if not Path(path).exists():
        raise FileNotFoundError(f"PDF not found: {path}")

    escaped = _powershell_escape(path)

    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$files = New-Object System.Collections.Specialized.StringCollection; "
        f"$files.Add('{escaped}'); "
        "[System.Windows.Forms.Clipboard]::SetFileDropList($files)"
    )

    subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-STA",
            "-Command",
            script,
        ],
        check=True,
        creationflags=getattr(
            subprocess,
            "CREATE_NO_WINDOW",
            0,
        ),
    )


def open_whatsapp() -> None:
    """Open WhatsApp Desktop and bring its window into foreground focus."""
    if os.name == "nt":
        import ctypes
        ctypes.WinDLL("user32", use_last_error=True).AllowSetForegroundWindow(-1)

    hwnd = _find_whatsapp_hwnd()
    if hwnd:
        _bring_window_to_front(hwnd)
        return

    try:
        # os.startfile uses the Windows shell directly and avoids
        # starting an extra cmd.exe process.
        os.startfile("whatsapp:")
    except OSError:
        # Fallback for systems where the protocol launch fails.
        subprocess.Popen(
            ["cmd", "/c", "start", "", "whatsapp:"],
            shell=False,
        )

    hwnd = _wait_for_whatsapp_hwnd(2.0)
    if not hwnd and os.name == "nt":
        appid = _find_store_whatsapp_appid()
        if appid:
            subprocess.Popen(
                ["explorer.exe", f"shell:AppsFolder\\{appid}"],
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            hwnd = _wait_for_whatsapp_hwnd(4.0)

    if hwnd:
        _bring_window_to_front(hwnd)


def prepare_pdf_for_whatsapp(pdf_path: str) -> None:
    """
    Put an already-generated PDF on the Windows clipboard first, then open
    and focus WhatsApp Desktop right after it is ready.

    This function does NOT generate the PDF.
    """

    path = Path(pdf_path).resolve()

    if not path.exists():
        raise FileNotFoundError(
            f"Temporary PDF not found: {path}"
        )

    # Put the generated PDF on the clipboard first so it is immediately
    # ready for Ctrl+V as soon as WhatsApp comes to the foreground.
    put_file_on_windows_clipboard(str(path))

    # Launch or wake WhatsApp Desktop and bring it cleanly into focus.
    open_whatsapp()

    print()
    print("WhatsApp Desktop opened.")
    print("Select the desired chat.")
    print("Press Ctrl+V to attach the PDF.")
    print()


def cleanup_temp_file(pdf_path: str) -> None:
    """
    Delete the temporary PDF.
    """

    try:
        path = Path(pdf_path)

        if path.exists():
            path.unlink()

        # Remove the bill-specific temporary folder if it is now empty.
        parent = path.parent
        if parent != parent.parent and parent.name.startswith("bill_"):
            try:
                parent.rmdir()
            except OSError:
                pass

    except OSError as error:
        print(
            f"Could not delete temporary PDF: {error}"
        )
