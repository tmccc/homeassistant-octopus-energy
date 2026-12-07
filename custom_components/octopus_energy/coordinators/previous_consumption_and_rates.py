from datetime import datetime, timedelta
import logging
from typing import Awaitable, Callable, Any
import asyncio

from homeassistant.util.dt import as_utc, utcnow
from homeassistant.helpers.update_coordinator import (
  DataUpdateCoordinator
)

from homeassistant.helpers import storage

from ..const import (
  CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES,
  COORDINATOR_REFRESH_IN_SECONDS,
  DATA_ACCOUNT,
  DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY,
  DOMAIN,
  DATA_INTELLIGENT_DISPATCHES,
  EVENT_ELECTRICITY_PREVIOUS_CONSUMPTION_RATES,
  EVENT_GAS_PREVIOUS_CONSUMPTION_RATES,
  REFRESH_RATE_IN_MINUTES_PREVIOUS_CONSUMPTION
)

from ..api_client import (ApiException, OctopusEnergyApiClient)
from ..utils import Tariff, private_rates_to_public_rates
from ..utils.datetime import local_day_bounds

from ..intelligent import adjust_intelligent_rates, is_intelligent_product
from ..coordinators.intelligent_dispatches import IntelligentDispatchesCoordinatorResult
from . import BaseCoordinatorResult, get_electricity_meter_tariff, get_gas_meter_tariff, register_refresh_coordinator
from ..utils.rate_information import get_min_max_average_rates
from ..octoplus import get_octoplus_historic_consumption_dates, is_octoplus_weekend, OctoplusSessionConsumptionDate

_LOGGER = logging.getLogger(__name__)
_HALF_HOUR = timedelta(minutes=30)
_RECENT_CONSUMPTION_PAGE_SIZE = 100

def __get_interval_end(item):
    return (item["end"].timestamp(), item["end"].fold)

def __sort_consumption(consumption_data):
  sorted = consumption_data.copy()
  sorted.sort(key=__get_interval_end)
  return sorted

class PreviousConsumptionCoordinatorResult(BaseCoordinatorResult):
  consumption: list
  rates: list
  unadjusted_rates: list | None
  standing_charge: float | None
  historic_weekday_consumption: list
  historic_weekend_consumption: list
  latest_consumption_timestamp: datetime | None

  def __init__(self,
               last_evaluated: datetime,
               request_attempts: int,
               consumption: list,
               rates: list,
               standing_charge,
               historic_weekday_consumption: list = None,
               historic_weekend_consumption: list = None,
               latest_consumption_timestamp: datetime | None = None,
               last_error: Exception | None = None,
               *,
               unadjusted_rates: list | None = None):
    super().__init__(last_evaluated, request_attempts, REFRESH_RATE_IN_MINUTES_PREVIOUS_CONSUMPTION, None, last_error)
    self.consumption = consumption
    self.rates = rates
    self.unadjusted_rates = unadjusted_rates if unadjusted_rates is not None else rates
    self.standing_charge = standing_charge
    self.historic_weekday_consumption = historic_weekday_consumption
    self.historic_weekend_consumption = historic_weekend_consumption
    self.latest_consumption_timestamp = latest_consumption_timestamp

def contains_consumption(consumptions: list, current_consumption):
  target_start = as_utc(current_consumption["start"])
  for consumption in consumptions:
    if as_utc(consumption["start"]) == target_start:
      return True
  
  return False

def extract_missing_consumption_periods(target_consumption_dates: list[OctoplusSessionConsumptionDate], consumptions: list):
  slots = {
    start for consumption in consumptions
    if (start := as_utc(consumption["start"])) + _HALF_HOUR == as_utc(consumption["end"])
  }
  new_target_consumption_dates = []
  for consumption_date in target_consumption_dates:
    start = as_utc(consumption_date.start)
    end = as_utc(consumption_date.end)
    expected_slots = (end - start) // _HALF_HOUR
    if any(start + offset * _HALF_HOUR not in slots for offset in range(expected_slots)):
      new_target_consumption_dates.append(consumption_date)

  return new_target_consumption_dates

