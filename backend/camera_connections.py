"""One RTSP resolver for preview, inference, API and connection tests."""
import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit, parse_qsl

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from typing import Literal

from . import camera_credentials as credentials
from .compatibilidad_datos import environment_value

QUICK_PATH = "/Streaming/Channels/101"
SECRET_QUERY_KEYS = {"password", "passwd", "pwd", "token", "access_token", "secret", "authorization", "auth", "credential"}


class RTSPConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["rtsp"] = "rtsp"
    mode: Literal["quick", "advanced"]
    host: str | None = Field(None, max_length=253)
    port: int = Field(554, ge=1, le=65535)
    path: str | None = Field(None, max_length=2000)
    url: str | None = Field(None, max_length=2500)
    username: str = Field("", max_length=256)
    password: SecretStr | None = Field(None, max_length=256)
    clear_password: bool = False


def valid_host(value):
    host = (value or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if not host or len(host) > 253 or re.fullmatch(r"[0-9.]+", host):
        raise ValueError("Host RTSP inválido")
    labels = host.rstrip(".").split(".")
    if any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels):
        raise ValueError("Host RTSP inválido")
    return host


def normalize(spec):
    if spec.clear_password and spec.password is not None:
        raise ValueError("No se puede sustituir y eliminar la contraseña a la vez")
    if any(ord(c) < 32 or ord(c) == 127 for c in spec.username):
        raise ValueError("Usuario RTSP inválido")
    if spec.password is not None and any(ord(c) < 32 or ord(c) == 127 for c in spec.password.get_secret_value()):
        raise ValueError("Contraseña RTSP inválida")
    if spec.mode == "quick":
        if spec.url or spec.path not in (None, QUICK_PATH):
            raise ValueError("Quick requiere la ruta inicial; usá Advanced para otra ruta")
        host = valid_host(spec.host)
        port, path, scheme = spec.port, QUICK_PATH, "rtsp"
    else:
        try:
            raw = spec.url or ""
            if any(c.isspace() or ord(c) < 32 for c in raw) or "\\" in raw:
                raise ValueError()
            parsed = urlsplit(raw)
            if parsed.scheme not in ("rtsp", "rtsps") or not parsed.netloc or "@" in parsed.netloc or parsed.fragment:
                raise ValueError()
            if any(key.lower() in SECRET_QUERY_KEYS for key, _ in parse_qsl(parsed.query)):
                raise ValueError()
            host = valid_host(parsed.hostname)
            port = parsed.port if parsed.port is not None else 554
            if not 1 <= port <= 65535 or parsed.netloc.endswith(":"):
                raise ValueError()
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            scheme = parsed.scheme
        except ValueError:
            raise ValueError("URL RTSP inválida o con credenciales incrustadas") from None
    authority = f"[{host}]" if ":" in host else host
    # Advanced preserves omitted port/path and host spelling: React compares href.
    url = (f"{scheme}://{authority}:{port}{path}" if spec.mode == "quick" else
           urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, "")))
    return dict(type="rtsp", mode=spec.mode, host=host, port=port,
                path=path, url=url, username=spec.username)


def legacy_url(camera):
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    source = (camera or {}).get("source_url") or ""
    return environment_value(source[4:], "").strip() if source.startswith("env:") else source.strip()


def existing_password(camera):
    if not camera:
        return None
    if camera.get("connection_json"):
        return credentials.get_password(camera.get("credential_ref"))
    try:
        return unquote(urlsplit(legacy_url(camera)).password or "") or None
    except ValueError:
        return None


def draft_password(spec, camera=None):
    if spec.clear_password:
        return None
    if spec.password is not None and spec.password.get_secret_value() != "":
        return spec.password.get_secret_value()
    return existing_password(camera)


def authenticated_url(config, password):
    parsed = urlsplit(config["url"])
    user = config.get("username", "")
    auth = ""
    if user or password:
        auth = quote(user, safe="")
        if password is not None:
            auth += ":" + quote(password, safe="")
        auth += "@"
    return urlunsplit((parsed.scheme, auth + parsed.netloc, parsed.path, parsed.query, ""))


def resolve(camera):
    if camera and camera.get("connection_json"):
        config = json.loads(camera["connection_json"])
        return authenticated_url(config, existing_password(camera))
    return legacy_url(camera)


def public_connection(camera):
    if camera.get("connection_json"):
        config = json.loads(camera["connection_json"])
        config["password_configured"] = existing_password(camera) is not None
        return config
    # Legacy remains internal. Normalize only safe fields; never return its URL.
    result = {"type": "legacy", "mode": "legacy_env", "password_configured": False}
    try:
        parsed = urlsplit(legacy_url(camera))
        if parsed.scheme in ("rtsp", "rtsps") and parsed.hostname:
            result.update(host=valid_host(parsed.hostname), port=parsed.port or 554,
                          path=parsed.path + ("?" + parsed.query if parsed.query and not any(
                              key.lower() in SECRET_QUERY_KEYS for key, _ in parse_qsl(parsed.query)) else ""),
                          username=unquote(parsed.username or ""),
                          password_configured=parsed.password is not None)
    except ValueError:
        pass
    return result
