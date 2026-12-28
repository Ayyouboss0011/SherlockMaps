"""Tests for the staged email verification (F01).

All DNS and SMTP interaction is faked; no network access is required.
"""

import asyncio
import os
import tempfile
from datetime import datetime, timezone

import pytest

# Point persisted data dirs at temp locations BEFORE importing the API server
# (module-level singletons read these environment variables at import time).
os.environ.setdefault("JOBS_DATA_DIR", tempfile.mkdtemp(prefix="sm-jobs-"))
os.environ.setdefault("SMTP_DATA_DIR", tempfile.mkdtemp(prefix="sm-smtp-"))

import dns.resolver  # noqa: E402

_TS = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc)

from core.processors.email_verifier import (  # noqa: E402
    EmailVerifier,
    EmailVerifierConfig,
    EmailVerificationResult,
    UNDELIVERABLE_VERDICTS,
    check_syntax,
    normalize_email_address,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeMXRecord:
    def __init__(self, preference: int, exchange: str) -> None:
        self.preference = preference
        self.exchange = exchange


class FakeResolver:
    """Stands in for dns.resolver.Resolver."""

    def __init__(self, mx=None, a=None, mx_exc=None, a_exc=None) -> None:
        self._mx = mx or []
        self._a = a or []
        self._mx_exc = mx_exc
        self._a_exc = a_exc
        self.calls: list[tuple[str, str]] = []

    def resolve(self, domain: str, rdtype: str):
        self.calls.append((domain, rdtype))
        if rdtype == "MX":
            if self._mx_exc is not None:
                raise self._mx_exc
            return [FakeMXRecord(p, e) for p, e in self._mx]
        if self._a_exc is not None:
            raise self._a_exc
        return list(self._a)


class FakeSMTP:
    """Stands in for smtplib.SMTP. Records the conversation."""

    def __init__(
        self,
        host: str,
        rcpt_code: int = 250,
        rcpt_message: bytes = b"OK",
        mail_code: int = 250,
        catch_all: bool = False,
        raise_on_rcpt: Exception | None = None,
    ) -> None:
        self.host = host
        self.rcpt_code = rcpt_code
        self.rcpt_message = rcpt_message
        self.mail_code = mail_code
        self.catch_all = catch_all
        self.raise_on_rcpt = raise_on_rcpt
        self.commands: list[tuple[str, str]] = []
        self.closed = False

    def ehlo(self, domain: str = ""):
        self.commands.append(("ehlo", domain))
        return (250, b"OK")

    def mail(self, sender: str):
        self.commands.append(("mail", sender))
        return (self.mail_code, b"OK")

    def rcpt(self, recip: str):
        self.commands.append(("rcpt", recip))
        if self.raise_on_rcpt is not None:
            raise self.raise_on_rcpt
        if recip.startswith("verify-"):
            # Catch-all probe: accepted only on catch-all domains.
            return (250, b"OK") if self.catch_all else (550, b"No such user")
        return (self.rcpt_code, self.rcpt_message)

    def quit(self):
        self.closed = True

    def close(self):
        self.closed = True


def make_verifier(
    resolver=None,
    smtp=None,
    connect_error: Exception | None = None,
    **config_kwargs,
) -> tuple[EmailVerifier, dict]:
    """Build a verifier with faked DNS and SMTP; returns (verifier, state)."""
    state: dict = {"smtp_instances": [], "connect_hosts": []}

    def resolver_factory():
        return resolver if resolver is not None else FakeResolver()

    def smtp_factory(host, port, timeout):
        state["connect_hosts"].append(host)
        if connect_error is not None:
            raise connect_error
        instance = smtp if smtp is not None else FakeSMTP(host)
        state["smtp_instances"].append(instance)
        return instance

    config = EmailVerifierConfig(
        dns_timeout=1.0,
        timeout=1.0,
        **config_kwargs,
    )
    verifier = EmailVerifier(config, smtp_factory=smtp_factory, dns_resolver_factory=resolver_factory)
    return verifier, state


# ---------------------------------------------------------------------------
# Syntax stage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "info@example.com",
        "first.last+tag@sub.example.co.uk",
        "a@b.io",
        "USER@Example.COM",
        "o'brien@cafe-example.de",
    ],
)
def test_syntax_accepts_valid_addresses(address: str) -> None:
    valid, reason = check_syntax(address)
    assert valid, reason


