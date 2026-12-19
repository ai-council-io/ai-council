import asyncio
import ssl
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import httpcore
import httpx
import pytest
from ai_council_shared import outbound_url
from ai_council_shared.outbound_url import OutboundUrlRefusedError, OutboundUrlUnresolvedError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from forge_service.outbound_proxy import ForgeProxyError
from forge_service.outbound_transport import ForgeOutboundTransport

_HOST = "forge.example.test"
_FIRST = "93.184.216.34"
_SECOND = "93.184.216.35"
_IPV6 = "2606:4700:4700::1111"
_OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"


class _Wire(httpcore.AsyncNetworkStream):
    def __init__(self, address: str, events: list[tuple], *, proxy_status: int = 200) -> None:
        self.address = address
        self.events = events
        self.proxy_status = proxy_status
        self.reply = b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if not buffer:
            return
        self.events.append(("write", self.address, buffer))
        if buffer.startswith(b"CONNECT "):
            self.reply = f"HTTP/1.1 {self.proxy_status} Fixture\r\nContent-Length: 0\r\n\r\n".encode()
        elif buffer.startswith((b"GET ", b"POST ")):
            self.reply = _OK

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        data, self.reply = self.reply[:max_bytes], self.reply[max_bytes:]
        return data

    async def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.AsyncNetworkStream:
        self.events.append(("tls", server_hostname, ssl_context.check_hostname, ssl_context.verify_mode))
        return self

    async def aclose(self) -> None:
        self.events.append(("close", self.address))

    def get_extra_info(self, info: str) -> object:
        return None


