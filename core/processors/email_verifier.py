"""Staged email address verification for the GoogleMapsCrawler.

This module verifies email addresses before they are used in outreach
campaigns. Verification runs in up to four stages:

1. **Syntax check** – RFC 5322-inspired validation of the address shape
   (length limits, allowed characters, valid domain labels and TLD).
2. **MX check** – DNS MX record lookup (with A-record fallback) to
   confirm the domain can actually receive mail.
3. **SMTP check** – an SMTP handshake (``EHLO`` / ``MAIL FROM`` /
   ``RCPT TO``) against the recipient's mail server. No message content
   is ever sent, so no email leaves the machine.
4. **Catch-all detection** – a random probe address on the same domain
   is tested; if the server accepts everything, the domain is flagged as
   catch-all and individual mailboxes cannot be confirmed.

The stages produce a verdict:

- ``valid``         – the address passed all enabled checks.
- ``invalid``       – the address is syntactically malformed.
- ``undeliverable`` – the domain has no mail server or the server
  permanently rejected the recipient (SMTP 5xx).
- ``risky``         – the domain is a catch-all; the server accepts the
  address but the individual mailbox might not exist.
- ``unknown``       – a check could not be completed (timeouts, DNS
  failures, server policy). Campaigns should treat these as sendable.

``deliverable`` is ``True`` unless a check proved the address cannot
receive mail (``invalid`` / ``undeliverable``).

Usage:
    from core.processors import EmailVerifier

    verifier = EmailVerifier()
    result = verifier.verify("info@example.com")
    print(result.verdict, result.reason)

    results = verifier.verify_many(["a@example.com", "b@example.org"])
"""

from __future__ import annotations

import logging
import os
import re
import smtplib
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

try:  # Optional dependency: required for the MX stage only.
    import dns.exception as _dns_exception
    import dns.resolver as _dns_resolver
except ImportError:  # pragma: no cover - exercised only without dnspython
    _dns_exception = None  # type: ignore[assignment]
    _dns_resolver = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------

VERDICT_VALID = "valid"
VERDICT_INVALID = "invalid"
VERDICT_UNDELIVERABLE = "undeliverable"
VERDICT_RISKY = "risky"
VERDICT_UNKNOWN = "unknown"

#: Verdicts that mean "the address cannot receive mail".
UNDELIVERABLE_VERDICTS = frozenset({VERDICT_INVALID, VERDICT_UNDELIVERABLE})

#: Verdicts that mean "we could not prove the address is bad".
SENDABLE_VERDICTS = frozenset({VERDICT_VALID, VERDICT_RISKY, VERDICT_UNKNOWN})

# ---------------------------------------------------------------------------
# Syntax rules
# ---------------------------------------------------------------------------

MAX_EMAIL_LENGTH = 254
MAX_LOCAL_PART_LENGTH = 64

_LOCAL_PART_RE = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
    r"(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$"
)
_DOMAIN_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_TLD_RE = re.compile(r"^[A-Za-z]{2,}$")

# Environment variable names used by EmailVerifierConfig.from_env().
ENV_TIMEOUT = "EMAIL_VERIFY_TIMEOUT"
ENV_DNS_TIMEOUT = "EMAIL_VERIFY_DNS_TIMEOUT"
ENV_SMTP_PORT = "EMAIL_VERIFY_SMTP_PORT"
ENV_SENDER = "EMAIL_VERIFY_SENDER"
ENV_HELO = "EMAIL_VERIFY_HELO"
ENV_MAX_WORKERS = "EMAIL_VERIFY_MAX_WORKERS"
ENV_CHECK_SMTP = "EMAIL_VERIFY_CHECK_SMTP"
ENV_CHECK_SYNTAX = "EMAIL_VERIFY_CHECK_SYNTAX"
ENV_CHECK_MX = "EMAIL_VERIFY_CHECK_MX"
ENV_DETECT_CATCH_ALL = "EMAIL_VERIFY_DETECT_CATCH_ALL"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _default_smtp_factory(host: str, port: int, timeout: float) -> Any:
    """Create an SMTP connection (replaceable in tests)."""
    return smtplib.SMTP(host, port, timeout=timeout)