async def async_get_missing_consumption(
    client: OctopusEnergyApiClient,
    identifier: str,
    serial_number: str,
    consumptions: list,
    consumption_dates: list[OctoplusSessionConsumptionDate]
  ):
  try:
    requests = []
    for consumption_date in consumption_dates:
      _LOGGER.debug(f"Retrieving historic consumption for '{identifier}/{serial_number}' between {consumption_date.start} and {consumption_date.end}")
      requests.append(client.async_get_electricity_consumption(identifier,
                                                               serial_number,
                                                               consumption_date.start,
                                                               consumption_date.end))
    consumption_data_responses = await asyncio.gather(*requests, return_exceptions=True)
    for response in consumption_data_responses:
      if isinstance(response, ApiException):
        _LOGGER.debug("Preserving cached historic consumption after an Octopus Energy API error")
        continue
      if isinstance(response, BaseException):
        raise response
      for response_consumption in response or []:
        if contains_consumption(consumptions, response_consumption) == False:
          consumptions.append(response_consumption)

    return consumptions
  except Exception as e:
    if isinstance(e, ApiException) == False:
      _LOGGER.error(e)
      raise
    return consumptions

def remove_old_consumptions(consumptions: list, earliest_datetime: datetime):
  new_rates = []
  if consumptions is not None:
    for consumption in consumptions:
      if (consumption["start"] >= earliest_datetime):
        new_rates.append(consumption)

  return new_rates

async def async_enhance_with_historic_consumption(
    current: datetime,
    client: OctopusEnergyApiClient,
    data: PreviousConsumptionCoordinatorResult,
    previous_data: PreviousConsumptionCoordinatorResult | None,
    identifier: str,
    serial_number: str,
    async_load_historic_consumptions: Callable[[str, str, bool], Awaitable[list]],
    async_save_historic_consumptions: Callable[[str, str, bool, list], Awaitable[None]]
  ):
  """Fetch the historic rates"""

  if data.consumption is None or (previous_data is not None and previous_data.last_evaluated == data.last_evaluated):
    return data

  # Determine what our existing historic rates are
  historic_weekday_consumptions = previous_data.historic_weekday_consumption if previous_data is not None else None
  if historic_weekday_consumptions is None:
    historic_weekday_consumptions = await async_load_historic_consumptions(identifier, serial_number, True)
  historic_weekday_consumptions = list(historic_weekday_consumptions or [])

  previous_weekday_earliest_start = historic_weekday_consumptions[0]["start"] if historic_weekday_consumptions is not None and len(historic_weekday_consumptions) > 0 else None
  previous_weekday_latest_end = historic_weekday_consumptions[-1]["end"] if historic_weekday_consumptions is not None and len(historic_weekday_consumptions) > 0 else None

  historic_weekend_consumptions = previous_data.historic_weekend_consumption if previous_data is not None else None
  if historic_weekend_consumptions is None:
    historic_weekend_consumptions = await async_load_historic_consumptions(identifier, serial_number, False)
  historic_weekend_consumptions = list(historic_weekend_consumptions or [])

  previous_weekend_earliest_start = historic_weekend_consumptions[0]["start"] if historic_weekend_consumptions is not None and len(historic_weekend_consumptions) > 0 else None
  previous_weekend_latest_end = historic_weekend_consumptions[-1]["end"] if historic_weekend_consumptions is not None and len(historic_weekend_consumptions) > 0 else None

  # Add our new consumptions if they don't already exist and we have a full day of data
  for consumption in data.consumption:
    is_weekend = is_octoplus_weekend(consumption["start"])
    if is_weekend and contains_consumption(historic_weekend_consumptions, consumption) == False:
      historic_weekend_consumptions.append(consumption)
    elif is_weekend == False and contains_consumption(historic_weekday_consumptions, consumption) == False:
      historic_weekday_consumptions.append(consumption)

  # Fetch rates that might be missing
  weekday_periods = get_octoplus_historic_consumption_dates(current, 15, weekend=False)
  earliest_weekday_start = weekday_periods[-1].start
  missing_weekday_consumptions = extract_missing_consumption_periods(weekday_periods, historic_weekday_consumptions)

  weekend_periods = get_octoplus_historic_consumption_dates(current, 8, weekend=True)
  earliest_weekend_start = weekend_periods[-1].start
  missing_weekend_consumptions = extract_missing_consumption_periods(weekend_periods, historic_weekend_consumptions)

  historic_weekday_consumptions = await async_get_missing_consumption(client, identifier, serial_number, historic_weekday_consumptions, missing_weekday_consumptions)
  historic_weekend_consumptions = await async_get_missing_consumption(client, identifier, serial_number, historic_weekend_consumptions, missing_weekend_consumptions)

  historic_weekday_consumptions = remove_old_consumptions(historic_weekday_consumptions, earliest_weekday_start)
  historic_weekend_consumptions = remove_old_consumptions(historic_weekend_consumptions, earliest_weekend_start)

  historic_weekday_consumptions.sort(key=lambda x: (x["start"].timestamp(), x["start"].fold))
  historic_weekend_consumptions.sort(key=lambda x: (x["start"].timestamp(), x["start"].fold))

  current_weekday_earliest_start = historic_weekday_consumptions[0]["start"] if historic_weekday_consumptions is not None and len(historic_weekday_consumptions) > 0 else None
  current_weekday_latest_end = historic_weekday_consumptions[-1]["end"] if historic_weekday_consumptions is not None and len(historic_weekday_consumptions) > 0 else None

  current_weekend_earliest_start = historic_weekend_consumptions[0]["start"] if historic_weekend_consumptions is not None and len(historic_weekend_consumptions) > 0 else None
  current_weekend_latest_end = historic_weekend_consumptions[-1]["end"] if historic_weekend_consumptions is not None and len(historic_weekend_consumptions) > 0 else None

  if current_weekday_earliest_start != previous_weekday_earliest_start or current_weekday_latest_end != previous_weekday_latest_end or len(missing_weekday_consumptions) > 0:
    _LOGGER.debug(f"Saving historic weekday consumption data: current_weekday_earliest_start: {current_weekday_earliest_start}; previous_weekday_earliest_start: {previous_weekday_earliest_start}; current_weekday_latest_end: {current_weekday_latest_end}; previous_weekday_latest_end: {previous_weekday_latest_end}; missing_weekday_consumptions: {len(missing_weekday_consumptions)}")
    await async_save_historic_consumptions(identifier, serial_number, True, historic_weekday_consumptions)

  if current_weekend_earliest_start != previous_weekend_earliest_start or current_weekend_latest_end != previous_weekend_latest_end or len(missing_weekend_consumptions) > 0:
    _LOGGER.debug(f"Saving historic weekend consumption data: current_weekend_earliest_start: {current_weekend_earliest_start}; previous_weekend_earliest_start: {previous_weekend_earliest_start}; current_weekend_latest_end: {current_weekend_latest_end}; previous_weekend_latest_end: {previous_weekend_latest_end}; missing_weekend_consumptions: {len(missing_weekend_consumptions)}")
    await async_save_historic_consumptions(identifier, serial_number, False, historic_weekend_consumptions)

  return PreviousConsumptionCoordinatorResult(
    data.last_evaluated,
    data.request_attempts,
    data.consumption,
    data.rates,
    data.standing_charge,
    historic_weekday_consumptions,
    historic_weekend_consumptions,
    data.latest_consumption_timestamp,
    unadjusted_rates=data.unadjusted_rates,
  )