@pytest.mark.parametrize(
    "address",
    [
        "",
        "   ",
        "plainaddress",
        "@example.com",
        "user@",
        "user@@example.com",
        "us er@example.com",
        "user@example",
        "user@-example.com",
        "user@exam ple.com",
        ".user@example.com",
        "user.@example.com",
        "us..er@example.com",
        "user@example.c",
        "user@exam" + "x" * 60 + ".com",
        "a" * 65 + "@example.com",
        "a" * 250 + "@example.com",
    ],
)
def test_syntax_rejects_invalid_addresses(address: str) -> None:
    valid, reason = check_syntax(address)
    assert not valid, f"expected rejection for {address!r}, got reason: {reason}"


def test_normalize_email_address() -> None:
    assert normalize_email_address("  Info@Example.COM ") == "info@example.com"
    assert normalize_email_address("") == ""
    assert normalize_email_address(None) == ""


def test_invalid_syntax_short_circuits_without_dns_or_smtp() -> None:
    resolver = FakeResolver(mx=[(10, "mx.example.com")])
    verifier, state = make_verifier(resolver=resolver)
    result = verifier.verify("not-an-email")
    assert result.verdict == "invalid"
    assert not result.deliverable
    assert resolver.calls == []
    assert state["smtp_instances"] == []


# ---------------------------------------------------------------------------
# MX stage
# ---------------------------------------------------------------------------


def test_mx_records_sorted_by_preference() -> None:
    resolver = FakeResolver(mx=[(20, "mx2.example.com."), (10, "mx1.example.com.")])
    verifier, state = make_verifier(resolver=resolver, smtp=FakeSMTP("mx1.example.com"))
    result = verifier.verify("user@example.com")
    assert result.mx_records == ["mx1.example.com", "mx2.example.com"]
    # First (lowest preference) host is used for the handshake.
    assert state["connect_hosts"] == ["mx1.example.com"]
    assert result.verdict == "valid"


def test_mx_nxdomain_is_undeliverable() -> None:
    resolver = FakeResolver(mx_exc=dns.resolver.NXDOMAIN())
    verifier, _ = make_verifier(resolver=resolver)
    result = verifier.verify("user@doesnotexist.example")
    assert result.verdict == "undeliverable"
    assert not result.deliverable
    assert "no MX or A record" in result.reason


def test_mx_missing_falls_back_to_a_record() -> None:
    resolver = FakeResolver(mx_exc=dns.resolver.NoAnswer(), a=["93.184.216.34"])
    verifier, state = make_verifier(resolver=resolver, smtp=FakeSMTP("example.com"))
    result = verifier.verify("user@example.com")
    assert result.mx_records == ["example.com"]
    assert state["connect_hosts"] == ["example.com"]
    assert result.verdict == "valid"


def test_mx_and_a_missing_is_undeliverable() -> None:
    resolver = FakeResolver(mx_exc=dns.resolver.NoAnswer(), a_exc=dns.resolver.NoAnswer())
    verifier, _ = make_verifier(resolver=resolver)
    result = verifier.verify("user@example.com")
    assert result.verdict == "undeliverable"


def test_dns_timeout_is_unknown_and_sendable() -> None:
    resolver = FakeResolver(mx_exc=dns.resolver.LifetimeTimeout())
    verifier, _ = make_verifier(resolver=resolver)
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert result.deliverable
    assert "DNS lookup failed" in result.reason


