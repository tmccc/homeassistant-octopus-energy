from unittest.mock import AsyncMock, Mock

from graphql import OperationType, parse
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
import pytest
import pytest_asyncio

from custom_components.octopus_energy import async_setup, customer_api_services
from custom_components.octopus_energy.api_client import ConnectionException, RequestException
from custom_components.octopus_energy.api_client.customer_account import (
  CUSTOMER_BILLING_QUERY,
  ELECTRICITY_METER_STATUS_QUERY,
  SMART_METER_DATA_PREFERENCES_QUERY,
)
from custom_components.octopus_energy.const import DATA_CLIENT, DOMAIN


@pytest_asyncio.fixture
async def hass(tmp_path):
  instance = HomeAssistant(str(tmp_path))
  if hasattr(dr, "async_setup"):
    dr.async_setup(instance)
  await dr.async_load(instance)
  instance.auth = await auth_manager_from_config(instance, [], [])
  assert await async_setup(instance, {})
  yield instance
  await instance.async_stop(force=True)


@pytest.fixture
def client(hass):
  account_client = Mock(
    async_run_rest_operation=AsyncMock(),
    async_run_graphql_query=AsyncMock(),
  )
  hass.data[DOMAIN] = {"A-TEST": {DATA_CLIENT: account_client}}
  return account_client


@pytest.fixture
def catalog(monkeypatch):
  reference = {
    "source": {"reference": "https://developer.oegb-kraken.energy/graphql/reference/"},
    "operations": {
      "query": {
        "account": {
          "arguments": {"accountNumber": {"type": "String!", "required": True}},
          "selection_required": True,
        },
      },
      "mutation": {
        "updateSmartMeterDataPreferences": {
          "arguments": {"input": {"type": "UpdateSmartMeterDataPreferencesInput!", "required": True}},
          "selection_required": True,
        },
      },
    },
  }
  monkeypatch.setattr(customer_api_services, "load_customer_graphql_catalog", Mock(return_value=reference))
  return reference


async def call(hass, action, data=None, context=None):
  return await hass.services.async_call(
    DOMAIN, action, data, blocking=True, return_response=True, context=context,
  )


@pytest.mark.asyncio
async def test_single_account_supplies_the_default_rest_account_and_paging(hass, client):
  body = {"number": "A-TEST", "properties": []}
  client.async_run_rest_operation.return_value = body

  assert await call(hass, "call_rest_operation", {"operation": "account"}) == body
  client.async_run_rest_operation.assert_awaited_once_with("account", {"account_number": "A-TEST"}, {}, max_pages=1)


@pytest.mark.asyncio
async def test_public_rest_uses_shared_session_without_loading_an_account(hass, monkeypatch):
  session = Mock()
  get_session = Mock(return_value=session)
  body = {"results": []}
  execute = AsyncMock(return_value=body)
  monkeypatch.setattr(customer_api_services, "async_get_clientsession", get_session)
  monkeypatch.setattr(customer_api_services, "async_execute_rest_operation", execute)

  query = {"brand": "OCTOPUS_ENERGY"}
  assert await call(hass, "call_rest_operation", {"operation": "products", "query_parameters": query}) == body

  get_session.assert_called_once_with(hass)
  execute.assert_awaited_once_with(session, None, "products", {}, query, max_pages=1)


@pytest.mark.asyncio
async def test_multiple_accounts_require_selection_and_use_only_selected_client(hass, client):
  other_client = Mock(async_run_rest_operation=AsyncMock(return_value={"results": []}))
  hass.data[DOMAIN]["A-OTHER"] = {DATA_CLIENT: other_client}
  data = {
    "operation": "electricity_consumption",
    "path_parameters": {"mpan": "1234567890000", "serial_number": "SAMPLE-1"},
    "query_parameters": {"period_from": "2026-12-04T00:00:00Z"},
    "max_pages": 2,
  }

  with pytest.raises(ServiceValidationError, match="Select the Octopus account"):
    await call(hass, "call_rest_operation", data)
  client.async_run_rest_operation.assert_not_awaited()
  other_client.async_run_rest_operation.assert_not_awaited()

  assert await call(hass, "call_rest_operation", {**data, "account_id": "A-OTHER"}) == {"results": []}
  other_client.async_run_rest_operation.assert_awaited_once_with(
    data["operation"], data["path_parameters"], data["query_parameters"], max_pages=2,
  )
  client.async_run_rest_operation.assert_not_awaited()


@pytest.mark.asyncio
async def test_customer_graphql_query_dispatches_with_the_single_account_as_variable(hass, client, catalog):
  client.async_run_graphql_query.return_value = {"data": {"account": {"number": "A-TEST"}}}

  response = await call(hass, "call_graphql_operation", {"operation": "account", "selection": "{ number }"})

  assert response == {"data": {"account": {"number": "A-TEST"}}}
  client.async_run_graphql_query.assert_awaited_once()
  sent = client.async_run_graphql_query.await_args
  query, variables = sent.args
  definition = parse(query).definitions[0]
  assert definition.operation is OperationType.QUERY
  assert definition.selection_set.selections[0].name.value == "account"
  assert "A-TEST" not in query
  assert variables == {"accountNumber": "A-TEST"}
  assert sent.kwargs == {"target": "kraken"}


