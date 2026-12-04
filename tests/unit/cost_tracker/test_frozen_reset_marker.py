from datetime import datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.sensor import RestoreSensor
from homeassistant.core import State
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt

from custom_components.octopus_energy.cost_tracker.cost_tracker import OctopusEnergyCostTrackerSensor
from custom_components.octopus_energy.cost_tracker.cost_tracker_month import OctopusEnergyCostTrackerMonthSensor
from custom_components.octopus_energy.cost_tracker.cost_tracker_week import OctopusEnergyCostTrackerWeekSensor
from custom_components.octopus_energy.utils.attributes import dict_to_typed_dict


LONDON = ZoneInfo("Europe/London")


def london(date):
  return datetime.fromisoformat(date).replace(tzinfo=LONDON)


CURRENT = london("2026-12-04T09:00:00")
FROZEN_RESET = london("2026-09-07")
DAY, WEEK, MONTH = (OctopusEnergyCostTrackerSensor, OctopusEnergyCostTrackerWeekSensor, OctopusEnergyCostTrackerMonthSensor)
PERIODS = [
  (DAY, "2026-12-04", "2026-12-05", ["2026-12-04T08:30:00"]),
  (WEEK, "2026-11-30", "2026-12-07", ["2026-12-03", "2026-11-30", "2026-12-02", "2026-12-01"]),
  (MONTH, "2026-12-01", "2027-01-01", ["2026-12-03", "2026-12-01", "2026-12-02"]),
]


def charge(start, duration, cost=6.25, consumption=12):
  return {"start": start.isoformat(), "end": (start + duration).isoformat(), "cost": cost,
          "cost_raw": cost, "consumption": consumption}


def setup_restored_entity(monkeypatch, kind, attributes, value=6.25, clock=lambda: CURRENT, manual=False, config=None):
  module = import_module(kind.__module__)
  tracker = kind.__new__(kind)
  tracker.hass = Mock()
  tracker._config = {"name": "test", "target_entity_id": "sensor.energy", "entity_accumulative_value": True,
                     "manual_reset": manual, **(config or {})}
  tracker._config_entry = SimpleNamespace(entry_id="fixture-entry")
  tracker._peak_type = None
  tracker._tracked_entity_unique_id = "test-source"
  tracker._state = None
  tracker._last_reset = None
  tracker.async_get_last_state = AsyncMock(return_value=State("sensor.fixture", str(value), attributes))
  tracker.async_get_last_sensor_data = AsyncMock(return_value=SimpleNamespace(native_value=value))
  tracker.async_write_ha_state = Mock()
  tracker.async_on_remove = Mock()
  monkeypatch.setattr(module, "now", clock)
  monkeypatch.setattr(dt, "DEFAULT_TIME_ZONE", LONDON)
  monkeypatch.setattr(RestoreSensor, "async_added_to_hass", AsyncMock())
  monkeypatch.setattr(CoordinatorEntity, "async_added_to_hass", AsyncMock())
  monkeypatch.setattr(module, "async_track_time_change", Mock(return_value=Mock()))
  monkeypatch.setattr(module, "async_track_state_change_event", Mock(return_value=Mock()))
  monkeypatch.setattr(module, "async_track_entity_registry_updated_event", Mock(return_value=Mock()))
  if kind is not DAY:
    monkeypatch.setattr(module.er, "async_get", lambda _: Mock(async_get_entity_id=Mock(return_value="sensor.daily_cost")))
  return tracker, module.async_track_time_change


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,period_start,next_period,dates", PERIODS)
@pytest.mark.parametrize("snapshot", ["current", "mixed", "stale", "empty", "future"])
async def test_frozen_marker_retains_current_records_and_resets_at_next_boundary(
  monkeypatch, kind, period_start, next_period, dates, snapshot,
):
  key = "tracked_charges" if kind is DAY else "accumulated_data"
  duration = timedelta(minutes=30) if kind is DAY else timedelta(days=1)
  current_rows = [charge(london(date), duration) for date in dates]
  # At midnight a previous period's final interval ends exactly at the boundary.
  stale_row = charge(london(period_start) - duration, duration)
  records = {
    "current": current_rows,
    "mixed": [stale_row, *current_rows, stale_row],
    "stale": [stale_row],
    "empty": [],
    "future": [charge(london(next_period) + duration, duration)],
  }[snapshot]
  attributes = {"last_reset": FROZEN_RESET.isoformat(), key: records, "total_consumption": 12}
  tracker, scheduler = setup_restored_entity(monkeypatch, kind, attributes)

  await tracker.async_added_to_hass()

  assert "last_reset" not in tracker.extra_state_attributes
  assert tracker._period_start == london(period_start)
  if snapshot in ("current", "mixed"):
    assert tracker.last_reset == FROZEN_RESET
    assert tracker.state_attributes["last_reset"] == FROZEN_RESET.isoformat()
    assert tracker.native_value == 6.25
    assert tracker.extra_state_attributes["total_consumption"] == 12
    assert tracker.extra_state_attributes[key] == dict_to_typed_dict(attributes)[key]
  else:
    assert tracker.last_reset == london(period_start)
    assert tracker.native_value == 0
    assert tracker.extra_state_attributes[key] == []

  on_midnight = scheduler.call_args.args[1]
  on_midnight(london(next_period) - timedelta(minutes=1))
  tracker.async_write_ha_state.assert_not_called()
  on_midnight(london(next_period))
  assert tracker.last_reset == london(next_period)
  assert tracker.native_value == 0
  assert tracker.extra_state_attributes[key] == []
  tracker.async_write_ha_state.assert_called_once()
  on_midnight(london(next_period) + timedelta(seconds=30))
  tracker.async_write_ha_state.assert_called_once()