def get_latest_day(consumption_data: list | None):
  intervals_by_day = {}
  for consumption in consumption_data or []:
    start = as_utc(consumption["start"])
    if start + _HALF_HOUR == as_utc(consumption["end"]):
      day_start, _ = local_day_bounds(start)
      intervals_by_day.setdefault(day_start, {})[start] = consumption

  for day_start in sorted(intervals_by_day, reverse=True):
    _, day_end = local_day_bounds(day_start)
    intervals = intervals_by_day[day_start]
    expected_starts = [day_start + offset * _HALF_HOUR for offset in range((day_end - day_start) // _HALF_HOUR)]
    if all(start in intervals for start in expected_starts):
      _LOGGER.debug("Latest complete consumption day ends at %s", day_end)
      return [intervals[start] for start in expected_starts]
  return None

async def _fetch_optional_standing_charge(fetch_standing_charge):
  try:
    return await fetch_standing_charge
  except ApiException:
    _LOGGER.debug("Standing charge unavailable for the previous consumption period")
    return None

async def async_fetch_consumption_and_rates(
  previous_data: PreviousConsumptionCoordinatorResult | None,
  current: datetime,
  account_info,
  client: OctopusEnergyApiClient,
  identifier: str,
  serial_number: str,
  is_electricity: bool,
  is_smart_meter: bool,
  fire_event: Callable[[str, "dict[str, Any]"], None],
  dispatches_results: dict[str, IntelligentDispatchesCoordinatorResult] = None,
  tariff_override: Tariff = None,
  intelligent_rate_mode: str = CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES,
  *,
  is_export: bool = False,

):
  """Fetch the previous consumption and rates"""

  if (account_info is None):
    return previous_data

  _LOGGER.debug(f"{'electricity' if is_electricity else 'gas'} {identifier}/{serial_number}: next_refresh: {previous_data.next_refresh if previous_data is not None else None}; ")
  if (previous_data == None or 
      current >= previous_data.next_refresh):
    rate_data = None
    unadjusted_rates = None
    standing_charge = None
    latest_consumption_timestamp = previous_data.latest_consumption_timestamp if previous_data is not None else None
    
    try:
      if (is_electricity == True):
        captured_consumption_data = await client.async_get_electricity_consumption(identifier, serial_number, page_size=_RECENT_CONSUMPTION_PAGE_SIZE)
        latest_consumption_timestamp = captured_consumption_data[-1]["end"] if captured_consumption_data is not None and len(captured_consumption_data) > 0 else latest_consumption_timestamp
        consumption_data = get_latest_day(captured_consumption_data)

        if consumption_data is not None:
          period_from = consumption_data[0]["start"]
          period_to = consumption_data[-1]["end"]

          tariff = get_electricity_meter_tariff(period_from, account_info, identifier, serial_number) if tariff_override is None else tariff_override
          if tariff is None:
            _LOGGER.error("Could not determine the electricity tariff for previous consumption")
            return previous_data

          # We'll calculate the wrong value if we don't have our intelligent dispatches
          if not is_export and is_intelligent_product(tariff.product):
            missing_dispatches = False
            if dispatches_results is None:
              missing_dispatches = True
            else:
              for item in dispatches_results.values():
                if item is None or item.dispatches is None:
                  missing_dispatches = True
                  break

            if missing_dispatches:
              _LOGGER.debug("Dispatches not available for intelligent tariff. Using existing rate information")
              return previous_data
          
          if (previous_data is not None and 
              previous_data.unadjusted_rates and
              previous_data.unadjusted_rates[0]["start"] == period_from and previous_data.unadjusted_rates[-1]["end"] == period_to):
            rate_data = previous_data.unadjusted_rates
            if previous_data.standing_charge is not None:
              standing_charge = {"value_inc_vat": previous_data.standing_charge}
            else:
              standing_charge = await _fetch_optional_standing_charge(
                client.async_get_electricity_standing_charge(tariff.product, tariff.code, period_from, period_to)
              )
          else:
            rate_data, standing_charge = await asyncio.gather(
              client.async_get_electricity_rates(tariff.product, tariff.code, is_smart_meter, period_from, period_to),
              _fetch_optional_standing_charge(client.async_get_electricity_standing_charge(tariff.product, tariff.code, period_from, period_to))
            )

          unadjusted_rates = rate_data
          if not is_export and dispatches_results is not None and rate_data is not None:
            for key, item in dispatches_results.items():
              if item is not None and item.dispatches is not None:
                rate_data = adjust_intelligent_rates(rate_data,
                                                    item.dispatches.planned,
                                                    item.dispatches.started,
                                                    item.dispatches.started_actual,
                                                    intelligent_rate_mode,
                                                    enforce_cap=True)
            
                _LOGGER.debug(f"Rates adjusted: {rate_data}; device id: {key} dispatches: {item.dispatches.to_dict()}")
        else:
          _LOGGER.debug(f"No previous consumption data retrieved for electricity {identifier}/{serial_number} - start: {captured_consumption_data[0]["start"] if captured_consumption_data is not None and len(captured_consumption_data) > 0 else ''}; end: {captured_consumption_data[-1]["end"] if captured_consumption_data is not None and len(captured_consumption_data) > 0 else ''}; total: {len(captured_consumption_data) if captured_consumption_data is not None else 0}")
      else:
        captured_consumption_data = await client.async_get_gas_consumption(identifier, serial_number, page_size=_RECENT_CONSUMPTION_PAGE_SIZE)
        latest_consumption_timestamp = captured_consumption_data[-1]["end"] if captured_consumption_data is not None and len(captured_consumption_data) > 0 else latest_consumption_timestamp
        consumption_data = get_latest_day(captured_consumption_data)

        if consumption_data is not None:
          period_from = consumption_data[0]["start"]
          period_to = consumption_data[-1]["end"]

          tariff = get_gas_meter_tariff(period_from, account_info, identifier, serial_number) if tariff_override is None else tariff_override
          if tariff is None:
            _LOGGER.error("Could not determine the gas tariff for previous consumption")
            return previous_data
          
          if (previous_data is not None and 
              previous_data.rates is not None and 
              len(previous_data.rates) > 0 and 
              previous_data.rates[0]["start"] == period_from and previous_data.rates[-1]["end"] == period_to):
            _LOGGER.info('Previous rates are for our target consumption, so using previously retrieved rates and standing charges')
            rate_data = previous_data.rates
            if previous_data.standing_charge is not None:
              standing_charge = {"value_inc_vat": previous_data.standing_charge}
            else:
              standing_charge = await _fetch_optional_standing_charge(
                client.async_get_gas_standing_charge(tariff.product, tariff.code, period_from, period_to)
              )
          else:
            rate_data, standing_charge = await asyncio.gather(
              client.async_get_gas_rates(tariff.product, tariff.code, period_from, period_to),
              _fetch_optional_standing_charge(client.async_get_gas_standing_charge(tariff.product, tariff.code, period_from, period_to))
            )
        else:
          _LOGGER.debug(f"No previous consumption data retrieved for gas {identifier}/{serial_number} - start: {captured_consumption_data[0]["start"] if captured_consumption_data is not None and len(captured_consumption_data) > 0 else ''}; end: {captured_consumption_data[-1]["end"] if captured_consumption_data is not None and len(captured_consumption_data) > 0 else ''}; total: {len(captured_consumption_data) if captured_consumption_data is not None else 0}")
      
      _LOGGER.debug(f"{'electricity' if is_electricity else 'gas'} {identifier}/{serial_number}: consumption_data: {len(consumption_data) if consumption_data is not None else None}; rate_data: {len(rate_data) if rate_data is not None else None}; standing_charge: {standing_charge}")
      if consumption_data and rate_data:
        _LOGGER.debug(f"Discovered previous consumption data for {'electricity' if is_electricity else 'gas'} {identifier}/{serial_number}")
        consumption_data = __sort_consumption(consumption_data)

        public_rates = private_rates_to_public_rates(rate_data)
        min_max_average_rates = get_min_max_average_rates(public_rates)

        if (is_electricity == True):
          fire_event(EVENT_ELECTRICITY_PREVIOUS_CONSUMPTION_RATES, { "mpan": identifier, "serial_number": serial_number, "tariff_code": tariff.code, "rates": public_rates, "min_rate": min_max_average_rates["min"], "max_rate": min_max_average_rates["max"], "average_rate": min_max_average_rates["average"] })
        else:
          fire_event(EVENT_GAS_PREVIOUS_CONSUMPTION_RATES, { "mprn": identifier, "serial_number": serial_number, "tariff_code": tariff.code, "rates": public_rates, "min_rate": min_max_average_rates["min"], "max_rate": min_max_average_rates["max"], "average_rate": min_max_average_rates["average"] })

        _LOGGER.debug(f"Fired event for {'electricity' if is_electricity else 'gas'} {identifier}/{serial_number}")

        return PreviousConsumptionCoordinatorResult(
          current,
          1,
          consumption_data,
          rate_data,
          standing_charge["value_inc_vat"] if standing_charge is not None else None,
          None,
          None,
          latest_consumption_timestamp,
          unadjusted_rates=unadjusted_rates,
        )
    
      
      return PreviousConsumptionCoordinatorResult(
        current,
        1,
        previous_data.consumption if previous_data is not None else None,
        previous_data.rates if previous_data is not None else None,
        previous_data.standing_charge if previous_data is not None else None,
        previous_data.historic_weekday_consumption if previous_data is not None else None,
        previous_data.historic_weekend_consumption if previous_data is not None else None,
        latest_consumption_timestamp,
        unadjusted_rates=previous_data.unadjusted_rates if previous_data is not None else None,
      )
    except Exception as e:
      if isinstance(e, ApiException) == False:
        raise
      
      result = None
      if previous_data is not None:
        result =  PreviousConsumptionCoordinatorResult(
          previous_data.last_evaluated,
          previous_data.request_attempts + 1,
          previous_data.consumption,
          previous_data.rates,
          previous_data.standing_charge,
          previous_data.historic_weekday_consumption,
          previous_data.historic_weekend_consumption,
          latest_consumption_timestamp,
          last_error=e,
          unadjusted_rates=previous_data.unadjusted_rates,
        )

        if (result.request_attempts == 2):
          _LOGGER.warning("Failed to retrieve previous %s consumption. Using cached data. See the diagnostics sensor. (%s)",
                          "electricity" if is_electricity else "gas", type(e).__name__)
      else:
        result = PreviousConsumptionCoordinatorResult(
          # We want to force into our fallback mode
          current - timedelta(minutes=REFRESH_RATE_IN_MINUTES_PREVIOUS_CONSUMPTION),
          2,
          None,
          None,
          None,
          None,
          None,
          latest_consumption_timestamp,
          last_error=e
        )
        _LOGGER.warning("Failed to retrieve previous %s consumption. See the diagnostics sensor. (%s)",
                        "electricity" if is_electricity else "gas", type(e).__name__)

      return result

  return previous_data 

async def async_create_previous_consumption_and_rates_coordinator(
    hass,
    account_id: str,
    client: OctopusEnergyApiClient,
    identifier: str,
    serial_number: str,
    is_electricity: bool,
    is_smart_meter: bool,
    intelligent_rate_mode: str,
    tariff_override: Tariff = None,
    *,
    is_export: bool = False):
  """Create reading coordinator"""
  previous_consumption_data_key = f'{identifier}_{serial_number}_previous_consumption_and_rates'

  async def async_load_historic_consumption(identifier: str, serial_number: str, is_weekday: bool):
    weekend_weekday_suffix = "weekday" if is_weekday else "weekend"
    store = storage.Store(hass, "1", f"octopus_energy.{identifier}_{serial_number}_{weekend_weekday_suffix}_consumption")

    try:
      data = await store.async_load()
      consumption = []
      if data is not None:
        _LOGGER.debug(f"Loaded historic consumption for {identifier}/{serial_number} ({weekend_weekday_suffix}) - {len(data)}")
        for item in data:
          consumption.append({
            "start": datetime.fromisoformat(item["start"]),
            "end": datetime.fromisoformat(item["end"]),
            "consumption": float(item["consumption"])
          })

      return consumption
    except:
      return []
    
  async def async_save_historic_consumption(identifier: str, serial_number: str, is_weekday: bool, consumption: list):
    weekend_weekday_suffix = "weekday" if is_weekday else "weekend"
    store = storage.Store(hass, "1", f"octopus_energy.{identifier}_{serial_number}_{weekend_weekday_suffix}_consumption")
    await store.async_save(consumption)
    _LOGGER.debug(f"Saved historic rates for {identifier}/{serial_number} ({weekend_weekday_suffix})")

  async def async_update_data():
    """Fetch data from API endpoint."""
    account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT] if DATA_ACCOUNT in hass.data[DOMAIN][account_id] else None
    account_info = account_result.account if account_result is not None else None
    dispatches: dict[str, IntelligentDispatchesCoordinatorResult] = hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES] if DATA_INTELLIGENT_DISPATCHES in hass.data[DOMAIN][account_id] else None
    previous_data = hass.data[DOMAIN][account_id][previous_consumption_data_key] if previous_consumption_data_key in hass.data[DOMAIN][account_id] else None
    current = utcnow()

    result = await async_fetch_consumption_and_rates(
      previous_data,
      current,
      account_info,
      client,
      identifier,
      serial_number,
      is_electricity,
      is_smart_meter,
      hass.bus.async_fire,
      dispatches,
      tariff_override,
      intelligent_rate_mode,
      is_export=is_export,
    )

    if (result is not None):
      hass.data[DOMAIN][account_id][previous_consumption_data_key] = result

      if is_electricity:
        # We'll build up historic rate information needed by saving sessions, free electricity, etc at the same time to try
        # and reduce load on the OE APIs. We need to store this locally in 30 minute increments due to the calculations, so
        # statistical data isn't good enough
        hass.data[DOMAIN][account_id][previous_consumption_data_key] = await async_enhance_with_historic_consumption(
          current,
          client,
          result,
          previous_data,
          identifier,
          serial_number,
          async_load_historic_consumption,
          async_save_historic_consumption
        )

    if previous_consumption_data_key in hass.data[DOMAIN][account_id]:
      return hass.data[DOMAIN][account_id][previous_consumption_data_key] 
    else:
      return None

  coordinator = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name=previous_consumption_data_key,
    update_method=async_update_data,
    # Because of how we're using the data, we'll update every minute, but we will only actually retrieve
    # data every 30 minutes
    update_interval=timedelta(seconds=COORDINATOR_REFRESH_IN_SECONDS),
    always_update=True
  )

  hass.data[DOMAIN][account_id][DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY.format(identifier, serial_number)] = coordinator

  register_refresh_coordinator(hass, account_id, "previous_consumption", coordinator, 4)
  return coordinator
