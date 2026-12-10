"""Tests for the shared HTTP transport."""

import io
import json
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError

import pytest

from openedx_search.transport import HTTPTransport, TransportError, _NoRedirect


class _Response(io.BytesIO):
    """A response body used as a context manager."""

    def __enter__(self):
        """Return the body."""
        return self

    def __exit__(self, *exc_info):
        """Close the body and propagate nothing."""
        self.close()
        return False


class _Opener:
    """A stand-in for urllib's opener that replays one outcome."""

    def __init__(self, outcome):
        """Store the outcome and start recording requests."""
        self.outcome = outcome
        self.requests = []

    def open(self, request, timeout=None):  # pylint: disable=unused-argument
        """Record the request and return or raise the configured outcome."""
        self.requests.append(request)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return _Response(self.outcome)


def _transport(monkeypatch, outcome, **kwargs):
    """Build a transport whose opener replays ``outcome``."""
    opener = _Opener(outcome)
    monkeypatch.setattr("openedx_search.transport.build_opener", lambda *args: opener)
    transport = HTTPTransport(
        "http://engine:7700",
        {"Authorization": "Bearer secret"},
        **kwargs,
    )
    return transport, opener


def test_request_sends_json_and_decodes_the_response(monkeypatch):
    """The method, URL, headers and body reach the engine; JSON comes back."""
    transport, opener = _transport(monkeypatch, json.dumps({"taskUid": 3}).encode())

    assert transport.request("POST", "/indexes", body={"uid": "course"}) == {"taskUid": 3}

    request = opener.requests[0]
    assert request.full_url == "http://engine:7700/indexes"
    assert request.get_method() == "POST"
    assert request.headers["Authorization"] == "Bearer secret"
    assert json.loads(request.data) == {"uid": "course"}


def test_request_without_a_body_returns_none(monkeypatch):
    """An empty response means the engine returned no payload."""
    transport, opener = _transport(monkeypatch, b"")

    assert transport.request("DELETE", "/indexes/course") is None
    assert opener.requests[0].data is None


def test_missing_resource_is_reported_as_not_found(monkeypatch):
    """A 404 is distinguishable from every other transport failure."""
    error = HTTPError("http://engine/indexes/x", 404, "Not Found", {}, io.BytesIO(b""))
    transport, _ = _transport(monkeypatch, error)

    with pytest.raises(TransportError) as excinfo:
        transport.request("GET", "/indexes/x")

    assert excinfo.value.status == 404
    assert excinfo.value.not_found
    assert not excinfo.value.retryable


def test_engine_error_message_is_kept_apart_from_the_exception_message(monkeypatch):
    """The engine's reason is available on ``detail``, never in ``str(error)``."""
    body = json.dumps({"message": "Existing data for field `org` cannot be coerced into an int64."})
    error = HTTPError("http://engine/collections/x", 400, "Bad Request", {}, io.BytesIO(body.encode()))
    transport, _ = _transport(monkeypatch, error)

    with pytest.raises(TransportError) as excinfo:
        transport.request("PATCH", "/collections/x", body={"fields": []})

    assert excinfo.value.detail == "Existing data for field `org` cannot be coerced into an int64."
    assert "coerced" not in str(excinfo.value)


def test_error_body_without_a_message_has_no_detail(monkeypatch):
    """A body that is not JSON, or has no ``message``, leaves ``detail`` empty."""
    error = HTTPError("http://engine/x", 400, "Bad Request", {}, io.BytesIO(b"<html>bad</html>"))
    transport, _ = _transport(monkeypatch, error)

    with pytest.raises(TransportError) as excinfo:
        transport.request("GET", "/x")

    assert excinfo.value.detail is None


def test_server_error_is_retryable(monkeypatch):
    """A 5xx may succeed when retried unchanged."""
    error = HTTPError("http://engine/x", 503, "Unavailable", {}, io.BytesIO(b""))
    transport, _ = _transport(monkeypatch, error)

    with pytest.raises(TransportError) as excinfo:
        transport.request("GET", "/indexes/x")

    assert excinfo.value.status == 503
    assert excinfo.value.retryable


