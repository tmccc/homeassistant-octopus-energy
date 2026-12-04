from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest

from custom_components.octopus_energy import statistics


@pytest.mark.parametrize("builder,multiplier", [
  (statistics.build_consumption_statistics, 1),
  (statistics.build_cost_statistics, 0.2),
])
def test_each_utc_hour_keeps_its_own_partial_consumption(builder, multiplier):
  london = ZoneInfo("Europe/London")
  midnight_utc = datetime(2026, 10, 25, tzinfo=timezone.utc)
  slots = [midnight_utc + timedelta(minutes=offset) for offset in (30, 60, 90, 180)]
  rates = [{"start": start, "end": start + timedelta(minutes=30), "value_inc_vat": 20} for start in slots]
  consumption = [{
    "start": rate["start"].astimezone(london), "end": rate["end"].astimezone(london), "consumption": index,
  } for index, rate in enumerate(rates, start=1)]

  hourly = builder(midnight_utc, list(reversed(consumption)), rates, "consumption", 50)

  assert [item["start"] for item in hourly] == [midnight_utc + timedelta(hours=hour) for hour in (0, 1, 3)]
  assert [item["sum"] for item in hourly] == pytest.approx([50 + total * multiplier for total in (1, 6, 10)])
  assert [item["state"] for item in hourly] == pytest.approx([total * multiplier for total in (1, 6, 10)])


@pytest.mark.asyncio
async def test_previous_sum_falls_back_beyond_seven_days_without_using_future_statistics(monkeypatch):
  hass = Mock()
  statistic_id = "octopus_energy:meter"
  cutoff = datetime(2026, 12, 4, tzinfo=timezone.utc)
  prior = cutoff - timedelta(days=12)
  after = cutoff + timedelta(days=1)
  history = [(prior, 42.5), (after, 1234.5)]

  async def read_period(function, instance, start, end, statistic_ids, period, units, types):
    assert instance is hass
    assert end == cutoff
    assert statistic_ids == {statistic_id}
    return {statistic_id: [{"sum": value} for timestamp, value in history if start <= timestamp < end]}

  recorder = Mock(async_add_executor_job=AsyncMock(side_effect=read_period))
  monkeypatch.setattr(statistics, "get_instance", lambda _: recorder)

  assert await statistics.async_get_last_sum(hass, cutoff, statistic_id) == 42.5
  assert recorder.async_add_executor_job.await_count == 2
