from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Configuration for parser-service."""

    service_name: str = "parser-service"
    grpc_port: int = 50051
    http_port: int = 8001

    # Supported parsing languages
    supported_languages: list[str] = ["python", "php", "typescript", "javascript"]


settings = Settings()
