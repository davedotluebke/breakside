"""
Tests for token verification against the Supabase project's published signing
keys (auth/signing_keys.py and the public-key half of auth/jwt_validation.py).

Nothing here leaves this machine. The discovery document is served by a fake
that the tests can change, fail, slow down and count; the tests of the fetch
itself answer it from a stand-in transport, and a last few from a listener on
127.0.0.1. Keys are generated per run.

Run with: pytest breakside_server/test_signing_keys.py -v
"""

import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import logging
import os
import time
import zlib
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient

from main import app
from auth import jwt_validation, signing_keys

PROJECT_URL = "https://project.example.test"
KEYS_ADDRESS = PROJECT_URL + "/auth/v1/.well-known/jwks.json"
REAL_FETCH = signing_keys._fetch  # the ``published`` fixture puts a fake in its place
REAL_SAVED_FILE = signing_keys._saved_file  # conftest puts "no copy" in its place
SHARED_SECRET = "shared-secret-for-tests-" + "0123456789abcdef"  # 40 bytes, not a real one

EC_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_EC_KEY = ec.generate_private_key(ec.SECP256R1())
P384_KEY = ec.generate_private_key(ec.SECP384R1())
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
WEAK_RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=1024)


# =============================================================================
# Helpers
# =============================================================================

def public_jwk(private_key, kid, **overrides):
    """The public half as Supabase publishes it. An override of None removes a field."""
    public = private_key.public_key()
    if isinstance(private_key, rsa.RSAPrivateKey):
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public))
        jwk["alg"] = "RS256"
    else:
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(public))
        jwk["alg"] = "ES256"
    jwk.update({"kid": kid, "use": "sig", "key_ops": ["verify"], "ext": True})
    jwk.update(overrides)
    return {name: value for name, value in jwk.items() if value is not None}


def claims(user_id="keys-user-1", email="keys@example.test", *, expired=False, **extra):
    now = datetime.now(timezone.utc)
    lifetime = timedelta(hours=-1 if expired else 1)
    payload = {
        "sub": user_id,
        "email": email,
        "aud": "authenticated",
        "role": "authenticated",
        "iat": int((now - timedelta(hours=2)).timestamp()) if expired else int(now.timestamp()),
        "exp": int((now + lifetime).timestamp()),
    }
    payload.update(extra)
    return {name: value for name, value in payload.items() if value is not None}


def signed(private_key, kid, *, algorithm=None, **claim_overrides):
    """An access token signed with a private key, naming ``kid`` in its header."""
    if algorithm is None:
        algorithm = "RS256" if isinstance(private_key, rsa.RSAPrivateKey) else "ES256"
    headers = {} if kid is None else {"kid": kid}
    return jwt.encode(claims(**claim_overrides), private_key, algorithm=algorithm, headers=headers)


def shared_secret_token(secret=SHARED_SECRET, **claim_overrides):
    return jwt.encode(claims(**claim_overrides), secret, algorithm="HS256")


def _b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def hand_made(header: dict, payload: dict, mac_key: bytes = b"") -> str:
    """A token assembled by hand, for the shapes a library refuses to produce."""
    signing_input = _b64(json.dumps(header).encode()) + b"." + _b64(json.dumps(payload).encode())
    signature = hmac.new(mac_key, signing_input, hashlib.sha256).digest() if mac_key else b""
    return (signing_input + b"." + _b64(signature)).decode()


def mac_token(key: bytes, **header) -> str:
    """An HS256 token whose MAC was made with exactly ``key``, the empty key
    included (which ``hand_made`` cannot express)."""
    head = {"alg": "HS256", "typ": "JWT", **header}
    signing_input = _b64(json.dumps(head).encode()) + b"." + _b64(json.dumps(claims()).encode())
    signature = hmac.new(key, signing_input, hashlib.sha256).digest()
    return (signing_input + b"." + _b64(signature)).decode()


async def body(*chunks):
    """A response body that arrives in pieces, as one from the network does."""
    for chunk in chunks:
        yield chunk


def verify(token):
    return asyncio.run(jwt_validation.verify_supabase_token(token))


def rejected(token) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        verify(token)
    return caught.value


class Published:
    """Stands in for the project's discovery endpoint."""

    def __init__(self):
        self.document = {"keys": []}
        self.fetches = 0
        self.error = None
        self.gate = None  # an asyncio.Event a fetch waits on, when set

    def publish(self, *jwks):
        self.document = {"keys": list(jwks)}

    async def fetch(self):
        self.fetches += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        return signing_keys.parse_key_set(self.document)


class Clock:
    def __init__(self):
        self.now = 10_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Naps:
    """Stands in for the keeper's sleep. The keeper stops at every nap until
    the test lets that time pass, so a test walks its schedule step by step."""

    def __init__(self, clock):
        self.clock = clock
        self.asked = []
        self._woken = None

    async def __call__(self, seconds):
        self.asked.append(seconds)
        self._woken = asyncio.Event()
        await self._woken.wait()

    async def napping(self, count):
        """Wait until the keeper is in its ``count``-th nap; how long it asked for."""
        for _ in range(10_000):
            if len(self.asked) == count and self._woken is not None and not self._woken.is_set():
                return self.asked[-1]
            await asyncio.sleep(0)
        raise AssertionError(f"the keeper never reached nap {count} (naps so far: {self.asked})")

    def wake(self, after=None):
        """Let time pass (the nap's own length, unless told otherwise) and end the nap."""
        self.clock.advance(self.asked[-1] if after is None else after)
        self._woken.set()


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture(scope="module", autouse=True)
def isolated_data_dir(tmp_path_factory):
    """The end-to-end tests mirror a user record to disk; keep it out of the
    repo's real ``data/``. Same shape as the fixture in test_auth.py."""
    data_dir = tmp_path_factory.mktemp("signing_keys_test_data")

    import config
    from storage import (
        game_storage, team_storage, player_storage, user_storage,
        membership_storage, index_storage,
    )

    patches = [
        (config, "DATA_DIR", data_dir),
        (config, "GAMES_DIR", data_dir / "games"),
        (config, "TEAMS_DIR", data_dir / "teams"),
        (config, "PLAYERS_DIR", data_dir / "players"),
        (config, "USERS_DIR", data_dir / "users"),
        (config, "MEMBERSHIPS_DIR", data_dir / "memberships"),
        (config, "INDEX_FILE", data_dir / "index.json"),
        (game_storage, "GAMES_DIR", data_dir / "games"),
        (team_storage, "TEAMS_DIR", data_dir / "teams"),
        (player_storage, "PLAYERS_DIR", data_dir / "players"),
        (user_storage, "USERS_DIR", data_dir / "users"),
        (membership_storage, "MEMBERSHIPS_DIR", data_dir / "memberships"),
        (membership_storage, "INDEX_FILE", data_dir / "memberships" / "_index.json"),
        (index_storage, "INDEX_FILE", data_dir / "index.json"),
        (index_storage, "GAMES_DIR", data_dir / "games"),
        (index_storage, "TEAMS_DIR", data_dir / "teams"),
        (index_storage, "PLAYERS_DIR", data_dir / "players"),
    ]
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in patches]
    for mod, name, value in patches:
        if name.endswith("_DIR"):
            value.mkdir(parents=True, exist_ok=True)
        setattr(mod, name, value)

    app.dependency_overrides.clear()

    yield data_dir

    for mod, name, original in saved:
        setattr(mod, name, original)


@pytest.fixture(autouse=True)
def published(monkeypatch):
    """A server that verifies with public keys only, and the fake endpoint it
    fetches them from. Tests that want the shared secret as well set it."""
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    monkeypatch.setenv("SUPABASE_URL", PROJECT_URL)
    monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
    monkeypatch.setattr(jwt_validation, "SUPABASE_JWT_SECRET", "")

    signing_keys.reset()
    jwt_validation._accepted_kinds.clear()
    endpoint = Published()
    endpoint.publish(public_jwk(EC_KEY, "ec-1"))
    monkeypatch.setattr(signing_keys, "_fetch", endpoint.fetch)

    yield endpoint

    signing_keys.reset()
    jwt_validation._accepted_kinds.clear()


@pytest.fixture
def clock(monkeypatch):
    moved = Clock()
    monkeypatch.setattr(signing_keys, "_now", moved)
    return moved


@pytest.fixture
def client():
    return TestClient(app)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# =============================================================================
# Reading the published key set
# =============================================================================

class TestKeySetParsing:
    def test_a_p256_key_is_an_es256_key(self):
        keys = signing_keys.parse_key_set({"keys": [public_jwk(EC_KEY, "ec-1")]})
        assert list(keys) == ["ec-1"]
        assert keys["ec-1"].algorithm == "ES256"

    def test_an_rsa_key_is_an_rs256_key(self):
        keys = signing_keys.parse_key_set({"keys": [public_jwk(RSA_KEY, "rsa-1")]})
        assert keys["rsa-1"].algorithm == "RS256"

    def test_a_key_without_optional_fields_still_loads(self):
        bare = public_jwk(EC_KEY, "ec-bare", alg=None, use=None, key_ops=None, ext=None)
        assert signing_keys.parse_key_set({"keys": [bare]})["ec-bare"].algorithm == "ES256"

    @pytest.mark.parametrize("entry", [
        {"kty": "oct", "kid": "shared", "k": "c2VjcmV0", "alg": "HS256"},
        public_jwk(EC_KEY, "has-private-part", d="AAAA"),
        public_jwk(EC_KEY, "for-encryption", use="enc"),
        public_jwk(EC_KEY, "cannot-verify", key_ops=["sign"]),
        public_jwk(EC_KEY, "odd-key-ops", key_ops="verify"),
        public_jwk(EC_KEY, "ec-labelled-hmac", alg="HS256"),
        public_jwk(EC_KEY, "ec-labelled-rsa", alg="RS256"),
        public_jwk(RSA_KEY, "rsa-labelled-ec", alg="ES256"),
        public_jwk(P384_KEY, "other-curve", alg=None),
        public_jwk(WEAK_RSA_KEY, "short-rsa"),
        public_jwk(EC_KEY, "", alg="ES256"),
        public_jwk(EC_KEY, None),
        {"kty": "OKP", "crv": "Ed25519", "kid": "edwards", "x": "AAAA"},
        {"kty": "EC", "crv": "P-256", "kid": "broken", "x": "!!", "y": "!!"},
        "not-an-object",
    ])
    def test_anything_else_is_skipped_and_the_good_key_survives(self, entry):
        keys = signing_keys.parse_key_set({"keys": [entry, public_jwk(EC_KEY, "ec-1")]})
        assert list(keys) == ["ec-1"]

    def test_a_real_private_key_is_never_loaded(self):
        """Published by mistake, a private key would verify exactly like its
        public half, so nothing would look wrong. It is refused for what it is."""
        private_ec = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(EC_KEY))
        private_ec.update({"kid": "ec-private", "alg": "ES256", "use": "sig"})
        private_rsa = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(RSA_KEY))
        private_rsa.update({"kid": "rsa-private", "alg": "RS256", "use": "sig"})
        assert "d" in private_ec and "d" in private_rsa

        keys = signing_keys.parse_key_set(
            {"keys": [private_ec, private_rsa, public_jwk(EC_KEY, "ec-1")]})
        assert list(keys) == ["ec-1"]

    def test_entries_that_are_skipped_do_not_use_up_the_key_limit(self):
        skipped = [public_jwk(EC_KEY, f"for-encryption-{n}", use="enc")
                   for n in range(signing_keys.MAX_KEYS + 4)]
        keys = signing_keys.parse_key_set({"keys": skipped + [public_jwk(EC_KEY, "ec-1")]})
        assert list(keys) == ["ec-1"]

    def test_no_more_usable_keys_than_the_limit_are_kept(self, caplog):
        many = [public_jwk(EC_KEY, f"ec-{n}") for n in range(signing_keys.MAX_KEYS + 3)]
        keys = signing_keys.parse_key_set({"keys": many})
        assert list(keys) == [f"ec-{n}" for n in range(signing_keys.MAX_KEYS)]
        assert any("3 after those were left out" in r.getMessage() for r in caplog.records)

    def test_a_document_full_of_odd_entries_does_not_flood_the_log(self, caplog):
        odd = [public_jwk(EC_KEY, f"for-encryption-{n}", use="enc") for n in range(200)]
        assert signing_keys.parse_key_set({"keys": odd}) == {}
        one_by_one = [r for r in caplog.records if "Ignoring published key" in r.getMessage()]
        assert len(one_by_one) == signing_keys.IGNORED_ENTRIES_LOGGED_ONE_BY_ONE
        assert any(r.getMessage().startswith("195 more entries") for r in caplog.records)

    def test_a_key_that_cannot_be_loaded_leaves_no_traceback(self, caplog):
        broken = {"kty": "EC", "crv": "P-256", "kid": "broken", "x": "!!", "y": "!!"}
        signing_keys.parse_key_set({"keys": [broken]})
        lines = [r for r in caplog.records if "broken" in r.getMessage()]
        assert len(lines) == 1 and not lines[0].exc_info

    def test_the_first_key_wins_when_an_id_repeats(self):
        keys = signing_keys.parse_key_set(
            {"keys": [public_jwk(EC_KEY, "same"), public_jwk(RSA_KEY, "same")]})
        assert keys["same"].algorithm == "ES256"

    def test_an_empty_set_is_a_valid_answer(self):
        assert signing_keys.parse_key_set({"keys": []}) == {}

    @pytest.mark.parametrize("document", [{}, [], None, "keys", {"keys": {"kid": "x"}}])
    def test_a_document_that_is_not_a_key_set_raises(self, document):
        with pytest.raises(ValueError):
            signing_keys.parse_key_set(document)


