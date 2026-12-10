"""Password hashing, one-time codes and recovery codes. Hand-written values only."""

from __future__ import annotations

import base64

import pytest

from bearproof.auth import passwords, recovery, totp

# Cheap hashing so the tests stay fast; the format carries its own cost settings.
FAST = {"n": 2**4, "r": 8, "p": 1}

# RFC 6238 appendix B secret ("12345678901234567890") and its published 6-digit codes.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode("ascii")


class TestPasswords:
    def test_round_trip(self) -> None:
        stored = passwords.hash_password("correct horse battery", **FAST)
        assert passwords.verify_password("correct horse battery", stored)
        assert not passwords.verify_password("correct horse batterz", stored)

    def test_hash_is_salted_and_does_not_contain_the_password(self) -> None:
        one = passwords.hash_password("correct horse battery", **FAST)
        two = passwords.hash_password("correct horse battery", **FAST)
        assert one != two
        assert "horse" not in one
        assert one.startswith("scrypt$16$8$1$")

    @pytest.mark.parametrize(
        "stored",
        [
            "",
            "plain-text",
            "scrypt$16$8$1$AAAA",
            "bcrypt$16$8$1$AAAA$AAAA",
            "scrypt$x$8$1$AAAA$AAAA",
            "scrypt$16$8$1$!!!!$AAAA",
            "scrypt$15$8$1$AAAA$AAAA",  # not a power of two
            "scrypt$4294967296$8$1$AAAA$AAAA",  # would need far too much memory
            "scrypt$16$0$1$AAAA$AAAA",
            "scrypt$16$8$1$AAAA$AAAA",  # key too short
        ],
    )
    def test_malformed_hash_never_matches(self, stored: str) -> None:
        assert not passwords.verify_password("anything at all", stored)

    def test_overlong_password_is_refused_without_hashing(self) -> None:
        stored = passwords.hash_password("correct horse battery", **FAST)
        assert not passwords.verify_password("x" * (passwords.MAX_PASSWORD_CHARS + 1), stored)

    def test_unicode_password(self) -> None:
        stored = passwords.hash_password("zażółć gęślą jaźń", **FAST)
        assert passwords.verify_password("zażółć gęślą jaźń", stored)

    @pytest.mark.parametrize(
        ("password", "fragment"),
        [
            ("short", "at least 12"),
            ("a" * 300, "at most"),
            ("aaaaaaaaaaaaaaaa", "repeats"),
            ("            ", "repeats"),
        ],
    )
    def test_policy_rejections_are_plain(self, password: str, fragment: str) -> None:
        with pytest.raises(passwords.PasswordError, match=fragment):
            passwords.check_policy(password, 12)

    def test_policy_accepts_a_passphrase(self) -> None:
        passwords.check_policy("tulip anchor velvet 42", 12)

    def test_decoy_check_runs_quietly(self) -> None:
        passwords.verify_decoy("whatever")


class TestTotp:
    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [
            (59, "287082"),
            (1111111109, "081804"),
            (1111111111, "050471"),
            (1234567890, "005924"),
            (2000000000, "279037"),
            (20000000000, "353130"),
        ],
    )
    def test_matches_rfc_6238_vectors(self, seconds: int, expected: str) -> None:
        assert totp.code_for_step(RFC_SECRET, totp.step_at(seconds)) == expected

    def test_new_secret_is_random_base32_that_decodes(self) -> None:
        a, b = totp.new_secret(), totp.new_secret()
        assert a != b
        assert len(a) == 32
        assert totp.code_for_step(a, 1).isdigit()

    def test_accepts_current_and_neighbouring_steps_only(self) -> None:
        now = 1111111109.0
        step = totp.step_at(now)
        for offset in (-1, 0, 1):
            code = totp.code_for_step(RFC_SECRET, step + offset)
            assert totp.verify(RFC_SECRET, code, now) == step + offset
        for offset in (-2, 2):
            code = totp.code_for_step(RFC_SECRET, step + offset)
            assert totp.verify(RFC_SECRET, code, now) is None

    def test_same_code_cannot_be_used_twice(self) -> None:
        now = 1111111109.0
        code = totp.code_for_step(RFC_SECRET, totp.step_at(now))
        accepted = totp.verify(RFC_SECRET, code, now)
        assert accepted is not None
        assert totp.verify(RFC_SECRET, code, now, last_used_step=accepted) is None

    def test_an_older_code_is_refused_after_a_newer_one_was_used(self) -> None:
        now = 1111111109.0
        step = totp.step_at(now)
        older = totp.code_for_step(RFC_SECRET, step - 1)
        assert totp.verify(RFC_SECRET, older, now, last_used_step=step) is None

    def test_typed_formatting_is_tolerated(self) -> None:
        now = 59.0
        assert totp.verify(RFC_SECRET, "287 082", now) is not None
        assert totp.verify(RFC_SECRET, " 287-082 ", now) is not None

    @pytest.mark.parametrize("typed", ["", "12345", "1234567", "abcdef", "28708２", "287082; x"])
    def test_wrong_shapes_are_refused(self, typed: str) -> None:
        assert totp.verify(RFC_SECRET, typed, 59.0) is None

    def test_wrong_code_is_refused(self) -> None:
        assert totp.verify(RFC_SECRET, "000000", 59.0) is None

    def test_provisioning_uri_has_what_an_app_needs(self) -> None:
        uri = totp.provisioning_uri("ABCDEFGH", "owner", "Bearproof")
        assert uri.startswith("otpauth://totp/Bearproof:owner?")
        assert "secret=ABCDEFGH" in uri
        assert "issuer=Bearproof" in uri
        assert "digits=6" in uri
        assert "period=30" in uri

    def test_provisioning_uri_escapes_the_label(self) -> None:
        uri = totp.provisioning_uri("ABCDEFGH", "a b&c", "My App")
        assert "My%20App:a%20b%26c" in uri


class TestRecovery:
    def test_codes_have_the_expected_shape_and_differ(self) -> None:
        codes = recovery.new_codes()
        assert len(codes) == recovery.COUNT
        assert len(set(codes)) == recovery.COUNT
        for code in codes:
            groups = code.split("-")
            assert [len(g) for g in groups] == [4, 4, 4, 4]
            assert recovery.normalise(code) == code.replace("-", "")

    def test_typing_style_does_not_matter(self) -> None:
        code = recovery.new_code()
        assert recovery.hash_code(code) == recovery.hash_code(code.lower())
        assert recovery.hash_code(code) == recovery.hash_code(code.replace("-", " "))

    def test_different_codes_hash_differently(self) -> None:
        a, b = recovery.new_code(), recovery.new_code()
        assert recovery.hash_code(a) != recovery.hash_code(b)

    @pytest.mark.parametrize(
        "typed", ["", "ABCD-EFGH", "ABCD-EFGH-IJKL-MN01", "ABCD EFGH IJKL MNO!"]
    )
    def test_invalid_codes_have_no_hash(self, typed: str) -> None:
        assert recovery.hash_code(typed) is None
