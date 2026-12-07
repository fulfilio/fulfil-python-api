"""Defines fixtures available to all tests."""

import os

import pytest

from fulfil_client import BearerAuth, Client
from fulfil_client.model import model_base

# Fixtures that talk to a live Fulfil instance. Any test using one of them
# is marked `integration` and skipped, with the reason in the summary, when
# FULFIL_API_KEY is not set.
LIVE_FIXTURES = {"client", "oauth_client", "Model", "ModelWithCache"}


def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="integration: FULFIL_API_KEY not set")
    for item in items:
        if LIVE_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.integration)
            if not os.environ.get("FULFIL_API_KEY"):
                item.add_marker(skip)


@pytest.fixture
def client():
    return Client("demo", os.environ["FULFIL_API_KEY"])


@pytest.fixture
def oauth_client():
    return Client("demo", auth=BearerAuth(os.environ["FULFIL_OAUTH_TOKEN"]))


@pytest.fixture
def Model(client):
    return model_base(client)


@pytest.fixture
def ModelWithCache(client):
    import redis

    return model_base(
        client, cache_backend=redis.StrictRedis(host="localhost", port=6379, db=0)
    )
