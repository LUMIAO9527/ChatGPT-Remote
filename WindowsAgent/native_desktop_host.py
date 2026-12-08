"""Run one official app-server for a Windows desktop and its Remote bridge."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile

import aiohttp

from native_desktop_proxy import QUERY_COMMANDS, WrapperError, diagnostic, relay, run_query


HOST_CONFIG_ENV = "CHATGPT_REMOTE_DESKTOP_HOST_CONFIG"
SETUP_FLAGS = {"--startup-oauth", "--print-startup-config", "--startup-sign-out"}
VALUE_FLAGS = {"-c", "--config", "--enable", "--disable", "--startup-client-info",
               "--code-mode-host", "--cloud-skills-snapshot", "--listen"}
BOOLEAN_FLAGS = SETUP_FLAGS | {"--analytics-default-enabled", "--strict-config", "--stdio"}


def app_server_command(arguments: list[str], endpoint: str, token: str) -> tuple[str, list[str]]:
    """Preserve the desktop's CLI arguments and select a single local transport."""
    if tuple(arguments) in QUERY_COMMANDS:
        return "query", list(arguments)
    forwarded = []
    transport_specified = False
    setup = False
    subcommand = False
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        index += 1
        if argument == "app-server" and not subcommand:
            forwarded.append(argument)
            subcommand = True
            continue
        flag, equals, value = argument.partition("=")
        if flag in VALUE_FLAGS:
            if not equals:
                if index == len(arguments) or arguments[index].startswith("-"):
                    raise WrapperError("desktop_argument_requires_value")
                value = arguments[index]
                index += 1
            if flag != "--listen":
                forwarded.extend([argument] if equals else [argument, value])
                continue
        elif argument in BOOLEAN_FLAGS:
            if argument != "--stdio":
                setup |= argument in SETUP_FLAGS
                forwarded.append(argument)
                continue
            value = "stdio://"
        else:
            raise WrapperError("unsupported_desktop_runtime_argument")
        if not subcommand or transport_specified or value != "stdio://":
            raise WrapperError("desktop_runtime_requires_stdio")
        transport_specified = True
    if not subcommand:
        raise WrapperError("desktop_app_server_required")
    if setup:
        return "setup", list(arguments)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    return "serve", [*forwarded, "--listen", endpoint, "--ws-auth", "capability-token",
                     "--ws-token-sha256", token_hash]


def load_host(path: Path) -> tuple[Path, str, str]:
    """Load the launcher-owned profile and its local capability."""
    directory = path.resolve().parent
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        keys = {"schemaVersion", "realCodexBinary", "port"}
        if (not isinstance(config, dict) or not keys <= config.keys() or
                set(config) - keys - {'codexHome'} or type(config['schemaVersion']) is not int):
            raise ValueError()
        if config["schemaVersion"] != 1 or type(config["port"]) is not int or not 1024 <= config["port"] <= 65535:
            raise ValueError()
        binary = Path(config["realCodexBinary"])
        own_exe = Path(sys.executable).resolve()
        actual_home = os.environ.get("CODEX_HOME")
        configured_home = Path(config.get('codexHome', directory / 'home'))
        if (not binary.is_absolute() or binary.name.casefold() != "codex.exe" or
                not binary.is_file() or binary.resolve() == own_exe or
                not configured_home.is_absolute() or not actual_home or
                Path(actual_home).resolve() != configured_home.resolve()):
            raise ValueError()
        token = (directory / "runtime-capability").read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", token):
            raise ValueError()
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise WrapperError("invalid_desktop_host_config") from error
    return binary.resolve(), f"ws://127.0.0.1:{config['port']}", token


