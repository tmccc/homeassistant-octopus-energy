from datetime import datetime, timedelta, timezone

from ..api_client.scratchcard import OctoplusScratchcardResponse
from ..api_client.octoplus_session import BaseOctoplusSession
from ..api_client.saving_sessions import SavingSession

from ..utils.datetime import OCTOPUS_TIMEZONE

def combine_events(sorted_events: list[BaseOctoplusSession]) -> list[BaseOctoplusSession]:
  if not sorted_events:
    return []

  combined_events = [sorted_events[0]]
  for event in sorted_events[1:]:
    last_event = combined_events[-1]
    if event.start <= last_event.end:
      last_event.end = max(last_event.end, event.end)
      last_event.duration_in_minutes = (last_event.end - last_event.start).total_seconds() / 60
    else:
      combined_events.append(event)

  return combined_events

def current_octoplus_sessions_event(current_date: datetime, events: list[BaseOctoplusSession]) -> BaseOctoplusSession | None:
  if events is None:
    return None

  sorted_events = combine_events(sorted(events, key=lambda event: event.start))

  current_event = None
  for event in sorted_events:
    if event.start <= current_date and event.end >= current_date:
      current_event = event
      break

  if current_event is None:
    return None

  return current_event

def get_next_octoplus_sessions_event(current_date: datetime, events: list[BaseOctoplusSession]) -> BaseOctoplusSession | None:
  if events is None:
    return None

  sorted_events = combine_events(sorted(events, key=lambda event: event.start))

  next_event = None
  for event in sorted_events:
    if event.start > current_date:
      next_event = event
      break

  if next_event is None:
    return None

  return next_event

class OctoplusSessionConsumptionDate:
  start: datetime
  end: datetime

  def __init__(self, start: datetime, end: datetime):
    self.start = start
    self.end = end