class TestKeySetAddress:
    def test_https_project_url(self):
        assert signing_keys.jwks_url() == PROJECT_URL + "/auth/v1/.well-known/jwks.json"

    def test_trailing_slash_is_ignored(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_URL", PROJECT_URL + "/")
        assert signing_keys.jwks_url() == PROJECT_URL + "/auth/v1/.well-known/jwks.json"

    @pytest.mark.parametrize("url", ["http://127.0.0.1:54321", "http://localhost:54321", "http://[::1]:54321"])
    def test_plain_http_is_allowed_on_this_machine(self, monkeypatch, url):
        monkeypatch.setenv("SUPABASE_URL", url)
        assert signing_keys.jwks_url() == url + "/auth/v1/.well-known/jwks.json"

    @pytest.mark.parametrize("url", [
        "http://project.example.test",
        "http://localhost.example.test",
        "ftp://project.example.test",
        "project.example.test",
        "https://",
        "https://[::1",
        "https:///auth",
    ])
    def test_anything_else_is_refused(self, monkeypatch, url):
        monkeypatch.setenv("SUPABASE_URL", url)
        assert signing_keys.jwks_url() is None
        assert signing_keys.configured() is False

    def test_no_url_means_not_configured(self, monkeypatch):
        import config
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "")
        assert signing_keys.configured() is False

    def test_the_config_constant_is_used_when_the_environment_is_silent(self, monkeypatch):
        import config
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "https://from-config.example.test")
        assert signing_keys.jwks_url().startswith("https://from-config.example.test/")


# =============================================================================
# Tokens signed with a published key
# =============================================================================

class TestPublicKeyTokens:
    def test_an_es256_token_is_accepted(self, published):
        user = verify(signed(EC_KEY, "ec-1", user_id="u-es", email="es@example.test"))
        assert user["id"] == "u-es"
        assert user["email"] == "es@example.test"
        assert user["role"] == "authenticated"
        assert published.fetches == 1

    def test_an_rs256_token_is_accepted(self, published):
        published.publish(public_jwk(RSA_KEY, "rsa-1"))
        assert verify(signed(RSA_KEY, "rsa-1", user_id="u-rs"))["id"] == "u-rs"

    def test_the_key_set_is_fetched_once_not_per_token(self, published):
        for _ in range(5):
            verify(signed(EC_KEY, "ec-1"))
        assert published.fetches == 1

    def test_expired(self):
        error = rejected(signed(EC_KEY, "ec-1", expired=True))
        assert error.status_code == 401
        assert "expired" in error.detail.lower()

    def test_wrong_audience(self):
        error = rejected(signed(EC_KEY, "ec-1", aud="somebody-else"))
        assert error.status_code == 401
        assert "audience" in error.detail.lower()

    def test_no_audience(self):
        assert rejected(signed(EC_KEY, "ec-1", aud=None)).status_code == 401

    def test_a_token_that_never_expires_is_refused(self):
        assert rejected(signed(EC_KEY, "ec-1", exp=None)).status_code == 401

    def test_no_user_id(self):
        error = rejected(signed(EC_KEY, "ec-1", sub=None))
        assert error.status_code == 401
        assert "user id" in error.detail.lower()

    def test_signed_with_a_different_key_under_a_published_id(self):
        assert rejected(signed(OTHER_EC_KEY, "ec-1")).status_code == 401

    def test_a_tampered_payload(self):
        head, payload, signature = signed(EC_KEY, "ec-1", user_id="honest").split(".")
        forged = _b64(json.dumps(claims(user_id="somebody-else")).encode()).decode()
        assert rejected(".".join([head, forged, signature])).status_code == 401

    def test_no_key_id_is_refused_without_a_fetch(self, published):
        error = rejected(signed(EC_KEY, None))
        assert error.status_code == 401
        assert published.fetches == 0

    def test_garbage_is_refused_without_a_fetch(self, published):
        for junk in ("", "abc", "a.b.c", "....", "eyJhbGciOiJFUzI1NiJ9"):
            assert rejected(junk).status_code == 401
        assert published.fetches == 0

    def test_an_unexpected_error_while_reading_the_header_is_a_401(self, monkeypatch, caplog):
        def explode(token):
            raise RuntimeError("not something PyJWT is known to raise")

        monkeypatch.setattr(jwt_validation.jwt, "get_unverified_header", explode)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 401

        # One line naming the kind of error. A caller can repeat this at will,
        # so no traceback and nothing of the token.
        lines = [r for r in caplog.records if "reading a token header" in r.getMessage()]
        assert len(lines) == 1
        assert "RuntimeError" in lines[0].getMessage()
        assert not lines[0].exc_info

    def test_a_header_nested_too_deep_to_parse_is_a_401(self, caplog):
        nested = "[" * 100_000 + "]" * 100_000
        token = _b64(('{"alg": "ES256", "kid": ' + nested + "}").encode()).decode() + ".e30.AAAA"
        assert rejected(token).status_code == 401
        assert not any(r.exc_info for r in caplog.records)

    def test_an_unexpected_error_while_verifying_is_a_401_without_a_traceback(
        self, monkeypatch, caplog
    ):
        def explode(*args, **kwargs):
            raise RuntimeError("not something PyJWT is known to raise")

        monkeypatch.setattr(jwt_validation.jwt, "decode", explode)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 401
        lines = [r for r in caplog.records if "verifying a token" in r.getMessage()]
        assert len(lines) == 1 and not lines[0].exc_info

    def test_public_key_tokens_are_refused_when_no_project_url_is_set(self, monkeypatch, published):
        import config
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "")
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        error = rejected(signed(EC_KEY, "ec-1"))
        assert error.status_code == 401
        assert published.fetches == 0


class TestClockDifference:
    """Two machines never agree to the second. A token stamped a few seconds
    ahead of this server's clock is a good token; one stamped minutes ahead is
    not, and neither is one that ran out a minute ago. Both kinds of token
    are checked the same way."""

    @pytest.fixture(params=["public key", "shared secret"])
    def minted(self, request, monkeypatch):
        if request.param == "shared secret":
            monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
            return shared_secret_token
        return lambda **overrides: signed(EC_KEY, "ec-1", **overrides)

    def test_stamped_a_few_seconds_ahead_of_this_clock(self, minted):
        ahead = int(time.time()) + 10
        assert verify(minted(iat=ahead, nbf=ahead, user_id="ahead"))["id"] == "ahead"

    def test_stamped_minutes_ahead(self, minted):
        ahead = int(time.time()) + 300
        assert rejected(minted(iat=ahead)).status_code == 401
        assert rejected(minted(nbf=ahead)).status_code == 401

    def test_run_out_a_few_seconds_ago(self, minted):
        just_now = int(time.time()) - 10
        assert verify(minted(exp=just_now, user_id="just-now"))["id"] == "just-now"

    def test_run_out_a_minute_ago(self, minted):
        error = rejected(minted(exp=int(time.time()) - 90))
        assert error.status_code == 401
        assert "expired" in error.detail.lower()

    def test_the_allowance_is_seconds_not_minutes(self):
        assert 0 < jwt_validation.CLOCK_LEEWAY_SECONDS <= 60


class TestSharedSecretTokens:
    @pytest.fixture(autouse=True)
    def with_the_secret(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)

    def test_one_with_an_expiry_is_accepted(self):
        assert verify(shared_secret_token(user_id="old-kind"))["id"] == "old-kind"

    def test_one_that_never_expires_is_refused(self):
        """Supabase never issues one. A token without an end would be good
        for as long as the secret is, whatever happens to the session."""
        assert rejected(shared_secret_token(exp=None)).status_code == 401

    def test_an_expiry_that_is_not_a_number_is_refused(self):
        assert rejected(shared_secret_token(exp="never")).status_code == 401


