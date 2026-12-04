"""Home Assistant actions for the Octopus Energy UK customer API."""

from dataclasses import asdict

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
import voluptuous as vol

from .api_client import ApiException, OctopusEnergyApiClient
from .api_client.customer_account import (
  async_get_customer_billing,
  async_get_electricity_meter_status,
  async_get_smart_meter_data_preferences,
)
from .api_client.customer_graphql import build_customer_graphql_request, load_customer_graphql_catalog
from .api_client.rest_api import MAX_REST_PAGES, REST_OPERATIONS, RestApiError, async_execute_rest_operation
from .const import CONFIG_ACCOUNT_ID, DATA_CLIENT, DOMAIN
from .utils.error import api_exception_to_string


def get_account_client(hass: HomeAssistant, account_id: str) -> OctopusEnergyApiClient:
  """Resolve the client attached to a loaded account."""
  client = hass.data.get(DOMAIN, {}).get(account_id, {}).get(DATA_CLIENT)
  if client is None:
    raise ServiceValidationError(f"Could not find an account with the id '{account_id}'")
  return client


def _get_account(hass: HomeAssistant, call: ServiceCall) -> tuple[str, OctopusEnergyApiClient]:
  if (account_id := call.data.get(CONFIG_ACCOUNT_ID)) is None:
    accounts = [account for account, data in hass.data.get(DOMAIN, {}).items() if DATA_CLIENT in data]
    if len(accounts) != 1:
      raise ServiceValidationError("Select the Octopus account to use by supplying its account ID")
    account_id = accounts[0]
  return account_id, get_account_client(hass, account_id)


