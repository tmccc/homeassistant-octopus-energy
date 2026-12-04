import base64
from datetime import timedelta
import json
import socket
from unittest.mock import AsyncMock, Mock

import aiohttp
from homeassistant.util.dt import now
import pytest

from custom_components.octopus_energy.api_client import (
  AuthenticationException,
  ConnectionException,
  OctopusEnergyApiClient,
  RequestException,
  ServerException,
  TimeoutException,
)


PRIVATE_VALUE = "private-provider-value"
QUERY = "query { viewer { id } }"


def response(status: int, body: str):
  result = Mock(status=status)
  result.request_info.headers = {}
  result.text = AsyncMock(return_value=body)
  return result


def mock_client(monkeypatch, *, authenticated: bool):
  client = OctopusEnergyApiClient(PRIVATE_VALUE)
  if authenticated:
    client._graphql_token = "test-access-token"
    client._graphql_expiration = now() + timedelta(hours=1)
  session = Mock()
  session.post.return_value.__aenter__ = AsyncMock()
  session.post.return_value.__aexit__ = AsyncMock(return_value=False)
  monkeypatch.setattr(client, "_create_client_session", AsyncMock(return_value=session))
  return client, session


@pytest.mark.asyncio
@pytest.mark.parametrize("authenticated", [True, False])
@pytest.mark.parametrize("failure,error", [
  (socket.gaierror(PRIVATE_VALUE), ConnectionException),
  (aiohttp.ServerDisconnectedError(PRIVATE_VALUE), ConnectionException),
  (TimeoutError(PRIVATE_VALUE), TimeoutException),
])
async def test_query_and_token_exchange_raise_safe_transport_errors(monkeypatch, caplog, failure, error, authenticated):
  client, session = mock_client(monkeypatch, authenticated=authenticated)
  session.post.return_value.__aenter__.side_effect = failure

  with pytest.raises(error) as caught:
    await client.async_run_graphql_query(QUERY)

  assert PRIVATE_VALUE not in str(caught.value)
  assert PRIVATE_VALUE not in caplog.text
  assert caught.value.__suppress_context__ is True
  assert session.post.call_args.kwargs["allow_redirects"] is False
  assert session.post.call_args.kwargs["timeout"] == client._timeout
  assert client._is_api_key_invalid is False
  if not authenticated and error is ConnectionException:
    assert client._token_retrieval_failures == 1


@pytest.mark.asyncio
async def test_interrupted_graphql_body_raises_connection_error(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  result = response(200, "")
  result.text.side_effect = aiohttp.ClientPayloadError(PRIVATE_VALUE)
  session.post.return_value.__aenter__.return_value = result

  with pytest.raises(ConnectionException, match="^Could not reach the Octopus Energy API$"):
    await client.async_run_graphql_query(QUERY)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,error,message", [
  (307, PRIVATE_VALUE, RequestException, "request failed"),
  (404, PRIVATE_VALUE, RequestException, "request failed"),
  (503, PRIVATE_VALUE, ServerException, "server error"),
  (401, PRIVATE_VALUE, AuthenticationException, "authentication failed"),
  (403, f"The request could not be satisfied. CloudFront {PRIVATE_VALUE}", ServerException, "server error"),
  (200, f"<h1>{PRIVATE_VALUE}</h1>", RequestException, "invalid JSON"),
  (200, json.dumps({"errors": PRIVATE_VALUE}), RequestException, "invalid GraphQL error response"),
  (200, json.dumps({"message": PRIVATE_VALUE}), RequestException, "invalid GraphQL response"),
])
async def test_graphql_rejects_bad_transport_responses_safely(monkeypatch, caplog, status, body, error, message):
  client, session = mock_client(monkeypatch, authenticated=True)
  result = response(status, body)
  session.post.return_value.__aenter__.return_value = result

  with pytest.raises(error, match=message) as caught:
    await client.async_run_graphql_query(QUERY)

  assert PRIVATE_VALUE not in str(caught.value)
  assert PRIVATE_VALUE not in caplog.text
  assert not getattr(caught.value, "errors", [])
  assert session.post.call_args.kwargs["allow_redirects"] is False
  if status in (307, 404, 503, 401):
    result.text.assert_not_awaited()


@pytest.mark.asyncio
async def test_graphql_keeps_genuine_provider_error_envelope(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  body = {"data": {"viewer": None}, "errors": [{
    "message": "Permission denied",
    "path": ["viewer"],
    "extensions": {"errorCode": "KT-CT-1139"},
  }]}
  session.post.return_value.__aenter__.return_value = response(200, json.dumps(body))

  assert await client.async_run_graphql_query(QUERY) == body


@pytest.mark.asyncio
@pytest.mark.parametrize("code,error", [("KT-CT-1139", AuthenticationException), ("unexpected", RequestException)])
async def test_authentication_exchange_redacts_graphql_messages(monkeypatch, caplog, code, error):
  client, session = mock_client(monkeypatch, authenticated=False)
  body = {"data": None, "errors": [{"message": PRIVATE_VALUE, "extensions": {"errorCode": code}}]}
  session.post.return_value.__aenter__.return_value = response(200, json.dumps(body))

  with pytest.raises(error) as caught:
    await client.async_refresh_token()

  assert type(caught.value) is error
  assert PRIVATE_VALUE not in str(caught.value)
  assert PRIVATE_VALUE not in caplog.text
  assert not caught.value.errors


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
  {"data": None},
  {"data": {"obtainKrakenToken": {"token": PRIVATE_VALUE, "refreshToken": PRIVATE_VALUE, "refreshExpiresIn": 1800000000}}},
])
async def test_malformed_token_responses_do_not_commit_credentials_or_mark_key_invalid(monkeypatch, body):
  client, session = mock_client(monkeypatch, authenticated=False)
  session.post.return_value.__aenter__.return_value = response(200, json.dumps(body))

  with pytest.raises(ServerException, match="^Octopus Energy returned an invalid authentication response$"):
    await client.async_refresh_token()

  assert client._is_api_key_invalid is False
  assert client._graphql_token is None
  assert client._graphql_refresh_token is None


@pytest.mark.asyncio
async def test_http_rejection_of_refresh_token_falls_back_to_api_key(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=False)
  client._graphql_refresh_token = "old-refresh-token"
  expiration = now() + timedelta(hours=1)
  claims = base64.urlsafe_b64encode(json.dumps({"exp": expiration.timestamp()}).encode()).decode()
  body = {"data": {"obtainKrakenToken": {
    "token": f"header.{claims}.signature", "refreshToken": "new-refresh-token",
    "refreshExpiresIn": expiration.timestamp(),
  }}}
  session.post.return_value.__aenter__.side_effect = [response(401, PRIVATE_VALUE), response(200, json.dumps(body))]

  await client.async_refresh_token()

  refresh, fallback = [call.kwargs["json"]["query"] for call in session.post.call_args_list]
  assert 'refreshToken: "old-refresh-token"' in refresh
  assert f'APIKey: "{PRIVATE_VALUE}"' in fallback
  assert client._graphql_refresh_token == "new-refresh-token"
  assert client._graphql_expiration == expiration
  assert client._is_api_key_invalid is False
