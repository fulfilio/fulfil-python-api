import base64
import hashlib
import hmac
import logging
import platform
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from importlib.metadata import version

import httpx2
from more_itertools import chunked

from .exceptions import (
    AuthenticationError,
    ClientError,
    Error,  # noqa
    RateLimitError,
    ServerError,
    UserError,
)
from .serialization import dumps, loads
from .signals import response_received

request_logger = logging.getLogger("fulfil_client.request")

#: Identifies this library in the User-Agent of every request.
CLIENT_USER_AGENT = (
    f"fulfil-client-python/{version('fulfil_client')} "
    f"python/{platform.python_version()} httpx2/{httpx2.__version__}"
)


def build_user_agent(user_agent=None):
    "``user_agent`` (e.g. ``MyApp/1.0``) followed by the client's own tokens"
    return f"{user_agent} {CLIENT_USER_AGENT}" if user_agent else CLIENT_USER_AGENT


#: Default timeout: fail fast when the host is unreachable, but never cut off
#: a slow RPC (reports, large writes) while the server is still working on it.
DEFAULT_TIMEOUT = httpx2.Timeout(None, connect=10.0)


class RateLimitRetryTransport(httpx2.BaseTransport):
    """
    Retries requests that the server rejected with 429 Too Many Requests.
    Waits until the ``X-RateLimit-Reset`` time the server sends, but never
    less than the exponential backoff, so concurrent clients don't all
    retry in the same second.

    A 429 means the request was not processed, so this is safe for every
    method, including the non-idempotent PUT/POST RPCs. When the retries
    run out, the last 429 response is returned and surfaces to the caller as
    :class:`RateLimitError`.
    """

    def __init__(self, transport, retries=5, backoff_factor=0.5, max_backoff=120):
        self.transport = transport
        self.retries = retries
        self.backoff_factor = backoff_factor
        self.max_backoff = max_backoff

    def _delay(self, attempt, response):
        delay = self.backoff_factor * (2**attempt)
        reset = response.headers.get("X-RateLimit-Reset")  # unix time
        if reset is not None:
            delay = max(delay, float(reset) - time.time())
        return min(delay, self.max_backoff)

    def handle_request(self, request):
        for attempt in range(self.retries):
            response = self.transport.handle_request(request)
            if response.status_code != 429:
                return response
            delay = self._delay(attempt, response)
            response.close()
            request_logger.info(
                "429 from %s, retry %d/%d in %.1fs",
                request.url,
                attempt + 1,
                self.retries,
                delay,
            )
            time.sleep(delay)
        return self.transport.handle_request(request)

    def close(self):
        self.transport.close()


def _error_body(rv):
    """
    The decoded JSON body of an error response, or its text when it is not
    JSON (e.g. the empty 400 a load balancer sends), so the caller always
    gets the status code instead of a JSONDecodeError.
    """
    try:
        return loads(rv.text)
    except ValueError:
        return rv.text


