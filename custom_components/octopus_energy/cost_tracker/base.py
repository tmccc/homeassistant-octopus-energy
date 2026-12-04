from datetime import datetime

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers.device import async_entity_id_to_device
from homeassistant.util.dt import as_local, as_utc, parse_datetime

from ..const import CONFIG_COST_TRACKER_MANUAL_RESET
from ..utils.conversions import round_pounds


def get_cost_tracker_unique_id(tracker_id: str, peak_type=None, period=None):
  base_name = f"octopus_energy_cost_tracker_{tracker_id}"
  if period is not None:
    base_name = f"{base_name}_{period}"
  return f"{base_name}_{peak_type}" if peak_type is not None else base_name


class BaseCostTracker:
  _period_start: datetime | None = None

  def __init__(self, hass, source_entity_id: str):

    self.device_entry = async_entity_id_to_device(
      hass,
      source_entity_id,
    )

  def _start_period(self, current: datetime, period_start: datetime, *data_keys: str, schedule_changed=False) -> bool:
    """Roll over the period independently of Recorder's published reset marker."""
    initializing = self._period_start is None
    if not initializing and as_utc(period_start) <= as_utc(self._period_start):
      return False
    self._period_start = period_start

    if initializing:
      now_utc = as_utc(current)
      start_utc = as_utc(period_start)
      marker = self._last_reset if isinstance(self._last_reset, datetime) else None
      if marker is not None and as_utc(marker) > now_utc:
        marker = None
      records = [record for key in data_keys for record in self._attributes.get(key, []) or []]
      configured_reset = schedule_changed and marker is not None and as_utc(marker) < start_utc
      if not configured_reset and any(start_utc <= start <= now_utc for start in map(_charge_start, records) if start is not None):
        # Older versions could carry a frozen Recorder marker while updating the data.
        # Changing it here would count the restored total as a new cycle.
        self._last_reset = marker or period_start
        return False
      if not records:
        if marker is not None and as_utc(marker) >= start_utc:
          self._last_reset = marker
          return False
        if marker is None and self._state is None:
          self._last_reset = period_start
          return False

    self._last_reset = period_start
    self._clear_period(*data_keys)
    return True

  def _clear_period(self, *data_keys: str) -> None:
    self._state = 0
    self._attributes["total_consumption"] = 0
    for key in data_keys:
      self._attributes[key] = []

  def _daily_cost_update(self, current: datetime, event):
    """Identify the day covered by a daily source update within our active period."""
    old_state, new_state = event.data.get("old_state"), event.data["new_state"]
    if new_state is None or new_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
      return None
    if "total_consumption" not in new_state.attributes:
      return None

    now_utc = as_utc(current)
    tracked = _dated_daily_charges(new_state, "tracked_charges", now_utc)
    untracked = _dated_daily_charges(new_state, "untracked_charges", now_utc)
    charges = tracked + untracked
    charge_day = max((day for day, _ in charges), default=None)
    if charge_day is None:
      # A normal midnight reset or blank first publication has no day's data.
      # An explicit reset of a populated daily tracker can clear today's row.
      if old_state is None or float(new_state.state) != 0 or float(new_state.attributes["total_consumption"]) != 0:
        return None
      charge_day = as_local(current).date()
      if _latest_charge_day(old_state, now_utc) != charge_day:
        return None

    if charge_day < self._period_start.date():
      return None
    if old_state is None and as_utc(self._last_reset) < as_utc(self._period_start):
      if any(as_local(start).date() == charge_day for record in self._attributes["accumulated_data"]
             if (start := _charge_start(record)) is not None):
        return None

    charge_date = as_local(current).replace(
      year=charge_day.year, month=charge_day.month, day=charge_day.day, hour=0, minute=0, second=0, microsecond=0,
    )
    if new_state.attributes.get(CONFIG_COST_TRACKER_MANUAL_RESET) or all(day == charge_day for day, _ in charges):
      return charge_date, float(new_state.state), float(new_state.attributes["total_consumption"])

    # An automatic tracker can retain older charges until its next boundary.
    # Those belong to their existing daily rows, not to the date being updated.
    cost = round_pounds(sum(_raw_cost(charge) for day, charge in tracked if day == charge_day))
    consumption = sum(charge["consumption"] for day, charge in charges if day == charge_day)
    return charge_date, cost, consumption


def _latest_charge_day(state, now_utc):
  return max((day for key in ("tracked_charges", "untracked_charges")
              for day, _ in _dated_daily_charges(state, key, now_utc)), default=None)


def _dated_daily_charges(state, key, now_utc):
  return [(as_local(start).date(), charge) for charge in state.attributes.get(key, []) or []
          if (start := _charge_start(charge)) is not None and start <= now_utc]


def _charge_start(charge):
  start = charge.get("start")
  if isinstance(start, str):
    try:
      start = parse_datetime(start)
    except ValueError:
      return None
  return as_utc(start) if isinstance(start, datetime) else None


def _raw_cost(charge):
  return charge.get("cost_raw", charge.get("cost", 0))
