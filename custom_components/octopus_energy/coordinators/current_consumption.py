from datetime import (datetime, timedelta)
import logging

from homeassistant.util.dt import (now)
from homeassistant.helpers.update_coordinator import (
  DataUpdateCoordinator
)

from ..const import (
  COORDINATOR_REFRESH_IN_SECONDS,
  DATA_CURRENT_CONSUMPTION_KEY,
  DOMAIN,
)

from ..api_client import (ApiException, OctopusEnergyApiClient)
from . import BaseCoordinatorResult, register_refresh_coordinator

_LOGGER = logging.getLogger(__name__)

class CurrentConsumptionCoordinatorResult(BaseCoordinatorResult):
  data: list

  def __init__(self, last_evaluated: datetime, request_attempts: int, refresh_rate_in_minutes: float,
               data: list | None, last_error: Exception | None = None, *, last_retrieved: datetime | None = None):
    super().__init__(last_evaluated, request_attempts, refresh_rate_in_minutes, last_retrieved, last_error)
    if not data:
      self.last_retrieved = None
    self.data = data

  @classmethod
  def from_poll(cls, current: datetime, refresh_interval: float, data: list | None,
                previous: "CurrentConsumptionCoordinatorResult | None"):
    # An empty response schedules the next poll without making cached readings fresh.
    if not data and previous is not None:
      return cls(current, 1, refresh_interval, previous.data, last_retrieved=previous.last_retrieved)
    return cls(current, 1, refresh_interval, data)

async def async_get_live_consumption(
  current_date: datetime,
  client: OctopusEnergyApiClient,
  device_id: str,
  previous_consumption: CurrentConsumptionCoordinatorResult | None,
  refresh_rate_in_minutes: float
):
  if previous_consumption is None or current_date >= previous_consumption.next_refresh:
    period_from = current_date.replace(hour=0, minute=0, second=0, microsecond=0)
    period_to = period_from + timedelta(days=1)
    
    try:
      data = await client.async_get_smart_meter_consumption(device_id, period_from, period_to)
      if data:
        _LOGGER.debug(f'Retrieved current consumption data for {device_id}; period_from: {period_from}; period_to: {period_to}; length: {len(data)}; last_from: {data[-1]["start"]}')
      return CurrentConsumptionCoordinatorResult.from_poll(current_date, refresh_rate_in_minutes, data, previous_consumption)
    except Exception as e:
      if isinstance(e, ApiException) == False:
        raise

      result: CurrentConsumptionCoordinatorResult = None
      if previous_consumption is not None:
        result = CurrentConsumptionCoordinatorResult(
          previous_consumption.last_evaluated,
          previous_consumption.request_attempts + 1,
          refresh_rate_in_minutes,
          previous_consumption.data,
          last_error=e,
          last_retrieved=previous_consumption.last_retrieved,
        )
        
        if (result.request_attempts == 2):
          _LOGGER.warning(f'Failed to retrieve smart meter consumption data - using cached version. See diagnostics sensor for more information.')
      else:
        result = CurrentConsumptionCoordinatorResult(
          # We want to force into our fallback mode
          current_date - timedelta(minutes=refresh_rate_in_minutes),
          2,
          refresh_rate_in_minutes,
          None,
          last_error=e
        )
        _LOGGER.warning(f'Failed to retrieve smart meter consumption data. See diagnostics sensor for more information.')
      
      return result
  
  return previous_consumption

async def async_create_current_consumption_coordinator(hass, account_id: str, client: OctopusEnergyApiClient, device_id: str, refresh_rate_in_minutes: float):
  """Create current consumption coordinator"""
  key = DATA_CURRENT_CONSUMPTION_KEY.format(device_id)

  # Reset data as we might have new information
  hass.data[DOMAIN][account_id][key] = None

  async def async_update_data():
    """Fetch data from API endpoint."""
    current: datetime = now()
    previous_consumption = hass.data[DOMAIN][account_id][key] if key in hass.data[DOMAIN][account_id] else None
    hass.data[DOMAIN][account_id][key] = await async_get_live_consumption(
      current,
      client,
      device_id,
      previous_consumption,
      refresh_rate_in_minutes
    )
    
    return hass.data[DOMAIN][account_id][key]

  coordinator = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name=f"current_consumption_{device_id}",
    update_method=async_update_data,
    update_interval=timedelta(seconds=COORDINATOR_REFRESH_IN_SECONDS),
    always_update=True
  )

  register_refresh_coordinator(hass, account_id, "current_consumption", coordinator, 5)
  return coordinator