def is_new_octoplus_session_date_valid(saving_session_start: datetime, previous_octoplus_sessions: list[SavingSession]):
  local_midnight = saving_session_start.astimezone(OCTOPUS_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
  start_of_day = local_midnight.astimezone(timezone.utc)
  end_of_day = (local_midnight + timedelta(days=1)).astimezone(timezone.utc)
  for saving_session in previous_octoplus_sessions:
    if start_of_day <= saving_session.start.astimezone(timezone.utc) < end_of_day:
      return False
  
  return True

def get_filtered_consumptions(consumptions: list, target_consumption_dates: list[OctoplusSessionConsumptionDate]):

  filtered_consumptions = []
  if target_consumption_dates is not None and consumptions is not None:
    for target_consumption_date in target_consumption_dates:
      for consumption in consumptions:
        if consumption["start"] >= target_consumption_date.start and consumption["start"] <= target_consumption_date.end and consumption["end"] >= target_consumption_date.start and consumption["end"] <= target_consumption_date.end:
          filtered_consumptions.append(consumption)
  
  return filtered_consumptions

def is_octoplus_weekend(timestamp: datetime) -> bool:
  return timestamp.astimezone(OCTOPUS_TIMEZONE).weekday() >= 5


def get_target_consumption_days(saving_session: datetime):
  return 4 if is_octoplus_weekend(saving_session) else 10


def _get_lookback_periods(start: datetime, count: int, weekend: bool, duration: timedelta | None,
                          previous_sessions: list[BaseOctoplusSession]) -> list[OctoplusSessionConsumptionDate]:
  dates = []
  local_start = start.astimezone(OCTOPUS_TIMEZONE)
  while len(dates) < count:
    local_start -= timedelta(days=1)
    if is_octoplus_weekend(local_start) != weekend or not is_new_octoplus_session_date_valid(local_start, previous_sessions):
      continue

    start_utc = local_start.astimezone(timezone.utc)
    # Historical imports cover local calendar days. Event samples cover the event's elapsed duration.
    end_utc = (local_start + timedelta(days=1)).astimezone(timezone.utc) if duration is None else start_utc + duration
    dates.append(OctoplusSessionConsumptionDate(start_utc, end_utc))

  return dates


def get_octoplus_historic_consumption_dates(current: datetime, count: int, *, weekend: bool):
  midnight = current.astimezone(OCTOPUS_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
  return _get_lookback_periods(midnight, count, weekend, None, [])


def get_octoplus_session_consumption_dates(saving_session: BaseOctoplusSession, previous_saving_sessions: list[BaseOctoplusSession]) -> list[OctoplusSessionConsumptionDate]:
  duration = saving_session.end.astimezone(timezone.utc) - saving_session.start.astimezone(timezone.utc)
  return _get_lookback_periods(
    saving_session.start, get_target_consumption_days(saving_session.start),
    is_octoplus_weekend(saving_session.start), duration, previous_saving_sessions
  )

class OctoplusSessionBaseline:
  start: datetime
  end: datetime
  baseline: float
  consumption_items: list
  is_incomplete_calculation: bool

  def __init__(self, start: datetime, end: datetime, baseline: float, consumption_items: list, is_incomplete_calculation: bool):
    self.start = start
    self.end = end
    self.baseline = baseline
    self.consumption_items = consumption_items
    self.is_incomplete_calculation = is_incomplete_calculation

class OctoplusSessionBaselinesResult:
  current_target: OctoplusSessionBaseline
  total_baseline: float
  baselines: list[OctoplusSessionBaseline]

  def __init__(self, current_target: OctoplusSessionBaseline, total_baseline: float, baselines: list[OctoplusSessionBaseline]):
    self.current_target = current_target
    self.total_baseline = total_baseline
    self.baselines = baselines

def get_octoplus_session_thirty_minute_periods(saving_session: BaseOctoplusSession):
  periods = []
  current = saving_session.start.astimezone(timezone.utc)
  end = saving_session.end.astimezone(timezone.utc)
  while current < end:
    periods.append({ "start": current, "end": current + timedelta(minutes=30)})
    current += timedelta(minutes=30)

  return periods

def get_octoplus_session_target(
  current: datetime, octoplus_session: BaseOctoplusSession | None, consumption_data: list | None,
  consumption_dates: list[OctoplusSessionConsumptionDate],
) -> OctoplusSessionBaselinesResult | None:
  if octoplus_session is None:
    return None
  
  current = current.astimezone(timezone.utc)
  if current > octoplus_session.end.astimezone(timezone.utc):
    return None

  # Split our saving session into thirty minute periods and work out which period we're within
  octoplus_session_periods = get_octoplus_session_thirty_minute_periods(octoplus_session)
  current_octoplus_session_period_index = 0
  if not octoplus_session_periods:
    return None
  session_start = octoplus_session_periods[0]["start"]
  if current > session_start:
    for index in range(len(octoplus_session_periods)):
      if current >= octoplus_session_periods[index]["start"] and current <= octoplus_session_periods[index]["end"]:
        current_octoplus_session_period_index = index
        break

  target_consumption_days = get_target_consumption_days(octoplus_session.start)

  readings_by_start = {}
  for item in consumption_data or []:
    readings_by_start.setdefault(item["start"].astimezone(timezone.utc), item)

  # Match by elapsed time from each historical window's London start, preserving UTC's distinct
  # intervals even when a clock change shifts or repeats a local hour.
  targets: list[OctoplusSessionBaseline] = []
  for saving_session_period in octoplus_session_periods:
    offset = saving_session_period["start"] - session_start
    target_consumption_data = []
    for window in consumption_dates:
      item = readings_by_start.get(window.start.astimezone(timezone.utc) + offset)
      if item is not None and item["end"].astimezone(timezone.utc) <= window.end.astimezone(timezone.utc):
        target_consumption_data.append(item)

    targets.append(OctoplusSessionBaseline(saving_session_period["start"],
                                       saving_session_period["end"],
                                       sum(map(lambda item: item["consumption"], target_consumption_data)) / len(target_consumption_data) if len(target_consumption_data) != 0 else 0,
                                       target_consumption_data,
                                       len(target_consumption_data) != target_consumption_days))

  current_target = targets[current_octoplus_session_period_index]

  return OctoplusSessionBaselinesResult(current_target, sum(map(lambda target: target.baseline, targets)), targets)


def is_scratchcard_available(data: OctoplusScratchcardResponse | None) -> bool:
  return data is not None and data.has_active_session and not data.has_scratchcard
