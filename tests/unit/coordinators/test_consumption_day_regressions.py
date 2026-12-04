from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt

from custom_components.octopus_energy.api_client import ServerException
from custom_components.octopus_energy.const import REFRESH_RATE_IN_MINUTES_HOME_PRO_CONSUMPTION
from custom_components.octopus_energy.coordinators import electricity_standing_charges, gas_standing_charges
from custom_components.octopus_energy.coordinators.current_consumption import (
  CurrentConsumptionCoordinatorResult,
  async_get_live_consumption,
)
from custom_components.octopus_energy.coordinators.current_consumption_home_pro import async_get_home_pro_consumption
from custom_components.octopus_energy.coordinators.previous_consumption_and_rates import (
  async_fetch_consumption_and_rates,
  async_get_missing_consumption,
  extract_missing_consumption_periods,
  get_latest_day,
)
from custom_components.octopus_energy.octoplus import OctoplusSessionConsumptionDate
from custom_components.octopus_energy.utils import Tariff, get_off_peak_cost
from custom_components.octopus_energy.utils.consumption import calculate_current_consumption
from custom_components.octopus_energy.utils.rate_information import get_unique_rates


LONDON = ZoneInfo("Europe/London")
HALF_HOUR = timedelta(minutes=30)


@pytest.fixture(autouse=True)
def london_timezone(monkeypatch):
  monkeypatch.setattr(dt, "DEFAULT_TIME_ZONE", LONDON)


def intervals(start, count):
  return [{"start": start + i * HALF_HOUR, "end": start + (i + 1) * HALF_HOUR, "consumption": i}
          for i in range(count)]


@pytest.mark.parametrize("start,end,count", [
  ("2026-03-29T00:00:00+00:00", "2026-03-29T23:00:00+00:00", 46),
  ("2026-10-24T23:00:00+00:00", "2026-10-26T00:00:00+00:00", 50),
])
def test_dst_day_is_complete_and_a_duplicate_cannot_hide_a_missing_interval(start, end, count):
  start, end = map(datetime.fromisoformat, (start, end))
  day = intervals(start, count)
  today_partial = intervals(end, 20)
  period = OctoplusSessionConsumptionDate(start.astimezone(LONDON), end.astimezone(LONDON))

  assert get_latest_day(list(reversed(day + today_partial))) == day
  assert extract_missing_consumption_periods([period], day) == []
  incomplete = day[1:] + [day[-1]]
  assert get_latest_day(incomplete + today_partial) is None
  assert extract_missing_consumption_periods([period], incomplete) == [period]


@pytest.mark.asyncio
async def test_historic_api_failure_keeps_cached_intervals_and_other_successes():
  start = datetime(2026, 11, 1, tzinfo=timezone.utc)
  cached, recovered = intervals(start, 2)
  periods = [OctoplusSessionConsumptionDate(start, start + timedelta(days=1)),
             OctoplusSessionConsumptionDate(start + timedelta(days=1), start + timedelta(days=2))]
  periods.append(OctoplusSessionConsumptionDate(start + timedelta(days=2), start + timedelta(days=3)))
  client = Mock(async_get_electricity_consumption=AsyncMock(side_effect=[ServerException(), [recovered], None]))

  historical = await async_get_missing_consumption(client, "test-meter", "serial", [cached], periods)

  assert historical == [cached, recovered]


@pytest.mark.asyncio
@pytest.mark.parametrize("energy", ["gas", "electricity"])
async def test_previous_day_coordinator_fetches_enough_rows_for_dst_and_today(energy):
  start = datetime(2026, 10, 24, 23, tzinfo=timezone.utc)
  day = intervals(start, 50)
  end = day[-1]["end"]
  fetch = AsyncMock(return_value=day + intervals(end, 20))
  rates = AsyncMock(return_value=[{**slot, "value_inc_vat": 12, "is_capped": False} for slot in day])
  charge = AsyncMock(return_value={"value_inc_vat": 25})
  client = Mock(**{f"async_get_{energy}_consumption": fetch, f"async_get_{energy}_rates": rates,
                  f"async_get_{energy}_standing_charge": charge})

  result = await async_fetch_consumption_and_rates(
    None, end + timedelta(hours=12), {}, client, "meter", "serial", energy == "electricity", True, Mock(),
    tariff_override=Tariff("PLAN", "TEST"),
  )

  assert result.consumption == day
  fetch.assert_awaited_once_with("meter", "serial", page_size=100)
  charge.assert_awaited_once_with("PLAN", "TEST", start, end)