@pytest.mark.asyncio
async def test_discovery_can_filter_the_mocked_graphql_catalog_or_list_rest(hass, catalog):
  query = await call(hass, "list_api_operations", {"operation_type": "query", "operation": "account"})
  assert query["source"] == {"graphql": catalog["source"]}
  assert query["operations"] == {"query": catalog["operations"]["query"]}

  rest = await call(hass, "list_api_operations", {"operation_type": "rest", "operation": "account"})
  assert set(rest["operations"]) == {"rest"}
  assert rest["operations"]["rest"]["account"]["method"] == "GET"

  with pytest.raises(ServiceValidationError, match="Unknown Octopus API operation"):
    await call(hass, "list_api_operations", {"operation_type": "mutation", "operation": "account"})


@pytest.mark.asyncio
async def test_customer_actions_allow_an_admin_and_reject_nonadmin_context(hass, client, catalog):
  admin = await hass.auth.async_create_user("Administrator", group_ids=[GROUP_ID_ADMIN])
  user = await hass.auth.async_create_user("Regular user", group_ids=[GROUP_ID_USER])
  assert admin.is_admin and not user.is_admin
  admin_context = Context(user_id=admin.id)
  user_context = Context(user_id=user.id)

  with pytest.raises(Unauthorized):
    await call(hass, "call_rest_operation", {"operation": "account"}, user_context)
  with pytest.raises(Unauthorized):
    await call(hass, "list_api_operations", context=user_context)
  with pytest.raises(Unauthorized):
    await call(hass, "call_graphql_operation", {
      "operation_type": "mutation", "operation": "updateSmartMeterDataPreferences",
    }, user_context)
  client.async_run_rest_operation.assert_not_awaited()
  client.async_run_graphql_query.assert_not_awaited()

  client.async_run_rest_operation.return_value = {"number": "A-TEST"}
  assert await call(hass, "call_rest_operation", {"operation": "account"}, admin_context) == {"number": "A-TEST"}
  assert (await call(hass, "list_api_operations", {"operation_type": "query"}, admin_context))["operations"] == {
    "query": catalog["operations"]["query"],
  }


@pytest.mark.asyncio
async def test_legacy_graphql_mutation_requires_admin_access(hass, client):
  admin = await hass.auth.async_create_user("Administrator", group_ids=[GROUP_ID_ADMIN])
  user = await hass.auth.async_create_user("Regular user", group_ids=[GROUP_ID_USER])
  query = "mutation FixtureMutation { fixture }"
  data = {"account_id": "A-TEST", "query": query}

  with pytest.raises(Unauthorized):
    await call(hass, "run_graphql_query", data, Context(user_id=user.id))
  client.async_run_graphql_query.assert_not_awaited()

  response = {"data": {"fixture": True}}
  client.async_run_graphql_query.return_value = response
  assert await call(hass, "run_graphql_query", data, Context(user_id=admin.id)) == response
  client.async_run_graphql_query.assert_awaited_once_with(query, None, "octopus")


@pytest.mark.asyncio
async def test_customer_read_only_actions_dispatch_the_fixed_queries(hass, client):
  client.async_run_graphql_query.side_effect = [
    {"data": {"account": {"balance": {"amount_minor_units": "1412", "currency": {"code": "GBP"}}}}},
    {"data": {"account": {"status": "ACTIVE", "consents": [], "electricityAgreements": []}}},
    {"data": {"preferences": {"reading_frequency": "HALF_HOURLY"}}},
  ]

  billing = await call(hass, "get_customer_billing", {"statement_limit": 3})
  assert billing["balance"] == {"amount_minor_units": 1412, "currency": "GBP"}
  meter_status = await call(hass, "get_electricity_meter_status")
  assert meter_status == {"account_status": "ACTIVE", "consents": [], "meter_points": []}
  preferences = await call(hass, "get_smart_meter_data_preferences")
  assert preferences == {"preferences": {"reading_frequency": "HALF_HOURLY"}}

  assert [sent.args for sent in client.async_run_graphql_query.await_args_list] == [
    (CUSTOMER_BILLING_QUERY, {"accountNumber": "A-TEST", "statementLimit": 3, "transactionLimit": 10}),
    (ELECTRICITY_METER_STATUS_QUERY, {"accountNumber": "A-TEST"}),
    (SMART_METER_DATA_PREFERENCES_QUERY, {"accountNumber": "A-TEST"}),
  ]
  assert all(sent.kwargs == {"target": "kraken"} for sent in client.async_run_graphql_query.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("action, data", [
  ("get_customer_billing", {}),
  ("get_electricity_meter_status", {}),
  ("get_smart_meter_data_preferences", {}),
  ("call_graphql_operation", {"operation": "account", "selection": "{ number }"}),
  ("run_graphql_query", {"account_id": "A-TEST", "query": "{ __typename }"}),
])
async def test_graphql_actions_report_a_connection_failure(hass, client, catalog, action, data):
  client.async_run_graphql_query.side_effect = ConnectionException("a private network error")

  with pytest.raises(HomeAssistantError, match="^Could not reach the Octopus Energy API$"):
    await call(hass, action, data)


@pytest.mark.asyncio
async def test_graphql_action_reports_an_unexpected_response_without_raw_details(hass, client, catalog):
  client.async_run_graphql_query.side_effect = RequestException("a private response body", [])

  with pytest.raises(HomeAssistantError, match="^Octopus Energy rejected the request or returned an unexpected response$"):
    await call(hass, "call_graphql_operation", {"operation": "account", "selection": "{ number }"})