def test_mx_stage_disabled_still_verifies_via_smtp() -> None:
    resolver = FakeResolver(mx=[(10, "mx.example.com")])
    verifier, state = make_verifier(resolver=resolver, smtp=FakeSMTP("mx.example.com"), check_mx=False)
    result = verifier.verify("user@example.com")
    assert result.verdict == "valid"
    # MX stage skipped, but the SMTP stage resolved a host on its own.
    assert state["connect_hosts"] == ["mx.example.com"]


# ---------------------------------------------------------------------------
# SMTP stage
# ---------------------------------------------------------------------------


def test_smtp_accept_is_valid() -> None:
    smtp = FakeSMTP("mx.example.com", rcpt_code=250, rcpt_message=b"2.1.0 OK")
    verifier, state = make_verifier(
        resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp, detect_catch_all=False
    )
    result = verifier.verify("user@example.com")
    assert result.verdict == "valid"
    assert result.deliverable
    assert result.smtp_response.startswith("250")
    # Only EHLO/MAIL/RCPT were issued - no DATA, so no email was sent.
    command_names = [name for name, _ in smtp.commands]
    assert command_names == ["ehlo", "mail", "rcpt"]
    assert smtp.closed


def test_smtp_permanent_rejection_is_undeliverable() -> None:
    smtp = FakeSMTP("mx.example.com", rcpt_code=550, rcpt_message=b"No such user")
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp)
    result = verifier.verify("user@example.com")
    assert result.verdict == "undeliverable"
    assert not result.deliverable
    assert "550" in result.smtp_response


def test_smtp_temporary_rejection_is_unknown_and_sendable() -> None:
    smtp = FakeSMTP("mx.example.com", rcpt_code=451, rcpt_message=b"Try later")
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp)
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert result.deliverable


def test_smtp_mail_from_rejection_is_unknown() -> None:
    smtp = FakeSMTP("mx.example.com", mail_code=553)
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp)
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert result.deliverable
    assert "handshake" in result.reason


def test_smtp_connect_failure_is_unknown_and_sendable() -> None:
    verifier, _ = make_verifier(
        resolver=FakeResolver(mx=[(10, "mx.example.com")]),
        connect_error=ConnectionRefusedError("port 25 blocked"),
    )
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert result.deliverable
    assert "unreachable" in result.reason


def test_smtp_disconnect_mid_handshake_is_unknown() -> None:
    import smtplib

    smtp = FakeSMTP("mx.example.com", raise_on_rcpt=smtplib.SMTPServerDisconnected())
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp)
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert result.deliverable


def test_only_first_mx_hosts_are_tried() -> None:
    resolver = FakeResolver(
        mx=[(10, "mx1.example.com"), (20, "mx2.example.com"), (30, "mx3.example.com"), (40, "mx4.example.com")]
    )
    verifier, state = make_verifier(resolver=resolver, connect_error=ConnectionRefusedError("blocked"))
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert len(state["connect_hosts"]) == EmailVerifier.MAX_MX_HOSTS


def test_fallback_to_second_mx_host() -> None:
    resolver = FakeResolver(mx=[(10, "mx1.example.com"), (20, "mx2.example.com")])
    state: dict = {"attempts": []}

    def smtp_factory(host, port, timeout):
        state["attempts"].append(host)
        if host == "mx1.example.com":
            raise ConnectionRefusedError("blocked")
        return FakeSMTP(host)

    config = EmailVerifierConfig(dns_timeout=1.0, timeout=1.0)
    verifier = EmailVerifier(config, smtp_factory=smtp_factory, dns_resolver_factory=lambda: resolver)
    result = verifier.verify("user@example.com")
    assert result.verdict == "valid"
    assert state["attempts"] == ["mx1.example.com", "mx2.example.com"]


# ---------------------------------------------------------------------------
# Catch-all detection
# ---------------------------------------------------------------------------


