import os
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

# Resolve project root and load .env file
ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT_DIR / ".env"
load_dotenv(dotenv_path=ENV_PATH)

# Centralized Settings
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./requirement_space.db").strip("'\" ")

ADMIN_INVITE_CODE_HASH = os.getenv("ADMIN_INVITE_CODE_HASH", "").strip()

# Load and validate LLM_CONFIG_ENCRYPTION_KEY
LLM_CONFIG_ENCRYPTION_KEY = os.getenv("LLM_CONFIG_ENCRYPTION_KEY", "").strip()

if not LLM_CONFIG_ENCRYPTION_KEY:
    raise ValueError(
        "CRITICAL CONFIG ERROR: 'LLM_CONFIG_ENCRYPTION_KEY' environment variable is missing. "
        "It must be configured in .env as a 32-byte URL-safe base64-encoded key for credential encryption."
    )

try:
    # Attempt to initialize Fernet to validate the key format
    Fernet(LLM_CONFIG_ENCRYPTION_KEY.encode())
except Exception as e:
    raise ValueError(
        f"CRITICAL CONFIG ERROR: 'LLM_CONFIG_ENCRYPTION_KEY' is invalid: {e!s}. "
        "A valid key must be 32 URL-safe base64-encoded bytes. "
        "You can generate one using: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
    )

# Session config
try:
    AUTH_SESSION_EXPIRE_DAYS = int(os.getenv("AUTH_SESSION_EXPIRE_DAYS", "30").strip())
except ValueError:
    AUTH_SESSION_EXPIRE_DAYS = 30

AUTH_COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "false").strip().lower() in ("true", "1", "yes")
ENV = os.getenv("ENV", "development").strip().lower()

if ENV == "production" and not AUTH_COOKIE_SECURE:
    raise ValueError("AUTH_COOKIE_SECURE must be true in production")

AUTH_COOKIE_DOMAIN = os.getenv("AUTH_COOKIE_DOMAIN", "").strip()
AUTH_COOKIE_SAMESITE = os.getenv("AUTH_COOKIE_SAMESITE", "lax").strip().lower()

# Delegated OAuth authorization server settings. The issuer is the public origin of
# this backend; the web app URL is where the consent page lives. Resources are the
# canonical audience identifiers bound into access tokens (RFC 8707 / RFC 9728).
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000").strip().rstrip("/")
PUBLIC_WEB_URL = os.getenv("PUBLIC_WEB_URL", "http://localhost:3000").strip().rstrip("/")
OAUTH_API_RESOURCE = os.getenv(
    "OAUTH_API_RESOURCE", f"{PUBLIC_BASE_URL}/api"
).strip().rstrip("/")
OAUTH_MCP_RESOURCE = os.getenv(
    "OAUTH_MCP_RESOURCE", f"{PUBLIC_BASE_URL}/mcp"
).strip().rstrip("/")
try:
    OAUTH_AUTHORIZATION_CODE_TTL_SECONDS = int(
        os.getenv("OAUTH_AUTHORIZATION_CODE_TTL_SECONDS", "300").strip()
    )
except ValueError:
    OAUTH_AUTHORIZATION_CODE_TTL_SECONDS = 300
try:
    OAUTH_ACCESS_TOKEN_TTL_SECONDS = int(
        os.getenv("OAUTH_ACCESS_TOKEN_TTL_SECONDS", "3600").strip()
    )
except ValueError:
    OAUTH_ACCESS_TOKEN_TTL_SECONDS = 3600
try:
    OAUTH_REFRESH_TOKEN_TTL_SECONDS = int(
        os.getenv("OAUTH_REFRESH_TOKEN_TTL_SECONDS", str(30 * 24 * 3600)).strip()
    )
except ValueError:
    OAUTH_REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3600

for _resource_name, _resource_value in (
    ("OAUTH_API_RESOURCE", OAUTH_API_RESOURCE),
    ("OAUTH_MCP_RESOURCE", OAUTH_MCP_RESOURCE),
):
    if not _resource_value.startswith(("http://", "https://")):
        raise ValueError(f"{_resource_name} must be an absolute http(s) URI")


def _oauth_resource_path(resource: str) -> str:
    from urllib.parse import urlparse

    return urlparse(resource).path.rstrip("/")


def _validate_oauth_resources(api_resource: str, mcp_resource: str) -> None:
    if api_resource == mcp_resource:
        raise ValueError("OAUTH_API_RESOURCE and OAUTH_MCP_RESOURCE must be distinct")
    # PRM 的 well-known 后缀由 resource path 决定；路径相同则无法同时发布两个
    # 资源文档（即使 origin 不同），启动时直接拒绝而不是静默返回其中一个。
    if _oauth_resource_path(api_resource) == _oauth_resource_path(mcp_resource):
        raise ValueError(
            "OAUTH_API_RESOURCE and OAUTH_MCP_RESOURCE must have distinct paths"
        )


_validate_oauth_resources(OAUTH_API_RESOURCE, OAUTH_MCP_RESOURCE)

if ENV == "production":
    if not PUBLIC_BASE_URL.startswith("https://"):
        raise ValueError("PUBLIC_BASE_URL must be an https origin in production")
    if not PUBLIC_WEB_URL.startswith("https://"):
        raise ValueError("PUBLIC_WEB_URL must be an https origin in production")
    if not OAUTH_API_RESOURCE.startswith("https://") or not OAUTH_MCP_RESOURCE.startswith(
        "https://"
    ):
        raise ValueError("OAuth protected resources must use https in production")

# Knowledge Base Settings
_raw_storage_dir = os.getenv("KNOWLEDGE_STORAGE_DIR", "storage/knowledge").strip()
KNOWLEDGE_STORAGE_DIR = (
    _raw_storage_dir
    if os.path.isabs(_raw_storage_dir)
    else str(ROOT_DIR / _raw_storage_dir)
)
try:
    KNOWLEDGE_MAX_FILE_SIZE_MB = int(os.getenv("KNOWLEDGE_MAX_FILE_SIZE_MB", "25").strip())
except ValueError:
    KNOWLEDGE_MAX_FILE_SIZE_MB = 25

allowed_exts_str = os.getenv("KNOWLEDGE_ALLOWED_EXTENSIONS", ".pdf,.docx,.pptx,.xlsx,.md,.txt,.csv,.json,.html").strip()
KNOWLEDGE_ALLOWED_EXTENSIONS = [ext.strip().lower() for ext in allowed_exts_str.split(",") if ext.strip()]

try:
    KNOWLEDGE_MAX_PROJECT_STORAGE_MB = int(os.getenv("KNOWLEDGE_MAX_PROJECT_STORAGE_MB", "200").strip())
except ValueError:
    KNOWLEDGE_MAX_PROJECT_STORAGE_MB = 200

# Feature Flag
KNOWLEDGE_BASE_ENABLED = os.getenv("KNOWLEDGE_BASE_ENABLED", "true").strip().lower() in ("true", "1", "yes")

LLM_LOCALE_VALIDATION_MODE = os.getenv(
    "LLM_LOCALE_VALIDATION_MODE",
    "observe",
).strip().lower()
if LLM_LOCALE_VALIDATION_MODE not in {"observe", "enforce"}:
    raise ValueError(
        "LLM_LOCALE_VALIDATION_MODE must be 'observe' or 'enforce'"
    )