class TestATokenCannotChooseItsCheck:
    """The classic confusions: each must fail, whatever else is configured."""

    @pytest.fixture(autouse=True)
    def both_key_types_published(self, published):
        published.publish(public_jwk(EC_KEY, "ec-1"), public_jwk(RSA_KEY, "rsa-1"))

    @pytest.fixture
    def signature_checks(self, monkeypatch):
        """The algorithm of every signature check the server attempts."""
        attempted = []
        real_decode = jwt_validation._decode

        def watched(token, key, algorithm, **kwargs):
            attempted.append(algorithm)
            return real_decode(token, key, algorithm, **kwargs)

        monkeypatch.setattr(jwt_validation, "_decode", watched)
        return attempted

    def _public_pem(self, private_key) -> bytes:
        return private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)

    @pytest.mark.parametrize("with_shared_secret", [False, True])
    def test_hs256_keyed_with_a_published_public_key(self, monkeypatch, with_shared_secret):
        """The public key is public. It must never work as an HMAC secret."""
        if with_shared_secret:
            monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        for private_key, kid in ((EC_KEY, "ec-1"), (RSA_KEY, "rsa-1")):
            token = hand_made(
                {"alg": "HS256", "typ": "JWT", "kid": kid}, claims(), self._public_pem(private_key))
            assert rejected(token).status_code == 401

    def test_rs256_token_naming_the_elliptic_curve_key(self, signature_checks):
        error = rejected(signed(RSA_KEY, "ec-1"))
        assert error.status_code == 401
        # Refused by this server's own comparison of the two. No signature
        # check is attempted, so the refusal does not rest on what the JWT
        # library makes of a key of the wrong type.
        assert error.detail == "Invalid token: algorithm does not match the signing key"
        assert signature_checks == []

    def test_es256_token_naming_the_rsa_key(self, signature_checks):
        error = rejected(signed(EC_KEY, "rsa-1"))
        assert error.status_code == 401
        assert error.detail == "Invalid token: algorithm does not match the signing key"
        assert signature_checks == []

    def test_a_public_key_token_is_checked_once_with_its_keys_algorithm(self, signature_checks):
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert verify(signed(RSA_KEY, "rsa-1"))["id"] == "keys-user-1"
        assert signature_checks == ["ES256", "RS256"]

    @pytest.mark.parametrize("algorithm", ["none", "None", "NONE", "HS384", "HS512", "ES384", "PS256", "EdDSA", "", None, ["ES256"], 256])
    def test_other_algorithms_are_refused(self, published, algorithm):
        token = hand_made({"alg": algorithm, "typ": "JWT", "kid": "ec-1"}, claims())
        assert rejected(token).status_code == 401
        assert published.fetches == 0

    def test_shared_secret_tokens_are_refused_once_the_secret_is_unset(self):
        error = rejected(shared_secret_token())
        assert error.status_code == 401

    def test_with_no_secret_set_the_empty_key_is_not_a_key(self, published, signature_checks):
        """No secret configured must mean "no HS256 at all", never "HS256
        with nothing as the key", which anyone could produce. The refusal is
        this server's own: no signature check is even attempted, so it does
        not rest on what the JWT library makes of an empty key."""
        assert rejected(mac_token(b"")).status_code == 401
        assert rejected(mac_token(b"", kid="ec-1")).status_code == 401
        assert signature_checks == []
        assert published.fetches == 0

    @pytest.mark.parametrize("configured", ["", " ", "\t\n", '""', "''", "changeme", "x" * 31])
    def test_a_blank_or_short_secret_is_not_a_key(self, monkeypatch, configured):
        """What is left in a config file once the real secret is taken out:
        nothing, a blank, a pair of quotes, a placeholder. Each would be a key
        that anyone can guess."""
        monkeypatch.setenv("SUPABASE_JWT_SECRET", configured)
        assert jwt_validation.get_jwt_secret() == ""
        for guess in {configured, configured.strip(), ""}:
            assert rejected(mac_token(guess.encode())).status_code == 401

    def test_a_secret_of_the_minimum_length_is_one(self, monkeypatch):
        secret = "x" * jwt_validation.MIN_SHARED_SECRET_BYTES
        monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
        assert verify(mac_token(secret.encode()))["id"] == "keys-user-1"

    def test_a_key_the_token_brings_along_is_ignored(self, published):
        """jwk, jku, x5u, x5c: a token may say where its key is to be found.
        The only key that counts is the published one with its kid."""
        own_key = public_jwk(OTHER_EC_KEY, "ec-1")
        for extra in (
            {"jwk": own_key},
            {"jku": "https://attacker.example.test/jwks.json"},
            {"x5u": "https://attacker.example.test/cert.pem"},
            {"x5c": ["AAAA"]},
        ):
            token = jwt.encode(
                claims(), OTHER_EC_KEY, algorithm="ES256", headers={"kid": "ec-1", **extra})
            assert rejected(token).status_code == 401, extra
        assert published.fetches == 1

    def test_a_shared_secret_token_signed_with_the_wrong_secret(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        assert rejected(shared_secret_token(secret="another-secret-" + "x" * 32)).status_code == 401

    def test_a_non_string_key_id(self):
        token = hand_made({"alg": "ES256", "typ": "JWT", "kid": ["ec-1"]}, claims())
        assert rejected(token).status_code == 401


# =============================================================================
# The key set over time: unknown keys, outages, rotation, revocation
# =============================================================================

class TestKeySetLifecycle:
    def test_an_unknown_key_is_refused_and_fetches_are_rate_limited(self, published, clock):
        for _ in range(20):
            error = rejected(signed(OTHER_EC_KEY, "made-up"))
            assert error.status_code == 401
            assert "unknown signing key" in error.detail
        assert published.fetches == 1

        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert rejected(signed(OTHER_EC_KEY, "made-up")).status_code == 401
        assert published.fetches == 2

    def test_a_known_key_still_verifies_while_junk_arrives(self, published, clock):
        verify(signed(EC_KEY, "ec-1"))
        for _ in range(5):
            rejected(signed(OTHER_EC_KEY, "made-up"))
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_retry_after_says_when_the_next_attempt_can_be(self, published, clock):
        published.error = OSError("network is unreachable")
        token = signed(EC_KEY, "ec-1")
        assert rejected(token).headers["Retry-After"] == "5"     # first failure
        clock.advance(2)
        assert rejected(token).headers["Retry-After"] == "3"     # same attempt, 2s later
        clock.advance(3)
        assert rejected(token).headers["Retry-After"] == "10"    # second failure
        for _ in range(6):
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)
            last = rejected(token).headers["Retry-After"]
        assert last == str(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)   # never more than a minute

    @pytest.mark.parametrize("next_attempt_in, expected", [
        (None, 1), (-30, 1), (0, 1), (0.2, 1), (4.1, 5), (60, 60), (3600, 60),
    ])
    def test_retry_after_stays_between_a_second_and_a_minute(
        self, monkeypatch, clock, next_attempt_in, expected
    ):
        """Whatever the schedule holds: never "retry at once", never a wait
        longer than the server itself would leave the endpoint alone."""
        monkeypatch.setattr(
            signing_keys, "_next_fetch_at",
            None if next_attempt_in is None else clock.now + next_attempt_in)
        assert signing_keys.retry_after_seconds() == expected

    def test_unreachable_at_first_is_a_503_not_a_401(self, published, clock):
        published.error = OSError("network is unreachable")
        error = rejected(signed(EC_KEY, "ec-1"))
        assert error.status_code == 503
        assert error.headers["Retry-After"] == "5"

        # Still inside the rate limit: no second fetch, same answer.
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503
        assert published.fetches == 1

        published.error = None
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_a_failed_fetch_is_retried_sooner_and_then_backs_off(self, published, clock):
        """5, 10, 20, 40 seconds, then the usual minute."""
        published.error = OSError("network is unreachable")
        token = signed(EC_KEY, "ec-1")
        assert rejected(token).status_code == 503
        assert published.fetches == 1

        for delay in (5, 10, 20, 40, 60, 60):
            clock.advance(delay - 1)
            assert rejected(token).status_code == 503
            assert published.fetches == 1, f"fetched before {delay}s had passed"
            clock.advance(1)
            assert rejected(token).status_code == 503
            assert published.fetches == 2, f"did not fetch once {delay}s had passed"
            published.fetches = 1

        # One good fetch puts the limit back to a minute.
        published.error = None
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)
        assert verify(token)["id"] == "keys-user-1"
        fetches = published.fetches
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES - 1)
        assert rejected(signed(OTHER_EC_KEY, "made-up")).status_code == 401
        assert published.fetches == fetches

    def test_a_fetch_that_hangs_is_given_up_on(self, monkeypatch, published):
        monkeypatch.setattr(signing_keys, "FETCH_DEADLINE_SECONDS", 0.05)

        async def scenario():
            published.gate = asyncio.Event()  # never set: the endpoint never answers
            started = time.monotonic()
            with pytest.raises(HTTPException) as caught:
                await jwt_validation.verify_supabase_token(signed(EC_KEY, "ec-1"))
            return caught.value, time.monotonic() - started

        error, took = asyncio.run(scenario())
        assert error.status_code == 503
        assert took < 2.0

    def test_an_outage_does_not_discard_the_keys_in_memory(self, published, clock):
        """Not just "the token that starts the failing refresh still passes":
        the keys must still be there after fetches have failed."""
        token = signed(EC_KEY, "ec-1")

        async def scenario():
            await jwt_validation.verify_supabase_token(token)
            published.error = OSError("network is unreachable")
            for _ in range(7):  # more than a day of failed refreshes
                clock.advance(4 * 3600)
                # Served from memory; this check starts a refresh, which fails.
                await jwt_validation.verify_supabase_token(token)
                await signing_keys._background
            return await jwt_validation.verify_supabase_token(token)

        assert asyncio.run(scenario())["id"] == "keys-user-1"
        assert published.fetches == 8
        assert signing_keys._failures_in_a_row == 7

    def test_during_an_outage_a_new_key_is_a_503(self, published, clock):
        verify(signed(EC_KEY, "ec-1"))
        published.error = OSError("network is unreachable")
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert rejected(signed(OTHER_EC_KEY, "ec-2")).status_code == 503
        # ...and the key that was known before the outage still verifies.
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_shared_secret_tokens_do_not_depend_on_the_key_endpoint(
        self, monkeypatch, published, clock
    ):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        published.error = OSError("network is unreachable")
        for _ in range(3):
            assert verify(shared_secret_token(user_id="on-the-secret"))["id"] == "on-the-secret"
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)

    def test_a_long_outage_is_not_logged_once_a_minute(self, published, clock, caplog):
        published.error = OSError("network is unreachable")
        token = signed(EC_KEY, "ec-1")
        for _ in range(65):
            rejected(token)
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)
        assert published.fetches == 65

        lines = [r.getMessage() for r in caplog.records if "Could not fetch" in r.getMessage()]
        # The first five, then the 30th and the 60th.
        assert len(lines) == signing_keys.FAILURES_LOGGED_ONE_BY_ONE + 2
        assert "OSError: network is unreachable" in lines[0]
        assert lines[-1].endswith("Failed attempts in a row: 60.")

    def test_the_log_says_when_the_endpoint_is_back(self, published, clock, caplog):
        """Also when the keys are the same as before the outage: without this
        line the log would end on "could not fetch"."""
        caplog.set_level(logging.INFO)
        assert asyncio.run(signing_keys.refresh()) is True
        published.error = OSError("network is unreachable")
        for wait in (signing_keys.MIN_SECONDS_BETWEEN_FETCHES, 5):
            clock.advance(wait)
            assert asyncio.run(signing_keys.refresh()) is False
        published.error = None
        clock.advance(10)
        assert asyncio.run(signing_keys.refresh()) is True
        assert any(
            r.getMessage() == "Supabase signing keys loaded again after 2 failed attempts: ec-1 (ES256)"
            for r in caplog.records)

    def test_a_failure_without_a_message_is_still_named(self, published, caplog):
        published.error = TimeoutError()
        rejected(signed(EC_KEY, "ec-1"))
        assert any("(TimeoutError)" in r.getMessage() for r in caplog.records)

    def test_rotation_a_token_naming_a_new_key_triggers_one_fetch(self, published, clock):
        verify(signed(EC_KEY, "ec-1"))
        published.publish(public_jwk(EC_KEY, "ec-1"), public_jwk(OTHER_EC_KEY, "ec-2"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)

        assert verify(signed(OTHER_EC_KEY, "ec-2", user_id="after-rotation"))["id"] == "after-rotation"
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"  # old tokens stay valid
        assert published.fetches == 2

    def test_revocation_a_key_dropped_from_the_set_stops_verifying(self, published, clock):
        token = signed(EC_KEY, "ec-1")

        async def scenario():
            await jwt_validation.verify_supabase_token(token)
            published.publish()  # the project revokes the key
            clock.advance(signing_keys.REFRESH_AFTER_SECONDS + 1)

            # Served from memory once more; that check starts the refresh.
            await jwt_validation.verify_supabase_token(token)
            await signing_keys._background

            with pytest.raises(HTTPException) as caught:
                await jwt_validation.verify_supabase_token(token)
            return caught.value

        error = asyncio.run(scenario())
        assert error.status_code == 401
        assert published.fetches == 2

    def test_the_log_names_a_key_that_is_no_longer_published(self, published, clock, caplog):
        caplog.set_level(logging.INFO)
        published.publish(public_jwk(EC_KEY, "ec-1"), public_jwk(OTHER_EC_KEY, "ec-2"))
        asyncio.run(signing_keys.refresh())

        published.publish(public_jwk(OTHER_EC_KEY, "ec-2"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)
        asyncio.run(signing_keys.refresh())
        assert any(
            r.getMessage() == "Supabase signing keys loaded: ec-2 (ES256). No longer published: ec-1"
            for r in caplog.records)

        published.publish()
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)
        asyncio.run(signing_keys.refresh())
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("no longer publishes any signing key (it published: ec-2)" in line for line in warnings)

    def test_an_unchanged_set_is_loaded_quietly(self, published, clock, caplog):
        caplog.set_level(logging.INFO)
        for _ in range(4):
            asyncio.run(signing_keys.refresh())
            clock.advance(signing_keys.REFRESH_AFTER_SECONDS)
        assert published.fetches == 4
        assert len([r for r in caplog.records if "signing keys loaded" in r.getMessage()]) == 1

    def test_a_fresh_set_is_not_refetched(self, published, clock):
        async def scenario():
            await jwt_validation.verify_supabase_token(signed(EC_KEY, "ec-1"))
            clock.advance(signing_keys.REFRESH_AFTER_SECONDS - 1)
            await jwt_validation.verify_supabase_token(signed(EC_KEY, "ec-1"))
            return signing_keys._background

        assert asyncio.run(scenario()) is None
        assert published.fetches == 1

    def test_requests_waiting_for_the_same_key_share_one_fetch(self, published):
        token = signed(EC_KEY, "ec-1")

        async def scenario():
            published.gate = asyncio.Event()
            waiting = [asyncio.create_task(jwt_validation.verify_supabase_token(token)) for _ in range(8)]
            await asyncio.sleep(0.05)
            in_flight = published.fetches
            published.gate.set()
            users = await asyncio.gather(*waiting)
            return in_flight, users

        in_flight, users = asyncio.run(scenario())
        assert in_flight == 1
        assert published.fetches == 1
        assert [user["id"] for user in users] == ["keys-user-1"] * 8

    def test_a_cancelled_fetch_does_not_use_up_the_rate_limit(self, published):
        token = signed(EC_KEY, "ec-1")

        async def scenario():
            published.gate = asyncio.Event()
            first = asyncio.create_task(jwt_validation.verify_supabase_token(token))
            await asyncio.sleep(0.05)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            published.gate = None
            return await jwt_validation.verify_supabase_token(token)

        assert asyncio.run(scenario())["id"] == "keys-user-1"
        assert published.fetches == 2

    def test_a_waiting_request_takes_over_a_cancelled_fetch(self, published):
        token = signed(EC_KEY, "ec-1")

        async def scenario():
            published.gate = asyncio.Event()
            first = asyncio.create_task(jwt_validation.verify_supabase_token(token))
            await asyncio.sleep(0.05)   # the first is fetching
            second = asyncio.create_task(jwt_validation.verify_supabase_token(token))
            await asyncio.sleep(0.05)   # the second waits for it
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            await asyncio.sleep(0.05)   # the second has started a fetch of its own
            in_flight = published.fetches
            published.gate.set()
            return in_flight, await second

        in_flight, user = asyncio.run(scenario())
        assert in_flight == 2
        assert user["id"] == "keys-user-1"

    def test_shared_secret_traffic_keeps_the_key_set_loaded(self, monkeypatch, published):
        """While every session is still on the shared secret, the server
        already learns the public key the project will rotate to."""
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)

        async def scenario():
            await jwt_validation.verify_supabase_token(shared_secret_token())
            await signing_keys._background

        asyncio.run(scenario())
        assert published.fetches == 1
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert published.fetches == 1

    def test_an_accepted_token_starts_nothing_while_a_fetch_is_in_flight(
        self, monkeypatch, published
    ):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)

        async def scenario():
            published.gate = asyncio.Event()
            waiting = asyncio.create_task(
                jwt_validation.verify_supabase_token(signed(EC_KEY, "ec-1")))
            await asyncio.sleep(0.05)  # that request is fetching the key set
            await jwt_validation.verify_supabase_token(shared_secret_token())
            started = signing_keys._background
            published.gate.set()
            await waiting
            return started

        assert asyncio.run(scenario()) is None
        assert published.fetches == 1

    def test_an_accepted_token_starts_nothing_while_the_rate_limit_holds(
        self, monkeypatch, published
    ):
        """With the key endpoint down, signed-in requests must not each start
        a task that can only find out it is too soon to fetch."""
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        published.error = OSError("network is unreachable")

        async def scenario():
            await jwt_validation.verify_supabase_token(shared_secret_token())
            the_attempt = signing_keys._background
            await the_attempt  # it fails; the next may start in five seconds
            await jwt_validation.verify_supabase_token(shared_secret_token())
            return signing_keys._background is the_attempt

        assert asyncio.run(scenario()) is True
        assert published.fetches == 1


