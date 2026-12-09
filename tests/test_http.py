"""
Offline tests for the HTTP layer, run against httpx2.MockTransport.
"""

import base64
import json
from urllib.parse import parse_qs

import httpx2
import pytest

from fulfil_client import BearerAuth, Client, ClientError, ServerError
from fulfil_client.client import CLIENT_USER_AGENT, RateLimitRetryTransport
from fulfil_client.exceptions import AuthenticationError, RateLimitError, UserError
from fulfil_client.oauth import Session


def make_client(handler, **kwargs):
    kwargs.setdefault("context", {"company": 1})
    return Client("acme", "api-key", transport=httpx2.MockTransport(handler), **kwargs)


def test_rpc_request_shape():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[{"id": 1}])

    client = make_client(handler, user_agent="test-agent")
    assert client.model("res.partner").search_read([], 0, 1, None, ["name"]) == [
        {"id": 1}
    ]
    client.model("res.partner").write([1], {"name": "x"})

    query, put = seen
    assert query.method == "QUERY"
    assert put.method == "PUT"
    assert str(query.url).startswith(
        "https://acme.fulfil.io/api/v2/model/res.partner/search_read?"
    )
    assert json.loads(query.url.params["context"]) == {"company": 1}
    assert json.loads(query.content) == [[], 0, 1, None, ["name"]]
    assert query.headers["x-api-key"] == "api-key"
    assert query.headers["content-type"] == "application/json"
    assert put.headers["content-type"] == "application/json"
    assert query.headers["user-agent"] == "test-agent " + CLIENT_USER_AGENT


def test_default_user_agent():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    client = make_client(handler)
    client.model("a").search([])
    client.set_user_agent("MyApp/2.0")
    client.model("a").search([])
    ua = seen[0].headers["user-agent"]
    assert ua == CLIENT_USER_AGENT
    assert ua.startswith("fulfil-client-python/")
    assert " python/" in ua and " httpx2/" in ua
    assert seen[1].headers["user-agent"] == "MyApp/2.0 " + CLIENT_USER_AGENT


def test_find_omits_field_param_when_none():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    model = make_client(handler).model("ir.model")
    model.find([])
    model.find([], fields=["a", "b"])
    assert "field" not in seen[0].url.params
    assert seen[1].url.params.get_list("field") == ["a", "b"]


def test_no_context_fetched_or_sent_by_default():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    client = Client("acme", "api-key", transport=httpx2.MockTransport(handler))
    assert seen == []  # no preferences fetched at construction
    model = client.model("res.partner")
    model.search([])
    model.get(1)
    model.find([])
    client.report("sale.order").execute(records=[1])
    assert [r.url.params.get("context") for r in seen] == [None] * 4


def test_context_overrides_merge():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    model = make_client(handler).model("res.partner")  # context={"company": 1}
    model.search([], context={"language": "fr"})
    model.find([], context={"language": "fr"})
    expected = {"company": 1, "language": "fr"}
    assert [json.loads(r.url.params["context"]) for r in seen] == [expected] * 2


def test_report_sends_json_body():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json={"ok": True})

    make_client(handler).report("sale.order").execute(records=[1])
    assert json.loads(seen[0].content) == {"objects": [1], "data": {}}


@pytest.mark.parametrize(
    "status, exc",
    [(400, ClientError), (401, AuthenticationError), (429, RateLimitError)],
)
def test_non_json_error_body_keeps_status(status, exc):
    client = make_client(lambda request: httpx2.Response(status, text=""))
    with pytest.raises(exc) as info:
        client.model("res.partner").search([])
    assert info.value.code == status


@pytest.mark.parametrize(
    "response, exc",
    [
        (httpx2.Response(400, json={"type": "UserError", "message": "m"}), UserError),
        (httpx2.Response(400, json={"type": "Other"}), ClientError),
        (httpx2.Response(401, json={"message": "no"}), AuthenticationError),
        (httpx2.Response(429, json={"message": "slow"}), RateLimitError),
        (httpx2.Response(404, json={"message": "missing"}), ClientError),
        (httpx2.Response(500, text="boom", headers={"X-Sentry-ID": "s1"}), ServerError),
    ],
)
def test_error_mapping(response, exc):
    client = make_client(lambda request: response)
    with pytest.raises(exc) as info:
        client.model("res.partner").search([])
    if exc is UserError:
        assert info.value.message == "m"
    else:
        assert info.value.code == response.status_code
    if exc is ServerError:
        assert info.value.sentry_id == "s1"


