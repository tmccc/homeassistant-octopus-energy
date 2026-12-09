"""Run an immediate refresh of the loaded Octopus account coordinators."""

from datetime import timedelta
import logging

from homeassistant.util.dt import utcnow

from .const import (
  DATA_ACCOUNT,
  DATA_FORCE_REFRESH_ALL,
  DATA_INTELLIGENT_DEVICES,
  DATA_OCTOPLUS_POINTS_ENTITY,
  DATA_REFRESH_COORDINATORS,
)

_MISSING = object()
_LOGGER = logging.getLogger(__name__)


async def async_refresh_all_account_data(account_data: dict) -> dict:
  """Refresh every registered source in dependency order, bypassing its timer.

  A coordinator's result owns the API schedule. Refreshing the coordinator alone
  can therefore return cached data. Move only its next due time temporarily;
  retain the result and its fallback data if the request fails.
  """
  previous_force = account_data.get(DATA_FORCE_REFRESH_ALL, _MISSING)
  account_data[DATA_FORCE_REFRESH_ALL] = True
  try:
    return await _async_refresh_registered_data(account_data)
  finally:
    if previous_force is _MISSING:
      account_data.pop(DATA_FORCE_REFRESH_ALL, None)
    else:
      account_data[DATA_FORCE_REFRESH_ALL] = previous_force


async def _async_refresh_registered_data(account_data: dict) -> dict:
  results = []
  latest_interval_end = None
  registered = sorted(account_data.get(DATA_REFRESH_COORDINATORS, ()), key=lambda item: item[0])

  for _, category, coordinator in registered:
    previous = coordinator.data
    if previous is None:
      previous = account_data.get(getattr(coordinator, "name", None))
    if previous is None and category == "account":
      previous = account_data.get(DATA_ACCOUNT)
    elif previous is None and category == "intelligent_devices":
      previous = account_data.get(DATA_INTELLIGENT_DEVICES)
    previous_due = getattr(previous, "next_refresh", None)
    if previous_due is not None:
      previous.next_refresh = utcnow() - timedelta(seconds=1)

    try:
      if category == "intelligent_dispatches":
        # The dispatch coordinator can be configured for manual-only updates.
        # Its public method also enforces Octopus's dispatch request limits.
        await coordinator.refresh_dispatches()
        update_succeeded = True
      else:
        await coordinator.async_refresh()
        update_succeeded = coordinator.last_update_success is not False
      current = coordinator.data
      if (category == "intelligent_dispatches" and current is not previous
          and getattr(current, "reused_recent_dispatches", False)):
        # A recent successful dispatch fetch already supplies current data.
        status = "unchanged"
      elif not update_succeeded or getattr(current, "last_error", None) is not None:
        status = "failed"
      elif current is None or current is previous:
        status = "unchanged"
      else:
        status = "refreshed"

      interval_end = getattr(current, "latest_consumption_timestamp", None)
      if interval_end is not None and (latest_interval_end is None or interval_end > latest_interval_end):
        latest_interval_end = interval_end
    except Exception as error:
      # An independent source should still be refreshed after this one fails.
      status = "failed"
      _LOGGER.warning("Manual refresh of %s failed (%s)", category, type(error).__name__)
    finally:
      if previous_due is not None:
        previous.next_refresh = previous_due

    results.append({"category": category, "status": status})

  points = account_data.get(DATA_OCTOPLUS_POINTS_ENTITY)
  if points is not None and getattr(points, "hass", None) is not None:
    previous_evaluated = points._last_evaluated
    try:
      await points.async_refresh_points()
      points.async_write_ha_state()
      status = "refreshed" if points._last_evaluated != previous_evaluated else "failed"
    except Exception as error:
      status = "failed"
      _LOGGER.warning("Manual refresh of Octoplus points failed (%s)", type(error).__name__)
    results.append({"category": "octoplus_points", "status": status})

  counts = {status: sum(item["status"] == status for item in results)
            for status in ("refreshed", "unchanged", "failed")}
  return {
    "checked_at": utcnow().isoformat(),
    "latest_interval_end": latest_interval_end.isoformat() if latest_interval_end is not None else None,
    "counts": counts,
    "results": results,
  }