@pytest.mark.asyncio
async def test_mixed_daily_tracker_prices_only_new_period_data_before_rollover(monkeypatch):
  previous = charge(london("2026-11-30T08:30:00"), timedelta(minutes=30), cost=4, consumption=10)
  started = london("2026-12-04T08:30:00")
  current = charge(started, timedelta(minutes=30), cost=2, consumption=5)
  tracker, _ = setup_restored_entity(monkeypatch, DAY, {"last_reset": FROZEN_RESET.isoformat(),
    "tracked_charges": [current, previous], "untracked_charges": [], "total_consumption": 15}, value=6)
  tracker.coordinator = SimpleNamespace(data=SimpleNamespace(rates=[
    {"start": time, "end": time + timedelta(minutes=30), "value_inc_vat": 40} for time in (started, CURRENT)
  ]))
  await tracker.async_added_to_hass()

  source_attributes = {"unit_of_measurement": "kWh", "state_class": "total_increasing"}
  await tracker._async_calculate_cost(SimpleNamespace(data={
    "old_state": State("sensor.energy", "10", source_attributes),
    "new_state": State("sensor.energy", "11", source_attributes),
  }))

  assert tracker.last_reset == FROZEN_RESET
  assert tracker.native_value == 6.4
  assert tracker.extra_state_attributes["total_consumption"] == 16
  assert next(item for item in tracker.extra_state_attributes["tracked_charges"]
              if item["start"].date() != CURRENT.date())["cost"] == 4


@pytest.mark.asyncio
async def test_manual_tracker_keeps_a_restored_charge_after_its_tariff_leaves_the_rate_window(monkeypatch):
  old = london("2026-12-01T08:30:00")
  historic_charge = {**charge(old, timedelta(minutes=30), cost=1, consumption=4), "rate": 0.25}
  tracker, _ = setup_restored_entity(monkeypatch, DAY, {
    "last_reset": old.isoformat(), "tracked_charges": [historic_charge], "untracked_charges": [],
    "total_consumption": 4,
  }, value=1, manual=True)
  tracker.coordinator = SimpleNamespace(data=SimpleNamespace(rates=[{
    "start": CURRENT, "end": CURRENT + timedelta(minutes=30), "value_inc_vat": 40,
  }]))
  await tracker.async_added_to_hass()

  await tracker._async_calculate_cost(SimpleNamespace(data={
    "old_state": State("sensor.energy", "10"), "new_state": State("sensor.energy", "12"),
  }))
  assert tracker.native_value == 1.80
  assert tracker.extra_state_attributes["total_consumption"] == 6
  assert tracker.last_reset == old

  await tracker.async_adjust_cost_tracker(old, 2)
  assert tracker.native_value == 1.30
  assert tracker.extra_state_attributes["total_consumption"] == 4
  assert tracker.last_reset == old


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [WEEK, MONTH])
async def test_rollup_only_adds_todays_share_of_a_manual_tracker(monkeypatch, kind):
  yesterday = london("2026-12-03")
  today = london("2026-12-04")
  old = charge(yesterday, timedelta(minutes=30), cost=1, consumption=4)
  new = charge(today, timedelta(minutes=30), cost=1, consumption=3)
  tracker, _ = setup_restored_entity(monkeypatch, kind, {
    "last_reset": yesterday.isoformat(), "accumulated_data": [old], "total_consumption": 4,
  }, value=1, manual=True)
  await tracker.async_added_to_hass()

  await tracker._async_calculate_cost(SimpleNamespace(data={
    "old_state": State("sensor.daily_cost", "1", {"manual_reset": True, "total_consumption": 4, "tracked_charges": [old]}),
    "new_state": State("sensor.daily_cost", "2", {"manual_reset": True, "total_consumption": 7, "tracked_charges": [old, new]}),
  }))
  assert tracker.native_value == 2
  assert tracker.extra_state_attributes["total_consumption"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [WEEK, MONTH])
