from datetime import (datetime)
from homeassistant.util.dt import as_utc

from ..coordinators.current_consumption import CurrentConsumptionCoordinatorResult

def get_total_consumption(consumption: list | None):
  total_consumption = 0
  if consumption is not None:
    for item in consumption:
      total_consumption += item["consumption"]

  return total_consumption

def get_current_consumption_delta(current_datetime: datetime, current_total_consumption: float, previous_updated: datetime, previous_total_consumption: float):
  if (previous_total_consumption is None or previous_updated is None):
    return None
  
  if current_datetime.date() == previous_updated.astimezone(current_datetime.tzinfo).date():
    return (current_total_consumption - previous_total_consumption)
  
  return current_total_consumption

class CurrentConsumption:
  def __init__(self, state: float, total_consumption: float, last_evaluated: datetime, data_last_retrieved: datetime):
    self.state = state
    self.total_consumption = total_consumption
    self.last_evaluated = last_evaluated
    self.data_last_retrieved = data_last_retrieved

def calculate_current_consumption(
  current_date: datetime,
  consumption_result: CurrentConsumptionCoordinatorResult,
  current_state: float,
  last_update: datetime,
  last_total_consumption: float | None
):
  data_last_retrieved = consumption_result.last_retrieved if consumption_result is not None else None
  consumption_data = consumption_result.data if consumption_result is not None else None

  if consumption_data and data_last_retrieved is not None:
    if data_last_retrieved.astimezone(current_date.tzinfo).date() != current_date.date():
      midnight = current_date.replace(hour=0, minute=0, second=0, microsecond=0)
      return CurrentConsumption(0, 0, midnight, data_last_retrieved)

    if last_update is None or as_utc(data_last_retrieved) > as_utc(last_update):
      total_consumption = get_total_consumption(consumption_data)
      delta = get_current_consumption_delta(current_date, total_consumption, last_update, last_total_consumption)
      return CurrentConsumption(delta, total_consumption, current_date if delta is not None else last_update, data_last_retrieved)

  return CurrentConsumption(current_state, last_total_consumption, last_update, data_last_retrieved)