def test_bearer_auth_header():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    client = Client(
        "acme",
        auth=BearerAuth("tok"),
        context={},
        transport=httpx2.MockTransport(handler),
    )
    client.model("a").search([])
    assert seen[0].headers["authorization"] == "Bearer tok"


def test_rate_limit_retry_then_success(monkeypatch):
    sleeps = []
    monkeypatch.setattr("fulfil_client.client.time.sleep", sleeps.append)
    monkeypatch.setattr("fulfil_client.client.time.time", lambda: 1000.0)
    statuses = iter([429, 429, 200])

    def handler(request):
        status = next(statuses)
        # Second 429 says tokens are back in 3s.
        headers = {"X-RateLimit-Reset": "1003"} if len(sleeps) == 1 else {}
        return httpx2.Response(status, json=[1], headers=headers)

    client = make_client(handler, retry_on_rate_limit=True)
    # QUERY is not in urllib3's retryable methods; it must be retried here.
    assert client.model("a").search([]) == [1]
    assert sleeps == [0.5, 3.0]


def test_retry_transport_reset_in_past_uses_backoff(monkeypatch):
    monkeypatch.setattr("fulfil_client.client.time.time", lambda: 1000.0)
    t = RateLimitRetryTransport(None)
    response = httpx2.Response(429, headers={"X-RateLimit-Reset": "990"})
    assert t._delay(1, response) == 1.0


def test_rate_limit_retry_exhausted_raises(monkeypatch):
    monkeypatch.setattr("fulfil_client.client.time.sleep", lambda s: None)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(429, json={"message": "slow"})

    client = make_client(handler, retry_on_rate_limit=True)
    with pytest.raises(RateLimitError):
        client.model("a").write([1], {})
    assert len(calls) == 6  # 1 + 5 retries


def test_retry_transport_backoff_capped():
    t = RateLimitRetryTransport(None, max_backoff=4)
    assert t._delay(10, httpx2.Response(429)) == 4


def test_oauth_flow():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/oauth/token":
            return httpx2.Response(
                200, json={"access_token": "at", "token_type": "Bearer"}
            )
        return httpx2.Response(200, json={})

    Session.setup("cid", "csecret")
    session = Session("acme", transport=httpx2.MockTransport(handler))
    url, state = session.create_authorization_url("https://app/cb", ["user_session"])
    assert url.startswith("https://acme.fulfil.io/oauth/authorize?")
    assert "state=" + state in url

    token = session.get_token("the-code")
    assert token["access_token"] == "at"
    token_request = seen[0]
    assert token_request.headers["user-agent"] == CLIENT_USER_AGENT
    assert token_request.headers["authorization"] == "Basic " + base64.b64encode(
        b"cid:csecret"
    ).decode("ascii")
    assert parse_qs(token_request.content.decode()) == {
        "grant_type": ["authorization_code"],
        "code": ["the-code"],
        "redirect_uri": ["https://app/cb"],
    }

    session.get("api/v2/model/res.user")
    assert seen[1].url == "https://acme.fulfil.io/api/v2/model/res.user"
    assert seen[1].headers["authorization"] == "Bearer at"


def test_oauth_token_error_raises():
    from oauthlib.oauth2 import InvalidGrantError

    Session.setup("cid", "csecret")
    session = Session(
        "acme",
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(400, json={"error": "invalid_grant"})
        ),
    )
    session.redirect_uri = "https://app/cb"
    with pytest.raises(InvalidGrantError):
        session.get_token("bad")


def test_oauth_accepts_granted_scope():
    """The server may grant a different scope than requested."""
    Session.setup("cid", "csecret")
    session = Session(
        "acme",
        redirect_uri="https://app/cb",
        scope=["openid", "email"],
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(
                200,
                json={
                    "access_token": "at",
                    "token_type": "Bearer",
                    "scope": "openid sale.order",
                },
            )
        ),
    )
    token = session.get_token("the-code")
    assert token["access_token"] == "at"
    assert token["scope"] == ["openid", "sale.order"]
