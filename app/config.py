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
    # OCR for scanned files (Azure AI Document Intelligence). Empty -> scanned files are rejected.
    docintel_endpoint: str = os.getenv("DOCINTEL_ENDPOINT", "").strip()
    docintel_key: str = os.getenv("DOCINTEL_KEY", "").strip()
    price_ocr_per_1k_pages: float = _float("PRICE_OCR_PER_1K_PAGES", 1.50)  # S0 read model, estimate
    require_auth: bool = os.getenv("REQUIRE_AUTH", "false").lower() == "true"
    # Web search through a remote MCP server (default: Tavily). Empty key -> the chat toggle is off.
    web_mcp_url: str = os.getenv("WEB_MCP_URL", "https://mcp.tavily.com/mcp/").strip()
    web_mcp_key: str = os.getenv("WEB_MCP_KEY", "").strip()
    web_mcp_tool: str = os.getenv("WEB_MCP_TOOL", "tavily_search").strip()
    # E-mail through Azure Communication Services (deploy/setup-email.ps1). Empty -> the mail app fallback.
    mail_connection_string: str = os.getenv("MAIL_CONNECTION_STRING", "").strip()
    mail_sender: str = os.getenv("MAIL_SENDER", "").strip()
    # Or a regular mailbox over SMTP (deploy/setup-gmail.ps1): Gmail with an app password. Takes precedence.
    mail_smtp_user: str = os.getenv("MAIL_SMTP_USER", "").strip()
    mail_smtp_password: str = os.getenv("MAIL_SMTP_PASSWORD", "").replace(" ", "").strip()
    mail_smtp_host: str = os.getenv("MAIL_SMTP_HOST", "smtp.gmail.com").strip()
    mail_smtp_port: int = int(os.getenv("MAIL_SMTP_PORT", "587"))
    # Paused by default: the code and the key stay ready; WEB_SEARCH_ON=true turns the toggle on.
    # On when a key is set; WEB_SEARCH_ON=false pauses it. Each chat still searches the web only
    # when the user turns the toggle on (ChatRequest.web).
    web_search_on: bool = os.getenv("WEB_SEARCH_ON", "true").lower() == "true"
    # Rate limiting (app/ratelimit.py reads its own variables: RATE_LIMIT_*, REDIS_URL).
    # Client IP from X-Forwarded-For only behind App Service, where the platform front end sets it.
    trust_proxy: bool = os.getenv("TRUST_PROXY", "true" if os.getenv("WEBSITE_SITE_NAME") else "false").lower() == "true"

    @property
    def web_search_configured(self) -> bool:
        return bool(self.web_mcp_url and self.web_mcp_key)

    @property
    def web_search_enabled(self) -> bool:
        return self.web_search_configured and self.web_search_on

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


def deployment_info() -> dict:
    """Where the app runs, for the "how it works" page. Service and region names
    only: never hostnames, keys or connection strings."""
    on_app_service = bool(os.getenv("WEBSITE_SITE_NAME"))  # set by App Service
    on_azure_db = "postgres.database.azure.com" in settings.database_url
    return {
        "hosting": "Azure App Service" if on_app_service else "local (uvicorn)",
        "app_region": os.getenv("REGION_NAME") or None,  # set by App Service
        "app_sku": os.getenv("WEBSITE_SKU") or None,  # set by App Service
        "database": "Azure Database for PostgreSQL Flexible Server" if on_azure_db else "PostgreSQL in Docker (local)",
        "db_region": os.getenv("DEPLOY_DB_REGION") or None,  # set by deploy script
        "openai_region": os.getenv("DEPLOY_OPENAI_REGION") or None,  # set by deploy script
        "auth_required": settings.require_auth,
        "ocr": "Azure AI Document Intelligence (prebuilt-read)" if settings.docintel_endpoint else None,
        "ocr_region": os.getenv("DEPLOY_OCR_REGION") or None,  # set by the OCR setup script
    }

DATA_DIR = ROOT / "data"
DOCS_DIR = DATA_DIR / "docs"