def test_response_over_the_limit_is_rejected(monkeypatch):
    """A response larger than the configured bound is not read in full."""
    transport, _ = _transport(monkeypatch, b"0123456789", max_response_bytes=4)

    with pytest.raises(TransportError, match="size limit"):
        transport.request("GET", "/indexes")


def test_invalid_json_is_rejected(monkeypatch):
    """A body that is not JSON is a transport failure, not a result."""
    transport, _ = _transport(monkeypatch, b"<html>oops</html>")

    with pytest.raises(TransportError, match="invalid JSON"):
        transport.request("GET", "/indexes")


def test_request_lines_sends_and_decodes_json_lines(monkeypatch):
    """Each item is one request line and each response line is one result."""
    transport, opener = _transport(monkeypatch, b'{"success":true}\n\n{"success":false}\n')

    results = transport.request_lines("POST", "/import", [{"id": "a"}, {"id": "b"}])

    assert results == [{"success": True}, {"success": False}]
    request = opener.requests[0]
    assert request.data == b'{"id": "a"}\n{"id": "b"}'
    assert request.headers["Content-type"] == "text/plain"
    assert request.headers["Authorization"] == "Bearer secret"


def test_request_lines_rejects_an_invalid_line(monkeypatch):
    """One undecodable line fails the whole response."""
    transport, _ = _transport(monkeypatch, b'{"success":true}\nnot json\n')

    with pytest.raises(TransportError, match="invalid JSON Lines"):
        transport.request_lines("POST", "/import", [{"id": "a"}])


@pytest.mark.parametrize(
    "url",
    [
        "ftp://engine:7700",
        "http://user:pass@engine:7700",
        "http://engine:7700?query=1",
        "http://engine:7700#fragment",
    ],
)
def test_url_must_be_a_plain_http_endpoint(monkeypatch, url):
    """Credentials, a query or a fragment in the URL are rejected up front."""
    monkeypatch.setattr("openedx_search.transport.build_opener", lambda *args: _Opener(b"{}"))

    with pytest.raises(ValueError):
        HTTPTransport(url, {"Authorization": "Bearer secret"})


class _TruncatedBody(io.BytesIO):
    """A body whose connection drops partway through."""

    def read(self, *args):
        """Fail the way http.client does when the engine closes the connection early."""
        raise IncompleteRead(b"{", 10)


def test_truncated_response_is_a_retryable_transport_error(monkeypatch):
    """A dropped connection mid-body surfaces as a transport failure, not an http.client exception."""
    transport, _ = _transport(monkeypatch, b"")
    monkeypatch.setattr(_Response, "read", _TruncatedBody.read)

    with pytest.raises(TransportError) as excinfo:
        transport.request("GET", "/indexes")

    assert excinfo.value.retryable


def test_truncated_error_body_still_reports_the_status(monkeypatch):
    """A dropped connection while reading an error body keeps the HTTP status and drops the detail."""
    error = HTTPError("http://engine/x", 400, "Bad Request", {}, _TruncatedBody(b""))
    transport, _ = _transport(monkeypatch, error)

    with pytest.raises(TransportError) as excinfo:
        transport.request("GET", "/x")

    assert excinfo.value.status == 400
    assert excinfo.value.detail is None


def test_transport_failure_is_retryable(monkeypatch):
    """A connection failure has no status and may be retried."""
    transport, _ = _transport(monkeypatch, URLError("refused"))

    with pytest.raises(TransportError) as excinfo:
        transport.request("GET", "/indexes")

    assert excinfo.value.status is None
    assert excinfo.value.retryable


def test_redirects_are_refused():
    """A redirect would forward the authorization header, so it is never followed."""
    handler = _NoRedirect()

    assert handler.redirect_request(None, None, 302, "Found", {}, "http://other") is None


def test_timeout_must_be_positive():
    """A zero or negative timeout is rejected."""
    with pytest.raises(ValueError, match="timeout"):
        HTTPTransport("http://engine:7700", {}, timeout=0)


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_response_limit_must_be_a_positive_integer(value):
    """The response bound is a positive integer, not a bool or a float."""
    with pytest.raises(ValueError, match="max_response_bytes"):
        HTTPTransport("http://engine:7700", {}, max_response_bytes=value)