def _default_helo_domain() -> str:
    try:
        fqdn = socket.getfqdn()
        if fqdn and "@" not in fqdn:
            return fqdn
    except OSError:
        pass
    return "localhost"


# ---------------------------------------------------------------------------
# Configuration and results
# ---------------------------------------------------------------------------


@dataclass
class EmailVerifierConfig:
    """Configuration for :class:`EmailVerifier`."""

    check_syntax: bool = True
    check_mx: bool = True
    check_smtp: bool = True
    detect_catch_all: bool = True
    timeout: float = 10.0
    dns_timeout: float = 5.0
    smtp_port: int = 25
    sender: str = ""
    helo_domain: str = ""
    max_workers: int = 8

    @classmethod
    def from_env(cls) -> "EmailVerifierConfig":
        """Build a config from ``EMAIL_VERIFY_*`` environment variables."""
        return cls(
            check_syntax=_env_bool(ENV_CHECK_SYNTAX, True),
            check_mx=_env_bool(ENV_CHECK_MX, True),
            check_smtp=_env_bool(ENV_CHECK_SMTP, True),
            detect_catch_all=_env_bool(ENV_DETECT_CATCH_ALL, True),
            timeout=_env_float(ENV_TIMEOUT, 10.0),
            dns_timeout=_env_float(ENV_DNS_TIMEOUT, 5.0),
            smtp_port=_env_int(ENV_SMTP_PORT, 25),
            sender=os.environ.get(ENV_SENDER, "").strip(),
            helo_domain=os.environ.get(ENV_HELO, "").strip(),
            max_workers=_env_int(ENV_MAX_WORKERS, 8),
        )


@dataclass
class EmailVerificationResult:
    """Outcome of verifying a single email address."""

    email: str
    verdict: str
    deliverable: bool
    syntax_valid: bool
    mx_records: list[str] = field(default_factory=list)
    smtp_response: str = ""
    catch_all: bool = False
    reason: str = ""
    checked_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "email": self.email,
            "verdict": self.verdict,
            "deliverable": self.deliverable,
            "syntax_valid": self.syntax_valid,
            "mx_records": list(self.mx_records),
            "smtp_response": self.smtp_response,
            "catch_all": self.catch_all,
            "reason": self.reason,
            "checked_at": self.checked_at,
        }


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------


