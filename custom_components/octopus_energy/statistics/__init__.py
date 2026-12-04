import logging
from datetime import datetime, timedelta, timezone
from itertools import groupby

from homeassistant.core import HomeAssistant
from homeassistant.util.dt import as_utc
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData
from homeassistant.components.recorder.statistics import (
    statistics_during_period
)

from ..const import DOMAIN
from ..utils import get_active_tariff
from ..utils.conversions import consumption_cost_in_pence

_LOGGER = logging.getLogger(__name__)

def build_consumption_statistics(current: datetime, consumptions, rates, consumption_key: str, latest_total_sum: float, target_rate = None):
  return _build_hourly_statistics(consumptions, rates, consumption_key, latest_total_sum, target_rate, include_cost=False)


def build_cost_statistics(current: datetime, consumptions, rates, consumption_key: str, latest_total_sum: float, target_rate = None):
  return _build_hourly_statistics(consumptions, rates, consumption_key, latest_total_sum, target_rate, include_cost=True)


def _build_hourly_statistics(consumptions, rates, consumption_key, running_sum, target_rate, *, include_cost):
  if not consumptions:
    return []

  rate_by_interval = {}
  for rate in rates:
    rate_by_interval.setdefault((as_utc(rate["start"]), as_utc(rate["end"])), rate["value_inc_vat"])

  def hour_start(consumption):
    return as_utc(consumption["start"]).replace(minute=0, second=0, microsecond=0)

  sorted_consumptions = sorted(consumptions, key=lambda item: as_utc(item["start"]))
  last_reset = hour_start(sorted_consumptions[0])
  state = 0
  statistics = []
  for hour, intervals in groupby(sorted_consumptions, key=hour_start):
    for consumption in intervals:
      interval = (as_utc(consumption["start"]), as_utc(consumption["end"]))
      if interval not in rate_by_interval:
        raise Exception(f"Failed to find rate for consumption between {interval[0]} and {interval[1]}")
      rate = rate_by_interval[interval]
      if target_rate is None or target_rate == rate:
        amount = consumption[consumption_key]
        if include_cost:
          # Keep the fractional penny until all intervals have been summed.
          amount = consumption_cost_in_pence(amount, rate) / 100
        running_sum += amount
        state += amount

    statistics.append(StatisticData(start=hour, last_reset=last_reset, sum=running_sum, state=state))

  return statistics


async def async_get_last_sum(hass: HomeAssistant, latest_date: datetime, statistic_id: str) -> float:
  recorder = get_instance(hass)
  for start in (latest_date - timedelta(days=7), datetime(1970, 1, 1, tzinfo=timezone.utc)):
    rows = await recorder.async_add_executor_job(
      statistics_during_period, hass, start, latest_date, {statistic_id}, "hour", None, {"sum"}
    )
    for row in reversed(rows.get(statistic_id, [])):
      if row["sum"] is not None:
        return row["sum"]
  return 0


def get_statistic_ids_to_remove(now, account_info):
  external_statistic_ids_to_remove = []

  if (account_info is None):
    return external_statistic_ids_to_remove

  if len(account_info["electricity_meter_points"]) > 0:
    for point in account_info["electricity_meter_points"]:
      # We only care about points that have active agreements
      electricity_tariff = get_active_tariff(now, point["agreements"])
      if electricity_tariff is None:
        for meter in point["meters"]:
          external_statistic_ids_to_remove.append(f"{DOMAIN}:electricity_{meter['serial_number']}_{point['mpan']}{'_export' if meter['is_export'] == True else ''}_previous_accumulative_consumption")
          external_statistic_ids_to_remove.append(f"{DOMAIN}:electricity_{meter['serial_number']}_{point['mpan']}{'_export' if meter['is_export'] == True else ''}_previous_accumulative_cost")
          external_statistic_ids_to_remove.append(f"{DOMAIN}:electricity_{meter['serial_number']}_{point['mpan']}_previous_accumulative_cost")
          _LOGGER.info(f'Skipping electricity meter due to no active agreement; mpan: {point["mpan"]}; serial number: {meter["serial_number"]}')
  else:
    _LOGGER.info('No electricity meters available')

  if len(account_info["gas_meter_points"]) > 0:
    for point in account_info["gas_meter_points"]:
      # We only care about points that have active agreements
      gas_tariff = get_active_tariff(now, point["agreements"])
      if gas_tariff is None:
        for meter in point["meters"]:
          external_statistic_ids_to_remove.append(f"{DOMAIN}:gas_{meter['serial_number']}_{point['mprn']}_previous_accumulative_consumption")
          external_statistic_ids_to_remove.append(f"{DOMAIN}:gas_{meter['serial_number']}_{point['mprn']}_previous_accumulative_cost")
          _LOGGER.info(f'Skipping gas meter due to no active agreement; mprn: {point["mprn"]}; serial number: {meter["serial_number"]}')
  else:
    _LOGGER.info('No gas meters available')

  return external_statistic_ids_to_remove