async def test_delayed_or_blank_daily_publication_does_not_overwrite_todays_total(monkeypatch, kind):
  yesterday = london("2026-12-03")
  today = london("2026-12-04")
  old = charge(yesterday, timedelta(days=1), cost=2, consumption=4)
  latest = charge(today, timedelta(days=1), cost=4.25, consumption=8)
  tracker, _ = setup_restored_entity(monkeypatch, kind, {"last_reset": FROZEN_RESET.isoformat(),
    "accumulated_data": [old, latest], "total_consumption": 12})
  await tracker.async_added_to_hass()

  def daily(charges, cost, consumption):
    return State("sensor.daily_cost", str(cost), {"last_reset": FROZEN_RESET.isoformat(), "tracked_charges": charges,
      "untracked_charges": [], "total_consumption": consumption})

  old_daily = daily([old], 3, 5)
  today_daily = daily([latest], 5, 9)
  empty = daily([], 0, 0)
  await tracker._async_calculate_cost(SimpleNamespace(data={"old_state": None, "new_state": empty}))
  await tracker._async_calculate_cost(SimpleNamespace(data={"old_state": None, "new_state": today_daily}))
  assert tracker.native_value == 6.25
  tracker.async_write_ha_state.assert_not_called()

  await tracker._async_calculate_cost(SimpleNamespace(data={"old_state": old_daily, "new_state": old_daily}))
  assert tracker.native_value == 7.25
  assert [(entry["start"].date(), entry["cost"]) for entry in tracker.extra_state_attributes["accumulated_data"]] == [
    (yesterday.date(), 3), (today.date(), 4.25),
  ]
  await tracker._async_calculate_cost(SimpleNamespace(data={"old_state": State("sensor.daily_cost", "unavailable"),
                                                             "new_state": today_daily}))
  assert tracker.native_value == 8
  await tracker._async_calculate_cost(SimpleNamespace(data={"old_state": today_daily, "new_state": empty}))
  assert tracker.native_value == 3
  assert tracker.last_reset == FROZEN_RESET


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [WEEK, MONTH])
async def test_mixed_automatic_daily_totals_do_not_duplicate_prior_days_in_accumulators(monkeypatch, kind):
  yesterday = london("2026-12-03")
  today = london("2026-12-04")
  previous = charge(yesterday, timedelta(minutes=30), cost=4, consumption=8)
  today_tracked = charge(today, timedelta(minutes=30), cost=2, consumption=5)
  today_untracked = charge(today, timedelta(minutes=30), cost=1, consumption=2)
  tracker, _ = setup_restored_entity(monkeypatch, kind, {"last_reset": FROZEN_RESET.isoformat(),
    "accumulated_data": [charge(yesterday, timedelta(days=1), cost=4, consumption=8)], "total_consumption": 8}, value=4)
  await tracker.async_added_to_hass()

  mixed = State("sensor.daily_cost", "6", {"tracked_charges": [today_tracked, previous],
    "untracked_charges": [today_untracked], "total_consumption": 15})
  await tracker._async_calculate_cost(SimpleNamespace(data={"old_state": None, "new_state": mixed}))

  assert tracker.native_value == 6
  assert tracker.extra_state_attributes["total_consumption"] == 15
  assert [item["cost"] for item in tracker.extra_state_attributes["accumulated_data"]] == [4, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,setting,old_config,new_config", [(WEEK, "weekday_reset", 3, 4), (MONTH, "month_day_reset", 3, 4)])
async def test_changing_reset_schedule_starts_the_deliberately_selected_period(monkeypatch, kind, setting, old_config, new_config):
  yesterday = london("2026-12-03")
  today = london("2026-12-04")
  tracker, _ = setup_restored_entity(monkeypatch, kind, {"last_reset": yesterday.isoformat(), setting: old_config,
    "accumulated_data": [charge(yesterday, timedelta(days=1)), charge(today, timedelta(days=1))],
    "total_consumption": 24}, config={setting: new_config})

  await tracker.async_added_to_hass()

  assert tracker.last_reset == today
  assert tracker.native_value == 0
  assert tracker.extra_state_attributes["accumulated_data"] == []
  assert tracker.extra_state_attributes[setting] == new_config


@pytest.mark.asyncio
async def test_manually_reset_daily_tracker_keeps_older_rows_until_explicit_reset(monkeypatch):
  old = charge(london("2026-11-01T08:30:00"), timedelta(minutes=30))
  tracker, scheduler = setup_restored_entity(monkeypatch, DAY, {"last_reset": FROZEN_RESET.isoformat(),
    "tracked_charges": [old], "untracked_charges": [], "total_consumption": 12}, manual=True)
  await tracker.async_added_to_hass()
  scheduler.assert_not_called()
  assert tracker.native_value == 6.25
  assert tracker.last_reset == FROZEN_RESET
  await tracker.async_reset_cost_tracker()
  assert tracker.native_value == 0
  assert tracker.extra_state_attributes["tracked_charges"] == []
