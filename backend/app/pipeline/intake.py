"""Claim intake: from officer uploads or from URLs (the eval hook). Creates the claim and queues it."""
import hashlib
import ipaddress
import socket
import time
from urllib.parse import unquote, urlparse

import httpx
from sqlalchemy.orm import Session

from app import audit, jobqueue
from app.config import get_settings
from app.models import Claim, Document
from app.pipeline.render import sniff_type

ALLOWED_TYPES = {"application/pdf", "image/jpeg", "image/png", "image/tiff", "image/webp"}


class IntakeError(ValueError):
    pass


def add_document(db: Session, claim: Claim, filename: str, data: bytes, source_url: str | None = None) -> Document:
    ctype = sniff_type(data, filename)
    if ctype not in ALLOWED_TYPES:
        raise IntakeError(f"{filename}: unsupported file type")
    doc = Document(claim_pk=claim.id, filename=filename[:250], content_type=ctype,
                   sha256=hashlib.sha256(data).hexdigest(), data=data, source_url=source_url)
    db.add(doc)
    return doc


def create_claim(
    db: Session,
    *,
    claim_id: str,
    policy_number: str,
    files: list[tuple[str, bytes]] | None = None,
    urls: list[str] | None = None,
    source: str = "upload",
    network: bool | None = None,
    claim_type: str = "inpatient",
    actor: str = "system:intake",
) -> Claim:
    claim = Claim(claim_id=claim_id.strip(), policy_number=policy_number.strip().upper(), source=source,
                  network=network, claim_type=claim_type, status="queued", stage="queued", progress=0)
    db.add(claim)
    db.flush()
    for name, data in files or []:
        add_document(db, claim, name, data)
    jobqueue.enqueue(db, "process_claim", {"claim_pk": claim.id, "urls": urls or []})
    audit.log(db, "claim_received", claim_pk=claim.id, actor=actor, human=not actor.startswith("system"),
              claim_id=claim.claim_id, policy_number=claim.policy_number, files=len(files or []) + len(urls or []),
              source=source)
    return claim


def _check_public(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise IntakeError(f"unsupported URL: {url[:100]}")
    try:
        infos = socket.getaddrinfo(u.hostname, None)
    except socket.gaierror as exc:
        raise IntakeError(f"cannot resolve {u.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise IntakeError(f"refusing to fetch internal address for {u.hostname}")


def download(url: str) -> tuple[str, bytes]:
    """Fetch one file with retries and a size cap. Only public http(s) hosts (no SSRF into the VPC)."""
    s = get_settings()
    _check_public(url)
    last = None
    for attempt in range(4):
        try:
            with httpx.stream("GET", url, timeout=30, follow_redirects=True) as r:
                if r.status_code >= 500 or r.status_code == 429:
                    raise httpx.HTTPStatusError("retryable", request=r.request, response=r)
                r.raise_for_status()
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > s.download_max_bytes:
                        raise IntakeError(f"file too large: {url[:100]}")
            name = unquote(urlparse(str(r.url)).path.rsplit("/", 1)[-1]) or f"file{attempt}"
            return name, bytes(buf)
        except IntakeError:
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500 and exc.response.status_code != 429:
                raise IntakeError(f"HTTP {exc.response.status_code} for {url[:100]}") from exc
            last = exc
        except httpx.TransportError as exc:
            last = exc
        time.sleep(2 ** attempt)
    raise RuntimeError(f"download failed: {url[:100]}: {last}")
