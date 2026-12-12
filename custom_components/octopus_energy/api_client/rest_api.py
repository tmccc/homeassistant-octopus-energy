"""Allowlisted read operations from the Octopus Energy UK REST API."""

from dataclasses import dataclass
from datetime import date
import re
from types import MappingProxyType
from typing import Any, ClassVar, Mapping

import aiohttp
from yarl import URL

from ..const import INTEGRATION_USER_AGENT


REST_API_ORIGIN = URL("https://api.oegb-kraken.energy")
MAX_REST_PAGES = 50
_PATH_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=30)
_PERIOD_PARAMETERS = ("period_from", "period_to", "page", "page_size")
_CONSUMPTION_PARAMETERS = (*_PERIOD_PARAMETERS, "group_by", "order_by")
_PRODUCT_PARAMETERS = (
  "available_at", "brand", "is_business", "is_green", "is_historical",
  "is_prepay", "is_tracker", "is_variable", "page",
)


@dataclass(frozen=True)
class RestOperation:
  """A read operation and its supported input parameters."""

  method: ClassVar[str] = "GET"
  path: str
  path_parameters: tuple[str, ...] = ()
  query_parameters: tuple[str, ...] = ()
  requires_auth: bool = False
  paginated: bool = False
  empty_response: bool = False


REST_OPERATIONS: Mapping[str, RestOperation] = MappingProxyType({
  "health_check": RestOperation("/external-client-healthcheck/", empty_response=True),
  # The accounts GET operation is documented in the REST API endpoints guide.
  "account": RestOperation("/v1/accounts/{account_number}/", ("account_number",), requires_auth=True),
  "electricity_meter_point": RestOperation(
    "/v1/electricity-meter-points/{mpan}/", ("mpan",), requires_auth=True,
  ),
  "electricity_consumption": RestOperation(
    "/v1/electricity-meter-points/{mpan}/meters/{serial_number}/consumption/",
    ("mpan", "serial_number"), _CONSUMPTION_PARAMETERS, requires_auth=True, paginated=True,
  ),
  "gas_consumption": RestOperation(
    "/v1/gas-meter-points/{mprn}/meters/{serial_number}/consumption/",
    ("mprn", "serial_number"), _CONSUMPTION_PARAMETERS, requires_auth=True, paginated=True,
  ),
  "grid_supply_points": RestOperation(
    "/v1/industry/grid-supply-points/", query_parameters=("page", "postcode"), paginated=True,
  ),
  "products": RestOperation("/v1/products/", query_parameters=_PRODUCT_PARAMETERS, paginated=True),
  "product": RestOperation("/v1/products/{product_code}/", ("product_code",)),
  **{
    f"{fuel}_{rate.replace('-', '_')}": RestOperation(
      f"/v1/products/{{product_code}}/{fuel}-tariffs/{{tariff_code}}/{rate}/",
      ("product_code", "tariff_code"), _PERIOD_PARAMETERS, paginated=True,
    )
    for fuel, rates in (
      ("electricity", (
        "day-unit-rates", "ev-device-off-peak-unit-rates", "ev-device-peak-unit-rates",
        "night-unit-rates", "standard-unit-rates", "standing-charges",
      )),
      ("gas", ("standard-unit-rates", "standing-charges")),
    )
    for rate in rates
  },
})


class RestApiError(RuntimeError):
  """A failed request or unexpected response from Octopus."""

  def __init__(self, message: str, *, status: int | None = None) -> None:
    super().__init__(message)
    self.status = status


def _query_value(key: str, value: Any) -> str:
  if key in ("page", "page_size"):
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
      return str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
      return value
    raise ValueError(f"{key} must be a positive integer")
  if key in ("available_at", "period_from", "period_to") and isinstance(value, date):
    return value.isoformat()
  if key.startswith("is_") and isinstance(value, bool):
    return "true" if value else "false"
  if isinstance(value, str):
    return value
  raise ValueError(f"{key} must be a string")


