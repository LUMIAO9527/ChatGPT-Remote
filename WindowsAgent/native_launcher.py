"""Explicit launcher for an existing native runtime; never starts an engine.

Configuration is local JSON.  `plan` performs validation without opening a
socket, reading token files, creating data directories, or spawning a process.
The actual pairing and status operations belong to native_server.py.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit

from app_version import APP_VERSION


HERE = Path(__file__).resolve().parent
SERVER = HERE / "native_server.py"
CONFIG_KEYS = {
    "schemaVersion", "mode", "endpoint", "proxyBinary", "proxySocket", "dataDir", "bind", "port",
    "nativeTokenFile", "desktopHostStatus", "publicUrl", "tlsCert", "tlsKey", "allowPrivateHttp",
}


class ConfigError(ValueError):
    """The configuration cannot be used without an explicit correction."""


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ConfigError(f"{field} must be a nonempty string without surrounding whitespace")
    if any(ord(char) < 32 for char in value):
        raise ConfigError(f"{field} contains control characters")
    return value


def _url(value: Any, field: str, schemes: tuple[str, ...]):
    value = _string(value, field)
    if any(char.isspace() for char in value) or "\\" in value:
        raise ConfigError(f"{field} contains whitespace or a backslash")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in schemes or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment):
            raise ValueError("unsupported URL")
        parsed.port
    except ValueError as exc:
        # A rejected URL may contain credentials. Do not echo it.
        raise ConfigError(f"{field} must use {'/'.join(schemes)} without URL credentials, query, or fragment") from exc
    return parsed


def _loopback_host(hostname: str) -> bool:
    # Keep this aligned with NativeClient's plaintext WebSocket policy.
    return hostname in ("localhost", "127.0.0.1", "::1")


def _path(value: Any, field: str, base_dir: Path) -> str:
    value = _string(value, field)
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return str(path.resolve())


def validate_config(value: Any, *, base_dir: Path) -> dict[str, Any]:
    """Return a normalized plan, without accessing token/certificate contents."""
    if not isinstance(value, dict):
        raise ConfigError("Configuration must be a JSON object")
    unknown = set(value) - CONFIG_KEYS
    if unknown:
        raise ConfigError("Unsupported configuration field(s): " + ", ".join(sorted(unknown)))
    if type(value.get("schemaVersion", 1)) is not int or value.get("schemaVersion", 1) != 1:
        raise ConfigError("schemaVersion must be 1")
    if value.get("mode", "existing-runtime") != "existing-runtime":
        raise ConfigError("Only existing-runtime mode is supported; no engine is created")
    has_endpoint = "endpoint" in value
    has_proxy = "proxyBinary" in value or "proxySocket" in value
    if has_endpoint == has_proxy:
        raise ConfigError("Select either endpoint or the proxyBinary/proxySocket pair")
    transport: dict[str, Any] = {}
    if has_endpoint:
        endpoint = _string(value.get("endpoint"), "endpoint")
        if endpoint.startswith("unix:"):
            raise ConfigError("For Windows AF_UNIX use explicit proxyBinary/proxySocket; Python UnixConnector is not used")
        parsed = _url(endpoint, "endpoint", ("ws", "wss"))
        if parsed.scheme == "ws" and not _loopback_host(parsed.hostname or ""):
            raise ConfigError("Plain WebSocket endpoints must be loopback; use wss for remote endpoints")
        transport["endpoint"] = endpoint
    else:
        if "nativeTokenFile" in value or "desktopHostStatus" in value:
            raise ConfigError("nativeTokenFile is supported only with endpoint; the local proxy uses socket access")
        for field in ("proxyBinary", "proxySocket"):
            transport[field] = _path(value.get(field), field, base_dir)
        suffix = Path(transport["proxyBinary"]).suffix.lower()
        if suffix in (".bat", ".cmd", ".ps1") or (sys.platform == "win32" and suffix != ".exe"):
            raise ConfigError("proxyBinary must be the actual native executable, not a shell script or npm shim")

    bind = _string(value.get("bind", "127.0.0.1"), "bind")
    try:
        address = ipaddress.ip_address(bind)
    except ValueError as exc:
        raise ConfigError("bind must be a literal IP address") from exc
    if not address.is_loopback and not address.is_unspecified:
        raise ConfigError("bind must be loopback or a wildcard address so local management remains reachable")
    port = value.get("port", 8766)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ConfigError("port must be an integer between 1 and 65535")
    allow_private_http = value.get("allowPrivateHttp", False)
    if type(allow_private_http) is not bool:
        raise ConfigError("allowPrivateHttp must be a JSON boolean")
    has_cert, has_key = bool(value.get("tlsCert")), bool(value.get("tlsKey"))
    if has_cert != has_key:
        raise ConfigError("tlsCert and tlsKey must be configured together")
    if not address.is_loopback and not (has_cert or allow_private_http):
        raise ConfigError("Non-loopback binding requires TLS or explicit allowPrivateHttp for a private tunnel")

    config: dict[str, Any] = {
        "schemaVersion": 1, "mode": "existing-runtime", **transport,
        "dataDir": _path(value.get("dataDir"), "dataDir", base_dir),
        "bind": bind, "port": port, "allowPrivateHttp": allow_private_http,
    }
    if "desktopHostStatus" in value and (not has_endpoint or "nativeTokenFile" not in value):
        raise ConfigError("desktopHostStatus requires an authenticated local endpoint")
    for field in ("nativeTokenFile", "desktopHostStatus", "tlsCert", "tlsKey"):
        if field in value:
            config[field] = _path(value[field], field, base_dir)
    if "publicUrl" in value:
        public = _url(value["publicUrl"], "publicUrl", ("http", "https"))
        if public.path not in ("", "/"):
            raise ConfigError("publicUrl must be an origin without a path prefix")
        if public.scheme == "http" and not (_loopback_host(public.hostname or "") or allow_private_http):
            raise ConfigError("A remote publicUrl requires https or explicit allowPrivateHttp for a private tunnel")
        config["publicUrl"] = value["publicUrl"].rstrip("/")
    return config


def load_config(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ConfigError("Configuration is larger than 1 MiB")
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError("Could not read a valid UTF-8 JSON configuration") from exc
    return validate_config(value, base_dir=path.resolve().parent)


def server_command(config: dict[str, Any], action: str, *, follow_account: bool = False) -> list[str]:
    """Build an argv list, never a shell command or arbitrary engine command."""
    if action not in ("serve", "status", "pair"):
        raise ConfigError("Unsupported server action")
    command = ([sys.executable, "--server"] if getattr(sys, "frozen", False)
               else [sys.executable, "-B", str(SERVER)])
    command.extend([action, "--data-dir", config["dataDir"]])
    if action == "serve":
        if "endpoint" in config:
            command.extend(["--endpoint", config["endpoint"]])
        else:
            command.extend(["--proxy-binary", config["proxyBinary"],
                            "--proxy-socket", config["proxySocket"]])
        command.extend(["--bind", config["bind"], "--port", str(config["port"])])
        for field, flag in (("nativeTokenFile", "--native-token-file"),
                            ("desktopHostStatus", "--desktop-host-status"),
                            ("publicUrl", "--public-url"), ("tlsCert", "--tls-cert"),
                            ("tlsKey", "--tls-key")):
            if field in config:
                command.extend([flag, config[field]])
        if config["allowPrivateHttp"]:
            command.append("--allow-private-http")
    elif action == "pair":
        if "publicUrl" in config:
            command.extend(["--public-url", config["publicUrl"]])
        if follow_account:
            command.append("--follow-account")
    return command


def build_plan(config: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": "existing-runtime",
        "desktopSharing": "unverified",
        "startsEngine": False,
        "owns": "bridge and its proxy process only" if "proxyBinary" in config else "bridge process only",
        "legacyServicePort": 8765,
        "legacyServiceModified": False,
        "transport": "official-byte-proxy" if "proxyBinary" in config else "websocket",
        **{key: config[key] for key in ("endpoint", "proxyBinary", "proxySocket") if key in config},
        "dataDir": config["dataDir"],
        "commands": {action: server_command(config, action)
                     for action in ("serve", "status", "pair")},
        "notes": ["Reachability and protocol compatibility are checked only when the bridge runs.",
                  "A working app-server connection does not prove sharing with the ChatGPT desktop.",
                  "Pairing uses the bridge's local management file, never the upstream account token."],
    }


def example_config() -> dict[str, Any]:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ChatGPT-Remote" / "native"
    return {"schemaVersion": 1, "mode": "existing-runtime",
            "endpoint": "REPLACE_WITH_AN_OBSERVED_WS_OR_WSS_ENDPOINT",
            "dataDir": str(base), "bind": "127.0.0.1", "port": 8766}


def run_child(command: list[str]) -> int:
    """Own this child only. Never search for or terminate a desktop/daemon PID."""
    child = subprocess.Popen(command, cwd=str(HERE.parent))
    try:
        return child.wait()
    except KeyboardInterrupt:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        return 130


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    packaged = getattr(sys, "frozen", False)
    if packaged and argv[:1] == ["--server"]:
        from native_server import main as server_main
        return server_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="plan", choices=("example", "plan", "start", "status", "pair"))
    parser.add_argument("--config", type=Path, help="Explicit local configuration JSON")
    parser.add_argument("--follow-account", action="store_true", help="Pair this phone to follow future account changes (pair only)")
    parser.add_argument("--version", action="version", version=APP_VERSION)
    args = parser.parse_args(argv)
    if args.follow_account and args.action != "pair":
        parser.error("--follow-account is only valid with pair")
    if args.action == "example":
        print(json.dumps(example_config(), indent=2, ensure_ascii=False))
        return 0
    if args.config is None:
        parser.error("--config is required; use example to print an editable template")
    try:
        config = load_config(args.config)
        if args.action == "plan":
            print(json.dumps(build_plan(config), indent=2, ensure_ascii=False))
            return 0
        if sys.version_info < (3, 11):
            raise ConfigError("Running the native bridge requires Python 3.11 or newer")
        action = "serve" if args.action == "start" else args.action
        command = server_command(config, action, follow_account=args.follow_account)
        if packaged:
            from native_server import main as server_main
            return server_main(command[2:])
        if not SERVER.is_file():
            raise ConfigError("native_server.py is missing from this checkout")
        return run_child(command)
    except (ConfigError, OSError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, ConfigError) else "Could not start the bridge process"}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
