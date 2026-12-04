from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.octopus_energy.api_client import AuthenticationException, RequestException
from custom_components.octopus_energy.api_client.customer_account import (
  CUSTOMER_BILLING_QUERY,
  ELECTRICITY_METER_STATUS_QUERY,
  SMART_METER_DATA_PREFERENCES_QUERY,
  async_get_customer_billing,
  async_get_electricity_meter_status,
  async_get_smart_meter_data_preferences,
)


def api_client(response):
  return Mock(async_run_graphql_query=AsyncMock(return_value=response))


def money(amount, currency="GBP"):
  return {"amount_minor_units": amount, "currency": {"code": currency}}


def connection(nodes, has_next_page=False):
  return {
    "edges": [None, {"node": None}, *[{"node": node} for node in nodes]],
    "pageInfo": {"hasNextPage": has_next_page},
  }


@pytest.mark.asyncio
async def test_read_customer_billing_keeps_the_api_sign_currency_and_minor_units():
  statement = {"id": "bill-test", "type": "STATEMENT", "issued_date": "2026-11-30", "from_date": "2026-11-01", "to_date": "2026-11-29"}
  transaction = {
    "id": "transaction-test",
    "type": "Charge",
    "posted_date": "2026-11-30",
    "title": "Export electricity",
    "billing_document_identifier": "document-test",
    "amount": money("-125"),
    "balance_after": money(125),
    "is_export": True,
  }
  client = api_client({"data": {"account": {
    "balance": money("-150"),
    "statements": connection([statement], True),
    "transactions": connection([transaction]),
  }}})

  result = await async_get_customer_billing(client, "A-SAMPLE", 2, 5)

  assert result == {
    "balance": {"amount_minor_units": -150, "currency": "GBP"},
    "statements": [statement],
    "transactions": [{
      **transaction,
      "amount": {"amount_minor_units": -125, "currency": "GBP"},
      "balance_after": {"amount_minor_units": 125, "currency": "GBP"},
    }],
    "has_more_statements": True,
    "has_more_transactions": False,
  }
  assert CUSTOMER_BILLING_QUERY.lstrip().startswith("query ")
  assert "amount_minor_units: amountAsMinorUnits" in CUSTOMER_BILLING_QUERY
  assert "currency: currencyDetails { code: iso4217CurrencyCode }" in CUSTOMER_BILLING_QUERY
  assert "temporaryUrl" not in CUSTOMER_BILLING_QUERY
  client.async_run_graphql_query.assert_awaited_once_with(
    CUSTOMER_BILLING_QUERY,
    {"accountNumber": "A-SAMPLE", "statementLimit": 2, "transactionLimit": 5},
    target="kraken",
  )


@pytest.mark.asyncio
async def test_empty_bills_and_unavailable_transactions_are_distinct():
  client = api_client({"data": {"account": {
    "balance": money(0), "statements": connection([]), "transactions": None,
  }}})
  result = await async_get_customer_billing(client, "A-SAMPLE")
  assert result["statements"] == [] and result["has_more_statements"] is False
  assert result["transactions"] is None and result["has_more_transactions"] is None


@pytest.mark.asyncio
async def test_null_billing_edges_and_page_info_keep_the_balance_available():
  client = api_client({"data": {"account": {
    "balance": money(200),
    "statements": {"edges": [], "pageInfo": None},
    "transactions": {"edges": None, "pageInfo": {"hasNextPage": False}},
  }}})

  assert await async_get_customer_billing(client, "A-SAMPLE") == {
    "balance": {"amount_minor_units": 200, "currency": "GBP"},
    "statements": [],
    "has_more_statements": None,
    "transactions": None,
    "has_more_transactions": None,
  }


@pytest.mark.asyncio
@pytest.mark.parametrize("account_fields", [
  {},
  {"balance": None},
  {"balance": {"currency": {"code": "GBP"}}},
  {"balance": {"amount_minor_units": 100, "currency": None}},
  {"balance": money(100, "gbp")},
  {"balance": money(100, None)},
  {"balance": money(True)},
  {"balance": money("10.5")},
  {"balance": money("1_000")},
])
async def test_missing_or_invalid_balance_is_reported_as_an_api_error(account_fields):
  client = api_client({"data": {"account": account_fields}})

  with pytest.raises(RequestException, match="Invalid Octopus money"):
    await async_get_customer_billing(client, "A-SAMPLE")


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_money", [
  {"amount": None, "balance_after": money(200)},
  {"amount": money(-100), "balance_after": {"amount_minor_units": 200, "currency": {}}},
  {"amount": money(-100)},
])
async def test_invalid_transaction_money_marks_the_whole_page_as_unavailable(invalid_money):
  statement = {"id": "bill-test", "type": "STATEMENT", "issued_date": None, "from_date": None, "to_date": None}
  valid_transaction = {"id": "valid", "type": "Charge", "amount": money(-20), "balance_after": money(100)}
  invalid_transaction = {"id": "invalid", "type": "Charge", **invalid_money}
  client = api_client({"data": {"account": {
    "balance": money("+200"),
    "statements": connection([statement], True),
    "transactions": connection([valid_transaction, invalid_transaction], True),
  }}})

  assert await async_get_customer_billing(client, "A-SAMPLE") == {
    "balance": {"amount_minor_units": 200, "currency": "GBP"},
    "statements": [statement],
    "transactions": None,
    "has_more_statements": True,
    "has_more_transactions": None,
  }