class TestKeptCurrentWithoutTraffic:
    """The keeper (``signing_keys.start``): the key set follows the project on
    a schedule, whether or not a single request arrives."""

    @pytest.fixture
    def naps(self, monkeypatch, clock):
        stand_in = Naps(clock)
        monkeypatch.setattr(signing_keys, "_sleep", stand_in)
        return stand_in

    def _run(self, scenario):
        async def with_shutdown():
            try:
                return await scenario()
            finally:
                await signing_keys.shutdown()

        return asyncio.run(with_shutdown())

    def test_it_fetches_at_once_and_again_ten_minutes_later(self, published, naps):
        async def scenario():
            signing_keys.start()
            first_nap = await naps.napping(1)
            fetched_by_then = published.fetches
            naps.wake()
            return first_nap, fetched_by_then, await naps.napping(2)

        first_nap, fetched_by_then, second_nap = self._run(scenario)
        assert fetched_by_then == 1
        assert first_nap == second_nap == signing_keys.REFRESH_AFTER_SECONDS
        assert published.fetches == 2

    def test_a_revoked_key_stops_verifying_on_an_idle_server(self, published, naps):
        """Nobody is signed in between the revocation and the token that tries
        its luck: no accepted token ever triggers a refresh."""
        token = signed(EC_KEY, "ec-1")

        async def scenario():
            signing_keys.start()
            await naps.napping(1)
            published.publish()  # revoked at Supabase
            naps.wake()
            await naps.napping(2)
            with pytest.raises(HTTPException) as caught:
                await jwt_validation.verify_supabase_token(token)
            return caught.value

        assert self._run(scenario).status_code == 401
        assert published.fetches == 2

    def test_a_new_key_becomes_known_on_an_idle_server(self, published, naps):
        async def scenario():
            signing_keys.start()
            await naps.napping(1)
            published.publish(public_jwk(EC_KEY, "ec-1"), public_jwk(OTHER_EC_KEY, "ec-2"))
            naps.wake()
            await naps.napping(2)
            return await jwt_validation.verify_supabase_token(
                signed(OTHER_EC_KEY, "ec-2", user_id="on-the-standby-key"))

        assert self._run(scenario)["id"] == "on-the-standby-key"
        assert published.fetches == 2  # the keeper's two; the token itself caused none

    def test_a_failed_fetch_is_retried_on_the_back_off_schedule(self, published, naps):
        published.error = OSError("network is unreachable")

        async def scenario():
            signing_keys.start()
            for nap in range(1, 7):
                await naps.napping(nap)
                naps.wake()
            await naps.napping(7)
            published.error = None
            naps.wake()
            return await naps.napping(8)

        assert self._run(scenario) == signing_keys.REFRESH_AFTER_SECONDS
        assert naps.asked[:7] == [5, 10, 20, 40, 60, 60, 60]
        assert published.fetches == 8

    def test_a_fetch_made_for_a_token_moves_the_schedule(self, published, clock, naps):
        async def scenario():
            signing_keys.start()
            await naps.napping(1)
            clock.advance(300)
            with pytest.raises(HTTPException):  # an unknown key: fetched on the spot
                await jwt_validation.verify_supabase_token(signed(OTHER_EC_KEY, "made-up"))
            naps.wake(after=300)  # ten minutes after the keeper's own fetch
            return await naps.napping(2)

        assert self._run(scenario) == 300  # it waits out the rest, and fetches nothing
        assert published.fetches == 2

    def test_it_outlives_an_unexpected_failure(self, published, naps, monkeypatch, caplog):
        real_refresh = signing_keys.refresh

        async def broken():
            raise RuntimeError("a bug, not a failed fetch")

        async def scenario():
            monkeypatch.setattr(signing_keys, "refresh", broken)
            signing_keys.start()
            first_nap = await naps.napping(1)
            monkeypatch.setattr(signing_keys, "refresh", real_refresh)
            naps.wake()
            await naps.napping(2)
            return first_nap

        assert self._run(scenario) == signing_keys.MIN_SECONDS_BETWEEN_FETCHES
        assert published.fetches == 1
        assert any("carries on" in r.getMessage() for r in caplog.records)

    def test_it_never_spins(self, published, naps, monkeypatch):
        """Whatever the schedule works out to, the keeper sleeps a second at least."""
        monkeypatch.setattr(signing_keys, "_refresh_due_in", lambda: -1.0)

        async def scenario():
            signing_keys.start()
            return await naps.napping(1)

        assert self._run(scenario) == 1.0

    def test_starting_twice_runs_one_keeper_and_shutdown_ends_it(self, published, naps):
        async def scenario():
            signing_keys.start()
            keeper = signing_keys._keeper
            signing_keys.start()
            the_same = signing_keys._keeper is keeper
            await naps.napping(1)
            await signing_keys.shutdown()
            return the_same, keeper.cancelled(), signing_keys._keeper

        assert self._run(scenario) == (True, True, None)
        assert published.fetches == 1

    def test_shutdown_ends_a_fetch_that_is_in_flight(self, published):
        async def scenario():
            published.gate = asyncio.Event()  # never set: the endpoint does not answer
            signing_keys.start()
            keeper = signing_keys._keeper
            while published.fetches == 0:
                await asyncio.sleep(0)
            await signing_keys.shutdown()
            return keeper.cancelled()

        assert asyncio.run(scenario()) is True
        assert signing_keys._next_fetch_at is None  # a cancelled fetch did not happen

    def test_nothing_starts_without_a_usable_project_url(self, monkeypatch, published, naps):
        monkeypatch.setenv("SUPABASE_URL", "http://project.example.test")

        async def scenario():
            signing_keys.start()
            return signing_keys._keeper

        assert self._run(scenario) is None
        assert published.fetches == 0


