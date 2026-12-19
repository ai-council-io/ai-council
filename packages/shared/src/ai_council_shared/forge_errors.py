"""Closed error codes shared by the forge RPCs and the gateway."""

from __future__ import annotations

from enum import StrEnum


class ForgeFailure(StrEnum):
    INTERNAL_ADDRESS = "forge_internal_address"
    METADATA_ADDRESS = "forge_metadata_address"
    INVALID_ADDRESS = "forge_invalid_address"
    DNS_TEMPORARY = "forge_dns_temporary"
    DNS_NAME = "forge_dns_name"
    PROXY = "forge_proxy"
    TLS = "forge_tls"
    STATE_INVALID = "state_invalid"
    REAUTH = "forge_reauth_required"
    OAUTH_CLIENT = "forge_oauth_client"
    TOKEN_REFUSED = "forge_token_refused"
    TOKEN_RESPONSE = "forge_token_response"
    PROVIDER_ERROR = "provider_error"
    UNAVAILABLE = "provider_unavailable"

    @classmethod
    def from_message(cls, message: str | None) -> ForgeFailure | None:
        try:
            return cls(message)
        except ValueError:
            return None

    @property
    def guidance(self) -> str:
        return _GUIDANCE[self]


_GUIDANCE = {
    ForgeFailure.INTERNAL_ADDRESS: (
        "Edit the forge address in Settings → Git Forges. For a trusted internal forge, "
        "ask your administrator to check AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL."
    ),
    ForgeFailure.METADATA_ADDRESS: "Cloud metadata endpoints cannot be used. Edit the forge address.",
    ForgeFailure.INVALID_ADDRESS: "The forge web or API address was refused. Check the saved address.",
    ForgeFailure.DNS_TEMPORARY: "The DNS resolver could not answer. Retry shortly.",
    ForgeFailure.DNS_NAME: "The forge name could not be resolved. Check the saved address and DNS.",
    ForgeFailure.PROXY: "The forge proxy could not establish a connection. Check the server proxy configuration.",
    ForgeFailure.TLS: "The forge TLS connection failed. Check the certificate and the server's trust settings.",
    ForgeFailure.STATE_INVALID: "That sign-in link expired or was already used. Start the connection again.",
    ForgeFailure.REAUTH: "Reconnect your forge account in Settings → Git Forges.",
    ForgeFailure.OAUTH_CLIENT: "Check the OAuth application credentials in Settings → Git Forges and connect again.",
    ForgeFailure.TOKEN_REFUSED: "The forge refused the token. Check its permissions and paste a valid token.",
    ForgeFailure.TOKEN_RESPONSE: "The forge returned an invalid OAuth token response. Check the OAuth application.",
    ForgeFailure.PROVIDER_ERROR: "The forge did not complete the request. Check the configuration and try again.",
    ForgeFailure.UNAVAILABLE: "The forge is unreachable right now. Try again shortly.",
}
