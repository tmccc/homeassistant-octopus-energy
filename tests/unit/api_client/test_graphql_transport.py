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
  PermissionException,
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
  timeout = session.post.call_args.kwargs["timeout"]
  assert timeout.total == 60
  assert timeout.sock_connect == timeout.sock_read == 20
  assert client._is_api_key_invalid is False
  if not authenticated:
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
  (400, PRIVATE_VALUE, RequestException, "request failed"),
  (400, json.dumps({"message": PRIVATE_VALUE}), RequestException, "request failed"),
  (404, PRIVATE_VALUE, RequestException, "request failed"),
  (503, PRIVATE_VALUE, ServerException, "server error"),
  (401, PRIVATE_VALUE, AuthenticationException, "authentication failed"),
  (403, PRIVATE_VALUE, PermissionException, "denied permission"),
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
async def test_intelligent_discovery_preserves_http_400_validation_message(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  message = "Cannot query field 'provider' on type 'SmartFlexDeviceInterface'."
  body = {"errors": [{"message": message, "locations": [{"line": 4, "column": 5}]}]}
  session.post.return_value.__aenter__.return_value = response(400, json.dumps(body))

  with pytest.raises(RequestException, match="Cannot query field 'provider'"):
    await client.async_get_intelligent_devices("A-FIXTURE0")


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["kraken", "octopus"])
async def test_graphql_http_400_validation_error_keeps_provider_envelope(monkeypatch, target):
  client, session = mock_client(monkeypatch, authenticated=True)
  body = {"errors": [{
    "message": 'Cannot query field "missingField" on type "Query".',
    "locations": [{"line": 1, "column": 9}],
  }]}
  session.post.return_value.__aenter__.return_value = response(400, json.dumps(body))

  assert await client.async_run_graphql_query(QUERY, target=target) == body
  origin = client._base_url if target == "kraken" else client._backend_base_url
  assert session.post.call_args.args[0] == f"{origin}/v1/graphql/"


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


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code,message", [
  (400, "KT-CT-11334", "HTTP 400"),
  (429, None, "HTTP 429"),
  (200, "KT-CT-1199", "KT-CT-1199"),
  (200, "KT-CT-11334", "KT-CT-11334"),
])
async def test_token_retrieval_rejections_use_cooldown_and_keep_safe_codes(monkeypatch, caplog, status, code, message):
  client, session = mock_client(monkeypatch, authenticated=False)
  body = PRIVATE_VALUE if code is None else json.dumps({"errors": [{"message": PRIVATE_VALUE, "extensions": {"errorCode": code}}]})
  session.post.return_value.__aenter__.return_value = response(status, body)

  with pytest.raises(RequestException, match=message) as caught:
    await client.async_refresh_token()
  with pytest.raises(ServerException, match="cooldown"):
    await client.async_refresh_token()

  assert session.post.call_count == 1
  assert client._token_retrieval_failures == 1
  assert client._is_api_key_invalid is False
  assert PRIVATE_VALUE not in str(caught.value)
  assert PRIVATE_VALUE not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["KT-CT-1120", "KT-CT-1124"])
async def test_expired_token_is_cleared_even_when_returning_raw_graphql_errors(monkeypatch, code):
  client, session = mock_client(monkeypatch, authenticated=True)
  client._graphql_refresh_token = "test-refresh-token"
  body = {"data": None, "errors": [{"message": "Expired", "extensions": {"errorCode": code}}]}
  session.post.return_value.__aenter__.return_value = response(200, json.dumps(body))

  assert await client.async_run_graphql_query(QUERY) == body
  assert client._graphql_token is None
  assert client._graphql_expiration is None
  assert client._graphql_refresh_token == "test-refresh-token"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_third_party_http_rejection_preserves_octopus_credentials(monkeypatch, status):
  client, session = mock_client(monkeypatch, authenticated=True)
  client._graphql_refresh_token = "test-refresh-token"
  client._graphql_refresh_expiration = now() + timedelta(days=1)
  expiration = client._graphql_expiration
  refresh_expiration = client._graphql_refresh_expiration
  session.get.return_value.__aenter__ = AsyncMock(return_value=response(status, PRIVATE_VALUE))
  session.get.return_value.__aexit__ = AsyncMock(return_value=False)

  with pytest.raises(PermissionException):
    await client.async_get_free_electricity_sessions("A-FIXTURE0")
  assert client._graphql_token == "test-access-token"
  assert client._graphql_refresh_token == "test-refresh-token"
  assert client._graphql_expiration == expiration
  assert client._graphql_refresh_expiration == refresh_expiration


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [aiohttp.ServerDisconnectedError(PRIVATE_VALUE), OSError(PRIVATE_VALUE)])
async def test_legacy_account_query_normalizes_connection_errors(monkeypatch, failure):
  client, session = mock_client(monkeypatch, authenticated=True)
  session.post.return_value.__aenter__.side_effect = failure
  with pytest.raises(ConnectionException, match="Could not reach the Octopus Energy API") as caught:
    await client.async_get_account("A-FIXTURE0")
  assert PRIVATE_VALUE not in str(caught.value)
  assert caught.value.__suppress_context__


@pytest.mark.asyncio
async def test_legacy_requests_inherit_configured_timeout():
  client = OctopusEnergyApiClient("fixture", timeout_in_seconds=7)
  try:
    session = await client._create_client_session()
    assert session.timeout.total == 60
    assert session.timeout.sock_connect == session.timeout.sock_read == 7
  finally:
    await client.async_close()
  assert client._is_api_key_invalid is False


@pytest.mark.asyncio
async def test_managed_session_uses_integration_headers_and_detaches_on_unload():
  session = Mock()
  session.post.return_value.__aenter__ = AsyncMock(return_value=response(200, '{"data":{}}'))
  session.post.return_value.__aexit__ = AsyncMock(return_value=False)
  factory = Mock(return_value=session)
  client = OctopusEnergyApiClient(PRIVATE_VALUE, session_factory=factory)
  client._graphql_token = "test-access-token"
  client._graphql_expiration = now() + timedelta(hours=1)
  await client.async_run_graphql_query(QUERY)
  assert await client._create_client_session() is session
  factory.assert_called_once_with(timeout=client._timeout)
  assert session.post.call_args.kwargs["headers"]["user-agent"] == client._default_headers["user-agent"]
  await client.async_close()
  session.detach.assert_called_once_with()
  session.close.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("cost", [None, 0, 3])
async def test_weekend_tokens_are_independent_of_event_cost(monkeypatch, cost):
  client, session = mock_client(monkeypatch, authenticated=True)
  event = {
    "eventType": "WEEKEND_HAPPY_HOUR", "id": "1", "code": "TEST",
    "startAt": "2026-12-13T12:00:00Z", "endAt": "2026-12-13T13:00:00Z",
    "rewardPerKwhInOctoPoints": 0, "capacityStatus": "AVAILABLE", "tokenCost": cost,
  }
  body = {"data": {"savingSessions": {
    "events": [event], "account": {"joinedEvents": [], "tokenBalance": 5},
  }}}
  session.post.return_value.__aenter__.return_value = response(200, json.dumps(body))
  result = await client.async_get_saving_sessions("A-FIXTURE0")
  assert "tokenCost" in session.post.call_args.kwargs["json"]["query"]
  assert result.token_balance == 5
  assert result.available_power_up_events[0].token_cost == cost