def test_catch_all_domain_is_risky_but_sendable() -> None:
    smtp = FakeSMTP("mx.example.com", catch_all=True)
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp)
    result = verifier.verify("anyone@example.com")
    assert result.verdict == "risky"
    assert result.deliverable
    assert result.catch_all
    # A probe address was sent through RCPT TO (still no DATA).
    probe_commands = [arg for name, arg in smtp.commands if name == "rcpt" and arg.startswith("verify-")]
    assert len(probe_commands) == 1


def test_catch_all_detection_can_be_disabled() -> None:
    smtp = FakeSMTP("mx.example.com", catch_all=True)
    verifier, _ = make_verifier(
        resolver=FakeResolver(mx=[(10, "mx.example.com")]),
        smtp=smtp,
        detect_catch_all=False,
    )
    result = verifier.verify("anyone@example.com")
    assert result.verdict == "valid"
    assert not result.catch_all
    probe_commands = [arg for name, arg in smtp.commands if name == "rcpt" and arg.startswith("verify-")]
    assert probe_commands == []


def test_normal_domain_is_not_flagged_catch_all() -> None:
    smtp = FakeSMTP("mx.example.com", rcpt_code=550)
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]), smtp=smtp)
    result = verifier.verify("user@example.com")
    assert not result.catch_all


# ---------------------------------------------------------------------------
# Batches, config, robustness
# ---------------------------------------------------------------------------


def test_verify_many_dedupes_and_preserves_order() -> None:
    verifier, _ = make_verifier(resolver=FakeResolver(mx=[(10, "mx.example.com")]))
    results = verifier.verify_many(
        ["Beta@Example.com", "beta@example.com", "  ", "alpha@example.com", "Alpha@EXAMPLE.com"]
    )
    assert [r.email for r in results] == ["beta@example.com", "alpha@example.com"]


def test_verify_many_empty_input() -> None:
    verifier, _ = make_verifier()
    assert verifier.verify_many([]) == []
    assert verifier.verify_many(["", "   "]) == []


def test_verify_many_runs_concurrently_and_returns_all_results() -> None:
    verifier, _ = make_verifier(
        resolver=FakeResolver(mx=[(10, "mx.example.com")]),
        max_workers=4,
    )
    emails = [f"user{i}@example.com" for i in range(12)]
    results = verifier.verify_many(emails)
    assert len(results) == 12
    assert all(isinstance(r, EmailVerificationResult) for r in results)
    assert [r.email for r in results] == emails


def test_unexpected_internal_error_is_contained_as_unknown() -> None:
    config = EmailVerifierConfig(dns_timeout=1.0, timeout=1.0)
    verifier = EmailVerifier(config)

    def boom(domain: str):
        raise RuntimeError("boom")

    # Break an internal stage so verify() must contain the error.
    verifier._lookup_mx = boom  # type: ignore[method-assign]
    result = verifier.verify("user@example.com")
    assert result.verdict == "unknown"
    assert result.deliverable
    assert "could not be completed" in result.reason


def test_config_from_env(monkeypatch) -> None:
    monkeypatch.setenv("EMAIL_VERIFY_TIMEOUT", "3.5")
    monkeypatch.setenv("EMAIL_VERIFY_SMTP_PORT", "2525")
    monkeypatch.setenv("EMAIL_VERIFY_CHECK_SMTP", "false")
    monkeypatch.setenv("EMAIL_VERIFY_SENDER", "verify@myhost.de")
    config = EmailVerifierConfig.from_env()
    assert config.timeout == 3.5
    assert config.smtp_port == 2525
    assert config.check_smtp is False
    assert config.sender == "verify@myhost.de"
    assert config.check_mx is True  # default untouched


def test_undeliverable_verdicts_set() -> None:
    assert UNDELIVERABLE_VERDICTS == {"invalid", "undeliverable"}