@pytest.mark.asyncio
@pytest.mark.parametrize("home_pro", [False, True])
async def test_empty_live_poll_keeps_last_readings_and_advances_refresh(home_pro):
  current = datetime(2026, 12, 4, tzinfo=timezone.utc)
  refresh_interval = REFRESH_RATE_IN_MINUTES_HOME_PRO_CONSUMPTION if home_pro else 15
  yesterday = current - timedelta(hours=1)
  old = CurrentConsumptionCoordinatorResult(yesterday, 1, refresh_interval, [
    {"start": yesterday, "end": yesterday + HALF_HOUR, "consumption": 2.75},
  ])
  fetch = AsyncMock(return_value=None)
  client = Mock(async_get_consumption=fetch, async_get_smart_meter_consumption=fetch)

  async def poll(instant, previous):
    if home_pro:
      return await async_get_home_pro_consumption(instant, client, True, previous)
    return await async_get_live_consumption(instant, client, "meter", previous, refresh_interval)

  result = await poll(current, old)
  assert result.last_evaluated == current
  assert result.last_retrieved == yesterday
  assert result.data == old.data
  assert await poll(current + timedelta(seconds=1), result) is result
  fetch.assert_awaited_once()
  if not home_pro:
    usage = calculate_current_consumption(current, result, 0.1, yesterday, 2.75)
    assert usage.state == usage.total_consumption == 0
    assert usage.data_last_retrieved == yesterday

    fetch.return_value = [{"start": current, "end": current + HALF_HOUR, "consumption": 0.45}]
    refreshed = await poll(current + timedelta(minutes=refresh_interval), result)
    usage = calculate_current_consumption(refreshed.last_evaluated, refreshed, usage.state, usage.last_evaluated, usage.total_consumption)
    assert usage.state == usage.total_consumption == 0.45


@pytest.mark.asyncio
@pytest.mark.parametrize("energy,coordinator,result_type", [
  ("electricity", electricity_standing_charges, electricity_standing_charges.ElectricityStandingChargeCoordinatorResult),
  ("gas", gas_standing_charges, gas_standing_charges.GasStandingChargeCoordinatorResult),
])
async def test_open_standing_charge_refreshes_once_per_local_day(monkeypatch, energy, coordinator, result_type):
  start = datetime(2026, 3, 29, tzinfo=timezone.utc)
  end = start + timedelta(hours=23)
  current = start + timedelta(hours=8)
  old_charge = {"start": None, "end": None, "tariff_code": "TEST", "value_inc_vat": 40}
  new_charge = {**old_charge, "value_inc_vat": 45}
  old = result_type(start - timedelta(hours=5), 1, old_charge)
  fetch = AsyncMock(return_value=new_charge)
  client = Mock(**{f"async_get_{energy}_standing_charge": fetch})
  monkeypatch.setattr(coordinator, f"get_{energy}_meter_tariff", lambda *args: Tariff("PLAN", "TEST"))
  refresh = getattr(coordinator, f"async_refresh_{energy}_standing_charges_data")

  result = await refresh(current, client, {}, "meter", "serial", old)
  repeated = await refresh(current + timedelta(hours=2), client, {}, "meter", "serial", result)

  assert result.standing_charge == repeated.standing_charge == new_charge
  assert result.last_retrieved == repeated.last_retrieved == current
  fetch.assert_awaited_once_with("PLAN", "TEST", start, end)


@pytest.mark.parametrize("start,day_hours,expected", [
  ("2026-03-29T00:00:00+00:00", 23, [9, 20]),
  ("2026-10-24T23:00:00+00:00", 25, [4, 9, 20]),
])
def test_rate_summaries_use_the_complete_local_day(start, day_hours, expected):
  start = datetime.fromisoformat(start)
  day = intervals(start, day_hours * 2)
  rates = [{**slot, "value_inc_vat": 20} for slot in day]
  rates[0]["value_inc_vat"] = 9
  if day_hours == 25:
    rates[-1]["value_inc_vat"] = 4
  next_day, = intervals(start + timedelta(hours=day_hours), 1)
  rates.append({**next_day, "value_inc_vat": 1})

  assert get_unique_rates(start, rates) == expected
  assert get_off_peak_cost(start, rates) == expected[0]
