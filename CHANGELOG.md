# Changelog

Releases up to 3.2.0 are listed on
[GitHub releases](https://github.com/fulfilio/fulfil-python-api/releases).

## Unreleased

## 4.0.1 - 2026-12-10

### Fixed

- Model RPC calls send `Content-Type: application/json`. Fulfil's edge
  load balancer rejects a QUERY without a Content-Type with an empty 400,
  so every read call (`search`, `read`, `search_read`, `search_count`)
  failed on 4.0.0.
- A 400, 401 or 429 whose body is not JSON raises `ClientError`,
  `AuthenticationError` or `RateLimitError` with the status code and body,
  instead of `JSONDecodeError`.

## 4.0.0 - 2026-12-08

### Breaking

- Python 3.11+ only. Python 2 compatibility code (`six`, `mock`,
  `simplejson` and `email.MIMEBase` fallbacks) is gone.
- Deprecated `Client.login()` and `SessionAuth` are removed. Use an API
  key, `BearerAuth` or OAuth.
- The unmaintained `money` package (broken on Python 3.12+) is replaced by
  a minimal `fulfil_client.money.Money` with `amount`, `currency`,
  `format()` and ordering. Arithmetic is not supported; use `.amount`.
- Dropped the unused `pyjwt` dependency.
- `requests` is replaced by [`httpx2`](https://github.com/pydantic/httpx2).
  `Client.session` is an `httpx2.Client`, `response_received` subscribers
  get `httpx2.Response` objects, network errors are `httpx2` exceptions,
  and `BearerAuth`/`APIKeyAuth` are `httpx2.Auth` subclasses.
- `retry_on_rate_limit` retries 429s on every method (QUERY and POST were
  not retried before), waits until the server's `X-RateLimit-Reset` time,
  and raises `RateLimitError` once retries run out instead of
  `requests.exceptions.RetryError`.
- `oauth.Session` is an `httpx2.Client` built on `oauthlib` instead of
  `requests_oauthlib.OAuth2Session`. `base_url` is an `httpx2.URL`, so use
  `base_url.join(path)` instead of string concatenation. The token request
  is unchanged (client credentials as Basic auth).
- `Client` no longer fetches the user's preferences when it is created,
  and requests no longer send the full context. The server builds the
  context from the user's current preferences; only overrides (the
  `context=` given to `Client` and to each call) are sent. As a result:
  - `client.context` holds only those overrides, not the preferences.
  - Invalid credentials raise on the first request, not in `Client()`.
  - Long-lived clients follow preference changes (e.g. the user's
    company). Pass `context={...}` or call `refresh_context()` to pin it.

### Changed

- Every request identifies the library in its `User-Agent`, e.g.
  `fulfil-client-python/4.0.0 python/3.12.4 httpx2/2.18.1`. A custom
  `user_agent` (`Client(user_agent="MyApp/1.0")` or `set_user_agent()`)
  is sent ahead of it instead of replacing it. The default was
  `Python Client`.
- `Model.find(context=...)` merges with the client's context like every
  other call, instead of replacing it.
- Default timeout: 10s connect, no read timeout. Override with
  `Client(timeout=...)`.
- New `Client(transport=...)`, plus `Client.close()` and context manager
  support.

- New `signals` extra (`pip install fulfil_client[signals]`) installs
  `blinker`. Without it, `response_received` stays a no-op.
- Packaging moved to `pyproject.toml` with the `uv_build` backend; the
  version lives in `pyproject.toml` (`uv version --bump ...`).
- Exceptions can be pickled (needed when errors cross a Celery worker
  boundary).

### Fixed

- `oauth.Session.get_token()` no longer raises `Warning: Scope has
  changed` when the server grants a different scope than requested
  (allowed by RFC 6749). The granted scope is in `token["scope"]`.