class TestFetchingTheDocument:
    """The real fetch, with a transport that answers in place of the network."""

    @pytest.fixture(autouse=True)
    def real_fetch(self, monkeypatch, published):
        monkeypatch.setattr(signing_keys, "_fetch", REAL_FETCH)

    def _answer(self, monkeypatch, handler):
        """Answer every request with ``handler(request)``; returns the requests seen."""
        import httpx

        seen = []

        def answering(request):
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(signing_keys, "_transport", httpx.MockTransport(answering))
        return seen

    def _serve(self, monkeypatch, content, status=200, **headers):
        import httpx

        if isinstance(content, (dict, list)):
            content = json.dumps(content).encode()
        return self._answer(
            monkeypatch, lambda request: httpx.Response(status, headers=headers, content=body(content)))

    def test_fetches_the_well_known_address_and_asks_for_no_compression(self, monkeypatch):
        seen = self._serve(monkeypatch, {"keys": [public_jwk(EC_KEY, "ec-1")]})
        assert asyncio.run(signing_keys.refresh()) is True
        assert str(seen[0].url) == KEYS_ADDRESS
        assert seen[0].method == "GET"
        assert seen[0].headers["accept-encoding"] == "identity"
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert len(seen) == 1

    def test_a_redirect_is_not_followed(self, monkeypatch):
        import httpx

        elsewhere = "https://elsewhere.example.test/jwks.json"

        def handler(request):
            if str(request.url) == elsewhere:
                keys = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode()
                return httpx.Response(200, content=body(keys))
            return httpx.Response(302, headers={"location": elsewhere})

        seen = self._answer(monkeypatch, handler)
        assert asyncio.run(signing_keys.refresh()) is False
        assert [str(request.url) for request in seen] == [KEYS_ADDRESS]

    def test_the_client_follows_no_redirect_and_times_every_operation(self):
        import httpx

        async def settings():
            async with signing_keys._http_client() as client:
                return client.follow_redirects, client.timeout

        follows, timeout = asyncio.run(settings())
        assert follows is False
        assert timeout == httpx.Timeout(signing_keys.FETCH_TIMEOUT_SECONDS)

    @pytest.mark.parametrize("status", [301, 302, 401, 404, 500, 503])
    def test_any_status_but_200_is_a_failed_fetch(self, monkeypatch, status):
        self._serve(monkeypatch, {"keys": [public_jwk(EC_KEY, "ec-1")]}, status=status)
        assert asyncio.run(signing_keys.refresh()) is False
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_a_body_that_is_not_json_is_a_failed_fetch(self, monkeypatch):
        self._serve(monkeypatch, b"<html>maintenance</html>")
        assert asyncio.run(signing_keys.refresh()) is False

    def test_a_body_that_is_not_a_key_set_is_a_failed_fetch(self, monkeypatch):
        self._serve(monkeypatch, {"error": "nope"})
        assert asyncio.run(signing_keys.refresh()) is False

    def _padded_to(self, size) -> bytes:
        """A valid key set of exactly ``size`` bytes."""
        document = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")], "padding": ""})
        padded = document[:-2] + "x" * (size - len(document)) + '"}'
        assert len(padded) == size
        return padded.encode()

    def test_a_document_of_exactly_the_size_limit_is_read(self, monkeypatch):
        self._serve(monkeypatch, self._padded_to(signing_keys.MAX_DOCUMENT_BYTES))
        assert asyncio.run(signing_keys.refresh()) is True

    def test_one_byte_more_is_a_failed_fetch(self, monkeypatch, caplog):
        self._serve(monkeypatch, self._padded_to(signing_keys.MAX_DOCUMENT_BYTES + 1))
        assert asyncio.run(signing_keys.refresh()) is False
        assert any("document too large" in r.getMessage() for r in caplog.records)

    def test_a_declared_oversize_is_refused_before_the_body_is_read(self, monkeypatch):
        import httpx

        pulled = []

        async def never_wanted():
            pulled.append(1)
            yield b'{"keys": []}'

        self._answer(monkeypatch, lambda request: httpx.Response(
            200,
            headers={"content-length": str(signing_keys.MAX_DOCUMENT_BYTES + 1)},
            content=never_wanted(),
        ))
        assert asyncio.run(signing_keys.refresh()) is False
        assert pulled == []

    def test_an_endless_body_is_dropped_at_the_limit_not_collected(self, monkeypatch):
        import httpx

        pulled = []

        async def endless():
            while True:
                pulled.append(1)
                yield b"x" * 16384

        self._answer(monkeypatch, lambda request: httpx.Response(200, content=endless()))
        assert asyncio.run(signing_keys.refresh()) is False
        assert len(pulled) == signing_keys.MAX_DOCUMENT_BYTES // 16384 + 1

    @pytest.mark.parametrize("encoding, pack", [("gzip", gzip.compress), ("deflate", zlib.compress)])
    def test_an_answer_that_is_compressed_anyway_is_still_read(self, monkeypatch, encoding, pack):
        packed = pack(json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode())
        self._serve(monkeypatch, packed, **{"content-encoding": encoding})
        assert asyncio.run(signing_keys.refresh()) is True
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_a_small_compressed_body_cannot_unfold_into_a_large_one(self, monkeypatch, caplog):
        """Twenty megabytes that travel as twenty kilobytes. Read in full they
        would be a valid, empty key set; they are refused at the size limit."""
        import tracemalloc

        unfolded = b'{"keys": []}' + b" " * (20 * 1024 * 1024)
        packed = gzip.compress(unfolded)
        del unfolded
        assert len(packed) < signing_keys.MAX_DOCUMENT_BYTES

        self._serve(monkeypatch, packed, **{"content-encoding": "gzip"})
        tracemalloc.start()
        try:
            fetched = asyncio.run(signing_keys.refresh())
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert fetched is False
        assert any("document too large" in r.getMessage() for r in caplog.records)
        # Refused while unfolding, not after: the twenty megabytes never existed here.
        assert peak < 4 * 1024 * 1024

    def test_a_compression_nobody_asked_for_or_knows_is_a_failed_fetch(self, monkeypatch):
        self._serve(monkeypatch, b'{"keys": []}', **{"content-encoding": "br"})
        assert asyncio.run(signing_keys.refresh()) is False

    def test_a_transport_error_is_a_failed_fetch(self, monkeypatch):
        import httpx

        def unreachable(request):
            raise httpx.ConnectError("no route to host")

        self._answer(monkeypatch, unreachable)
        assert asyncio.run(signing_keys.refresh()) is False
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_nothing_is_fetched_from_a_refused_address(self, monkeypatch):
        seen = self._serve(monkeypatch, {"keys": [public_jwk(EC_KEY, "ec-1")]})
        monkeypatch.setenv("SUPABASE_URL", "http://project.example.test")
        assert asyncio.run(signing_keys.refresh()) is False
        assert seen == []

    def test_a_token_cannot_send_the_server_elsewhere_for_its_key(self, monkeypatch):
        seen = self._serve(monkeypatch, {"keys": [public_jwk(EC_KEY, "ec-1")]})
        token = jwt.encode(claims(), OTHER_EC_KEY, algorithm="ES256", headers={
            "kid": "the-attackers-key",
            "jku": "https://attacker.example.test/jwks.json",
            "x5u": "https://attacker.example.test/cert.pem",
        })
        assert rejected(token).status_code == 401
        assert [str(request.url) for request in seen] == [KEYS_ADDRESS]

    def test_without_a_stand_in_a_test_reaches_nothing(self):
        """The suite's default (conftest.py): the transport refuses, so a test
        that forgets its fake endpoint gets a failed fetch, not the network."""
        assert asyncio.run(signing_keys.refresh()) is False


