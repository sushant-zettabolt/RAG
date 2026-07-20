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
    """auth(<group> | "none" | "ingest") -> headers dict for that caller.

    A role that is a group name ("UG1"…) means "a caller who is a member of that group".
    In local/header mode this fabricates X-Auth-Groups directly — the value is just the
    group name, since resolve_groups passes names through when there's no GROUP_MAP.
    In prod/bearer mode it looks up a real Entra JWT (bearer_token_<group>) from
    config.yaml and skips the test if that token isn't configured.
    """
    def _make(role):
        if env["auth_mode"] == "header":
            if role == "none":
                return {}
            if role == "ingest":
                return {"X-Ingest-Role": env["ingest_role_header"]}
            return {"X-Auth-Groups": role}  # role IS the group name locally

        token_key = {
            "none": "bearer_token_no_groups",
            "ingest": "bearer_token_ingest",
        }.get(role, f"bearer_token_{role.lower()}")
        token = env.get(token_key)
        if not token:
            pytest.skip(f"prod bearer token '{token_key}' not set in tests/config.yaml")
        return {"Authorization": f"Bearer {token}"}

    return _make
