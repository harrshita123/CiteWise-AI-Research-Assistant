"""Acquire only owner-granted open-access PDFs, with DNS-pinned HTTPS connections."""
from datetime import datetime, timedelta, timezone
import http.client
import ipaddress
import re
import socket
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit

import jwt

from ..telemetry import event
from .publication_identity import extract_identity_input, extracted_paper_metadata
from .publication_metadata import normalized_title


class FullTextError(Exception):
    """Safe machine-readable acquisition failure."""


def _acq_log(component, message, operation, **fields):
    """Readable per-stage acquisition telemetry. Never logs full URLs or tokens."""
    event("studio_full_text_acquisition", component=component, message=message,
          operation_id=operation, **fields)


def _candidate_provider(url, grant):
    """Classify a candidate by its host for logs, without exposing the full URL."""
    host = (urlsplit(url).hostname or "").lower()
    if host == "arxiv.org" or host.endswith(".arxiv.org"):
        return "arXiv", host
    if url == grant.get("url"):
        return "OpenAlex", host
    return "Unpaywall", host


def attach_full_text_grants(records, owner, secret):
    """Authorize acquiring a publication identity through any open-access resolver.

    A grant is issued whenever the record carries a locator we can resolve later
    (a direct OA PDF, a DOI for Unpaywall, or an arXiv identifier) and is not
    already an indexed library paper. The downloaded document's own identity is
    re-checked on acquisition, so a DOI-keyed lookup cannot substitute a wrong paper.
    """
    if not secret:
        return records
    expiry = datetime.now(timezone.utc) + timedelta(days=7)
    return [
        {**record, "full_text_grant": jwt.encode(
            {"sub": owner, "type": "studio_open_pdf", "record": record["id"], "url": record.get("pdf_url"),
             "doi": record.get("doi"), "arxiv_id": record.get("arxiv_id"), "title": record["title"], "exp": expiry},
            secret, algorithm="HS256")}
        if (record.get("pdf_url") or record.get("doi") or record.get("arxiv_id")) and not record.get("paper_id") else record
        for record in records
    ]


def open_grant(token, owner, secret):
    if not secret or not isinstance(token, str) or len(token) > 8192:
        raise FullTextError("missing_grant")
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"], subject=owner,
                             options={"require": ["sub", "exp"]})
    except jwt.InvalidTokenError:
        raise FullTextError("expired_or_invalid_grant") from None
    if payload.get("type") != "studio_open_pdf":
        raise FullTextError("invalid_grant")
    return payload


def resolve_candidates(grant, client, operation=None):
    """Ordered open-access PDF URLs for one authorized publication identity.

    Direct OA link first, then an arXiv PDF derived from a known identifier, then
    Unpaywall's open locations for the DOI. Every URL is still validated and
    identity-checked by the downloader; this function only proposes locations.
    """
    urls, seen = [], set()

    def add(value):
        if isinstance(value, str) and value and value not in seen:
            seen.add(value)
            urls.append(value)

    add(grant.get("url"))
    direct = len(urls)
    if grant.get("arxiv_id"):
        add("https://arxiv.org/pdf/" + grant["arxiv_id"])
    arxiv = len(urls) - direct
    doi = grant.get("doi")
    # Unpaywall requires a contact email; skip the call when none is configured.
    if doi and client is not None and getattr(client, "crossref_email", ""):
        before = len(urls)
        try:
            payload = client.json("unpaywall", "/v2/" + quote(doi, safe=""))
        except Exception as error:
            payload = None
            # ProviderError messages are curated safe strings (e.g. "HTTP 404", "rate limited").
            _acq_log("FULL TEXT SEARCH", "Unpaywall lookup failed", operation, provider="Unpaywall",
                     outcome="failed", reason=str(error)[:60] or type(error).__name__)
        if isinstance(payload, dict):
            for location in (payload.get("best_oa_location"), *(payload.get("oa_locations") or [])):
                if isinstance(location, dict):
                    add(location.get("url_for_pdf"))
            _acq_log("FULL TEXT SEARCH", "Unpaywall open locations found", operation,
                     provider="Unpaywall", outcome="ok", is_oa=payload.get("is_oa"),
                     location_count=len(urls) - before)
    elif doi and client is not None:
        _acq_log("FULL TEXT SEARCH", "Unpaywall skipped: no contact email configured", operation,
                 provider="Unpaywall", outcome="skipped")
    _acq_log("FULL TEXT SEARCH", "Candidate open-access locations resolved", operation,
             outcome="ok" if urls else "failed", candidate_count=len(urls),
             direct_oa=direct, arxiv=arxiv, unpaywall=len(urls) - direct - arxiv)
    return urls