@pytest.mark.asyncio
@pytest.mark.parametrize("statement_limit,transaction_limit", [(0, 1), (1, 51), (True, 1), (1, 1.5)])
async def test_invalid_page_limits_do_not_call_the_api(statement_limit, transaction_limit):
  client = api_client(None)
  with pytest.raises(ValueError, match="integers between 1 and 50"):
    await async_get_customer_billing(client, "A-SAMPLE", statement_limit, transaction_limit)
  client.async_run_graphql_query.assert_not_awaited()


@pytest.mark.asyncio
async def test_meter_status_groups_active_and_pending_agreements_and_keeps_octopus_status():
  import_point = {
    "mpan": "1234567890000",
    "direction": "IMPORT",
    "status": "ON_SUPPLY",
    "is_on_supply": True,
    "is_meter_reading_due": False,
    "last_validated_reading_date": "2026-12-04",
    "smart_start_date": "2026-12-04",
    "latest_supply_period": {"supply_start_at": "2026-12-04T00:00:00Z", "supply_end_at": None},
    "smart_tariff_onboarding": {
      "latest_status": "TEST_STATUS", "latest_terms_status": None,
      "smart_tariff_code": "TEST_TARIFF", "last_updated": "2026-12-05T01:01:00Z",
    },
  }
  export_point = {
    "mpan": "1234567890001",
    "direction": "EXPORT",
    "status": "PENDING",
    "is_on_supply": False,
    "is_meter_reading_due": False,
    "last_validated_reading_date": None,
    "smart_start_date": None,
    "latest_supply_period": None,
    "smart_tariff_onboarding": None,
  }
  consent = {"code": "TEST_CONSENT", "value": "TEST_VALUE", "signed_at": None}
  active = {"valid_from": "2026-12-04T00:00:00Z", "valid_to": "2026-12-10T00:00:00Z"}
  pending = {"valid_from": "2026-12-10T00:00:00Z", "valid_to": None}
  tariff = {"tariff_code": "E-1R-SAMPLE-A", "product_code": "SAMPLE"}
  client = api_client({"data": {"account": {
    "status": "ACTIVE", "consents": [consent], "electricityAgreements": [
      {**active, "tariff": tariff, "meter_point": import_point},
      {**pending, "tariff": None, "meter_point": import_point},
      {**pending, "tariff": tariff, "meter_point": export_point},
    ],
  }}})

  result = await async_get_electricity_meter_status(client, "A-SAMPLE")
  assert result == {
    "account_status": "ACTIVE",
    "consents": [consent],
    "meter_points": [
      {**import_point, "agreements": [{**active, **tariff}, {**pending, "tariff_code": None, "product_code": None}]},
      {**export_point, "agreements": [{**pending, **tariff}]},
    ],
  }
  assert ELECTRICITY_METER_STATUS_QUERY.lstrip().startswith("query ")
  assert "electricityAgreements(active: false)" in ELECTRICITY_METER_STATUS_QUERY
  client.async_run_graphql_query.assert_awaited_once_with(
    ELECTRICITY_METER_STATUS_QUERY, {"accountNumber": "A-SAMPLE"}, target="kraken",
  )
  assert (await async_get_electricity_meter_status(client, "A-SAMPLE", export_point["mpan"]))["meter_points"] == result["meter_points"][1:]


@pytest.mark.asyncio
@pytest.mark.parametrize("preferences", [None, {
  "reading_frequency": "HALF_HOURLY",
  "readings_analysis_consent_provided": False,
  "readings_analysis_consent_updated_at": "2026-12-04T00:00:00Z",
}])
async def test_meter_preferences_returns_recorded_consent_without_sending_a_mutation(preferences):
  client = api_client({"data": {"preferences": preferences}})
  assert await async_get_smart_meter_data_preferences(client, "A-SAMPLE") == preferences
  assert SMART_METER_DATA_PREFERENCES_QUERY.lstrip().startswith("query ")
  client.async_run_graphql_query.assert_awaited_once_with(
    SMART_METER_DATA_PREFERENCES_QUERY, {"accountNumber": "A-SAMPLE"}, target="kraken",
  )


@pytest.mark.asyncio
async def test_provider_errors_instead_of_missing_reading_or_balance_are_reported():
  denied = {"message": "Unauthorised", "extensions": {"errorCode": "KT-CT-1111"}}
  billing = api_client({"data": {"account": None}, "errors": [denied]})
  with pytest.raises(AuthenticationException, match="Unauthorised"):
    await async_get_customer_billing(billing, "A-SAMPLE")
  missing = api_client({"data": {"account": None}})
  with pytest.raises(RequestException, match="Failed to read Octopus customer account"):
    await async_get_electricity_meter_status(missing, "A-SAMPLE")
