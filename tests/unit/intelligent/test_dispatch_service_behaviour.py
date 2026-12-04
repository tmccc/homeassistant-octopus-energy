from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from homeassistant.util import dt as dt_util

from custom_components.octopus_energy.api_client.intelligent_dispatches import SimpleIntelligentDispatchItem
from custom_components.octopus_energy.intelligent import (
  get_dispatch_hours_for_intelligent_day,
  is_within_intelligent_cap,
  mock_intelligent_dispatches,
)
from custom_components.octopus_energy.intelligent.dispatching import OctopusEnergyIntelligentDispatching
from custom_components.octopus_energy.storage.intelligent_dispatches_history import (
  IntelligentDispatchesHistory,
  IntelligentDispatchesHistoryItem,
)


def test_cap_uses_local_noon_for_utc_and_local_callers(monkeypatch):
  london = ZoneInfo("Europe/London")
  monkeypatch.setattr(dt_util, "DEFAULT_TIME_ZONE", london)
  rate_end = datetime(2026, 7, 1, 11, 30, tzinfo=timezone.utc)
  dispatches = [
    SimpleIntelligentDispatchItem(rate_end - timedelta(hours=7), rate_end - timedelta(hours=1)),
    SimpleIntelligentDispatchItem(rate_end - timedelta(minutes=30), rate_end),
  ]

  assert is_within_intelligent_cap(rate_end, dispatches)
  assert get_dispatch_hours_for_intelligent_day(rate_end.astimezone(london), dispatches, True) == 0.5


def test_cap_counts_elapsed_hours_across_a_dst_clock_change(monkeypatch):
  london = ZoneInfo("Europe/London")
  monkeypatch.setattr(dt_util, "DEFAULT_TIME_ZONE", london)
  start = datetime(2026, 10, 25, 1, 15, tzinfo=london, fold=0)
  end = datetime(2026, 10, 25, 1, 45, tzinfo=london, fold=1)

  assert get_dispatch_hours_for_intelligent_day(end, [SimpleIntelligentDispatchItem(start, end)], True) == 1.5


@pytest.mark.asyncio
async def test_dispatch_history_lookup_does_not_refresh_the_provider():
  timestamp = datetime(2026, 12, 4, tzinfo=timezone.utc)
  item = IntelligentDispatchesHistoryItem(timestamp, mock_intelligent_dispatches())
  coordinator = SimpleNamespace(
    data=SimpleNamespace(history=IntelligentDispatchesHistory([item])),
    refresh_dispatches=AsyncMock(),
  )

  result = await OctopusEnergyIntelligentDispatching.async_get_point_in_time_intelligent_dispatch_history(
    SimpleNamespace(coordinator=coordinator), timestamp + timedelta(minutes=1),
  )

  assert result == item.to_dict()
  coordinator.refresh_dispatches.assert_not_awaited()