def json_response(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        rv = function(*args, **kwargs)
        if rv.status_code != httpx2.codes.OK:
            if rv.status_code == 400:
                # Usually an user error
                error = _error_body(rv)
                if isinstance(error, dict) and error.get("type") == "UserError":
                    # These are error messages meant to be displayed to the
                    # user.
                    raise UserError(
                        message=error.get("message"),
                        code=error.get("code"),
                        description=error.get("description"),
                    )
                else:
                    # Some unknown error type. Raise a generic client error
                    # with everything we have
                    raise ClientError(error, rv.status_code)
            elif rv.status_code == 401:
                # Bearer tokens may have expired or the user may have
                # logged out. Either way raise this error so the app
                # can decide how to handle logouts.
                raise AuthenticationError(_error_body(rv), rv.status_code)
            elif rv.status_code == 429:
                raise RateLimitError(_error_body(rv), rv.status_code)
            elif 402 <= rv.status_code and rv.status_code < 500:
                # 4XX range errors always have a JSON response
                # with a code, message and description.
                error = rv.text
                if rv.headers.get("Content-Type") == "application/json":
                    error = loads(rv.text).get("message", error)
                raise ClientError(error, rv.status_code)
            else:
                # 5XX Internal Server errors
                raise ServerError(
                    rv.text, rv.status_code, rv.headers.get("X-Sentry-ID")
                )
        return loads(rv.text)

    return wrapper


class BearerAuth(httpx2.Auth):
    "Bearer Authentication"

    type_ = "BearerAuth"

    def __init__(self, access_token):
        self.access_token = access_token

    def auth_flow(self, request):
        request.headers["Authorization"] = "Bearer " + self.access_token
        yield request


class APIKeyAuth(httpx2.Auth):
    "API key based Authentication"

    type_ = "APIKey"

    def __init__(self, api_key):
        self.api_key = api_key

    def auth_flow(self, request):
        request.headers["x-api-key"] = self.api_key
        yield request


class Client:
    def __init__(
        self,
        subdomain,
        api_key=None,
        context=None,
        auth=None,
        user_agent=None,
        base_url="fulfil.io",
        retry_on_rate_limit=False,
        timeout=DEFAULT_TIMEOUT,
        transport=None,
    ):
        """
        :param user_agent: Identifies your application, e.g. ``MyApp/1.0``.
                           Sent ahead of the client's own version tokens.
        :param timeout: Passed to :class:`httpx2.Client`. Defaults to a 10s
                        connect timeout and no read timeout.
        :param transport: An :class:`httpx2.BaseTransport` to send requests
                          through (e.g. :class:`httpx2.MockTransport` in
                          tests). Defaults to an :class:`httpx2.HTTPTransport`
                          that retries failed connections.
        """
        self.subdomain = subdomain

        if self.subdomain == "localhost":
            self.host = "http://localhost:8000"
        else:
            self.host = "https://{}.{}".format(self.subdomain, base_url)

        self.base_url = "%s/api/v2" % self.host

        if transport is None:
            # Connect failures happen before anything reaches the server,
            # so retrying them is safe for every method.
            transport = httpx2.HTTPTransport(retries=3)
        if retry_on_rate_limit:
            transport = RateLimitRetryTransport(transport)

        self.session = httpx2.Client(
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": build_user_agent(user_agent)},
        )
        if api_key is not None:
            self.set_auth(APIKeyAuth(api_key))
        else:
            self.set_auth(auth)

        # Context overrides sent with every request. The server builds the
        # context from the user's preferences and applies these on top, so
        # there is nothing to fetch or send by default.
        self.context = dict(context or {})

    def set_auth(self, auth):
        self.session.auth = auth
        if auth is None:
            return
        if isinstance(auth, BearerAuth):
            self.base_url = "%s/api/v2" % self.host

    def set_user_agent(self, user_agent):
        self.session.headers.update({"User-Agent": build_user_agent(user_agent)})

    def close(self):
        "Close the underlying connection pool"
        self.session.close()

    def context_params(self, context=None):
        """
        Query params carrying the client's context overrides merged with
        ``context``. Empty when there is nothing to override.
        """
        ctx = {**self.context, **(context or {})}
        return {"context": dumps(ctx)} if ctx else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def refresh_context(self):
        """
        Fetch the user's preferences and send them as overrides with every
        request, pinning the context to its current value. Not needed for
        normal use: the server applies the latest preferences itself.
        """
        User = self.model("res.user")

        self.context = User.get_preferences(True)
        return self.context

    def today(self):
        Date = self.model("ir.date")
        rv = Date.today()
        return rv

    def model(self, name):
        return Model(self, name)

    def record(self, model_name, id):
        return Record(self.model(model_name), id)

    def report(self, name):
        return Report(self, name)

    def wizard(self, name):
        return Wizard(self, name)

    def interactive_report(self, name):
        return InteractiveReport(self, name)

    def is_auth_alive(self):
        "Return true if the auth is not expired, else false"
        model = self.model("ir.model")
        try:
            model.search([], None, 1, None)
        except ClientError as err:
            if err and err.message["code"] == 403:
                return False
            raise
        except Exception:
            raise
        else:
            return True


class WizardSession:
    """An object to represent a specific session"""

    def __init__(self, wizard, context):
        self.wizard = wizard

        if context is None:
            context = {}
        self.context = context
        self.session_id, self.start_state, self.end_state = self.wizard.create(
            context=context
        )

        # Local state variables
        self.data = defaultdict(dict)
        self.state = None

        # Start the session
        self.execute(self.start_state)

    def execute(self, state, context=None):
        ctx = self.context.copy()
        if context is not None:
            ctx.update(context)

        self.state = state
        while self.state != self.end_state:
            result = self.parse_result(
                self.wizard.execute(self.session_id, self.data, self.state, ctx)
            )
            if "view" in result:
                return result
        return result

    def parse_result(self, result):
        if "view" in result:
            view = result["view"]
            self.data[view["state"]].update(view["defaults"])
        else:
            self.state = self.end_state
        return result

    def delete(self):
        """
        Delete the session
        """
        self.wizard.delete(self.session_id)


class Wizard:
    def __init__(self, client, wizard_name, **kwargs):
        self.client = client
        self.wizard_name = wizard_name
        self.context = kwargs.get("context", {})

    @contextmanager
    def session(self, **context):
        _session = WizardSession(self, context)
        yield _session
        _session.delete()

    @property
    def path(self):
        return "%s/wizard/%s" % (self.client.base_url, self.wizard_name)

    @json_response
    def execute(self, session_id, data, state, context=None):
        ctx = self.client.context.copy()
        ctx.update(context or {})
        request_logger.debug("Wizard::%s.execute::%s" % (self.wizard_name, state))
        rv = self.client.session.put(
            self.path + "/execute",
            content=dumps([session_id, data, state, ctx]),
        )
        # Call response signal
        return rv

    @json_response
    def create(self, context=None):
        ctx = self.client.context.copy()
        ctx.update(context or {})
        request_logger.debug("Wizard::%s.create" % (self.wizard_name,))
        rv = self.client.session.put(self.path + "/create", content=dumps([ctx]))
        # Call response signal
        return rv

    @json_response
    def delete(self, session_id):
        ctx = self.client.context.copy()
        request_logger.debug("Wizard::%s.delete" % (self.wizard_name,))
        rv = self.client.session.put(
            self.path + "/delete", content=dumps([session_id, ctx])
        )
        # Call response signal
        return rv


class Record:
    def __init__(self, model, id):
        self.model = model
        self.id = id

    def __getattr__(self, name):
        return getattr(self.model, name)

    def update(self, data=None, **kwargs):
        """
        Update the record right away.

        :param data: dictionary of changes
        :param kwargs: possibly a list of keyword args to change
        """
        if data is None:
            data = {}
        data.update(kwargs)
        return self.model.write([self.id], data)


class Model:
    def __init__(self, client, model_name):
        self.client = client
        self.model_name = model_name

    def __getattr__(self, name):
        @json_response
        def proxy_method(*args, **kwargs):
            context = kwargs.pop("context", None)
            request_logger.debug(
                "%s.%s::%s::%s" % (self.model_name, name, args, kwargs)
            )
            http_method = (
                "QUERY"
                if name in ("search", "read", "search_read", "search_count")
                else "PUT"
            )
            rv = self.client.session.request(
                http_method,
                self.path + "/%s" % name,
                content=dumps(args),
                params=self.client.context_params(context),
                # Fulfil's edge load balancer rejects a QUERY without a
                # Content-Type with an empty 400.
                headers={"Content-Type": "application/json"},
            )
            response_received.send(rv)
            return rv

        return proxy_method

    @property
    def path(self):
        return "%s/model/%s" % (self.client.base_url, self.model_name)

    @json_response
    def get(self, id, context=None):
        rv = self.client.session.get(
            self.path + "/%d" % id,
            params=self.client.context_params(context),
        )
        response_received.send(rv)
        return rv

    def search_read_all(
        self, domain, order, fields, batch_size=500, context=None, offset=0, limit=None
    ):
        """
        An endless iterator that iterates over records.

        :param domain: A search domain
        :param order: The order clause for search read
        :param fields: The fields argument for search_read
        :param batch_size: The optimal batch size when sending paginated
                           requests
        """
        if context is None:
            context = {}

        # Fetch all the ids first
        ids = self.search(domain, offset, limit, order, context=context)

        for sub_ids in chunked(ids, batch_size):
            for record in self.read(sub_ids, fields, context=context):
                yield record

    @json_response
    def find(
        self,
        filter=None,
        page=1,
        per_page=10,
        fields=None,
        order=None,
        context=None,
    ):
        """
        Find records that match the filter.

        Pro Tip: The fields could have nested fields names if the field is
        a relationship type. For example if you were looking up an order
        and also want to get the shipping address country then fields would be:

            `['shipment_address', 'shipment_address.country']`

        but country in this case is the ID of the country which is not very
        useful if you don't already have a map. You can fetch the country code
        by adding `'shipment_address.country.code'` to the fields.

        :param filter: A domain expression (Refer docs for domain syntax)
        :param page: The page to fetch to get paginated results
        :param per_page: The number of records to fetch per page
        :param fields: A list of field names to fetch.
        :param order: Sorting order of result (Refer docs for order syntax)
        :param context: Any overrides to the context.
        """
        if filter is None:
            filter = []

        params = {
            "filter": dumps(filter or []),
            "page": page,
            "per_page": per_page,
            "order": dumps(order),
            **self.client.context_params(context),
        }
        if fields is not None:
            params["field"] = fields
        rv = self.client.session.get(self.path, params=params)
        response_received.send(rv)
        return rv

    def attach(self, id, filename, url):
        """Add an attachmemt to record from url

        :param id: ID of record
        :param filename: File name of attachment
        :param url: Public url to download file from.
        """
        Attachment = self.client.model("ir.attachment")
        return Attachment.add_attachment_from_url(
            filename, url, "%s,%s" % (self.model_name, id)
        )


class Report:
    def __init__(self, client, report_name):
        self.client = client
        self.report_name = report_name

    @property
    def path(self):
        return "%s/report/%s" % (self.client.base_url, self.report_name)

    @json_response
    def execute(self, records=None, data=None, **kwargs):
        context = kwargs.pop("context", None)
        rv = self.client.session.put(
            self.path,
            json={
                "objects": records or [],
                "data": data or {},
            },
            params=self.client.context_params(context),
        )
        response_received.send(rv)
        return rv


class InteractiveReport:
    def __init__(self, client, model_name):
        self.client = client
        self.model_name = model_name

    @property
    def path(self):
        return "%s/model/%s/execute" % (self.client.base_url, self.model_name)

    @json_response
    def execute(self, **kwargs):
        context = kwargs.pop("context", None)
        rv = self.client.session.put(
            self.path,
            content=dumps([kwargs]),
            params=self.client.context_params(context),
        )
        response_received.send(rv)
        return rv


class AsyncResult:
    """
    When the server returns an AsyncResult (usually for long running tasks),
    an instance of this class is created in the response. The object provides
    a convenient wrapper with which you can poll for the status of the task
    and result.
    """

    PENDING = "PENDING"
    STARTED = "STARTED"
    FAILURE = "FAILURE"
    SUCCESS = "SUCCESS"
    RETRY = "RETRY"

    def __init__(self, task_id, token, client):
        self.task_id = task_id
        self.token = token
        self.client = client
        self.result = None
        self.state = self.PENDING
        self.start_time = datetime.utcnow()

    @property
    def path(self):
        return "%s/async-result" % (self.client.base_url)

    def bind(self, client):
        self.client = client
        return self

    @json_response
    def _fetch_result(self):
        if self.client is None:
            raise Exception(
                "Unbound AsyncResults cannot refresh status.\n"
                "Hint: Bind `result.bind(client)` and try again."
            )
        rv = self.client.session.post(
            self.path,
            json={"tasks": [[self.task_id, self.token]]},
        )
        response_received.send(rv)
        return rv

    def refresh_if_needed(self):
        """
        Refresh the status of the task from server if required.
        """
        if self.state in (self.PENDING, self.STARTED):
            try:
                (response,) = self._fetch_result()["tasks"]
            except (KeyError, ValueError):
                raise Exception("Unable to find results for task.")

            if "error" in response:
                self.state == self.FAILURE
                raise ServerError(response["error"])

            if "state" in response:
                self.state = response["state"]
                self.result = response["result"]

    def failed(self):
        """
        Returns true of the task failed
        """
        self.refresh_if_needed()
        return self.state == self.FAILURE

    def ready(self):
        """
        Returns True if the task has been executed.

        If the task is still running, pending, or is waiting for retry then
        False is returned.
        """
        self.refresh_if_needed()
        return self.state == self.SUCCESS

    def wait(self, timeout=None):
        """
        Wait until task is ready, and return its result.

        Not implemented yet
        """
        raise Exception("Not implemented yet")

    @property
    def time_lapsed(self):
        """
        Time lapsed since the task was started

        Returned only when the task is still in progress
        """
        return datetime.utcnow() - self.start_time


def verify_webhook(data, secret, hmac_header):
    """
    Verify the webhook and return a true or false

    :param data: Payload body of the request
    :param secret: Base64 encoded secret of the webhook.
                   The secret is base64 encoded when read
                   over API or copied from UI.
    :param hmac_header: Value of the header in the request
    """
    digest = hmac.new(
        base64.b64decode(secret), data.encode("utf-8"), hashlib.sha256
    ).digest()
    computed_hmac = base64.b64encode(digest)
    return hmac.compare_digest(computed_hmac, hmac_header.encode("utf-8"))
