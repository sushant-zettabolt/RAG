"""Environment configuration. All secrets arrive as Key Vault-backed Container App
secret env vars (see terraform/entra_shim.tf) — this module never reads Key Vault
itself, matching the existing mcp/app pattern for weaviate-key / jina-key.
"""
import os


class Settings:
    def __init__(self) -> None:
        self.entra_tenant_id = _require("ENTRA_TENANT_ID")
        self.entra_upstream_client_id = _require("ENTRA_UPSTREAM_CLIENT_ID")
        self.entra_upstream_client_secret = _require("ENTRA_UPSTREAM_CLIENT_SECRET")
        self.entra_resource_app_id = _require("ENTRA_RESOURCE_APP_ID")
        self.entra_resource_scope = os.environ.get("ENTRA_RESOURCE_SCOPE", "access_as_user")
        self.shim_public_base_url = _require("SHIM_PUBLIC_BASE_URL").rstrip("/")

        self.database_url = _require("SHIM_DATABASE_URL")

        self.introspect_shared_secret = _require("SHIM_INTROSPECT_SHARED_SECRET")

        self.opaque_access_token_ttl_seconds = int(
            os.environ.get("OPAQUE_ACCESS_TOKEN_TTL_SECONDS", "900")
        )
        self.registration_expiry_days = int(os.environ.get("REGISTRATION_EXPIRY_DAYS", "90"))
        self.auth_code_ttl_seconds = int(os.environ.get("SHIM_AUTH_CODE_TTL_SECONDS", "120"))

    @property
    def entra_authorize_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.entra_tenant_id}/oauth2/v2.0/authorize"

    @property
    def entra_token_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.entra_tenant_id}/oauth2/v2.0/token"

    @property
    def entra_scope(self) -> str:
        return f"api://{self.entra_resource_app_id}/{self.entra_resource_scope} offline_access openid"

    @property
    def shim_callback_url(self) -> str:
        return f"{self.shim_public_base_url}/callback"


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set — refusing to start")
    return value


settings: Settings | None = None


def get_settings() -> Settings:
    global settings
    if settings is None:
        settings = Settings()
    return settings
