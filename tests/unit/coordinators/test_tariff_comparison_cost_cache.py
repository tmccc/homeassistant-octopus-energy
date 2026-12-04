from datetime import datetime, timedelta, timezone
from importlib import import_module
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.octopus_energy.api_client import ServerException
from custom_components.octopus_energy.const import (
  CONFIG_TARIFF_COMPARISON_NAME,
  CONFIG_TARIFF_COMPARISON_PRODUCT_CODE,
  CONFIG_TARIFF_COMPARISON_TARIFF_CODE,
  REFRESH_RATE_IN_MINUTES_PREVIOUS_CONSUMPTION,
)
from custom_components.octopus_energy.coordinators.previous_consumption_and_rates import PreviousConsumptionCoordinatorResult
from custom_components.octopus_energy.electricity.previous_accumulative_cost_override import OctopusEnergyPreviousAccumulativeElectricityCostOverride
from custom_components.octopus_energy.gas.previous_accumulative_cost_override import OctopusEnergyPreviousAccumulativeGasCostOverride


@pytest.mark.asyncio
@pytest.mark.parametrize("energy,sensor_type", [
  ("electricity", OctopusEnergyPreviousAccumulativeElectricityCostOverride),
  ("gas", OctopusEnergyPreviousAccumulativeGasCostOverride),
])
async def test_tariff_comparison_resets_retry_and_caches_requested_day(monkeypatch, energy, sensor_type):
  start = datetime(2026, 12, 3, tzinfo=timezone.utc)
  current = start + timedelta(days=1, hours=8)
  readings = [{
    "start": start + timedelta(minutes=30 * index),
    "end": start + timedelta(minutes=30 * (index + 1)),
    "consumption": 1.0,
  } for index in range(48)]
  rates = [{**reading, "tariff_code": "TEST", "is_capped": False, "value_inc_vat": 10} for reading in readings]
  standing_charge = {"start": None, "end": None, "value_inc_vat": 20, "tariff_code": "TEST"}
  fetch_rates = AsyncMock(side_effect=[ServerException(), rates])
  fetch_standing_charge = AsyncMock(return_value=standing_charge)
  client = MagicMock(**{
    f"async_get_{energy}_rates": fetch_rates,
    f"async_get_{energy}_standing_charge": fetch_standing_charge,
  })
  coordinator = MagicMock()
  coordinator.async_request_refresh = AsyncMock()
  coordinator.data = PreviousConsumptionCoordinatorResult(current, 1, readings, rates, 20)
  hass = MagicMock()
  meter = {"serial_number": "test", "consumption_units": "kWh", "is_smart_meter": True, "is_export": False,
           "manufacturer": "", "model": "", "firmware": ""}
  config = {CONFIG_TARIFF_COMPARISON_NAME: "test", CONFIG_TARIFF_COMPARISON_PRODUCT_CODE: "TEST-PRODUCT",
            CONFIG_TARIFF_COMPARISON_TARIFF_CODE: "TEST"}
  module = import_module(sensor_type.__module__)
  monkeypatch.setattr(module, "utcnow", lambda: current)
  monkeypatch.setattr(f"custom_components.octopus_energy.{energy}.base.generate_entity_id", lambda *args, **kwargs: "sensor.test")
  if energy == "gas":
    sensor = sensor_type(hass, "account", coordinator, client, meter, {"mprn": "meter"}, 40.0, config)
  else:
    sensor = sensor_type(hass, "account", coordinator, client, meter, {"mpan": "meter"}, config)

  await sensor.async_update()
  assert sensor._request_attempts == 2
  current = sensor._next_refresh
  await sensor.async_update()
  assert sensor.native_value is not None
  assert sensor._request_attempts == 1
  assert sensor._next_refresh == current + timedelta(minutes=REFRESH_RATE_IN_MINUTES_PREVIOUS_CONSUMPTION)

  current = sensor._next_refresh
  coordinator.data = PreviousConsumptionCoordinatorResult(current, 1, readings, rates, 20)
  await sensor.async_update()
  assert fetch_rates.await_count == fetch_standing_charge.await_count == 2
