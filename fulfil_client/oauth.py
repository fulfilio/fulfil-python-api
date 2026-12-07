import httpx2
from oauthlib.common import generate_token
from oauthlib.oauth2 import InsecureTransportError, WebApplicationClient
from oauthlib.oauth2.rfc6749.utils import is_secure_transport

from fulfil_client.client import build_user_agent


class Session(httpx2.Client):
    """
    OAuth2 authorization-code flow against a Fulfil instance.

    Once a token is fetched (or passed in as ``token``) every request made
    through this session carries it as a Bearer token.
    """

    client_id = None
    client_secret = None

    def __init__(self, subdomain, redirect_uri=None, scope=None, token=None, **kwargs):
        if not (self.client_id and self.client_secret):
            raise Exception("Missing client_id or client_secret.")
        self.fulfil_subdomain = subdomain
        self.redirect_uri = redirect_uri
        self.scope = scope
        self.token = token or {}
        self._client = WebApplicationClient(self.client_id, token=self.token)
        kwargs.setdefault("auth", self._bearer_auth_flow)
        kwargs.setdefault("headers", {"User-Agent": build_user_agent()})
        if subdomain == "localhost":
            kwargs.setdefault("base_url", "http://localhost:8000/")
        else:
            kwargs.setdefault("base_url", "https://%s.fulfil.io/" % subdomain)
        super().__init__(**kwargs)

    def _bearer_auth_flow(self, request):
        if self.token.get("access_token"):
            request.headers["Authorization"] = "Bearer " + self.token["access_token"]
        return request

    @classmethod
    def setup(cls, client_id, client_secret):
        """Configure client in session"""
        cls.client_id = client_id
        cls.client_secret = client_secret

    def create_authorization_url(self, redirect_uri, scope, state=None, **kwargs):
        """
        :return: (authorization_url, state)
        """
        self.redirect_uri = redirect_uri
        self.scope = scope
        state = state or generate_token()
        url = self._client.prepare_request_uri(
            str(self.base_url.join("oauth/authorize")),
            redirect_uri=self.redirect_uri,
            scope=self.scope,
            state=state,
            **kwargs,
        )
        return url, state

    def get_token(self, code):
        """
        Exchange an authorization code for a token, store it on the session
        and return it. The granted scope is in ``token["scope"]``. Raises an
        ``oauthlib.oauth2`` error if the server rejects the exchange.
        """
        token_url = str(self.base_url.join("oauth/token"))
        if not is_secure_transport(token_url):
            raise InsecureTransportError()
        body = self._client.prepare_request_body(
            code=code,
            redirect_uri=self.redirect_uri,
            include_client_id=False,
        )
        rv = self.post(
            token_url,
            content=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            auth=httpx2.BasicAuth(self.client_id, self.client_secret),
        )
        # The user picks permissions on the consent screen, so the granted
        # scope (in token["scope"]) can differ from the requested one
        # (RFC 6749 section 5.1). Don't pass scope, or oauthlib raises on it.
        self._client.parse_request_body_response(rv.text)
        self.token = self._client.token
        return self.token
