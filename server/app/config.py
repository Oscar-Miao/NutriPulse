"""Typed server configuration and zero-dependency .env loader."""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = REPO_ROOT / ".env"


def load_dotenv(path: Path | None = None) -> bool:
    """Load key=value pairs from .env into os.environ without overriding existing vars."""
    env_file = path or DEFAULT_ENV_FILE
    if not env_file.is_file():
        return False
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
    return True


@dataclass(frozen=True)
class ServerConfig:
    mode: str = "local"
    host: str = "127.0.0.1"
    port: int = 8787
    api_token: str = ""
    public_url: str = ""
    cors_origins: tuple[str, ...] = ("*",)

    @property
    def is_cloud(self) -> bool:
        return self.mode == "cloud"

    @property
    def is_loopback(self) -> bool:
        return self.host in ("127.0.0.1", "localhost", "::1")

    @classmethod
    def from_env(cls) -> "ServerConfig":
        mode = os.environ.get("NUTRIPULSE_MODE", "local").strip().lower() or "local"
        host = os.environ.get("NUTRIPULSE_HOST", "0.0.0.0" if mode == "cloud" else "127.0.0.1").strip()
        port_raw = os.environ.get("NUTRIPULSE_PORT", "8787").strip()
        try:
            port = int(port_raw)
        except ValueError as exc:
            raise RuntimeError(f"Invalid NUTRIPULSE_PORT: {port_raw!r}") from exc
        if not 1 <= port <= 65535:
            raise RuntimeError(f"NUTRIPULSE_PORT out of range: {port}")
        api_token = os.environ.get("NUTRIPULSE_API_TOKEN", "")
        public_url = os.environ.get("NUTRIPULSE_PUBLIC_URL", "").strip().rstrip("/")
        raw_origins = os.environ.get("NUTRIPULSE_CORS_ORIGINS", "*").strip()
        origins = tuple(item.strip() for item in raw_origins.split(",") if item.strip()) or ("*",)
        return cls(
            mode=mode,
            host=host,
            port=port,
            api_token=api_token,
            public_url=public_url,
            cors_origins=origins,
        )

    def validate(self) -> None:
        if self.mode not in ("local", "cloud"):
            raise RuntimeError("NUTRIPULSE_MODE must be 'local' or 'cloud'")
        if self.is_cloud:
            if self.host not in ("0.0.0.0", "::", "localhost"):
                try:
                    ipaddress.ip_address(self.host)
                except ValueError as exc:
                    raise RuntimeError("Cloud mode requires a valid bind address or 0.0.0.0") from exc
            if not self.api_token or len(self.api_token) < 24:
                raise RuntimeError("Cloud mode requires NUTRIPULSE_API_TOKEN of at least 24 characters")
            return

        if not self.is_loopback:
            try:
                address = ipaddress.ip_address(self.host)
            except ValueError as exc:
                raise RuntimeError("LAN mode requires an explicit private interface address") from exc
            trusted = (
                address.version == 4
                and any(
                    address in ipaddress.ip_network(network)
                    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
                )
            ) or (address.version == 6 and address in ipaddress.ip_network("fc00::/7"))
            if not trusted:
                raise RuntimeError("LAN mode requires an explicit private interface address")
            if not self.api_token:
                raise RuntimeError("LAN mode requires NUTRIPULSE_API_TOKEN")
            if len(self.api_token) < 24:
                raise RuntimeError("LAN mode requires a random administrator token of at least 24 characters")

    def cors_allow_origin(self, request_origin: str | None) -> str | None:
        if "*" in self.cors_origins:
            return request_origin or "*"
        if request_origin and request_origin in self.cors_origins:
            return request_origin
        return None
