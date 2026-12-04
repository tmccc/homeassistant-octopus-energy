from datetime import datetime, timedelta, timezone
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.sensor import RestoreSensor
from homeassistant.util import dt

from custom_components.octopus_energy.const import (
  CONFIG_COST_TRACKER_MONTH_DAY_RESET,
  CONFIG_COST_TRACKER_WEEKDAY_RESET,
)
from custom_components.octopus_energy.cost_tracker import add_consumption, calculate_consumption_and_cost
from custom_components.octopus_energy.cost_tracker.cost_tracker_month import OctopusEnergyCostTrackerMonthSensor
from custom_components.octopus_energy.cost_tracker.cost_tracker_week import OctopusEnergyCostTrackerWeekSensor


LONDON = ZoneInfo("Europe/London")


@pytest.fixture(autouse=True)
def london_timezone(monkeypatch):
  monkeypatch.setattr(dt, "DEFAULT_TIME_ZONE", LONDON)


def local(date):
  return datetime.fromisoformat(date).replace(tzinfo=LONDON)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,config,periods", [
  (OctopusEnergyCostTrackerWeekSensor, {CONFIG_COST_TRACKER_WEEKDAY_RESET: 0},
   ("2026-10-19", "2026-10-26", "2026-11-02")),
  (OctopusEnergyCostTrackerMonthSensor, {CONFIG_COST_TRACKER_MONTH_DAY_RESET: 28},
   ("2026-02-28", "2026-03-28", "2026-04-28")),
])
async def test_restores_reset_and_resets_each_future_period(monkeypatch, kind, config, periods):
  first, second, third = map(local, periods)
  # Older versions sometimes saved a restart during the period instead of its boundary.
  previous_reset = first + timedelta(days=1)
  module = import_module(kind.__module__)
  sensor = kind.__new__(kind)
  sensor.hass = Mock()
  sensor._config = {"name": "Test tracker", **config}
  sensor._config_entry = SimpleNamespace(entry_id="test-entry")
  sensor._peak_type = None
  sensor._tracked_entity_unique_id = "test-daily-tracker"
  sensor._state = None
  sensor._last_reset = None
  sensor.async_get_last_state = AsyncMock(return_value=SimpleNamespace(
    state="6.25",
    attributes={"last_reset": previous_reset.isoformat(), "total_consumption": 12, "accumulated_data": [
      {"start": previous_reset.isoformat(), "cost": 6.25, "consumption": 12},
    ]},
  ))
  sensor.async_get_last_sensor_data = AsyncMock(return_value=SimpleNamespace(native_value=6.25))
  sensor.async_write_ha_state = Mock()
  sensor.async_on_remove = Mock()
  scheduler = Mock(return_value=Mock())
  monkeypatch.setattr(RestoreSensor, "async_added_to_hass", AsyncMock())
  monkeypatch.setattr(module, "async_track_time_change", scheduler)
  monkeypatch.setattr(module, "now", lambda: first + timedelta(days=2))
  monkeypatch.setattr(module.er, "async_get", lambda _: Mock(async_get_entity_id=Mock(return_value=None)))

  await sensor.async_added_to_hass()

  assert sensor.last_reset == previous_reset
  assert sensor.native_value == 6.25
  assert "last_reset" not in sensor.extra_state_attributes
  reset = scheduler.call_args.args[1]
  reset(second)
  assert sensor.last_reset == second
  assert sensor.native_value == 0
  assert sensor.extra_state_attributes["accumulated_data"] == []
  sensor._recalculate_cost(second, 2.5, 5)
  reset(second + timedelta(days=1))
  assert sensor.native_value == 2.5
  reset(third + timedelta(days=2))
  assert sensor.last_reset == third
  assert sensor.native_value == 0


def test_costing_matches_both_repeated_half_hours_after_restore():
  initial = datetime(2026, 10, 25, 1, 15, tzinfo=LONDON, fold=0)
  repeated = initial.replace(fold=1)
  result = add_consumption(initial, [], [], 1, None, None, None, False, True)
  restored = [{**slot, "start": dt.as_local(slot["start"]), "end": dt.as_local(slot["end"])}
              for slot in result.tracked_consumption_data]
  result = add_consumption(repeated, restored, [], 2, None, None, None, False, True)
  starts = [datetime(2026, 10, 25, hour, tzinfo=timezone.utc) for hour in (0, 1)]
  rates = [{"start": start, "end": start + timedelta(minutes=30), "value_inc_vat": rate}
           for start, rate in zip(starts, [10, 30])]

  cost = calculate_consumption_and_cost(result.tracked_consumption_data, rates, 0, None)

  assert cost["total_consumption"] == 3
  assert cost["total_cost"] == pytest.approx(0.7)
  assert [charge["start"] for charge in cost["charges"]] == starts


def test_spring_transition_slot_has_thirty_elapsed_minutes():
  instant = local("2026-03-29T00:45:00")
  result = add_consumption(instant, [], [], 1, None, None, None, False, True)

  slot, = result.tracked_consumption_data
  assert slot["start"] == datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc)
  assert slot["end"] == datetime(2026, 3, 29, 1, tzinfo=timezone.utc)


def test_eleven_percent_drop_from_total_increasing_source_starts_new_cycle():
  result = add_consumption(local("2026-04-01T12:00:00"), [], [], 89, 100, None, None, True, True,
                           state_class="total_increasing")

  slot, = result.tracked_consumption_data
  assert slot["consumption"] == 89
