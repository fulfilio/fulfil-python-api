"""Defines fixtures available to all tests."""

import os

import pytest

from fulfil_client import BearerAuth, Client
from fulfil_client.model import model_base

# Fixtures that talk to a live Fulfil instance. Any test using one of them
# is marked `integration` and skipped, with the reason in the summary, when
# FULFIL_API_KEY is not set. FULFIL_SUBDOMAIN and FULFIL_BASE_URL pick the
# instance (default: demo.fulfil.io); REDIS_URL the cache backend.
LIVE_FIXTURES = {"client", "oauth_client", "Model", "ModelWithCache"}


def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="integration: FULFIL_API_KEY not set")
    for item in items:
        if LIVE_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.integration)
            if not os.environ.get("FULFIL_API_KEY"):
                item.add_marker(skip)


def instance():
    return {
        "subdomain": os.environ.get("FULFIL_SUBDOMAIN", "demo"),
        "base_url": os.environ.get("FULFIL_BASE_URL", "fulfil.io"),
    }


@pytest.fixture
def client():
    return Client(api_key=os.environ["FULFIL_API_KEY"], **instance())


@pytest.fixture
def oauth_client():
    return Client(auth=BearerAuth(os.environ["FULFIL_OAUTH_TOKEN"]), **instance())


@pytest.fixture
def Model(client):
    return model_base(client)


@pytest.fixture
def ModelWithCache(client):
    import redis

    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    return model_base(client, cache_backend=redis.Redis.from_url(url))