def child_environment(real_binary: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop(HOST_CONFIG_ENV, None)
    if getattr(sys, "frozen", False):
        adapter = Path(sys.executable).resolve()
        for key in ("CODEX_CLI_PATH", "CODEX_APP_RUNTIME_CLI_PATH"):
            value = env.get(key)
            if value and Path(value).resolve() == adapter:
                env[key] = str(real_binary)
    return env


def launched_by_desktop(real_binary: Path) -> bool:
    """Only the official ChatGPT executable may select the NX shared transport."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    parent = kernel.OpenProcess(0x1000, False, os.getppid())  # PROCESS_QUERY_LIMITED_INFORMATION
    if not parent:
        return False
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        if not kernel.QueryFullProcessImageNameW(parent, 0, path, ctypes.byref(size)):
            return False
        desktop = real_binary.parent.parent / "ChatGPT.exe"
        return Path(path.value).resolve() == desktop.resolve()
    finally:
        kernel.CloseHandle(parent)


@contextlib.contextmanager
def system_dll_search():
    if not getattr(sys, "frozen", False):
        yield
        return
    set_directory = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    set_directory.argtypes = [wintypes.LPCWSTR]
    set_directory.restype = wintypes.BOOL
    if not set_directory(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        set_directory(str(sys._MEIPASS))


class JobLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
        ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
        ("active_process_limit", wintypes.DWORD), ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
    ]


class ExtendedJobLimits(ctypes.Structure):
    _fields_ = [
        ("basic", JobLimits), ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory_limit", ctypes.c_size_t), ("job_memory_limit", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


@contextlib.contextmanager
def runtime_job(pid: int):
    """Close the owned process tree if Windows terminates the desktop adapter."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = ExtendedJobLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        process = kernel.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA and TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel.AssignProcessToJobObject(job, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(process)
        yield
    finally:
        kernel.CloseHandle(job)


def owns_listener(pid: int, port: int) -> bool:
    """Match the IPv4 loopback listener to the exact process we launched."""
    query = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                      wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    query.restype = wintypes.DWORD
    size = wintypes.DWORD()
    owner_pid_listener = 3
    insufficient_buffer = 122
    result = query(None, ctypes.byref(size), False, socket.AF_INET, owner_pid_listener, 0)
    if result != insufficient_buffer:
        return False
    buffer = ctypes.create_string_buffer(size.value)
    result = query(buffer, ctypes.byref(size), False, socket.AF_INET, owner_pid_listener, 0)
    if result != 0:
        return False
    (count,) = struct.unpack_from("<I", buffer)
    rows_end = 4 + count * struct.calcsize("<6I")
    for _, address, local_port, _, _, owner in struct.iter_unpack("<6I", buffer.raw[4:rows_end]):
        if owner == pid and address == 0x0100007f and socket.ntohs(local_port & 0xffff) == port:
            return True
    return False


async def wait_for_runtime(child: asyncio.subprocess.Process, endpoint: str) -> None:
    address, _, port = endpoint.rpartition(":")
    assert address == "ws://127.0.0.1"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1)) as session:
        async with asyncio.timeout(12):
            while child.returncode is None:
                if owns_listener(child.pid, int(port)):
                    try:
                        async with session.get(f"http://127.0.0.1:{port}/readyz") as response:
                            if response.status == 200:
                                return
                    except (aiohttp.ClientError, TimeoutError):
                        pass
                await asyncio.sleep(.15)
    raise WrapperError("desktop_app_server_start_failed")


def listener_verified(path: Path, endpoint: str) -> bool:
    try:
        proof = json.loads(path.read_text(encoding='utf-8'))
        return (proof['endpoint'] == endpoint and type(proof['pid']) is int and
                owns_listener(proof['pid'], int(endpoint.rpartition(':')[2])))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def publish_listener(path: Path, pid: int, endpoint: str) -> None:
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        json.dump({'pid': pid, 'endpoint': endpoint}, stream)
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


class DesktopHostUnavailable(WrapperError):
    """The shared listener failed before the adapter could read desktop input."""


async def run_host(binary: Path, arguments: list[str], endpoint: str, token: str, status: Path) -> None:
    port = int(endpoint.rpartition(":")[2])
    try:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
    except OSError:
        raise DesktopHostUnavailable("desktop_app_server_port_in_use") from None
    child = None
    listening = False
    try:
        with system_dll_search():
            child = await asyncio.create_subprocess_exec(
                str(binary), *arguments, env=child_environment(binary), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        with runtime_job(child.pid):
            await wait_for_runtime(child, endpoint)
            publish_listener(status, child.pid, endpoint)
            listening = True
            await relay({"endpoint": endpoint}, bearer_token=token)
    except (WrapperError, OSError, TimeoutError, aiohttp.ClientError) as error:
        if listening:
            raise
        code = str(error) if isinstance(error, WrapperError) else "desktop_app_server_start_failed"
        raise DesktopHostUnavailable(code) from error
    finally:
        if child is not None and child.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                child.terminate()
            await asyncio.wait_for(child.wait(), 4)


def main() -> int:
    if os.name != "nt":
        diagnostic("desktop_host_requires_windows")
        return 2
    try:
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        path = os.environ.get(HOST_CONFIG_ENV)
        if not path:
            raise WrapperError("desktop_host_config_required")
        binary, endpoint, token = load_host(Path(path))
        requested = sys.argv[1:]
        if launched_by_desktop(binary):
            try:
                kind, arguments = app_server_command(requested, endpoint, token)
            except WrapperError as error:
                diagnostic(str(error))
            else:
                if kind == "query":
                    with system_dll_search():
                        return asyncio.run(run_query({"realCodexBinary": str(binary)}, arguments))
                if kind == "serve":
                    try:
                        asyncio.run(run_host(binary, arguments, endpoint, token,
                                             Path(path).resolve().with_name('desktop-listener.json')))
                        return 0
                    except DesktopHostUnavailable as error:
                        diagnostic(str(error))
        with system_dll_search():
            return subprocess.call([str(binary), *requested], env=child_environment(binary))
    except WrapperError as error:
        diagnostic(str(error))
        return 2
    except KeyboardInterrupt:
        return 130
    except (OSError, TimeoutError, aiohttp.ClientError) as error:
        diagnostic("desktop_host_failed", type=type(error).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
