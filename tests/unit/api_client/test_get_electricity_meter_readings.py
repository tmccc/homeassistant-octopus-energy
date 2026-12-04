import json
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.octopus_energy.api_client import (
  OctopusEnergyApiClient,
  RequestException,
  TimeoutException,
  electricity_meter_readings_query,
  integration_context_header,
)


def mock_request(monkeypatch, body):
  client = OctopusEnergyApiClient("test-api-key")
  client._graphql_token = "test-token"
  session = Mock()
  response = Mock(status=200)
  response.request_info.headers = {integration_context_header: "electricity-meter-readings"}
  response.text = AsyncMock(return_value=json.dumps(body))
  session.post.return_value.__aenter__ = AsyncMock(return_value=response)
  session.post.return_value.__aexit__ = AsyncMock(return_value=False)
  monkeypatch.setattr(client, "async_refresh_token", AsyncMock())
  monkeypatch.setattr(client, "_create_client_session", AsyncMock(return_value=session))
  return client, session


@pytest.mark.asyncio
@pytest.mark.parametrize("mpan", [None, "1234567890000", "-missing-"])
async def test_returns_bounded_readings_for_active_meters(monkeypatch, mpan):
  opening_reading = {
    "read_at": "2026-12-04T00:00:00Z",
    "reading_source": "DATA_COLLECTOR",
    "reading_type": "CHANGE_OF_SUPPLY",
    "registers": [{"identifier": "1", "name": "Rate 1", "value": "004321.120", "is_quarantined": False}],
  }
  import_meter = {
    "mpan": "1234567890000",
    "direction": "IMPORT",
    "meters": [{
      "serial_number": "TEST-METER",
      "readings": {
        "edges": [None, {"node": None}, {"node": opening_reading}],
        "pageInfo": {"hasNextPage": True},
      },
    }],
  }
  export_meter = {
    "mpan": "1234567890001",
    "direction": "EXPORT",
    "meters": [{
      "serial_number": "TEST-METER",
      "readings": {"edges": [], "pageInfo": {"hasNextPage": False}},
    }, {
      "serial_number": "OTHER-METER",
      "readings": None,
    }],
  }
  client, session = mock_request(monkeypatch, {"data": {"account": {"electricityAgreements": [
    {"meterPoint": import_meter},
    {"meterPoint": import_meter},
    {"meterPoint": export_meter},
  ]}}})

  result = await client.async_get_electricity_meter_readings("A-TEST", 5, mpan)

  client.async_refresh_token.assert_awaited_once()
  session.post.assert_called_once_with(
    "https://api.oegb-kraken.energy/v1/graphql/",
    json={
      "query": electricity_meter_readings_query,
      "variables": {"accountNumber": "A-TEST", "limit": 5},
    },
    headers={"Authorization": "test-token", integration_context_header: "electricity-meter-readings"},
    timeout=client._timeout,
    allow_redirects=False,
  )
  expected = [
    {"mpan": "1234567890000", "direction": "IMPORT", "serial_number": "TEST-METER", "readings": [opening_reading], "has_more": True},
    {"mpan": "1234567890001", "direction": "EXPORT", "serial_number": "TEST-METER", "readings": [], "has_more": False},
    {"mpan": "1234567890001", "direction": "EXPORT", "serial_number": "OTHER-METER", "readings": None, "has_more": None},
  ]
  assert result == [meter for meter in expected if mpan is None or meter["mpan"] == mpan]


@pytest.mark.asyncio
@pytest.mark.parametrize("body,error", [
  ({"data": {"account": None}}, "Failed to retrieve electricity meter readings"),
  ({"errors": [{"message": "Reading query failed"}]}, "Reading query failed"),
])
async def test_api_failure_does_not_look_like_an_empty_meter_history(monkeypatch, body, error):
  client, _ = mock_request(monkeypatch, body)
  with pytest.raises(RequestException, match=error):
    await client.async_get_electricity_meter_readings("A-TEST", 5)


@pytest.mark.asyncio
async def test_timeout_is_translated_to_api_exception(monkeypatch):
  client, _ = mock_request(monkeypatch, {})
  monkeypatch.setattr(client, "_create_client_session", AsyncMock(side_effect=TimeoutError))
  with pytest.raises(TimeoutException):
    await client.async_get_electricity_meter_readings("A-TEST", 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("connection,readings,has_more", [
  ({"edges": None, "pageInfo": {"hasNextPage": False}}, None, None),
  ({"edges": [None, {"node": None}], "pageInfo": None}, [], None),
  ({"edges": [{"node": {"read_at": "2026-12-04T00:00:00Z"}}]}, [{"read_at": "2026-12-04T00:00:00Z"}], None),
])
async def test_nullable_reading_connections_keep_missing_and_empty_readings_distinct(monkeypatch, connection, readings, has_more):
  client, _ = mock_request(monkeypatch, readings_response(connection))

  result = await client.async_get_electricity_meter_readings("A-TEST", 5)

  assert [(meter["readings"], meter["has_more"]) for meter in result] == [(readings, has_more)]


@pytest.mark.asyncio
@pytest.mark.parametrize("connection", [
  "invalid response",
  {"edges": "invalid response"},
  {"edges": ["invalid response"]},
  {"edges": [{"node": "invalid response"}]},
  {"edges": [], "pageInfo": "invalid response"},
  {"edges": [], "pageInfo": {"hasNextPage": "invalid response"}},
])
async def test_malformed_reading_connections_raise_safe_api_error(monkeypatch, connection):
  client, _ = mock_request(monkeypatch, readings_response(connection))

  with pytest.raises(RequestException, match="^Octopus Energy returned invalid electricity meter readings$") as error:
    await client.async_get_electricity_meter_readings("A-TEST", 5)

  assert error.value.errors == []


def readings_response(connection):
  return {"data": {"account": {"electricityAgreements": [
    None,
    {"meterPoint": None},
    {"meterPoint": {
      "mpan": "1234567890000",
      "meters": [None, {"serial_number": "TEST-METER", "readings": connection}],
    }},
  ]}}}
