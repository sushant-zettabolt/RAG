import os
import sys

import yaml
import pytest

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")

# test_auth.py imports the service's group resolver directly — it's pure logic over env
# vars, so it's tested in-process rather than against the running container.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp", "app"))


@pytest.fixture(scope="session")
def env():
    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    active = cfg["active"]
    settings = dict(cfg[active])
    settings["_active"] = active
    return settings


@pytest.fixture(scope="session")
def base_url(env):
    return env["base_url"].rstrip("/")


@pytest.fixture(scope="session")
def auth(env):
    """auth("finance" | "legal" | "none" | "ingest") -> headers dict for that role.

    In local/header mode this fabricates X-Auth-Groups directly (there's no APIM
    locally to derive it from a token). In prod/bearer mode it looks up a real
    Entra JWT from config.yaml and skips the test if that token isn't configured.
    """
    def _make(role):
        if env["auth_mode"] == "header":
            return {
                "finance": {"X-Auth-Groups": env["finance_groups"]},
                "legal": {"X-Auth-Groups": env["legal_groups"]},
                "none": {},
                "ingest": {"X-Ingest-Role": env["ingest_role_header"]},
            }[role]

        token_key = {
            "finance": "bearer_token_finance",
            "legal": "bearer_token_legal",
            "none": "bearer_token_no_groups",
            "ingest": "bearer_token_ingest",
        }[role]
        token = env.get(token_key)
        if not token:
            pytest.skip(f"prod bearer token '{token_key}' not set in tests/config.yaml")
        return {"Authorization": f"Bearer {token}"}

    return _make
