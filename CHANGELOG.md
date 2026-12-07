# Changelog

Releases up to 3.2.0 are listed on
[GitHub releases](https://github.com/fulfilio/fulfil-python-api/releases).

## Unreleased

### Breaking

- Python 3.11+ only. Python 2 compatibility code (`six`, `mock`,
  `simplejson` and `email.MIMEBase` fallbacks) is gone.
- Deprecated `Client.login()` and `SessionAuth` are removed. Use an API
  key, `BearerAuth` or OAuth.
- The unmaintained `money` package (broken on Python 3.12+) is replaced by
  a minimal `fulfil_client.money.Money` with `amount`, `currency`,
  `format()` and ordering. Arithmetic is not supported; use `.amount`.
- Dropped the unused `pyjwt` dependency.

### Changed

- New `signals` extra (`pip install fulfil_client[signals]`) installs
  `blinker`. Without it, `response_received` stays a no-op.
- Packaging moved to `pyproject.toml` with the `uv_build` backend; the
  version lives in `pyproject.toml` (`uv version --bump ...`).
- Exceptions can be pickled (needed when errors cross a Celery worker
  boundary).
