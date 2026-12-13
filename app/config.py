"""App settings, read once from environment variables (.env supported)."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

EMBEDDING_DIM = 1536


def _float(name: str, default: float) -> float:
    return float(os.getenv(name) or default)


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://nadlan:nadlan_local_only@localhost:5433/nadlan"
    )
    azure_endpoint: str = os.getenv("AZURE_OPENAI_ENDPOINT", "").strip()
    azure_api_key: str = os.getenv("AZURE_OPENAI_API_KEY", "").strip()
    azure_api_version: str = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")
    chat_deployment: str = os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt-4.1-mini")
    embedding_deployment: str = os.getenv(
        "AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-small"
    )
    # USD per 1M tokens. Estimates only: verify against Azure pricing.
    price_chat_input: float = _float("PRICE_CHAT_INPUT_PER_M", 0.40)
    price_chat_output: float = _float("PRICE_CHAT_OUTPUT_PER_M", 1.60)
    price_embedding: float = _float("PRICE_EMBEDDING_PER_M", 0.02)
    require_auth: bool = os.getenv("REQUIRE_AUTH", "false").lower() == "true"

    @property
    def provider(self) -> str:
        # No endpoint configured -> everything runs locally with the mock provider.
        return "azure" if self.azure_endpoint else "mock"

    @property
    def chat_model(self) -> str:
        return self.chat_deployment if self.provider == "azure" else "mock-rule-agent"

    @property
    def embedding_model(self) -> str:
        return self.embedding_deployment if self.provider == "azure" else "mock-ngram-hash"


settings = Settings()

DATA_DIR = ROOT / "data"
DOCS_DIR = DATA_DIR / "docs"
