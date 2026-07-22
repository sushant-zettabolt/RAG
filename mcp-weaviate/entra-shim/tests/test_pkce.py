import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from pkce import compute_s256_challenge, verify_pkce


def test_matching_verifier_passes():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    challenge = compute_s256_challenge(verifier)
    assert verify_pkce(verifier, challenge, "S256") is True


def test_wrong_verifier_fails():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    challenge = compute_s256_challenge(verifier)
    assert verify_pkce("wrong-verifier", challenge, "S256") is False


def test_plain_method_always_rejected():
    # §8: S256 only. A client asking for `plain` must fail closed, not fall back.
    assert verify_pkce("secret", "secret", "plain") is False


def test_empty_inputs_rejected():
    assert verify_pkce("", "", "S256") is False
    assert verify_pkce("verifier", "", "S256") is False
    assert verify_pkce("", "challenge", "S256") is False


def test_known_rfc7636_vector():
    # RFC 7636 Appendix B worked example.
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    expected_challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert compute_s256_challenge(verifier) == expected_challenge
    assert verify_pkce(verifier, expected_challenge, "S256") is True