def test_result_to_dict_roundtrip() -> None:
    result = EmailVerificationResult(
        email="user@example.com",
        verdict="valid",
        deliverable=True,
        syntax_valid=True,
        mx_records=["mx.example.com"],
        smtp_response="250 OK",
        reason="Mail server accepted the recipient",
        checked_at="2026-12-28T10:00:00+00:00",
    )
    payload = result.to_dict()
    assert payload["email"] == "user@example.com"
    assert payload["mx_records"] == ["mx.example.com"]
    assert payload["checked_at"] == "2026-12-28T10:00:00+00:00"


# ---------------------------------------------------------------------------
# API endpoint + send-flow integration
# ---------------------------------------------------------------------------


def test_verify_endpoint_returns_aggregates(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import core.api.server as server_module

    class StubVerifier:
        def __init__(self, config=None) -> None:
            self.config = config

        def verify_many(self, emails):
            outcomes = {
                "good@example.com": ("valid", True),
                "bad@@syntax.com": ("invalid", False),
                "gone@example.com": ("undeliverable", False),
                "catchall@example.com": ("risky", True),
            }
            results = []
            for email in emails:
                verdict, deliverable = outcomes.get(email.lower(), ("unknown", True))
                results.append(
                    EmailVerificationResult(
                        email=email.lower(),
                        verdict=verdict,
                        deliverable=deliverable,
                        syntax_valid=verdict != "invalid",
                        reason=f"stub: {verdict}",
                        checked_at="2026-12-28T10:00:00+00:00",
                    )
                )
            return results

    monkeypatch.setattr(server_module, "EmailVerifier", StubVerifier)
    client = TestClient(server_module.app)

    response = client.post(
        "/emails/verify",
        json={
            "emails": [
                "good@example.com",
                "bad@@syntax.com",
                "gone@example.com",
                "catchall@example.com",
            ]
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 4
    assert body["deliverable"] == 2
    assert body["undeliverable"] == 2
    assert body["counts"] == {
        "valid": 1,
        "invalid": 1,
        "undeliverable": 1,
        "risky": 1,
        "unknown": 0,
    }
    by_email = {item["email"]: item for item in body["results"]}
    assert by_email["good@example.com"]["verdict"] == "valid"
    assert by_email["catchall@example.com"]["deliverable"] is True


def test_verify_endpoint_rejects_empty_and_oversized_requests() -> None:
    from fastapi.testclient import TestClient

    import core.api.server as server_module

    client = TestClient(server_module.app)
    assert client.post("/emails/verify", json={"emails": []}).status_code == 422
    too_many = client.post("/emails/verify", json={"emails": [f"u{i}@example.com" for i in range(1001)]})
    assert too_many.status_code == 400


def test_verify_endpoint_passes_options_to_verifier(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import core.api.server as server_module

    captured: dict = {}

    class CapturingVerifier:
        def __init__(self, config=None) -> None:
            captured["config"] = config

        def verify_many(self, emails):
            return []

    monkeypatch.setattr(server_module, "EmailVerifier", CapturingVerifier)
    client = TestClient(server_module.app)
    response = client.post(
        "/emails/verify",
        json={"emails": ["user@example.com"], "check_smtp": False, "check_mx": False, "detect_catch_all": False},
    )
    assert response.status_code == 200
    config = captured["config"]
    assert config.check_smtp is False
    assert config.check_mx is False
    assert config.detect_catch_all is False


def test_process_send_skips_undeliverable_when_verify_enabled(monkeypatch) -> None:
    from core.api import email_sender as sender_module
    from core.api.email_sender import EmailSenderStore
    from core.api.models import EmailTemplate, SmtpEncryption, SmtpSettingsUpdate

    class StubVerifier:
        def __init__(self, *args, **kwargs) -> None:
            self.verified: list[str] = []

        def verify(self, email: str) -> EmailVerificationResult:
            self.verified.append(email)
            if email.startswith("bad"):
                return EmailVerificationResult(
                    email=email,
                    verdict="undeliverable",
                    deliverable=False,
                    syntax_valid=True,
                    reason="stub: rejected by mail server",
                )
            return EmailVerificationResult(
                email=email,
                verdict="valid",
                deliverable=True,
                syntax_valid=True,
                reason="stub: accepted",
            )

    stub_instances: list[StubVerifier] = []

    def stub_verifier_factory(*args, **kwargs):
        instance = StubVerifier(*args, **kwargs)
        stub_instances.append(instance)
        return instance

    monkeypatch.setattr(sender_module, "EmailVerifier", stub_verifier_factory)

    sent: list[str] = []

    def fake_send_single(smtp, sender, to_email, subject, body, html):
        sent.append(to_email)

    monkeypatch.setattr(sender_module, "_send_single", fake_send_single)

    with tempfile.TemporaryDirectory() as data_dir:
        store = EmailSenderStore(data_dir=data_dir)
        store.update_smtp(
            SmtpSettingsUpdate(
                host="smtp.example.com",
                port=587,
                encryption=SmtpEncryption.NONE,
                enabled=True,
                from_email="sender@example.com",
            )
        )
        template = EmailTemplate(
            id="tpl-1",
            name="Test",
            subject="Hello",
            body="Hi {{company_name}}",
            html=False,
            created_at=_TS,
            updated_at=_TS,
        )
        recipients = [
            {"email": "good@example.com", "company_name": "Good GmbH"},
            {"email": "bad@example.com", "company_name": "Bad GmbH"},
            {"email": "risky@example.com", "company_name": "Risky GmbH"},
        ]
        history_id = store.create_send(job_id="job-1", template=template, recipients=recipients)

        asyncio.run(
            store.process_send(
                history_id=history_id,
                template=template,
                recipients=recipients,
                delay_seconds=0,
                verify=True,
            )
        )

        entries, total = store.get_history(limit=100)
        assert total == 3
        by_email = {entry.email: entry for entry in entries}
        assert by_email["good@example.com"].status == "sent"
        assert by_email["risky@example.com"].status == "sent"
        assert by_email["bad@example.com"].status == "skipped"
        assert "Verification failed" in (by_email["bad@example.com"].error or "")
        # Only deliverable addresses were actually sent to.
        assert sorted(sent) == ["good@example.com", "risky@example.com"]
        # The verifier was used for every recipient.
        assert stub_instances and sorted(stub_instances[0].verified) == sorted(r["email"] for r in recipients)


def test_process_send_without_verify_never_runs_verifier(monkeypatch) -> None:
    from core.api import email_sender as sender_module
    from core.api.email_sender import EmailSenderStore
    from core.api.models import EmailTemplate, SmtpEncryption, SmtpSettingsUpdate

    def exploding_verifier(*args, **kwargs):
        raise AssertionError("verifier must not be constructed when verify=False")

    monkeypatch.setattr(sender_module, "EmailVerifier", exploding_verifier)

    sent: list[str] = []
    monkeypatch.setattr(
        sender_module,
        "_send_single",
        lambda smtp, sender, to_email, subject, body, html: sent.append(to_email),
    )

    with tempfile.TemporaryDirectory() as data_dir:
        store = EmailSenderStore(data_dir=data_dir)
        store.update_smtp(
            SmtpSettingsUpdate(host="smtp.example.com", encryption=SmtpEncryption.NONE, enabled=True, from_email="s@example.com")
        )
        template = EmailTemplate(
            id="tpl-1",
            name="Test",
            subject="Hello",
            body="Hi",
            html=False,
            created_at=_TS,
            updated_at=_TS,
        )
        recipients = [{"email": "good@example.com", "company_name": "Good GmbH"}]
        history_id = store.create_send(job_id="job-1", template=template, recipients=recipients)
        asyncio.run(
            store.process_send(
                history_id=history_id,
                template=template,
                recipients=recipients,
                delay_seconds=0,
                verify=False,
            )
        )
        assert sent == ["good@example.com"]