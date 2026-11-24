"""Signature du webhook et pseudonymisation du numéro (CDC §5.7, §10.4, §13)."""

from app.core.security import hash_phone_number, verify_whatsapp_signature
from tests.conftest import APP_SECRET, sign

BODY = b'{"object":"whatsapp_business_account"}'


def test_valid_signature_is_accepted() -> None:
    assert verify_whatsapp_signature(BODY, sign(BODY), APP_SECRET)


def test_signature_of_another_body_is_rejected() -> None:
    assert not verify_whatsapp_signature(BODY + b" ", sign(BODY), APP_SECRET)


def test_signature_with_wrong_secret_is_rejected() -> None:
    assert not verify_whatsapp_signature(BODY, sign(BODY, "autre-secret"), APP_SECRET)


def test_missing_or_malformed_header_is_rejected() -> None:
    assert not verify_whatsapp_signature(BODY, None, APP_SECRET)
    assert not verify_whatsapp_signature(BODY, sign(BODY).removeprefix("sha256="), APP_SECRET)


def test_phone_hash_is_stable_and_normalized() -> None:
    first = hash_phone_number("+221 77 000 00 01", "secret")
    assert first == hash_phone_number("221770000001", "secret")
    assert len(first) == 64
    assert "221770000001" not in first


def test_phone_hash_depends_on_secret() -> None:
    assert hash_phone_number("221770000001", "a") != hash_phone_number("221770000001", "b")
