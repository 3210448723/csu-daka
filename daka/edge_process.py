"""Process ownership for Edge instances started by this application."""

import os
import signal
import subprocess
import time


class EdgeProcess:
    """Keep ownership even when an Edge launcher exits before its browser."""

    def __init__(self, args, headless):
        self.headless = headless
        self._process = _WindowsJob(args) if os.name == "nt" else _PosixGroup(args)

    def poll(self):
        return self._process.poll()

    def owns_pid(self, pid):
        return self._process.owns_pid(pid)

    def request_exit(self):
        return self._process.request_exit()

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while self._process.running():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.1, remaining))
        return True

    def stop(self):
        if self._process.running():
            self._process.kill()
        return self.wait(8.0)

    def release(self):
        self._process.release()


class _WindowsJob:
    """Put the suspended launcher in a job before it can create descendants."""

    def __init__(self, args):
        import _winapi
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

        def bind(name, result, *params):
            function = getattr(kernel, name)
            function.restype = result
            function.argtypes = params
            return function

        handle = wintypes.HANDLE
        dword = wintypes.DWORD
        boolean = wintypes.BOOL
        create_job = bind("CreateJobObjectW", handle, ctypes.c_void_p, wintypes.LPCWSTR)
        assign = bind("AssignProcessToJobObject", boolean, handle, handle)
        resume = bind("ResumeThread", dword, handle)
        self._is_in_job = bind("IsProcessInJob", boolean, handle, handle, ctypes.POINTER(boolean))
        self._terminate_job = bind("TerminateJobObject", boolean, handle, wintypes.UINT)
        self._query_job = bind("QueryInformationJobObject", boolean, handle, ctypes.c_int,
                               ctypes.c_void_p, dword, ctypes.POINTER(dword))

        class Accounting(ctypes.Structure):
            _fields_ = [(name, ctypes.c_longlong) for name in (
                "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime",
            )] + [(name, dword) for name in (
                "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses",
            )]

        self._accounting = Accounting
        self._ctypes = ctypes
        self._winapi = _winapi
        self._boolean = boolean
        self._job = create_job(None, None)
        if not self._job:
            raise ctypes.WinError(ctypes.get_last_error())

        self._launcher = None
        try:
            create_suspended = 0x00000004
            launcher, thread, _, _ = _winapi.CreateProcess(
                args[0], subprocess.list2cmdline(args), None, None, False,
                create_suspended | subprocess.DETACHED_PROCESS,
                None, None, subprocess.STARTUPINFO(),
            )
            self._launcher = launcher
            try:
                if not assign(self._job, launcher) or resume(thread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
            except BaseException:
                _winapi.TerminateProcess(launcher, 1)
                raise
            finally:
                _winapi.CloseHandle(thread)
        except BaseException:
            self.release()
            raise

    def poll(self):
        if self._winapi.WaitForSingleObject(self._launcher, 0) == self._winapi.WAIT_OBJECT_0:
            return self._winapi.GetExitCodeProcess(self._launcher)
        return None

    def running(self):
        stats = self._accounting()
        if not self._query_job(self._job, 1, self._ctypes.byref(stats), self._ctypes.sizeof(stats), None):
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        return bool(stats.ActiveProcesses)

    def owns_pid(self, pid):
        if pid is None:
            return False
        try:
            query_limited_information = 0x1000
            process = self._winapi.OpenProcess(query_limited_information, False, pid)
        except OSError:
            return False
        try:
            belongs = self._boolean()
            return bool(self._is_in_job(process, self._job, self._ctypes.byref(belongs)) and belongs.value)
        finally:
            self._winapi.CloseHandle(process)

    def request_exit(self):
        # Windows graceful shutdown goes through a CDP connection verified as ours.
        return False

    def kill(self):
        if not self._terminate_job(self._job, 1):
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def release(self):
        if self._launcher is not None:
            self._winapi.CloseHandle(self._launcher)
        self._winapi.CloseHandle(self._job)


class _PosixGroup:
    """Start Edge in a separate session and retain its process group ID."""

    def __init__(self, args):
        self._launcher = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )

    def poll(self):
        # Leave the exited launcher unreaped while the group may still need a signal.
        status = os.waitid(os.P_PID, self._launcher.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        return status.si_status if status else None

    def running(self):
        if self.poll() is None:
            return True
        # The launcher can exit while the browser and its workers remain in the group.
        processes = subprocess.run(["ps", "-A", "-o", "pgid=", "-o", "stat="],
                                   capture_output=True, check=True, timeout=5)
        group = str(self._launcher.pid).encode("ascii")
        for line in processes.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == group and not parts[1].startswith(b"Z"):
                return True
        return False

    def owns_pid(self, pid):
        return False

    def _signal(self, signum):
        try:
            os.killpg(self._launcher.pid, signum)
        except ProcessLookupError:
            return False
        return True

    def request_exit(self):
        return self._signal(signal.SIGTERM)

    def kill(self):
        self._signal(signal.SIGKILL)

    def release(self):
        self._launcher.poll()
