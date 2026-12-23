"""Only manage processes belonging to the selected Windows box installation."""

from __future__ import annotations

import ntpath
import os

import psutil

PROCESS_NAME = "HSAng.exe"
_CEF_TYPES = {"renderer", "gpu-process", "utility", "crashpad-handler"}


def _path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path))


def _session_id(pid: int) -> int:
    import pywintypes
    import win32ts

    try:
        return win32ts.ProcessIdToSessionId(pid)
    except pywintypes.error as exc:
        if not psutil.pid_exists(pid):
            raise psutil.NoSuchProcess(pid) from exc
        if exc.winerror == 5:
            raise psutil.AccessDenied(pid) from exc
        raise


class BoxProcesses:
    """Match exact executable paths and the current interactive session, never a name prefix."""

    def __init__(self, exe_path: str):
        self.exe = _path_key(ntpath.abspath(exe_path))
        if ntpath.basename(self.exe) != PROCESS_NAME.lower():
            raise ValueError("请选择盒子安装目录下的 HSAng.exe。")
        folder = ntpath.dirname(self.exe)
        self.browser = ntpath.join(folder, "browser.exe")
        self.log = ntpath.join(folder, "debug.log")
        self.session = _session_id(os.getpid())

    def _matches(self, proc, path: str) -> bool:
        return _path_key(proc.exe()) == path and _session_id(proc.pid) == self.session

    def _candidates(self, path: str):
        for item in psutil.process_iter(["name"]):
            if (item.info["name"] or "").lower() != ntpath.basename(path):
                continue
            try:
                # process_iter may cache a Process across PID reuse.
                proc = psutil.Process(item.pid)
                if not self._matches(proc, path):
                    continue
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                # An unrelated protected browser must not prevent launching the box.
                if path == self.exe:
                    raise
                continue
            yield proc

    def main(self) -> list:
        return list(self._candidates(self.exe))

    def _orphan(self, proc) -> bool:
        parent = proc.ppid()
        if parent <= 0 or psutil.pid_exists(parent):
            return False
        args = proc.cmdline()
        kinds = [arg.removeprefix("--type=") for arg in args if arg.startswith("--type=")]
        logs = [_path_key(arg.removeprefix("--log-file=")) for arg in args if arg.startswith("--log-file=")]
        return len(kinds) == 1 and kinds[0] in _CEF_TYPES and logs == [self.log]

    def orphans(self) -> list:
        result = []
        for proc in self._candidates(self.browser):
            try:
                if self._orphan(proc):
                    result.append(proc)
            except psutil.NoSuchProcess:
                continue
        return result

    def stop(self, proc, *, orphan: bool, timeout: float) -> bool:
        """Revalidate identity while holding the handle we will actually terminate."""
        import win32api
        import win32con
        import win32event

        try:
            access = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE
            handle = win32api.OpenProcess(access, False, proc.pid)
        except win32api.error as exc:
            if not proc.is_running():
                return True
            if exc.winerror == 5:
                raise PermissionError("没有权限结束旧盒子进程") from exc
            raise
        try:
            current = psutil.Process(proc.pid)
            if current != proc or not self._matches(current, self.browser if orphan else self.exe):
                return False
            if orphan and (not self._orphan(current) or self.main()):
                return False
            try:
                win32api.TerminateProcess(handle, 1)
            except win32api.error as exc:
                if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0:
                    return True  # It exited on its own during validation.
                if exc.winerror == 5:
                    raise PermissionError("没有权限结束旧盒子进程") from exc
                raise
            return win32event.WaitForSingleObject(handle, int(timeout * 1000)) == win32event.WAIT_OBJECT_0
        except psutil.NoSuchProcess:
            return True
        finally:
            handle.Close()