class EmailVerifier:
    """Verifies email addresses with staged syntax/DNS/SMTP checks.

    Args:
        config: Verification configuration; defaults to
            :meth:`EmailVerifierConfig.from_env`.
        smtp_factory: Optional ``factory(host, port, timeout) -> SMTP``
            callable, mainly for testing.
        dns_resolver_factory: Optional zero-argument callable returning a
            ``dns.resolver.Resolver``-like object, mainly for testing.
    """

    #: Maximum number of MX hosts tried per address.
    MAX_MX_HOSTS = 3

    def __init__(
        self,
        config: Optional[EmailVerifierConfig] = None,
        smtp_factory: Optional[Callable[[str, int, float], Any]] = None,
        dns_resolver_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.config = config or EmailVerifierConfig.from_env()
        self._smtp_factory = smtp_factory or _default_smtp_factory
        self._dns_resolver_factory = dns_resolver_factory

        self._helo = self.config.helo_domain or _default_helo_domain()
        if self.config.sender:
            self._sender = self.config.sender
        else:
            sender_domain = self._helo.split("@")[-1] if "@" in self._helo else self._helo
            self._sender = f"verifier@{sender_domain}" if sender_domain else "verifier@localhost"

    # ------------------------------------------------------------------ API

    def verify(self, email: str) -> EmailVerificationResult:
        """Verify a single email address through all enabled stages.

        Unexpected internal errors are contained: the address is reported
        as ``unknown`` (sendable) instead of raising, so one bad address
        can never break a batch.
        """
        try:
            return self._verify_stages(email)
        except Exception as e:  # defensive: never let one address break a batch
            logger.warning("Email verification failed unexpectedly for %r: %s", email, e)
            return EmailVerificationResult(
                email=normalize_email_address(email) or (email or "").strip(),
                verdict=VERDICT_UNKNOWN,
                deliverable=True,
                syntax_valid=False,
                reason=f"Verification could not be completed: {e}",
                checked_at=datetime.now(timezone.utc).isoformat(),
            )

    def _verify_stages(self, email: str) -> EmailVerificationResult:
        normalized = normalize_email_address(email)
        checked_at = datetime.now(timezone.utc).isoformat()

        def result(
            verdict: str,
            reason: str,
            *,
            syntax_valid: bool = False,
            mx_records: Optional[list[str]] = None,
            smtp_response: str = "",
            catch_all: bool = False,
        ) -> EmailVerificationResult:
            return EmailVerificationResult(
                email=normalized or (email or "").strip(),
                verdict=verdict,
                deliverable=verdict in SENDABLE_VERDICTS,
                syntax_valid=syntax_valid,
                mx_records=mx_records or [],
                smtp_response=smtp_response,
                catch_all=catch_all,
                reason=reason,
                checked_at=checked_at,
            )

        if not normalized:
            return result(VERDICT_INVALID, "Empty or whitespace-only email address")

        # Stage 1: syntax -------------------------------------------------
        syntax_valid = True
        if self.config.check_syntax:
            syntax_valid, syntax_reason = check_syntax(normalized)
            if not syntax_valid:
                return result(VERDICT_INVALID, f"Invalid syntax: {syntax_reason}")

        domain = normalized.rsplit("@", 1)[-1]

        # Stage 2: MX / A records ------------------------------------------
        mx_records: list[str] = []
        if self.config.check_mx:
            mx_records, not_found, dns_error = self._lookup_mx(domain)
            if dns_error:
                return result(
                    VERDICT_UNKNOWN,
                    f"DNS lookup failed: {dns_error}",
                    syntax_valid=syntax_valid,
                )
            if not_found or not mx_records:
                return result(
                    VERDICT_UNDELIVERABLE,
                    "Domain has no MX or A record (cannot receive mail)",
                    syntax_valid=syntax_valid,
                )

        # Stage 3+4: SMTP handshake and catch-all detection -----------------
        if self.config.check_smtp:
            hosts = mx_records
            if not hosts:
                # The MX stage was disabled: resolve a host anyway so the
                # SMTP handshake can still run.
                hosts, _not_found, _dns_error = self._lookup_mx(domain)
                if not hosts:
                    return result(
                        VERDICT_UNKNOWN,
                        "No mail host could be resolved for the SMTP check",
                        syntax_valid=syntax_valid,
                    )
            status, detail, catch_all = self._smtp_verify(hosts, normalized, domain)
            if status == "accepted":
                if catch_all and self.config.detect_catch_all:
                    return result(
                        VERDICT_RISKY,
                        "Mail server accepts every address on this domain "
                        "(catch-all); the individual mailbox cannot be confirmed",
                        syntax_valid=syntax_valid,
                        mx_records=mx_records,
                        smtp_response=detail,
                        catch_all=True,
                    )
                return result(
                    VERDICT_VALID,
                    "Mail server accepted the recipient",
                    syntax_valid=syntax_valid,
                    mx_records=mx_records,
                    smtp_response=detail,
                )
            if status == "rejected":
                return result(
                    VERDICT_UNDELIVERABLE,
                    f"Mail server permanently rejected the recipient ({detail})",
                    syntax_valid=syntax_valid,
                    mx_records=mx_records,
                    smtp_response=detail,
                )
            if status == "temporary":
                return result(
                    VERDICT_UNKNOWN,
                    f"Mail server returned a temporary rejection ({detail})",
                    syntax_valid=syntax_valid,
                    mx_records=mx_records,
                    smtp_response=detail,
                )
            if status == "policy":
                return result(
                    VERDICT_UNKNOWN,
                    f"Mail server refused the verification handshake ({detail})",
                    syntax_valid=syntax_valid,
                    mx_records=mx_records,
                    smtp_response=detail,
                )
            return result(
                VERDICT_UNKNOWN,
                f"Mail server unreachable: {detail}",
                syntax_valid=syntax_valid,
                mx_records=mx_records,
                smtp_response=detail,
            )

        # SMTP check disabled (or no MX hosts): fall back to earlier stages.
        if self.config.check_mx and mx_records:
            note = "MX record found"
            if not self.config.check_smtp:
                note += "; SMTP check disabled"
            return result(
                VERDICT_VALID,
                note,
                syntax_valid=syntax_valid,
                mx_records=mx_records,
            )
        return result(
            VERDICT_VALID,
            "Syntax check passed" if self.config.check_syntax else "No checks enabled",
            syntax_valid=syntax_valid,
        )

    def verify_many(self, emails: list[str]) -> list[EmailVerificationResult]:
        """Verify many addresses, deduplicated (case-insensitive) and in order.

        Empty/whitespace-only entries are dropped. Verification runs in a
        thread pool (``config.max_workers``); results preserve the order of
        first occurrence.
        """
        seen: set[str] = set()
        ordered: list[str] = []
        for raw in emails or []:
            normalized = normalize_email_address(raw)
            if normalized and normalized not in seen:
                seen.add(normalized)
                ordered.append(normalized)

        if not ordered:
            return []
        if len(ordered) == 1:
            return [self.verify(ordered[0])]

        workers = max(1, min(self.config.max_workers, len(ordered)))
        if workers == 1:
            return [self.verify(email) for email in ordered]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(self.verify, ordered))

    # ------------------------------------------------------------- stages

    def _lookup_mx(self, domain: str) -> tuple[list[str], bool, str]:
        """Resolve mail exchangers for ``domain``.

        Returns ``(hosts, not_found, error)``:

        - ``hosts``: mail hosts in preference order (A-record fallback
          returns the domain itself).
        - ``not_found``: ``True`` when the domain provably has no mail
          server (NXDOMAIN, or no MX and no A record).
        - ``error``: non-empty when DNS failed for another reason
          (timeouts, SERVFAIL, missing dnspython).
        """
        if _dns_resolver is None or _dns_exception is None:
            return [], False, "dnspython is not installed"
        resolver_module = _dns_resolver
        exception_module = _dns_exception

        try:
            resolver = self._create_resolver()
        except Exception as e:  # pragma: no cover - defensive
            return [], False, f"resolver setup failed: {e}"

        hosts: list[str] = []
        mx_missing = False
        try:
            answers = resolver.resolve(domain, "MX")
            records = sorted(
                ((int(r.preference), str(r.exchange).rstrip(".")) for r in answers),
                key=lambda item: item[0],
            )
            hosts = [host for _, host in records if host]
        except resolver_module.NXDOMAIN:
            return [], True, ""
        except resolver_module.NoAnswer:
            mx_missing = True
        except (resolver_module.LifetimeTimeout, exception_module.DNSException, OSError):
            return [], False, "query timed out or server failed"

        if hosts:
            return hosts, False, ""

        if mx_missing:
            # Fallback: some domains accept mail on their A record.
            try:
                resolver.resolve(domain, "A")
                return [domain], False, ""
            except (resolver_module.NXDOMAIN, resolver_module.NoAnswer):
                return [], True, ""
            except (resolver_module.LifetimeTimeout, exception_module.DNSException, OSError):
                return [], False, "A-record fallback query timed out or server failed"
        return [], True, ""

    def _create_resolver(self) -> Any:
        if self._dns_resolver_factory is not None:
            return self._dns_resolver_factory()
        resolver_module = _dns_resolver
        if resolver_module is None:  # pragma: no cover - guarded by _lookup_mx
            raise RuntimeError("dnspython is not installed")
        resolver = resolver_module.Resolver()
        resolver.timeout = min(self.config.dns_timeout, self.config.timeout)
        resolver.lifetime = max(self.config.dns_timeout, 1.0)
        return resolver

    def _smtp_verify(
        self, hosts: list[str], email: str, domain: str
    ) -> tuple[str, str, bool]:
        """Run the RCPT TO handshake against the recipient's mail servers.

        Returns ``(status, detail, catch_all)`` where status is one of
        ``accepted``, ``rejected``, ``temporary``, ``policy`` or ``error``.
        """
        last_error = "no mail server responded"
        for host in hosts[: self.MAX_MX_HOSTS]:
            try:
                smtp = self._smtp_factory(host, self.config.smtp_port, self.config.timeout)
            except Exception as e:
                last_error = f"{host}: {e}"
                logger.debug("Email verification: connect to %s failed: %s", host, e)
                continue

            try:
                smtp.ehlo(self._helo)
                code, message = smtp.mail(self._sender)
                if code >= 400:
                    return "policy", f"MAIL FROM rejected with {code}", False

                code, message = smtp.rcpt(email)
                if code in (250, 251, 252):
                    catch_all = False
                    if self.config.detect_catch_all:
                        catch_all = self._probe_catch_all(smtp, domain)
                    return "accepted", f"{code} {message}".strip(), catch_all
                if 400 <= code < 500:
                    return "temporary", f"{code} {message}".strip(), False
                if code >= 500:
                    return "rejected", f"{code} {message}".strip(), False
                return "temporary", f"unexpected reply {code}", False
            except smtplib.SMTPServerDisconnected as e:
                last_error = f"{host}: disconnected ({e})"
            except (smtplib.SMTPException, OSError) as e:
                last_error = f"{host}: {e}"
            finally:
                self._close_smtp(smtp)
        return "error", last_error, False

    def _probe_catch_all(self, smtp: Any, domain: str) -> bool:
        """Send RCPT TO for a random address; True if the server accepts it."""
        probe = f"verify-{uuid.uuid4().hex[:12]}@{domain}"
        try:
            code, _message = smtp.rcpt(probe)
            return code in (250, 251, 252)
        except Exception:
            return False

    @staticmethod
    def _close_smtp(smtp: Any) -> None:
        try:
            smtp.quit()
        except Exception:
            try:
                smtp.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def normalize_email_address(email: Optional[str]) -> str:
    """Trim and lowercase an email address (``''`` for empty input)."""
    return (email or "").strip().lower()


def check_syntax(email: str) -> tuple[bool, str]:
    """Validate an email address's shape.

    Returns ``(is_valid, reason)``. The reason is an empty string for
    valid addresses and a short human-readable explanation otherwise.
    """
    address = (email or "").strip()
    if not address:
        return False, "empty address"
    if len(address) > MAX_EMAIL_LENGTH:
        return False, f"longer than {MAX_EMAIL_LENGTH} characters"

    if address.count("@") != 1:
        return False, "missing or multiple @ signs"

    local, domain = address.split("@")
    if not local:
        return False, "missing local part"
    if len(local) > MAX_LOCAL_PART_LENGTH:
        return False, f"local part longer than {MAX_LOCAL_PART_LENGTH} characters"
    if not _LOCAL_PART_RE.match(local):
        return False, "invalid characters in local part"

    if not domain:
        return False, "missing domain"
    labels = domain.split(".")
    if len(labels) < 2:
        return False, "domain needs at least one dot (public TLD required)"
    for label in labels:
        if not _DOMAIN_LABEL_RE.match(label):
            return False, f"invalid domain label '{label}'"
    if not _TLD_RE.match(labels[-1]):
        return False, "TLD must be at least 2 letters"
    return True, ""