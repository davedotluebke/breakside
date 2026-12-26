"""
Tests for token verification against the Supabase project's published signing
keys (auth/signing_keys.py and the public-key half of auth/jwt_validation.py).

Nothing here touches the network: the discovery document is served by a fake
that the tests can change, fail, slow down and count. Keys are generated per
run.

Run with: pytest breakside_server/test_signing_keys.py -v
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import time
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

    def test_an_unexpected_error_while_reading_the_header_is_a_401(self, monkeypatch):
        def explode(token):
            raise RuntimeError("not something PyJWT is known to raise")

        monkeypatch.setattr(jwt_validation.jwt, "get_unverified_header", explode)
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 401

    def test_public_key_tokens_are_refused_when_no_project_url_is_set(self, monkeypatch, published):
        import config
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.setattr(config, "SUPABASE_URL", "")
        monkeypatch.setenv("SUPABASE_JWT_SECRET", SHARED_SECRET)
        error = rejected(signed(EC_KEY, "ec-1"))
        assert error.status_code == 401
        assert published.fetches == 0


class TestATokenCannotChooseItsCheck:
    """The classic confusions: each must fail, whatever else is configured."""

    @pytest.fixture(autouse=True)
    def both_key_types_published(self, published):
        published.publish(public_jwk(EC_KEY, "ec-1"), public_jwk(RSA_KEY, "rsa-1"))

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

    def test_rs256_token_naming_the_elliptic_curve_key(self):
        error = rejected(signed(RSA_KEY, "ec-1"))
        assert error.status_code == 401

    def test_es256_token_naming_the_rsa_key(self):
        assert rejected(signed(EC_KEY, "rsa-1")).status_code == 401

    @pytest.mark.parametrize("algorithm", ["none", "None", "NONE", "HS384", "HS512", "ES384", "PS256", "EdDSA", "", None, ["ES256"], 256])
    def test_other_algorithms_are_refused(self, published, algorithm):
        token = hand_made({"alg": algorithm, "typ": "JWT", "kid": "ec-1"}, claims())
        assert rejected(token).status_code == 401
        assert published.fetches == 0

    def test_shared_secret_tokens_are_refused_once_the_secret_is_unset(self):
        error = rejected(shared_secret_token())
        assert error.status_code == 401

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
        verify(signed(EC_KEY, "ec-1"))
        published.error = OSError("network is unreachable")
        clock.advance(24 * 3600)
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"

    def test_during_an_outage_a_new_key_is_a_503(self, published, clock):
        verify(signed(EC_KEY, "ec-1"))
        published.error = OSError("network is unreachable")
        clock.advance(signing_keys.MIN_SECONDS_BETWEEN_FETCHES + 1)
        assert rejected(signed(OTHER_EC_KEY, "ec-2")).status_code == 503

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


class TestFetchingTheDocument:
    """The real fetch, with only the HTTP client replaced."""

    @pytest.fixture(autouse=True)
    def real_fetch(self, monkeypatch):
        monkeypatch.undo()  # drop the fake _fetch; restore the environment below
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
        monkeypatch.setenv("SUPABASE_URL", PROJECT_URL)
        monkeypatch.delenv("SUPABASE_JWT_SECRET", raising=False)
        monkeypatch.setattr(jwt_validation, "SUPABASE_JWT_SECRET", "")
        signing_keys.reset()

    def _serve(self, monkeypatch, status=200, document=None, content=None):
        import httpx

        seen = []

        async def fake_get(client, url, **kwargs):
            seen.append({"url": url, "follow_redirects": client.follow_redirects, **kwargs})
            if content is not None:
                return httpx.Response(status, content=content)
            return httpx.Response(status, json=document)

        monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
        return seen

    def test_fetches_the_well_known_address_without_following_redirects(self, monkeypatch):
        seen = self._serve(monkeypatch, document={"keys": [public_jwk(EC_KEY, "ec-1")]})
        assert asyncio.run(signing_keys.refresh()) is True
        assert seen[0]["url"] == PROJECT_URL + "/auth/v1/.well-known/jwks.json"
        assert seen[0]["follow_redirects"] is False
        assert verify(signed(EC_KEY, "ec-1"))["id"] == "keys-user-1"
        assert len(seen) == 1

    @pytest.mark.parametrize("status", [301, 302, 401, 404, 500, 503])
    def test_any_status_but_200_is_a_failed_fetch(self, monkeypatch, status):
        self._serve(monkeypatch, status=status, document={"keys": [public_jwk(EC_KEY, "ec-1")]})
        assert asyncio.run(signing_keys.refresh()) is False
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_a_body_that_is_not_json_is_a_failed_fetch(self, monkeypatch):
        self._serve(monkeypatch, content=b"<html>maintenance</html>")
        assert asyncio.run(signing_keys.refresh()) is False

    def test_a_body_that_is_not_a_key_set_is_a_failed_fetch(self, monkeypatch):
        self._serve(monkeypatch, document={"error": "nope"})
        assert asyncio.run(signing_keys.refresh()) is False

    def test_an_oversized_body_is_a_failed_fetch(self, monkeypatch):
        padding = json.dumps({"keys": [], "padding": "x" * signing_keys.MAX_DOCUMENT_BYTES})
        self._serve(monkeypatch, content=padding.encode())
        assert asyncio.run(signing_keys.refresh()) is False

    def test_a_transport_error_is_a_failed_fetch(self, monkeypatch):
        import httpx

        async def unreachable(client, url, **kwargs):
            raise httpx.ConnectError("no route to host")

        monkeypatch.setattr(httpx.AsyncClient, "get", unreachable)
        assert asyncio.run(signing_keys.refresh()) is False
        assert rejected(signed(EC_KEY, "ec-1")).status_code == 503

    def test_nothing_is_fetched_from_a_refused_address(self, monkeypatch):
        seen = self._serve(monkeypatch, document={"keys": [public_jwk(EC_KEY, "ec-1")]})
        monkeypatch.setenv("SUPABASE_URL", "http://project.example.test")
        assert asyncio.run(signing_keys.refresh()) is False
        assert seen == []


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

    def test_an_invalid_token_on_an_optional_endpoint_is_still_anonymous(self, client):
        response = client.get("/api/teams", headers=bearer(signed(OTHER_EC_KEY, "ec-1")))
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
    @pytest.fixture(autouse=True)
    def startup_side_effects_stay_here(self, monkeypatch):
        """Running the app lifespan installs the real team eraser into
        account_deletion for the rest of the process; other test modules
        count on the fallback. Put back whatever was there."""
        import account_deletion
        monkeypatch.setattr(account_deletion, "_team_eraser", account_deletion._team_eraser)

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

    def test_startup_begins_loading_the_keys_and_does_not_wait_for_them(self, published):
        with TestClient(app):  # the context manager runs the lifespan
            deadline = time.monotonic() + 2.0
            while published.fetches == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert published.fetches == 1

    def test_startup_succeeds_while_the_endpoint_is_down(self, published):
        published.error = OSError("network is unreachable")
        with TestClient(app) as started:
            assert started.get("/health").status_code == 200

    def test_a_server_without_auth_fetches_nothing_at_startup(self, monkeypatch, published):
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        with TestClient(app) as started:
            assert started.get("/health").status_code == 200
            time.sleep(0.05)
        assert published.fetches == 0
