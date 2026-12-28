"""Data processors for the GoogleMapsCrawler."""

from .url_validator import URLValidator
from .deduplication_processor import DeduplicationProcessor
from .email_verifier import (
    EmailVerifier,
    EmailVerifierConfig,
    EmailVerificationResult,
    check_syntax,
    normalize_email_address,
)

__all__ = [
    "URLValidator",
    "DeduplicationProcessor",
    "EmailVerifier",
    "EmailVerifierConfig",
    "EmailVerificationResult",
    "check_syntax",
    "normalize_email_address",
]