import ipaddress
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import dns.exception
import dns.resolver
from fastapi import HTTPException

from .config import get_settings


class UnsafeTarget(ValueError):
    pass


class TargetResolutionError(ValueError):
    pass


@dataclass(frozen=True)
class ResolvedTarget:
    hostname: str
    address: str
    port: int
    path: str
    demo: bool


def _dns_addresses(host: str, deadline: float, *, demo: bool = False) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    addresses = []
    for record_type in (("A",) if demo else ("A", "AAAA")):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("DNS resolution timed out")
        try:
            answer = dns.resolver.resolve(host, record_type, lifetime=remaining, search=demo)
        except dns.resolver.NoAnswer:
            continue
        except dns.exception.Timeout:
            raise TimeoutError("DNS resolution timed out") from None
        except dns.exception.DNSException:
            raise TargetResolutionError("Host could not be resolved") from None
        addresses.extend(ipaddress.ip_address(str(record)) for record in answer)
    if not addresses:
        raise TargetResolutionError("Host could not be resolved")
    return addresses


def resolve_target_url(value: str, *, resolve_demo: bool = True, timeout_seconds: float = 5.0) -> ResolvedTarget:
    """Resolve on every check; the caller must connect to address, not hostname."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise UnsafeTarget("Invalid URL") from None

    settings = get_settings()
    is_demo = (
        settings.allow_local_demo_target
        and parts.scheme == "http"
        and host == "demo-target"
        and port == 8080
        and parts.path == "/health"
        and not (parts.username or parts.password or parts.query or parts.fragment)
    )
    if is_demo:
        if not resolve_demo:
            return ResolvedTarget(host, host, port, "/health", True)
        address = _dns_addresses(host, time.monotonic() + timeout_seconds, demo=True)[0]
        return ResolvedTarget(host, str(address), port, "/health", True)

    if parts.scheme != "https" or not host or parts.username or parts.password or parts.fragment:
        raise UnsafeTarget("Use a public HTTPS URL without credentials or a fragment")
    if port not in (None, 443):
        raise UnsafeTarget("Only the default HTTPS port is supported")
    normalized_host = host.lower().rstrip(".")
    if normalized_host in {"localhost", "localhost.localdomain"} or normalized_host.endswith(".local"):
        raise UnsafeTarget("Use a public HTTPS host")

    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        addresses = _dns_addresses(host, time.monotonic() + timeout_seconds)
    if not addresses or any(not address.is_global for address in addresses):
        raise UnsafeTarget("Target must resolve only to public addresses")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return ResolvedTarget(host, str(addresses[0]), 443, path, False)


def validate_target_url(value: str) -> str:
    try:
        resolve_target_url(value, resolve_demo=False)
    except (UnsafeTarget, TargetResolutionError, TimeoutError) as exc:
        raise HTTPException(status_code=422, detail={"field": "url", "message": str(exc)}) from None
    return value