def _request_url(
  route: RestOperation,
  path_parameters: Mapping[str, Any],
  query_parameters: Mapping[str, Any],
) -> URL:
  if set(path_parameters) != set(route.path_parameters):
    expected = ", ".join(route.path_parameters) or "none"
    raise ValueError(f"Expected REST path parameters: {expected}")
  if set(query_parameters).difference(route.query_parameters):
    allowed = ", ".join(route.query_parameters) or "none"
    raise ValueError(f"Supported REST query parameters: {allowed}")

  path_values = {}
  for key, value in path_parameters.items():
    if isinstance(value, int) and not isinstance(value, bool):
      value = str(value)
    if not isinstance(value, str) or not _PATH_VALUE.fullmatch(value):
      raise ValueError(f"Invalid REST path parameter: {key}")
    path_values[key] = value

  query = {key: _query_value(key, value) for key, value in query_parameters.items() if value is not None}
  return REST_API_ORIGIN.with_path(route.path.format(**path_values)).with_query(query)


def _next_page_url(current: URL, next_link: Any) -> URL:
  if not isinstance(next_link, str) or not next_link:
    raise RestApiError("Octopus returned an invalid REST pagination link")
  try:
    next_url = current.join(URL(next_link))
    # Do not send the account API key to a different host or API operation.
    if (
      next_url.origin() == REST_API_ORIGIN
      and next_url.user is None
      and next_url.password is None
      and next_url.fragment == ""
      and next_url.raw_path == current.raw_path
    ):
      return next_url
  except (UnicodeError, ValueError):
    pass
  raise RestApiError("Octopus returned an invalid REST pagination link")


async def async_execute_rest_operation(
  client_session: aiohttp.ClientSession,
  api_key: str | None,
  operation: str,
  path_parameters: Mapping[str, Any] | None = None,
  query_parameters: Mapping[str, Any] | None = None,
  *,
  max_pages: int = 1,
  timeout: aiohttp.ClientTimeout = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
  """Read a documented endpoint, optionally gathering pages in API order."""
  if not isinstance(operation, str) or (route := REST_OPERATIONS.get(operation)) is None:
    raise ValueError("Unknown Octopus REST operation")
  if type(max_pages) is not int or not 1 <= max_pages <= MAX_REST_PAGES:
    raise ValueError(f"max_pages must be an integer between 1 and {MAX_REST_PAGES}")
  if not route.paginated and max_pages != 1:
    raise ValueError("This Octopus REST operation does not support pagination")
  if route.requires_auth and not api_key:
    raise ValueError("An Octopus API key is required for this operation")
  if path_parameters is not None and not isinstance(path_parameters, Mapping):
    raise ValueError("REST path parameters must be a mapping")
  if query_parameters is not None and not isinstance(query_parameters, Mapping):
    raise ValueError("REST query parameters must be a mapping")

  url = _request_url(route, path_parameters or {}, query_parameters or {})
  auth = aiohttp.BasicAuth(api_key, "") if route.requires_auth else None
  result = None
  visited = set()
  for page_index in range(max_pages):
    if url in visited:
      raise RestApiError("Octopus returned a repeated REST pagination link")
    visited.add(url)

    try:
      async with client_session.get(
        url, auth=auth, allow_redirects=False, timeout=timeout, headers={"user-agent": INTEGRATION_USER_AGENT},
      ) as response:
        if not 200 <= response.status < 300:
          raise RestApiError(f"Octopus REST operation {operation} returned HTTP {response.status}", status=response.status)
        if route.empty_response:
          return {"status": response.status}
        data = await response.json()
    except TimeoutError:
      raise RestApiError(f"Octopus REST operation {operation} timed out") from None
    except (aiohttp.ContentTypeError, ValueError):
      raise RestApiError(f"Octopus REST operation {operation} returned invalid JSON") from None
    except aiohttp.ClientError:
      raise RestApiError(f"Octopus REST operation {operation} could not reach the API") from None

    if not isinstance(data, dict) or (route.paginated and not isinstance(data.get("results"), list)):
      raise RestApiError(f"Octopus REST operation {operation} returned an unexpected response")
    if result is None:
      result = data
    else:
      result["results"].extend(data["results"])
      result["next"] = data.get("next")

    if not route.paginated or data.get("next") is None or page_index + 1 == max_pages:
      return result
    url = _next_page_url(url, data["next"])

  raise AssertionError("REST pagination returned no response")
