import ipaddress
import socket
from urllib.parse import urlsplit

from fastapi import HTTPException

from .config import get_settings


def validate_target_url(value: str) -> str:
    """Validate a target at configuration time. The checker must revalidate and pin an IP."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise HTTPException(status_code=422, detail={"field": "url", "message": "Invalid URL"}) from None

    settings = get_settings()
    is_demo = (
        settings.allow_local_demo_target
        and parts.scheme == "http"
        and host == "demo-target"
        and port == 8080
        and parts.path == "/health"
    )
    if is_demo and not (parts.username or parts.password or parts.query or parts.fragment):
        return value

    if parts.scheme != "https" or not host or parts.username or parts.password or parts.fragment:
        raise HTTPException(status_code=422, detail={"field": "url", "message": "Use a public HTTPS URL without credentials or a fragment"})
    if port not in (None, 443):
        raise HTTPException(status_code=422, detail={"field": "url", "message": "Only the default HTTPS port is supported"})

    try:
        address = ipaddress.ip_address(host)
        addresses = [address]
    except ValueError:
        if host.lower() in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            raise HTTPException(status_code=422, detail={"field": "url", "message": "Use a public HTTPS host"}) from None
        try:
            answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
        except (socket.gaierror, ValueError):
            raise HTTPException(status_code=422, detail={"field": "url", "message": "Host could not be resolved"}) from None

    if not addresses or any(not address.is_global for address in addresses):
        raise HTTPException(status_code=422, detail={"field": "url", "message": "Target must resolve only to public addresses"})
    return value