def acquire_full_text(grant, limit, client=None, operation=None):
    """Download the first open-access candidate whose own identity matches the grant."""
    candidates = resolve_candidates(grant, client, operation)
    if not candidates:
        raise FullTextError("no_candidate")
    failure = "unavailable"
    for attempt, url in enumerate(candidates, 1):
        provider, host = _candidate_provider(url, grant)
        try:
            content = download_open_pdf(url, limit)
        except FullTextError as error:
            failure = str(error)
            _acq_log("PDF DOWNLOAD", "Candidate download failed", operation,
                     provider=provider, host=host, attempt=attempt, outcome="failed", reason=failure)
            continue
        _acq_log("PDF DOWNLOAD", "Candidate downloaded", operation,
                 provider=provider, host=host, attempt=attempt, outcome="ok", bytes=len(content))
        if matches_publication(content, grant):
            _acq_log("PDF VALIDATION", "Publication identity verified", operation,
                     provider=provider, host=host, outcome="ok")
            _acq_log("FULL TEXT SEARCH", "Full text acquired", operation,
                     provider=provider, host=host, outcome="ok", bytes=len(content))
            return content
        failure = "publication_identity_mismatch"
        _acq_log("PDF VALIDATION", "Downloaded document identity did not match the record", operation,
                 provider=provider, host=host, outcome="failed")
    _acq_log("FULL TEXT SEARCH", "No accessible full text found", operation,
             outcome="failed", reason=failure, candidate_count=len(candidates))
    raise FullTextError(failure)


def _destination(url):
    if len(url) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise FullTextError("unsafe_url")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        if (parsed.scheme != "https" or not hostname or parsed.port not in (None, 443) or parsed.fragment
                or parsed.username is not None or parsed.password is not None
                or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", hostname, re.I)
                or not re.search(r"[a-z]", hostname.rsplit(".", 1)[-1], re.I)):
            raise FullTextError("unsafe_url")
        answers = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    except (ValueError, OSError):
        raise FullTextError("unavailable") from None
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved or
                      getattr(ip, "ipv4_mapped", None) is not None or
                      getattr(ip, "sixtofour", None) is not None or getattr(ip, "teredo", None) is not None
                      for ip in ips):
        raise FullTextError("unsafe_address")
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    return hostname, str(ips[0]), target


def download_open_pdf(url, limit):
    deadline = monotonic() + 25
    for _ in range(4):
        hostname, ip, target = _destination(url)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise FullTextError("timeout")
        connection = http.client.HTTPSConnection(hostname, timeout=min(6, remaining))
        # Retain the HTTPS hostname for SNI and certificate validation while connecting
        # to the exact validated address. No proxy, cookies, authorization, or HTTP fallback.
        def connect_pinned(_address, timeout, source_address=None):
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            transport = socket.socket(family, socket.SOCK_STREAM)
            try:
                transport.settimeout(timeout)
                transport.connect((ip, 443))
                return transport
            except BaseException:
                transport.close()
                raise
        connection._create_connection = connect_pinned
        try:
            # Open-access publishers and repositories expect a client that identifies
            # itself; many reject or serve an HTML interstitial to User-Agent-less
            # requests. This honest token does not defeat bot challenges (e.g. sites
            # behind a JavaScript challenge still refuse us, as they should).
            connection.request("GET", target, headers={
                "User-Agent": "Mozilla/5.0 (compatible; CiteWise/1.0; open-access full-text harvester)",
                "Accept": "application/pdf,*/*;q=0.8", "Accept-Encoding": "identity"})
            with connection.getresponse() as response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location:
                        raise FullTextError("invalid_redirect")
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    raise FullTextError("unavailable")
                media = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
                if (media not in {"application/pdf", "application/octet-stream"} or
                        response.getheader("Content-Encoding", "identity").lower() != "identity"):
                    raise FullTextError("not_pdf")
                length = response.getheader("Content-Length")
                if length and (not length.isdecimal() or len(length) > 12 or int(length) > limit):
                    raise FullTextError("too_large")
                content = bytearray()
                while len(content) <= limit:
                    if monotonic() > deadline:
                        raise FullTextError("timeout")
                    part = response.read1(min(65_536, limit + 1 - len(content)))
                    if not part:
                        break
                    content.extend(part)
                if len(content) > limit:
                    raise FullTextError("too_large")
                if not content.startswith(b"%PDF-"):
                    raise FullTextError("not_pdf")
                return bytes(content)
        except (OSError, http.client.HTTPException, UnicodeError):
            raise FullTextError("unavailable") from None
        finally:
            connection.close()
    raise FullTextError("too_many_redirects")


def matches_publication(content, grant):
    """Require the downloaded document's own bibliographic identity to agree."""
    try:
        extracted = extracted_paper_metadata(extract_identity_input(content)) or {}
    except (RuntimeError, ValueError):
        return False
    expected_doi, actual_doi = grant.get("doi"), extracted.get("doi")
    if expected_doi and actual_doi and expected_doi != actual_doi:
        return False
    actual_title = normalized_title(extracted.get("title") or "")
    expected_title = normalized_title(grant["title"])
    if actual_title and actual_title == expected_title:
        return True
    return bool(expected_doi and actual_doi == expected_doi and actual_title and
                set(actual_title.split()) <= set(expected_title.split()) and len(actual_title.split()) >= 4)
