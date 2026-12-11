"""Unit tests for the forge connection-test probes (T1.11.c.iii).

Hermetic — every probe runs against an ``httpx.MockTransport`` so no real
GitHub network access happens.  A real RSA key is generated once so
the GitHub App-JWT signing path is exercised for real (RS256).
"""
from __future__ import annotations

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from forge_service.connection_test import (
    ConnectionTestResult,
    GitHubApp,
    GitHubAppRefusedError,
    fetch_github_app,
    probe_github,
)


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


# Generated once — RSA-2048 keygen is ~50ms; sharing keeps the suite fast.
_PEM = _rsa_pem()


def _client(handler: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


def _fake_dns(host: str) -> list[str]:
    """Resolve every test host to a public address.

    The probes check where a user-supplied URL points before fetching it, so
    without this a unit test would depend on real DNS for names like
    ``github.example`` — which does not resolve, making the probe refuse before
    the mocked transport is ever reached.
    """
    return ["93.184.216.34"]


#: What `GET /app` answers, in the shape GitHub documents ("Get the authenticated app"): the
#: App's slug and the page it lives on. A fixture without `html_url` is a response GitHub
#: never sends, and the install road reads exactly that field.
_APP = {
    "id": 5107032,
    "slug": "ai-council-local",
    "name": "AI Council local",
    "html_url": "https://github.com/apps/ai-council-local",
}


@pytest.mark.asyncio
class TestFetchGitHubApp:
    """The App names itself (2026-09-28): nobody types its slug.

    Settings → Git Forges asked a person for an "app slug", a word GitHub's App settings page
    does not show; the field received the App's client secret, and the install link built from
    it pointed at a page that does not exist. `GET /app`, signed with the App ID and private key
    the person does have, answers the slug and the App's page itself.
    """

    async def test_the_app_names_its_page_and_slug(self) -> None:
        async with _client(lambda _r: httpx.Response(200, json=_APP)) as http:
            app = await fetch_github_app(
                resolver=_fake_dns,
                app_id="5107032", private_key_pem=_PEM,
                api_base_url="https://api.github.com", http=http,
            )
        assert app == GitHubApp(
            slug="ai-council-local", html_url="https://github.com/apps/ai-council-local",
        )

    async def test_rejected_credentials_are_refused_with_a_sentence(self) -> None:
        async with _client(lambda _r: httpx.Response(401)) as http:
            with pytest.raises(GitHubAppRefusedError, match="rejected the App credentials"):
                await fetch_github_app(
                    resolver=_fake_dns,
                    app_id="5107032", private_key_pem=_PEM,
                    api_base_url="https://api.github.com", http=http,
                )

    async def test_a_bad_key_is_refused_before_github_is_asked(self) -> None:
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            return httpx.Response(200, json=_APP)

        async with _client(handler) as http:
            with pytest.raises(GitHubAppRefusedError, match="private key"):
                await fetch_github_app(
                    resolver=_fake_dns,
                    app_id="5107032", private_key_pem="not a key",
                    api_base_url="https://api.github.com", http=http,
                )
        assert asked == []

    async def test_an_answer_that_does_not_name_the_page_is_refused(self) -> None:
        async with _client(lambda _r: httpx.Response(200, json={"id": 5107032})) as http:
            with pytest.raises(GitHubAppRefusedError, match="did not name"):
                await fetch_github_app(
                    resolver=_fake_dns,
                    app_id="5107032", private_key_pem=_PEM,
                    api_base_url="https://api.github.com", http=http,
                )

    async def test_a_transport_failure_is_left_to_the_caller(self) -> None:
        """Unreachable is not "misconfigured": the caller maps it to a retryable status."""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        async with _client(handler) as http:
            with pytest.raises(httpx.ConnectError):
                await fetch_github_app(
                    resolver=_fake_dns,
                    app_id="5107032", private_key_pem=_PEM,
                    api_base_url="https://api.github.com", http=http,
                )


@pytest.mark.asyncio
class TestProbeGitHub:
    async def test_2xx_is_ok_and_signs_a_valid_app_jwt(self) -> None:
        captured: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization", "")
            return httpx.Response(200, json=_APP)

        async with _client(handler) as http:
            result = await probe_github(
                resolver=_fake_dns,
                app_id="123456", private_key_pem=_PEM,
                api_base_url="https://api.github.com", http=http,
            )
        assert result == ConnectionTestResult(ok=True)
        assert captured["url"] == "https://api.github.com/app"
        # The Authorization carries a real RS256 JWT with iss=app_id.
        assert captured["auth"].startswith("Bearer ")
        decoded = jwt.decode(
            captured["auth"].removeprefix("Bearer "),
            options={"verify_signature": False},
        )
        assert decoded["iss"] == "123456"

    async def test_401_is_rejected(self) -> None:
        async with _client(lambda _r: httpx.Response(401)) as http:
            result = await probe_github(
                resolver=_fake_dns,
                app_id="1", private_key_pem=_PEM,
                api_base_url="https://api.github.com", http=http,
            )
        assert result.ok is False
        assert "rejected" in result.error_message.lower()
        assert "401" in result.error_message

    async def test_unexpected_status_is_not_ok(self) -> None:
        async with _client(lambda _r: httpx.Response(500)) as http:
            result = await probe_github(
                resolver=_fake_dns,
                app_id="1", private_key_pem=_PEM,
                api_base_url="https://api.github.com", http=http,
            )
        assert result.ok is False
        assert "500" in result.error_message

    async def test_malformed_pem_is_a_credential_error_not_a_crash(self) -> None:
        # No HTTP call should be made when the key can't be signed.
        def handler(_r: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("must not hit the network on a bad key")

        async with _client(handler) as http:
            result = await probe_github(
                resolver=_fake_dns,
                app_id="1", private_key_pem="-----BEGIN NONSENSE-----",
                api_base_url="https://api.github.com", http=http,
            )
        assert result.ok is False
        assert "private key" in result.error_message.lower()

    async def test_network_error_is_unreachable(self) -> None:
        def handler(_r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom")

        async with _client(handler) as http:
            result = await probe_github(
                resolver=_fake_dns,
                app_id="1", private_key_pem=_PEM,
                api_base_url="https://api.github.com", http=http,
            )
        assert result.ok is False
        assert "could not reach" in result.error_message.lower()
