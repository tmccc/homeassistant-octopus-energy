"""Tests for the documented Octopus Energy UK REST operations."""

from datetime import datetime, timezone
import json
from unittest.mock import AsyncMock, MagicMock

from aiohttp import BasicAuth
import pytest

from custom_components.octopus_energy.api_client.rest_api import (
  MAX_REST_PAGES,
  REST_OPERATIONS,
  RestApiError,
  async_execute_rest_operation,
)


def _session(*payloads, status=200):
  """Mock the response contexts without connecting to Octopus."""
  session = MagicMock()
  responses = [MagicMock(status=status, json=AsyncMock(return_value=data)) for data in payloads]
  session.get.return_value.__aenter__.side_effect = responses
  return session


def test_catalog_contains_the_customer_endpoints():
  assert set(REST_OPERATIONS) == {
    "account", "electricity_meter_point", "electricity_consumption", "gas_consumption",
    "grid_supply_points", "health_check", "products", "product",
    "electricity_day_unit_rates", "electricity_ev_device_off_peak_unit_rates",
    "electricity_ev_device_peak_unit_rates", "electricity_night_unit_rates",
    "electricity_standard_unit_rates", "electricity_standing_charges",
    "gas_standard_unit_rates", "gas_standing_charges",
  }
  assert all(route.method == "GET" for route in REST_OPERATIONS.values())


@pytest.mark.asyncio
async def test_public_filters_and_response_fields_are_preserved():
  response = {"count": 1, "next": None, "previous": None, "results": [{"code": "TEST"}]}
  session = _session(response)
  result = await async_execute_rest_operation(session, "secret", "products", query_parameters={
    "brand": "OCTOPUS_ENERGY", "is_business": False,
    "available_at": datetime(2026, 12, 4, tzinfo=timezone.utc),
  })

  assert result == response
  args, kwargs = session.get.call_args
  assert args[0].path == "/v1/products/"
  assert dict(args[0].query) == {
    "brand": "OCTOPUS_ENERGY", "is_business": "false", "available_at": "2026-12-04T00:00:00+00:00",
  }
  assert kwargs["auth"] is None
  assert kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_authenticated_requests_follow_pages_and_preserve_resume_link():
  prefix = "https://api.oegb-kraken.energy/v1/gas-meter-points/000001/meters/TEST-123/consumption/"
  first_value = {"consumption": 0.01234, "interval_start": "2026-12-04T00:00:00Z"}
  second_value = {"consumption": 0.04321, "interval_start": "2026-12-04T00:30:00Z"}
  resume = f"{prefix}?group_by=day&page=3"
  session = _session(
    {"count": 8, "previous": None, "next": f"{prefix}?group_by=day&page=2", "results": [first_value]},
    {"count": 8, "previous": prefix, "next": resume, "results": [second_value]},
  )

  result = await async_execute_rest_operation(
    session, "secret", "gas_consumption", {"mprn": "000001", "serial_number": "TEST-123"},
    {"group_by": "day"}, max_pages=2,
  )

  assert result == {"count": 8, "previous": None, "next": resume, "results": [first_value, second_value]}
  assert len(session.get.call_args_list) == 2
  assert str(session.get.call_args_list[0].args[0]) == f"{prefix}?group_by=day"
  assert all(call.kwargs["auth"] == BasicAuth("secret", "") for call in session.get.call_args_list)
  assert all(call.kwargs["timeout"].total == 30 for call in session.get.call_args_list)
  assert json.loads(json.dumps(result)) == result


@pytest.mark.asyncio
async def test_single_page_retains_the_upstream_response_and_does_not_follow_next():
  data = {"count": 2, "next": "?page=2", "previous": None, "results": [{"value_inc_vat": 9.977525}]}
  session = _session(data)
  result = await async_execute_rest_operation(session, "secret", "gas_standard_unit_rates", {
    "product_code": "VAR-22-11-01", "tariff_code": "G-1R-VAR-22-11-01-A",
  })

  assert result == data
  assert session.get.call_count == 1
  assert session.get.call_args.args[0].path.endswith("/standard-unit-rates/")
  assert session.get.call_args.kwargs["auth"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("next_link", [
  "https://example.com/v1/products/?page=2",
  "https://api.oegb-kraken.energy/v1/accounts/A-123/?page=2",
  "http://api.oegb-kraken.energy/v1/products/?page=2",
  "https://user@api.oegb-kraken.energy/v1/products/?page=2",
  "https://:password@api.oegb-kraken.energy/v1/products/?page=2",
])
async def test_pagination_rejects_external_urls_and_different_operations(next_link):
  session = _session({"results": [], "next": next_link})
  with pytest.raises(RestApiError, match="invalid REST pagination link"):
    await async_execute_rest_operation(session, "secret", "products", max_pages=2)
  session.get.assert_called_once()


@pytest.mark.asyncio
async def test_pagination_rejects_repeated_urls():
  session = _session({"results": [], "next": "?page=2"}, {"results": [], "next": "?page=2"})
  with pytest.raises(RestApiError, match="repeated REST pagination link"):
    await async_execute_rest_operation(session, "secret", "products", max_pages=3)
  assert session.get.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("operation", "paths", "query", "pages", "message"), [
  ("https://example.com", {}, {}, 1, "Unknown Octopus REST operation"),
  ("product", {}, {}, 1, "Expected REST path parameters"),
  ("product", {"product_code": "../accounts"}, {}, 1, "Invalid REST path parameter"),
  ("products", {}, {"url": "https://example.com"}, 1, "Supported REST query parameters"),
  ("products", {}, {"page": False}, 1, "positive integer"),
  ("products", {}, {}, MAX_REST_PAGES + 1, "max_pages must be an integer"),
  ("account", {"account_number": "A-TEST"}, {}, 2, "does not support pagination"),
])
async def test_invalid_requests_do_not_reach_octopus(operation, paths, query, pages, message):
  session = _session()
  with pytest.raises(ValueError, match=message):
    await async_execute_rest_operation(session, "secret", operation, paths, query, max_pages=pages)
  session.get.assert_not_called()


@pytest.mark.asyncio
async def test_health_check_supports_the_documented_empty_body():
  session = _session(None)
  assert await async_execute_rest_operation(session, "secret", "health_check") == {"status": 200}
  assert session.get.call_args.args[0].path == "/external-client-healthcheck/"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 401, 429, 503])
async def test_http_errors_expose_status_without_credentials_or_response_body(status):
  session = _session({"account_number": "A-TEST", "private_value": "private body"}, status=status)
  with pytest.raises(RestApiError) as raised:
    await async_execute_rest_operation(session, "secret", "account", {"account_number": "A-TEST"})
  assert raised.value.status == status
  assert "secret" not in str(raised.value)
  assert "A-TEST" not in str(raised.value)
  assert "private body" not in str(raised.value)
  session.get.assert_called_once()