class TestOneClientForEveryFetch:
    """Building an HTTP client sets up TLS, which is the slow part of a
    fetch and happens on the event loop. One client serves every fetch."""

    @pytest.fixture(autouse=True)
    def real_fetch(self, monkeypatch, published):
        monkeypatch.setattr(signing_keys, "_fetch", REAL_FETCH)

    @pytest.fixture
    def built(self, monkeypatch):
        """Every HTTP client that gets built, with the arguments it got."""
        import httpx

        made = []
        real_init = httpx.AsyncClient.__init__

        def counting(client, *args, **kwargs):
            made.append((client, kwargs))
            real_init(client, *args, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", counting)
        return made

    def _serving(self, monkeypatch, *statuses):
        """A stand-in for the network that answers with the key set; the
        statuses, if given, are used up first. Returns the requests seen."""
        import httpx

        seen = []
        left = list(statuses)
        document = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode()

        def answering(request):
            seen.append(request)
            return httpx.Response(left.pop(0) if left else 200, content=body(document))

        monkeypatch.setattr(signing_keys, "_transport", httpx.MockTransport(answering))
        return seen

    def test_what_the_key_address_sets_as_a_cookie_is_not_sent_back(self, monkeypatch, clock):
        """One client for every fetch must not turn into one session: a
        client made per fetch never returned a cookie, and this one does not
        either."""
        import httpx

        seen = []
        document = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode()

        def answering(request):
            seen.append(request)
            return httpx.Response(
                200, content=body(document),
                headers=[("Set-Cookie", "edge=abc123; Path=/; Max-Age=3600"),
                         ("Set-Cookie", "other=1")])

        monkeypatch.setattr(signing_keys, "_transport", httpx.MockTransport(answering))

        async def three():
            for _ in range(3):
                assert await signing_keys.refresh() is True
                clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)

        asyncio.run(three())
        assert len(seen) == 3
        assert all("cookie" not in request.headers for request in seen)

    def test_two_fetches_share_one_client(self, monkeypatch, clock, built):
        seen = self._serving(monkeypatch)

        async def twice():
            first = await signing_keys.refresh()
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            return first, await signing_keys.refresh()

        assert asyncio.run(twice()) == (True, True)
        assert len(seen) == 2
        assert len(built) == 1

    def test_a_fetch_that_failed_leaves_the_client_in_use(self, monkeypatch, clock, built):
        seen = self._serving(monkeypatch, 503)

        async def fail_then_work():
            first = await signing_keys.refresh()
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            return first, await signing_keys.refresh()

        assert asyncio.run(fail_then_work()) == (False, True)
        assert len(seen) == 2
        assert len(built) == 1

    def test_a_fetch_that_broke_gets_a_new_client_next_time(self, monkeypatch, clock, built):
        """A connection that failed leaves the client in a state nobody
        vouches for. It is closed, and the next fetch starts clean."""
        import httpx

        calls = []
        document = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode()

        def answering(request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ConnectError("connection refused")
            return httpx.Response(200, content=body(document))

        monkeypatch.setattr(signing_keys, "_transport", httpx.MockTransport(answering))

        async def fail_then_work():
            first = await signing_keys.refresh()
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            second = await signing_keys.refresh()
            await asyncio.sleep(0)  # let the first client finish closing
            return first, second

        assert asyncio.run(fail_then_work()) == (False, True)
        assert len(built) == 2
        assert built[0][0].is_closed

    def test_a_fetch_that_ran_out_of_time_gets_a_new_client_next_time(
        self, monkeypatch, clock, built
    ):
        import httpx

        calls = []
        document = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode()

        async def answering(request):
            calls.append(request)
            if len(calls) == 1:
                await asyncio.sleep(30)
            return httpx.Response(200, content=body(document))

        monkeypatch.setattr(signing_keys, "_transport", httpx.MockTransport(answering))
        monkeypatch.setattr(signing_keys, "FETCH_DEADLINE_SECONDS", 0.05)

        async def stall_then_work():
            first = await signing_keys.refresh()
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            return first, await signing_keys.refresh()

        assert asyncio.run(stall_then_work()) == (False, True)
        assert len(built) == 2
        assert built[0][0].is_closed

    def test_it_keeps_no_connection_open_between_fetches(self, monkeypatch, built):
        """Ten minutes pass between two fetches. A connection kept that long
        is one the other end has closed by then."""
        self._serving(monkeypatch)
        assert asyncio.run(signing_keys.refresh()) is True
        (_, kwargs), = built
        assert kwargs["limits"].max_keepalive_connections == 0
        assert kwargs["follow_redirects"] is False

    def test_shutdown_closes_it(self, monkeypatch, built):
        self._serving(monkeypatch)

        async def run():
            await signing_keys.refresh()
            await signing_keys.shutdown()

        asyncio.run(run())
        (client, _), = built
        assert client.is_closed

    def test_another_event_loop_gets_a_client_of_its_own(self, monkeypatch, clock, built):
        """The test client runs every request on a new event loop, and a
        client must not be carried from one loop to the next."""
        seen = self._serving(monkeypatch)
        assert asyncio.run(signing_keys.refresh()) is True
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True
        assert len(seen) == 2
        assert len(built) == 2

    def test_a_changed_stand_in_is_not_answered_by_the_old_client(self, monkeypatch, clock):
        first = self._serving(monkeypatch)

        async def run():
            await signing_keys.refresh()
            second = self._serving(monkeypatch)
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            await signing_keys.refresh()
            return second

        second = asyncio.run(run())
        assert (len(first), len(second)) == (1, 1)


class TestTheSavedCopy:
    """The key set lives in memory, so a restart begins with none. If the
    project's key address cannot be reached just then, nobody who is signed
    in could be verified until it is back. A copy of the last set that loaded
    is kept on disk for exactly that case, and for no other."""

    @pytest.fixture(autouse=True)
    def copy_file(self, tmp_path, monkeypatch):
        path = tmp_path / "signing-keys.json"
        monkeypatch.setattr(signing_keys, "_saved_file", lambda: path)
        return path

    def restart(self):
        """What a restart does to the key set: memory is empty again."""
        signing_keys.reset()

    def down(self, published):
        published.error = OSError("network is unreachable")

    def write(self, copy_file, *jwks, **overrides):
        document = {"version": 1, "source": KEYS_ADDRESS, "savedAt": time.time(),
                    "keys": list(jwks)}
        document.update(overrides)
        copy_file.write_text(json.dumps(document))

    def kids(self, copy_file):
        return [key["kid"] for key in json.loads(copy_file.read_text())["keys"]]

    # ---- writing it --------------------------------------------------------

    def test_a_set_that_loads_is_written_down(self, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        saved = json.loads(copy_file.read_text())
        assert self.kids(copy_file) == ["ec-1"]
        assert saved["source"] == KEYS_ADDRESS
        assert abs(saved["savedAt"] - time.time()) < 60

    def test_it_holds_public_keys_and_nothing_else(self, published, copy_file):
        published.publish(public_jwk(EC_KEY, "ec-1", somethingElse="x"),
                          public_jwk(RSA_KEY, "rsa-1"))
        verify(signed(EC_KEY, "ec-1"))
        ec_key, rsa_key = json.loads(copy_file.read_text())["keys"]
        assert set(ec_key) == {"kid", "alg", "kty", "crv", "x", "y"}
        assert set(rsa_key) == {"kid", "alg", "kty", "n", "e"}
        assert (ec_key["alg"], rsa_key["alg"]) == ("ES256", "RS256")

    def test_it_is_not_rewritten_by_every_fetch(self, published, clock, copy_file, monkeypatch):
        wall = Clock()
        wall.now = time.time()
        monkeypatch.setattr(signing_keys, "_wall_clock", wall)
        verify(signed(EC_KEY, "ec-1"))
        first = copy_file.read_text()

        for _ in range(3):  # the same keys, a few minutes apart
            clock.advance(signing_keys.REFRESH_AFTER_SECONDS)
            wall.advance(signing_keys.REFRESH_AFTER_SECONDS)
            assert asyncio.run(signing_keys.refresh()) is True
        assert copy_file.read_text() == first

        wall.advance(signing_keys.SAVED_COPY_RESTAMP_SECONDS)
        clock.advance(signing_keys.REFRESH_AFTER_SECONDS)
        assert asyncio.run(signing_keys.refresh()) is True
        again = json.loads(copy_file.read_text())
        assert again["savedAt"] > json.loads(first)["savedAt"]
        assert self.kids(copy_file) == ["ec-1"]

    def test_a_changed_set_is_written_at_once(self, published, clock, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        published.publish(public_jwk(EC_KEY, "ec-1"), public_jwk(OTHER_EC_KEY, "ec-2"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True
        assert self.kids(copy_file) == ["ec-1", "ec-2"]

    def test_a_project_that_stops_publishing_keys_empties_it(self, published, clock, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        published.publish()
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True
        assert self.kids(copy_file) == []

        self.restart()
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_a_copy_that_cannot_be_written_does_not_undo_the_load(
        self, published, tmp_path, monkeypatch, caplog
    ):
        in_the_way = tmp_path / "a-file"
        in_the_way.write_text("not a directory")
        monkeypatch.setattr(signing_keys, "_saved_file", lambda: in_the_way / "signing-keys.json")
        caplog.set_level(logging.WARNING)

        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert any("copy of the signing keys" in r.getMessage() for r in caplog.records)

    def _no_room(self, monkeypatch):
        def refuse(path, document):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(signing_keys, "_write_json", refuse)

    def test_a_write_that_fails_takes_the_earlier_copy_away(
        self, published, clock, copy_file, monkeypatch
    ):
        """The copy on disk names a key. The project then stops publishing
        that key, and the new set cannot be written. What must not stay
        behind is the earlier copy: after a restart that meets an outage it
        would vouch for a key the project has taken back."""
        verify(signed(EC_KEY, "ec-1"))
        assert self.kids(copy_file) == ["ec-1"]

        self._no_room(monkeypatch)
        published.publish(public_jwk(OTHER_EC_KEY, "ec-2"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True
        assert verify(signed(OTHER_EC_KEY, "ec-2"))["id"] == "keys-user-1"   # memory is right
        assert not copy_file.exists()

        self.restart()
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_the_same_when_the_project_stops_publishing_keys_altogether(
        self, published, clock, copy_file, monkeypatch
    ):
        verify(signed(EC_KEY, "ec-1"))
        self._no_room(monkeypatch)
        published.publish()
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True
        assert not copy_file.exists()

    def test_an_earlier_copy_that_cannot_be_removed_either_is_an_error_in_the_log(
        self, published, clock, copy_file, monkeypatch, caplog
    ):
        verify(signed(EC_KEY, "ec-1"))
        self._no_room(monkeypatch)

        def refuse(path):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(signing_keys, "_remove_file", refuse)
        caplog.set_level(logging.WARNING)
        for kid in ("ec-2", "ec-3", "ec-4"):
            published.publish(public_jwk(OTHER_EC_KEY, kid))
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            assert asyncio.run(signing_keys.refresh()) is True

        loud = [r for r in caplog.records
                if r.levelno >= logging.ERROR and "copy of the signing keys" in r.getMessage()]
        assert len(loud) == 1, "once, not at every fetch"
        assert "could not be removed" in loud[0].getMessage()
        assert self.kids(copy_file) == ["ec-1"]   # what the line is about

    def test_a_write_that_works_again_puts_the_copy_back(
        self, published, clock, copy_file, monkeypatch
    ):
        verify(signed(EC_KEY, "ec-1"))
        with monkeypatch.context() as broken:
            self._no_room(broken)
            published.publish(public_jwk(OTHER_EC_KEY, "ec-2"))
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
            assert asyncio.run(signing_keys.refresh()) is True
            assert not copy_file.exists()

        # The same set as the one last written, and still no file: it is
        # written, not taken for unchanged.
        published.publish(public_jwk(EC_KEY, "ec-1"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True
        assert self.kids(copy_file) == ["ec-1"]

    def test_no_place_for_a_copy_means_no_copy(self, published, monkeypatch):
        """The whole suite runs like this (conftest.py)."""
        monkeypatch.setattr(signing_keys, "_saved_file", lambda: None)
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_its_place_is_the_data_directory(self, monkeypatch, tmp_path):
        import config
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        assert REAL_SAVED_FILE() == tmp_path / "signing-keys.json"

    # ---- using it ----------------------------------------------------------

    def test_a_restart_while_the_key_address_is_down(self, published, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        assert verify(signed(EC_KEY, "ec-1", user_id="still-in"))["id"] == "still-in"

    def test_without_a_copy_that_restart_is_a_503(self, published, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        copy_file.unlink()
        self.restart()
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_the_keeper_alone_brings_it_back(self, published, copy_file, clock, monkeypatch):
        """No request has to arrive first: the fetch at startup fails, and the
        copy is in memory when the first token comes."""
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        naps = Naps(clock)
        monkeypatch.setattr(signing_keys, "_sleep", naps)

        async def run():
            signing_keys.start()
            await naps.napping(1)
            before = published.fetches
            user = await jwt_validation.verify_supabase_token(signed(EC_KEY, "ec-1"))
            fetched_for_it = published.fetches - before
            await signing_keys.shutdown()
            return user, fetched_for_it

        user, fetched_for_it = asyncio.run(run())
        assert user["id"] == "keys-user-1"
        assert fetched_for_it == 0

    def test_a_key_the_copy_does_not_hold_is_cannot_tell(self, published, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        verify(signed(EC_KEY, "ec-1"))
        error = rejected(signed(OTHER_EC_KEY, "ec-2"))
        assert error.status_code == 503
        assert "Retry-After" in error.headers

    def test_a_forged_token_is_refused_on_the_copy_as_on_the_real_set(self, published, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        assert rejected(signed(OTHER_EC_KEY, "ec-1")).status_code == 401
        assert rejected(signed(EC_KEY, "ec-1", expired=True)).status_code == 401

    def test_the_fetched_set_takes_over_as_soon_as_it_arrives(self, published, clock, copy_file):
        """A key revoked while the server was down: it comes back from the
        copy, and goes with the first answer from the key address."""
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        verify(signed(EC_KEY, "ec-1"))

        published.error = None
        published.publish(public_jwk(OTHER_EC_KEY, "ec-2"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True

        assert rejected(signed(EC_KEY, "ec-1")).status_code == 401
        assert verify(signed(OTHER_EC_KEY, "ec-2"))["id"] == "keys-user-1"
        assert self.kids(copy_file) == ["ec-2"]

    def test_the_server_keeps_asking_while_it_runs_on_the_copy(self, published, clock, copy_file):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        verify(signed(EC_KEY, "ec-1"))
        assert signing_keys._refresh_due_in() <= signing_keys.FIRST_RETRY_SECONDS
        assert signing_keys.loaded_without_keys() is False
        assert jwt_validation.verification_problem() is None

    def test_the_log_says_where_the_keys_came_from(self, published, copy_file, caplog):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        caplog.set_level(logging.WARNING)
        verify(signed(EC_KEY, "ec-1"))
        records = [r for r in caplog.records if "saved" in r.getMessage()]
        assert len(records) == 1
        assert "ec-1" in records[0].getMessage()
        # An error, not a warning: a server that starts like this is running
        # on borrowed time, and whoever restarted it should see the line.
        assert records[0].levelno == logging.ERROR

    def test_the_log_does_not_claim_more_than_it_knows(self, published, copy_file, caplog):
        """The key address may answer, only not with a key set."""
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        published.error = ValueError("HTTP 500")
        caplog.set_level(logging.WARNING)
        verify(signed(EC_KEY, "ec-1"))
        line = next(r.getMessage() for r in caplog.records if "saved" in r.getMessage())
        assert "cannot be reached" not in line
        assert "no key set" in line.lower()

    # ---- for a day, counted from when it was saved --------------------------

    def _outage_after_a_restart(self, published, copy_file, monkeypatch, *, copy_age):
        wall = Clock()
        wall.now = time.time()
        monkeypatch.setattr(signing_keys, "_wall_clock", wall)
        self.write(copy_file, public_jwk(EC_KEY, "ec-1"), savedAt=wall.now - copy_age)
        self.down(published)
        return wall

    def test_keys_from_the_copy_count_for_a_day_from_when_it_was_saved(
        self, published, clock, copy_file, monkeypatch, caplog
    ):
        hour = 3600
        wall = self._outage_after_a_restart(published, copy_file, monkeypatch, copy_age=20 * hour)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

        wall.advance(3 * hour)        # 23 hours old
        clock.advance(3 * hour)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

        caplog.clear()
        caplog.set_level(logging.WARNING)
        wall.advance(1 * hour + 60)   # a day and a minute
        clock.advance(1 * hour + 60)
        error = rejected(signed(EC_KEY, "ec-1"))
        assert error.status_code == 503
        assert "Retry-After" in error.headers
        assert signing_keys._keys == {}
        loud = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(loud) == 1
        assert "no longer used" in loud[0].getMessage()

    def test_they_do_not_come_back_until_a_set_loads(
        self, published, clock, copy_file, monkeypatch
    ):
        hour = 3600
        wall = self._outage_after_a_restart(published, copy_file, monkeypatch, copy_age=23 * hour)
        verify(signed(EC_KEY, "ec-1"))
        wall.advance(2 * hour)
        clock.advance(2 * hour)
        for _ in range(3):
            assert rejected(signed(EC_KEY, "ec-1")).status_code == 503
            clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)

        published.error = None
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_the_keeper_drops_them_with_nobody_signed_in(
        self, published, clock, copy_file, monkeypatch
    ):
        """The day is over when it is over, not when the next token arrives."""
        hour = 3600
        wall = self._outage_after_a_restart(published, copy_file, monkeypatch, copy_age=23 * hour)
        asyncio.run(signing_keys.refresh())
        assert list(signing_keys._keys) == ["ec-1"]

        wall.advance(2 * hour)
        clock.advance(2 * hour)
        asyncio.run(signing_keys.refresh())
        assert signing_keys._keys == {}

    def test_a_set_that_loads_is_not_dropped_a_day_later(
        self, published, clock, copy_file, monkeypatch
    ):
        """The day is the copy's. A set the key address gave stays in memory
        for as long as the server runs, as it always did."""
        hour = 3600
        wall = self._outage_after_a_restart(published, copy_file, monkeypatch, copy_age=23 * hour)
        verify(signed(EC_KEY, "ec-1"))
        published.error = None
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert asyncio.run(signing_keys.refresh()) is True

        self.down(published)
        wall.advance(30 * hour)
        clock.advance(30 * hour)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    # ---- not using it ------------------------------------------------------

    def test_it_is_never_used_while_the_key_address_answers(self, published, copy_file):
        """Whatever the file holds: a set that can be fetched is the only one
        trusted, and it replaces the file."""
        self.write(copy_file, public_jwk(OTHER_EC_KEY, "from-the-file"))
        assert rejected(signed(OTHER_EC_KEY, "from-the-file")).status_code == 401
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert self.kids(copy_file) == ["ec-1"]

    def test_it_is_not_used_once_a_set_has_loaded(self, published, clock, copy_file):
        """A server that has fetched its keys and then loses the key address
        keeps the set in memory. The file adds nothing to it."""
        verify(signed(EC_KEY, "ec-1"))
        self.write(copy_file, public_jwk(EC_KEY, "ec-1"), public_jwk(OTHER_EC_KEY, "from-the-file"))
        self.down(published)
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert rejected(signed(OTHER_EC_KEY, "from-the-file")).status_code == 503
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_nor_once_a_set_with_no_keys_has_loaded(self, published, clock, copy_file):
        """The project publishes no key, and the server knows it: that answer
        is a loaded set. A file that turns up afterwards does not overrule
        it when a later fetch fails."""
        published.publish()
        assert asyncio.run(signing_keys.refresh()) is True
        assert signing_keys.loaded_without_keys() is True

        self.write(copy_file, public_jwk(EC_KEY, "ec-1"))
        self.down(published)
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503
        assert signing_keys._keys == {}

    def test_an_old_copy_is_not_used(self, published, copy_file, monkeypatch):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        self.down(published)
        later = time.time() + signing_keys.SAVED_COPY_MAX_AGE_SECONDS + 60
        monkeypatch.setattr(signing_keys, "_wall_clock", lambda: later)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_a_copy_dated_ahead_of_the_clock_is_not_used(self, published, copy_file):
        self.write(copy_file, public_jwk(EC_KEY, "ec-1"), savedAt=time.time() + 3600)
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_a_copy_from_another_project_is_not_used(self, published, copy_file, monkeypatch):
        verify(signed(EC_KEY, "ec-1"))
        self.restart()
        monkeypatch.setenv("SUPABASE_URL", "https://another-project.example.test")
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    @pytest.mark.parametrize("content", [
        b"",
        b"not json",
        b"[]",
        b"null",
        b'{"version": 1}',
        b"\xff\xfe\x00binary",
    ])
    def test_a_file_that_makes_no_sense_is_ignored(self, published, copy_file, content):
        copy_file.write_bytes(content)
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    @pytest.mark.parametrize("overrides", [
        {"version": 2}, {"version": 0}, {"version": "1"}, {"version": None},
        {"version": 1.5}, {"version": [1]},
        {"savedAt": "today"}, {"savedAt": None}, {"savedAt": True}, {"savedAt": [1.0]},
        {"savedAt": float("inf")}, {"savedAt": float("nan")}, {"savedAt": -1.0},
        {"savedAt": 1.0}, {"source": 7}, {"source": None}, {"source": KEYS_ADDRESS + "/"},
    ], ids=repr)
    def test_a_good_key_in_a_file_that_is_off_in_one_field_is_not_used(
        self, published, copy_file, overrides
    ):
        """Each of these is a file that would bring back a key that verifies,
        if the one field were not looked at."""
        self.write(copy_file, public_jwk(EC_KEY, "ec-1"), **overrides)
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_the_same_file_with_every_field_right_is_used(self, published, copy_file):
        self.write(copy_file, public_jwk(EC_KEY, "ec-1"))
        self.down(published)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_keys_that_are_not_a_list_are_ignored(self, published, copy_file):
        self.write(copy_file, keys={"ec-1": public_jwk(EC_KEY, "ec-1")})
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_an_oversized_file_is_not_read(self, published, copy_file):
        self.write(copy_file, public_jwk(EC_KEY, "ec-1"),
                   padding="x" * (signing_keys.MAX_DOCUMENT_BYTES * 2))
        self.down(published)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_only_public_verification_keys_come_back_from_it(self, published, copy_file):
        """The file goes through the same reader as the published document."""
        private = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(OTHER_EC_KEY))
        private.update({"kid": "private", "alg": "ES256"})
        symmetric = {"kty": "oct", "kid": "shared", "alg": "HS256",
                     "k": _b64(b"k" * 32).decode()}
        self.write(copy_file, private, symmetric, public_jwk(EC_KEY, "ec-1"))
        self.down(published)

        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert list(signing_keys._keys) == ["ec-1"]
        assert rejected(mac_token(b"k" * 32, kid="shared")).status_code == 401


class TestAgainstARealConnection:
    """The limits on time and size against a real connection to a listener on
    this machine: what a stand-in transport cannot show."""

    @pytest.fixture(autouse=True)
    def the_real_client(self, monkeypatch, published):
        monkeypatch.setattr(signing_keys, "_fetch", REAL_FETCH)
        monkeypatch.setattr(signing_keys, "_transport", None)

    def _against(self, monkeypatch, respond, check):
        """Run ``check()`` with SUPABASE_URL naming a listener that answers
        every request with ``respond(writer)``."""
        async def scenario():
            async def handle(reader, writer):
                try:
                    await reader.readuntil(b"\r\n\r\n")
                    await respond(writer)
                except (ConnectionError, asyncio.IncompleteReadError, asyncio.CancelledError):
                    pass
                finally:
                    writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv("SUPABASE_URL", f"http://127.0.0.1:{port}")
            try:
                return await check()
            finally:
                server.close()

        return asyncio.run(scenario())

    @staticmethod
    async def _timed_refresh():
        started = time.monotonic()
        fetched = await signing_keys.refresh()
        return fetched, time.monotonic() - started

    def test_a_normal_answer(self, monkeypatch):
        document = json.dumps({"keys": [public_jwk(EC_KEY, "ec-1")]}).encode()

        async def respond(writer):
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(document) + document)
            await writer.drain()

        async def check():
            fetched = await signing_keys.refresh()
            user = await jwt_validation.verify_supabase_token(signed(EC_KEY, "ec-1"))
            return fetched, user["id"]

        assert self._against(monkeypatch, respond, check) == (True, "keys-user-1")

    def test_a_listener_that_never_answers_is_given_up_on(self, monkeypatch, caplog):
        monkeypatch.setattr(signing_keys, "FETCH_DEADLINE_SECONDS", 0.2)

        async def respond(writer):
            await asyncio.sleep(3600)

        fetched, took = self._against(monkeypatch, respond, self._timed_refresh)
        assert fetched is False
        assert took < 5.0
        assert any("TimeoutError" in r.getMessage() for r in caplog.records)

    def test_a_body_that_drips_past_the_deadline_is_given_up_on(self, monkeypatch, caplog):
        """Every single read succeeds in time; only the fetch as a whole is late."""
        monkeypatch.setattr(signing_keys, "FETCH_DEADLINE_SECONDS", 0.3)

        async def respond(writer):
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n")
            while True:
                writer.write(b"1\r\n \r\n")
                await writer.drain()
                await asyncio.sleep(0.02)

        fetched, took = self._against(monkeypatch, respond, self._timed_refresh)
        assert fetched is False
        assert took < 5.0
        assert any("TimeoutError" in r.getMessage() for r in caplog.records)

    def test_an_endless_body_is_cut_at_the_size_limit(self, monkeypatch, caplog):
        async def respond(writer):
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n")
            block = b"4000\r\n" + b"x" * 16384 + b"\r\n"
            while True:
                writer.write(block)
                await writer.drain()

        fetched, took = self._against(monkeypatch, respond, self._timed_refresh)
        assert fetched is False
        assert took < 5.0  # well inside the deadline: the size limit ended it, not the clock
        assert any("document too large" in r.getMessage() for r in caplog.records)


# =============================================================================
# Through the API: the switch from the shared secret to signing keys
# =============================================================================

class TestTheSwitchThroughTheApi:
    def test_during_the_switch_both_kinds_are_accepted(self, client, monkeypatch):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)

        old = client.get("/api/auth/me", headers=bearer(shared_secret_token(user_id="switch-old")))
        new = client.get("/api/auth/me", headers=bearer(signed(EC_KEY, "ec-1", user_id="switch-new")))

        assert old.status_code == 200 and old.json()["id"] == "switch-old"
        assert new.status_code == 200 and new.json()["id"] == "switch-new"

    def test_after_the_switch_only_public_key_tokens_are_accepted(self, client):
        old = client.get("/api/auth/me", headers=bearer(shared_secret_token(user_id="late-old")))
        new = client.get("/api/auth/me", headers=bearer(signed(EC_KEY, "ec-1", user_id="late-new")))

        assert old.status_code == 401
        assert new.status_code == 200 and new.json()["id"] == "late-new"

    def test_before_the_switch_nothing_changes(self, client, monkeypatch, published):
        """A project that publishes no keys: the shared secret works as it
        always has, and a public-key token names a key nobody published."""
        published.publish()
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)

        old = client.get("/api/auth/me", headers=bearer(shared_secret_token(user_id="before-old")))
        new = client.get("/api/auth/me", headers=bearer(signed(EC_KEY, "ec-1")))

        assert old.status_code == 200 and old.json()["id"] == "before-old"
        assert new.status_code == 401

    def test_keys_unavailable_is_a_503_with_retry_after(self, client, published):
        published.error = OSError("network is unreachable")
        response = client.get("/api/auth/me", headers=bearer(signed(EC_KEY, "ec-1")))
        assert response.status_code == 503
        assert response.headers["retry-after"] == "5"

    def test_keys_unavailable_does_not_turn_a_signed_in_user_into_an_anonymous_one(
        self, client, published
    ):
        """GET /api/teams answers an anonymous caller with an empty list. A
        signed-in client whose token cannot be checked right now must see an
        error to retry on, not an empty account."""
        published.error = OSError("network is unreachable")
        response = client.get("/api/teams", headers=bearer(signed(EC_KEY, "ec-1")))
        assert response.status_code == 503

    @pytest.mark.parametrize("path", [
        "/api/teams", "/api/games", "/api/players", "/api/invites/ABCD2345/info",
    ])
    def test_a_rejected_token_is_a_401_where_signing_in_is_optional(self, client, path):
        """These answer a signed-out caller too. A caller who does present a
        token is told when it does not verify: answered as signed out, a
        signed-in app would show an empty account, and it only renews its
        session on a 401."""
        for token in (
            signed(OTHER_EC_KEY, "ec-1"),            # signed by somebody else
            signed(EC_KEY, "ec-1", expired=True),    # run out
            "not-a-token",
        ):
            response = client.get(path, headers=bearer(token))
            assert response.status_code == 401, (path, token[:12], response.text)
            assert response.headers["www-authenticate"] == "Bearer"

    def test_a_good_token_is_signed_in_there(self, client):
        response = client.get("/api/teams", headers=bearer(signed(EC_KEY, "ec-1")))
        assert response.status_code == 200

    def test_no_token_is_still_signed_out_there(self, client):
        response = client.get("/api/teams")
        assert response.status_code == 200
        assert response.json()["teams"] == []

    @pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer ", "Token abc"])
    def test_a_header_that_carries_no_bearer_token_is_signed_out(self, client, header):
        response = client.get("/api/teams", headers={"Authorization": header})
        assert response.status_code == 200
        assert response.json()["teams"] == []

    def test_no_token_is_still_401(self, client):
        assert client.get("/api/auth/me").status_code == 401


class TestWhatTheLogShows:
    def test_one_line_the_first_time_each_kind_is_accepted(self, monkeypatch, caplog):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        caplog.set_level(logging.INFO)

        for _ in range(3):
            verify(shared_secret_token())
            verify(signed(EC_KEY, "ec-1"))

        lines = [r.getMessage() for r in caplog.records if "First token accepted" in r.getMessage()]
        assert len(lines) == 2
        assert any("shared secret (HS256)" in line for line in lines)
        assert any("public key ec-1 (ES256)" in line for line in lines)

    def test_the_loaded_keys_are_named(self, caplog):
        caplog.set_level(logging.INFO)
        verify(signed(EC_KEY, "ec-1"))
        assert any("ec-1 (ES256)" in r.getMessage() for r in caplog.records)

    def test_a_key_id_cannot_break_a_log_line(self, published, caplog):
        """Key ids come from outside. One with a line break in it must not be
        able to write a second, made-up line into the log."""
        caplog.set_level(logging.INFO)
        odd = "one\nERROR a line that was never logged"
        published.publish(public_jwk(EC_KEY, odd))
        assert verify(signed(EC_KEY, odd))["id"] == "keys-user-1"
        messages = [r.getMessage() for r in caplog.records]
        assert any("one?ERROR" in message for message in messages)
        assert not any("\n" in message for message in messages)

    def test_no_token_or_claim_reaches_the_log(self, caplog):
        caplog.set_level(logging.DEBUG)
        token = signed(EC_KEY, "ec-1", user_id="private-user-id", email="private@example.test")
        verify(token)
        rejected(signed(OTHER_EC_KEY, "ec-1", user_id="private-user-id"))
        text = "\n".join(r.getMessage() for r in caplog.records)
        assert token not in text
        assert token.split(".")[2] not in text
        assert "private-user-id" not in text
        assert "private@example.test" not in text


# =============================================================================
# Startup
# =============================================================================

class TestStartupCheck:
    def test_a_project_url_alone_is_enough(self):
        jwt_validation.assert_auth_configured()

    def test_a_shared_secret_alone_is_enough(self, monkeypatch):
        import config
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "")
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        jwt_validation.assert_auth_configured()

    def test_neither_refuses_to_start(self, monkeypatch):
        import config
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "")
        with pytest.raises(RuntimeError) as caught:
            jwt_validation.assert_auth_configured()
        assert "SUPABASE_URL" in str(caught.value)
        assert "SUPABASE_JWT_SECRET" in str(caught.value)

    def test_a_plain_http_project_url_does_not_count(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_URL", "http://project.example.test")
        with pytest.raises(RuntimeError):
            jwt_validation.assert_auth_configured()

    def test_auth_disabled_needs_nothing(self, monkeypatch):
        import config
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "")
        jwt_validation.assert_auth_configured()

    @pytest.mark.parametrize("too_short", ['""', "changeme", "x" * 31])
    def test_a_secret_too_short_to_be_one_refuses_to_start(self, monkeypatch, too_short):
        """Even with a usable project URL: such a value is a mistake, and as a
        key it would be one that anyone can guess."""
        monkeypatch.setenv("SUPABASE_JWT_SECRET", too_short)
        with pytest.raises(RuntimeError) as caught:
            jwt_validation.assert_auth_configured()
        assert "SUPABASE_JWT_SECRET" in str(caught.value)
        assert too_short not in str(caught.value)

    @pytest.mark.parametrize("blank", ["", " ", "\t"])
    def test_a_blank_secret_counts_as_not_set(self, monkeypatch, caplog, blank):
        caplog.set_level(logging.INFO)
        monkeypatch.setenv("SUPABASE_JWT_SECRET", blank)
        jwt_validation.assert_auth_configured()  # the project URL alone is enough
        assert any(
            "shared secret (HS256) off (SUPABASE_JWT_SECRET is not set)" in r.getMessage()
            for r in caplog.records)

    def test_a_short_secret_is_no_obstacle_when_auth_is_off(self, monkeypatch):
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        monkeypatch.setenv("SUPABASE_JWT_SECRET", "changeme")
        jwt_validation.assert_auth_configured()

    def test_the_start_line_says_which_checks_are_on(self, monkeypatch, caplog):
        caplog.set_level(logging.INFO)
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        jwt_validation.assert_auth_configured()
        assert any(
            r.getMessage() == "Token verification: public signing keys on, shared secret (HS256) on"
            for r in caplog.records)

    def test_startup_does_not_wait_for_the_keys_and_shutdown_ends_the_keeper(self, published):
        published.gate = asyncio.Event()  # never set: the key endpoint does not answer
        with TestClient(app) as started:  # the context manager runs the lifespan
            assert started.get("/health").status_code == 200
            deadline = time.monotonic() + 2.0
            while published.fetches == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert published.fetches == 1
            assert signing_keys._keeper is not None and not signing_keys._keeper.done()
        assert signing_keys._keeper is None

    def test_startup_succeeds_while_the_endpoint_is_down(self, published):
        published.error = OSError("network is unreachable")
        with TestClient(app) as started:
            assert started.get("/health").status_code == 200

    def test_a_server_without_auth_fetches_nothing_at_startup(self, monkeypatch, published):
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        with TestClient(app) as started:
            assert started.get("/health").status_code == 200
            time.sleep(0.05)
            assert signing_keys._keeper is None
        assert published.fetches == 0


class TestWhenNothingCanVerifyAToken:
    """No shared secret, and a project that publishes no signing key: the one
    broken configuration that only shows once the key set has been fetched.
    A project still on its legacy secret and a server that lost
    ``SUPABASE_JWT_SECRET`` is exactly this. Startup cannot refuse it, so the
    health check and the log have to say it."""

    @pytest.fixture(autouse=True)
    def a_project_without_signing_keys(self, published):
        published.publish()

    def test_health_fails_and_the_log_says_why(self, client, caplog):
        assert client.get("/health").status_code == 200  # nothing fetched yet: not known

        refused = client.get("/api/auth/me", headers=bearer(signed(EC_KEY, "ec-1")))
        assert refused.status_code == 401

        health = client.get("/health")
        assert health.status_code == 503
        assert health.json() == {"status": "unhealthy", "detail": "sign-in tokens cannot be verified"}

        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1
        assert "SUPABASE_JWT_SECRET is not set" in errors[0]
        assert "publishes no signing key" in errors[0]

    def test_a_restart_into_this_state_fails_the_health_check(self):
        """What the deploy script looks at a few seconds after a restart."""
        with TestClient(app) as started:
            deadline = time.monotonic() + 2.0
            while started.get("/health").status_code != 503 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started.get("/health").status_code == 503

    def test_with_the_shared_secret_set_an_empty_key_set_is_the_normal_state(
        self, client, monkeypatch, caplog
    ):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        asyncio.run(signing_keys.refresh())
        assert client.get("/health").status_code == 200
        assert jwt_validation.verification_problem() is None
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    def test_a_secret_too_short_to_use_does_not_count(self, client, monkeypatch):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", "changeme")
        asyncio.run(signing_keys.refresh())
        assert client.get("/health").status_code == 503

    def test_it_heals_when_the_project_gets_a_key(self, client, published, clock):
        asyncio.run(signing_keys.refresh())
        assert client.get("/health").status_code == 503

        published.publish(public_jwk(EC_KEY, "ec-1"))
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES)
        asyncio.run(signing_keys.refresh())
        assert client.get("/health").status_code == 200

    def test_a_key_endpoint_that_cannot_be_reached_is_not_this_fault(self, client, published, caplog):
        """That is an outage, which may heal; tokens get a 503 meanwhile."""
        published.error = OSError("network is unreachable")
        asyncio.run(signing_keys.refresh())
        assert client.get("/health").status_code == 200
        assert jwt_validation.verification_problem() is None
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    def test_a_server_without_auth_is_healthy_whatever_the_project_publishes(
        self, client, monkeypatch
    ):
        asyncio.run(signing_keys.refresh())
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        assert client.get("/health").status_code == 200

    def test_a_failing_check_does_not_undo_the_load(self, monkeypatch, published, caplog):
        def broken():
            raise RuntimeError("a bug in the check")

        monkeypatch.setattr(signing_keys, "on_load", broken)
        published.publish(public_jwk(EC_KEY, "ec-1"))
        assert asyncio.run(signing_keys.refresh()) is True
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
