from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from custom_components.octopus_energy.const import DATA_ACCOUNT, DOMAIN
from custom_components.octopus_energy.statistics import refresh


@pytest.mark.asyncio
@pytest.mark.parametrize("fuel", ["electricity", "gas"])
@pytest.mark.parametrize("date,utc_boundaries", [
  ("2026-07-01", ["2026-06-30T23:00:00+00:00", "2026-07-01T23:00:00+00:00", "2026-07-02T23:00:00+00:00"]),
  ("2026-03-29", ["2026-03-29T00:00:00+00:00", "2026-03-29T23:00:00+00:00", "2026-03-30T23:00:00+00:00"]),
  ("2026-10-25", ["2026-10-24T23:00:00+00:00", "2026-10-26T00:00:00+00:00", "2026-10-27T00:00:00+00:00"]),
])
async def test_manual_stats_refresh_applies_the_tariff_for_each_uk_day(monkeypatch, fuel, date, utc_boundaries):
  first, switch, end = map(datetime.fromisoformat, utc_boundaries)
  monkeypatch.setattr(refresh, "now", lambda: end)
  notify = Mock()
  monkeypatch.setattr(refresh.persistent_notification, "async_create", notify)
  monkeypatch.setattr(refresh, "async_import_external_statistics_from_consumption", AsyncMock())
  import_cost = AsyncMock()
  monkeypatch.setattr(refresh, "async_import_external_statistics_from_cost", import_cost)

  point_key = "mpan" if fuel == "electricity" else "mprn"
  account = {
    f"{fuel}_meter_points": [{
      point_key: "point",
      "meters": [{"serial_number": "serial"}],
      "agreements": [
        {"start": first.isoformat(), "end": switch.isoformat(), "tariff_code": "OLD", "product_code": "OLD-PRODUCT"},
        {"start": switch.isoformat(), "tariff_code": "NEW", "product_code": "NEW-PRODUCT"},
      ],
    }],
  }
  hass = SimpleNamespace(data={DOMAIN: {"account": {DATA_ACCOUNT: SimpleNamespace(account=account)}}})
  half_hour = timedelta(minutes=30)

  async def consumption(_point, _serial, period_from, period_to):
    return [{"start": start, "end": start + half_hour, "consumption": 1} for start in (period_from, period_to - half_hour)]

  async def rates(_product, tariff, *args):
    period_from, period_to = args[-2:]
    rate = 12 if tariff == "OLD" else 23
    return [{"start": start, "end": start + half_hour, "value_inc_vat": rate} for start in (period_from, period_to - half_hour)]

  get_consumption = AsyncMock(side_effect=consumption)
  get_rates = AsyncMock(side_effect=rates)
  client = Mock(**{f"async_get_{fuel}_consumption": get_consumption, f"async_get_{fuel}_rates": get_rates})

  if fuel == "electricity":
    await refresh.async_refresh_previous_electricity_consumption_data(hass, client, "account", date, "point", "serial", True, False)
    rate_args = (True,)
  else:
    await refresh.async_refresh_previous_gas_consumption_data(hass, client, "account", date, "point", "serial", "kwh", 39.5)
    rate_args = ()

  assert get_consumption.await_args_list == [call("point", "serial", first, switch), call("point", "serial", switch, end)]
  assert get_rates.await_args_list == [
    call("OLD-PRODUCT", "OLD", *rate_args, first, switch),
    call("NEW-PRODUCT", "NEW", *rate_args, switch, end),
  ]
  assert [[row["rate"] for row in request.args[4]] for request in import_cost.await_args_list] == [[0.12, 0.12], [0.23, 0.23]]
  assert notify.call_args.kwargs["title"] == "Consumption data refreshed"