@callback
def async_register_customer_api_services(hass: HomeAssistant) -> None:
  """Register discovery and customer API actions once, including admin checks."""
  if hass.services.has_service(DOMAIN, "list_api_operations"):
    return

  async def list_api_operations(call: ServiceCall) -> dict:
    kind = call.data["operation_type"]
    name = call.data.get("operation")
    operations = {}
    sources = {}
    if kind in ("all", "query", "mutation"):
      catalog = await hass.async_add_executor_job(load_customer_graphql_catalog)
      sources["graphql"] = catalog["source"]
      for operation_type, entries in catalog["operations"].items():
        if kind in ("all", operation_type):
          operations[operation_type] = entries
    if kind in ("all", "rest"):
      sources["rest"] = {
        "openapi": "https://api.oegb-kraken.energy/v1/schema?namespaces=default",
        "guide": "https://developer.oegb-kraken.energy/guides/rest/api-endpoints/",
      }
      operations["rest"] = {
        operation: {"method": route.method, **asdict(route)} for operation, route in REST_OPERATIONS.items()
      }
    if name is not None:
      operations = {kind: {name: entries[name]} for kind, entries in operations.items() if name in entries}
      if not operations:
        raise ServiceValidationError(f"Unknown Octopus API operation '{name}'")
    return {"source": sources, "operations": operations}

  async def call_graphql_operation(call: ServiceCall) -> dict:
    account_id, client = _get_account(hass, call)
    catalog = await hass.async_add_executor_job(load_customer_graphql_catalog)
    try:
      request, variables = build_customer_graphql_request(
        catalog, account_id, call.data["operation_type"], call.data["operation"],
        call.data["arguments"], call.data.get("selection"), call.data.get("selection_variables"),
      )
    except ValueError as error:
      raise ServiceValidationError(str(error)) from error
    try:
      response = await client.async_run_graphql_query(request, variables, target="kraken")
    except ApiException as error:
      raise HomeAssistantError(api_exception_to_string(error)) from error
    if not isinstance(response, dict) or not {"data", "errors"}.intersection(response):
      raise HomeAssistantError("Octopus returned an unexpected GraphQL response")
    return response

  async def call_rest_operation(call: ServiceCall) -> dict:
    operation = call.data["operation"]
    if (route := REST_OPERATIONS.get(operation)) is None:
      raise ServiceValidationError(f"Unknown Octopus REST operation '{operation}'")
    path_parameters = dict(call.data["path_parameters"])
    query_parameters = call.data["query_parameters"]
    max_pages = call.data["max_pages"]
    try:
      if route.requires_auth:
        account_id, client = _get_account(hass, call)
        if operation == "account":
          path_parameters.setdefault("account_number", account_id)
        return await client.async_run_rest_operation(operation, path_parameters, query_parameters, max_pages=max_pages)
      return await async_execute_rest_operation(
        async_get_clientsession(hass), None, operation, path_parameters, query_parameters, max_pages=max_pages,
      )
    except ValueError as error:
      raise ServiceValidationError(str(error)) from error
    except RestApiError as error:
      raise HomeAssistantError(str(error)) from error

  async def get_customer_billing(call: ServiceCall) -> dict:
    account_id, client = _get_account(hass, call)
    try:
      return await async_get_customer_billing(client, account_id, call.data["statement_limit"], call.data["transaction_limit"])
    except ApiException as error:
      raise HomeAssistantError(api_exception_to_string(error)) from error

  async def get_electricity_meter_status(call: ServiceCall) -> dict:
    account_id, client = _get_account(hass, call)
    try:
      return await async_get_electricity_meter_status(client, account_id, call.data.get("mpan"))
    except ApiException as error:
      raise HomeAssistantError(api_exception_to_string(error)) from error

  async def get_electricity_meter_readings(call: ServiceCall) -> dict:
    account_id, client = _get_account(hass, call)
    try:
      meters = await client.async_get_electricity_meter_readings(
        account_id, call.data["limit"], call.data.get("mpan"),
      )
    except ApiException as error:
      raise HomeAssistantError(f"Could not retrieve electricity meter readings. {api_exception_to_string(error)}") from error
    return {"meters": meters}

  async def get_smart_meter_data_preferences(call: ServiceCall) -> dict:
    account_id, client = _get_account(hass, call)
    try:
      preferences = await async_get_smart_meter_data_preferences(client, account_id)
    except ApiException as error:
      raise HomeAssistantError(api_exception_to_string(error)) from error
    return {"preferences": preferences}

  account = {vol.Optional(CONFIG_ACCOUNT_ID): cv.string}
  limit = vol.All(cv.positive_int, vol.Range(min=1, max=50))
  actions = (
    ("list_api_operations", list_api_operations, {
      vol.Optional("operation_type", default="all"): vol.In(("all", "query", "mutation", "rest")),
      vol.Optional("operation"): cv.string,
    }),
    ("call_graphql_operation", call_graphql_operation, {
      **account,
      vol.Required("operation"): cv.string,
      vol.Optional("operation_type", default="query"): vol.In(("query", "mutation")),
      vol.Optional("arguments", default=dict): dict,
      vol.Optional("selection"): cv.string,
      vol.Optional("selection_variables"): dict,
    }),
    ("call_rest_operation", call_rest_operation, {
      **account,
      vol.Required("operation"): cv.string,
      vol.Optional("path_parameters", default=dict): dict,
      vol.Optional("query_parameters", default=dict): dict,
      vol.Optional("max_pages", default=1): vol.All(cv.positive_int, vol.Range(min=1, max=MAX_REST_PAGES)),
    }),
    ("get_customer_billing", get_customer_billing, {
      **account,
      vol.Optional("statement_limit", default=10): limit,
      vol.Optional("transaction_limit", default=10): limit,
    }),
    ("get_electricity_meter_status", get_electricity_meter_status, {
      **account,
      vol.Optional("mpan"): cv.string,
    }),
    ("get_electricity_meter_readings", get_electricity_meter_readings, {
      **account,
      vol.Optional("mpan"): cv.string,
      vol.Optional("limit", default=10): limit,
    }),
    ("get_smart_meter_data_preferences", get_smart_meter_data_preferences, account),
  )
  for name, handler, schema in actions:
    async_register_admin_service(hass, DOMAIN, name, handler, vol.Schema(schema), SupportsResponse.ONLY)