class _Network(httpcore.AsyncNetworkBackend):
    def __init__(self, *, failures: int = 0, proxy_status: int = 200) -> None:
        self.events: list[tuple] = []
        self.failures = failures
        self.proxy_status = proxy_status

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> _Wire:
        self.events.append(("dial", host, port))
        if self.failures:
            self.failures -= 1
            raise httpcore.ConnectError("fixture dial failure")
        return _Wire(host, self.events, proxy_status=self.proxy_status)

    async def sleep(self, seconds: float) -> None:
        self.events.append(("retry", seconds))


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.upper(), raising=False)
    for key in (outbound_url.ALLOWLIST_ENV, "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(key, raising=False)


def _dns(monkeypatch: pytest.MonkeyPatch, network: _Network, *answers: list[str]) -> None:
    remaining = iter(answers)

    def lookup(host: str) -> list[str]:
        network.events.append(("dns", host))
        return next(remaining)

    monkeypatch.setattr(outbound_url, "_default_resolver", lookup)


def _client(network: _Network, url: str = f"https://{_HOST}:8443", *, retries: int = 0) -> httpx.AsyncClient:
    transport = ForgeOutboundTransport(httpx.URL(url), retries=retries, network=network)
    return httpx.AsyncClient(base_url=url, transport=transport, trust_env=False)


@pytest.mark.asyncio
async def test_new_and_reused_sockets_use_the_current_checked_address(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network()
    _dns(monkeypatch, network, [_FIRST], [_FIRST], [_SECOND], [_SECOND])
    async with _client(network) as client:
        assert (await client.get("/first")).text == "ok"
        assert (await client.get("/reuse")).text == "ok"
        assert (await client.post("/changed", content=b"one post")).text == "ok"

    assert [event for event in network.events if event[0] == "dial"] == [
        ("dial", _FIRST, 8443),
        ("dial", _SECOND, 8443),
    ]
    writes = [(entry[1], entry[2]) for entry in network.events if entry[0] == "write"]
    assert [ip for ip, data in writes if data.startswith((b"GET ", b"POST "))] == [_FIRST, _FIRST, _SECOND]
    assert all(f"Host: {_HOST}:8443".encode() in data for _, data in writes if b"HTTP/1.1" in data)
    assert [event for event in network.events if event[0] == "tls"] == [
        ("tls", _HOST, True, ssl.CERT_REQUIRED),
        ("tls", _HOST, True, ssl.CERT_REQUIRED),
    ]
    assert writes.count((_SECOND, b"one post")) == 1
    assert [event for event in network.events if event[0] == "close"] == [("close", _FIRST), ("close", _SECOND)]


@pytest.mark.asyncio
async def test_every_retry_and_fallback_checks_fresh_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network(failures=2)
    _dns(monkeypatch, network, [_FIRST, _IPV6], [_FIRST, _IPV6], [_SECOND])
    async with _client(network, retries=1) as client:
        assert (await client.get("/data")).text == "ok"
    assert [event[:2] for event in network.events if event[0] in {"dns", "dial"}] == [
        ("dns", _HOST),
        ("dial", _FIRST),
        ("dns", _HOST),
        ("dial", _IPV6),
        ("dns", _HOST),
        ("dial", _SECOND),
    ]


@pytest.mark.asyncio
async def test_dns_uses_the_callers_connection_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network()
    release_dns = Event()

    def wait_for_dns(host: str) -> list[str]:
        release_dns.wait()
        return [_FIRST]

    monkeypatch.setattr(outbound_url, "_default_resolver", wait_for_dns)
    try:
        async with _client(network) as client:
            with pytest.raises(OutboundUrlUnresolvedError):
                async with asyncio.timeout(1):
                    await client.get("/slow-dns", timeout=httpx.Timeout(5, connect=0.05))
    finally:
        release_dns.set()
    assert network.events == []


@pytest.mark.asyncio
async def test_redirect_is_refused_without_a_second_request(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network()
    _dns(monkeypatch, network, [_FIRST])

    async def redirect(wire: _Wire, max_bytes: int, timeout: float | None = None) -> bytes:
        return b"HTTP/1.1 302 Found\r\nLocation: /another-path\r\nContent-Length: 0\r\n\r\n"

    monkeypatch.setattr(_Wire, "read", redirect)
    async with _client(network, retries=2) as client:
        with pytest.raises(OutboundUrlRefusedError, match="redirect refused"):
            await client.get("/initial", follow_redirects=True)
    assert len([event for event in network.events if event[0] == "write"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("after", ["dial failure", "successful request"])
async def test_policy_refusal_stops_before_socket_or_write(monkeypatch: pytest.MonkeyPatch, after: str) -> None:
    network = _Network(failures=int(after == "dial failure"))
    _dns(monkeypatch, network, [_FIRST], ["10.0.0.8"])
    async with _client(network, retries=2) as client:
        if after == "successful request":
            assert (await client.get("/known")).text == "ok"
        with pytest.raises(OutboundUrlRefusedError):
            await client.get("/refuse")
    assert [event for event in network.events if event[0] == "dial"] == [("dial", _FIRST, 8443)]
    assert all(b"/refuse" not in event[2] for event in network.events if event[0] == "write")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,headers,extensions",
    [
        (f"http://{_HOST}:8443", {}, {}),
        (f"https://{_HOST}", {}, {}),
        ("https://other.example.test:8443", {}, {}),
        (f"https://{_HOST}:8443", {"Host": "other.example.test"}, {}),
        (f"https://{_HOST}:8443", {}, {"sni_hostname": "other.example.test"}),
    ],
)
async def test_origin_host_and_tls_name_are_fixed(url: str, headers: dict, extensions: dict) -> None:
    network = _Network()
    async with _client(network) as client:
        with pytest.raises(OutboundUrlRefusedError):
            await client.get(url, headers=headers, extensions=extensions)
    assert network.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("proxy_scheme", ["http", "https"])
async def test_proxy_tunnels_to_the_checked_ip_and_keeps_forge_identity(
    monkeypatch: pytest.MonkeyPatch,
    scheme: str,
    proxy_scheme: str,
) -> None:
    network = _Network()
    monkeypatch.setenv(f"{scheme.upper()}_PROXY", f"{proxy_scheme}://proxy-owner:secret@proxy.example.test:3128")
    _dns(monkeypatch, network, [_IPV6])
    async with _client(network, f"{scheme}://{_HOST}:8443") as client:
        assert (await client.get("/payload")).text == "ok"
    assert ("dial", "proxy.example.test", 3128) in network.events
    writes = [event[2] for event in network.events if event[0] == "write"]
    assert writes[0].startswith(f"CONNECT [{_IPV6}]:8443 HTTP/1.1".encode())
    assert b"Proxy-Authorization: Basic " in writes[0]
    assert f"Host: {_HOST}:8443".encode() in writes[1]
    assert b"Proxy-Authorization" not in writes[1]
    names = [event[1] for event in network.events if event[0] == "tls"]
    expected_names = ["proxy.example.test"] if proxy_scheme == "https" else []
    if scheme == "https":
        expected_names.append(_HOST)
    assert names == expected_names


@pytest.mark.asyncio
async def test_no_proxy_uses_original_forge_name(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network()
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example.test:3128")
    monkeypatch.setenv("NO_PROXY", f".{_HOST.removeprefix('forge.')}")
    _dns(monkeypatch, network, [_FIRST])
    async with _client(network) as client:
        assert (await client.get("/payload")).text == "ok"
    assert ("dial", _FIRST, 8443) in network.events


@pytest.mark.asyncio
async def test_proxy_refusal_closes_tunnel_without_sending_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network(proxy_status=405)
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example.test:3128")
    _dns(monkeypatch, network, [_FIRST])
    async with _client(network) as client:
        with pytest.raises(ForgeProxyError, match="refused CONNECT"):
            await client.post("/payload", content=b"not sent")
    assert [event[:2] for event in network.events] == [
        ("dns", _HOST),
        ("dial", "proxy.example.test"),
        ("write", "proxy.example.test"),
        ("close", "proxy.example.test"),
    ]


def test_unsupported_proxy_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALL_PROXY", "socks5://proxy.example.test:3128")
    with pytest.raises(ForgeProxyError, match=r"HTTP\(S\)"):
        _client(_Network())


def _server_certificate(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, _HOST)])
    now = datetime.now(UTC)
    leaf = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(_HOST)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.mark.asyncio
async def test_real_tls_checks_the_original_hostname(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cert, key = _server_certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setenv(outbound_url.ALLOWLIST_ENV, "127.0.0.1/32")
    monkeypatch.setattr(outbound_url, "_default_resolver", lambda host: ["127.0.0.1"])
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert, key)
    names: list[str | None] = []
    server_tls.set_servername_callback(lambda sock, name, ctx: names.append(name))
    requests: list[bytes] = []

    async def reply(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(_OK)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(reply, "127.0.0.1", 0, ssl=server_tls) as server:
        port = server.sockets[0].getsockname()[1]
        good = httpx.URL(f"https://{_HOST}:{port}")
        bad = good.copy_with(host="mismatch.example.test")
        async with httpx.AsyncClient(transport=ForgeOutboundTransport(good), trust_env=False) as client:
            assert (await client.get(good)).text == "ok"
        async with httpx.AsyncClient(transport=ForgeOutboundTransport(bad), trust_env=False) as client:
            with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                await client.get(bad)
    assert names == [_HOST, bad.host]
    assert len(requests) == 1
    assert f"Host: {_HOST}:{port}".encode() in requests[0]
