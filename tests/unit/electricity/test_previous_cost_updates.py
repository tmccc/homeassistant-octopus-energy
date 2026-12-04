from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.octopus_energy.coordinators.previous_consumption_and_rates import PreviousConsumptionCoordinatorResult
from custom_components.octopus_energy.electricity import previous_accumulative_cost
from custom_components.octopus_energy.electricity.previous_accumulative_cost import OctopusEnergyPreviousAccumulativeElectricityCost
from unit import create_consumption_data, create_rate_data


def make_sensor(monkeypatch, peak_type=None):
  coordinator = MagicMock()
  coordinator.async_request_refresh = AsyncMock()
  hass = MagicMock()
  meter = {
    "serial_number": "test", "is_smart_meter": True, "is_export": False,
    "manufacturer": "", "model": "", "firmware": "",
  }
  monkeypatch.setattr(
    "custom_components.octopus_energy.electricity.base.generate_entity_id", lambda *args, **kwargs: "sensor.test"
  )
  return OctopusEnergyPreviousAccumulativeElectricityCost(hass, coordinator, meter, {"mpan": "meter"}, peak_type)


@pytest.mark.asyncio
async def test_corrected_previous_rates_update_sensor_and_statistics_without_resetting_day(monkeypatch):
  submit = AsyncMock()
  monkeypatch.setattr(previous_accumulative_cost, "async_import_external_statistics_from_cost", submit)
  sensor = make_sensor(monkeypatch)
  start = datetime(2026, 12, 3, tzinfo=timezone.utc)
  end = start + timedelta(hours=1)
  readings = create_consumption_data(start, end)
  discounted = create_rate_data(start, end, [10, 10])
  corrected = create_rate_data(start, end, [30, 10])

  sensor.coordinator.data = PreviousConsumptionCoordinatorResult(end, 1, readings, discounted, 20)
  await sensor.async_update()
  assert sensor.native_value == 0.40
  assert sensor.last_reset == start

  sensor.coordinator.data = PreviousConsumptionCoordinatorResult(end, 1, readings, corrected, 20)
  await sensor.async_update()
  await sensor.async_update()

  assert sensor.native_value == 0.60
  assert sensor.last_reset == start
  assert submit.await_count == 2
  assert submit.await_args.args[5] == corrected


@pytest.mark.asyncio
async def test_standard_rate_sensor_does_not_publish_peak_after_tariff_structure_changes(monkeypatch):
  sensor = make_sensor(monkeypatch, peak_type="standard")
  start = datetime(2026, 12, 3, tzinfo=timezone.utc)
  end = start + timedelta(hours=1, minutes=30)
  readings = create_consumption_data(start, end)
  three_rates = create_rate_data(start, end, [10, 20, 30])
  two_rates = create_rate_data(start, end, [10, 30])

  sensor.coordinator.data = PreviousConsumptionCoordinatorResult(end, 1, readings, three_rates, None)
  await sensor.async_update()
  assert sensor.native_value == 0.20

  sensor.coordinator.data = PreviousConsumptionCoordinatorResult(end, 1, readings, two_rates, None)
  await sensor.async_update()
  assert sensor.native_value is None

  sensor.coordinator.data = PreviousConsumptionCoordinatorResult(end, 1, readings, three_rates, None)
  await sensor.async_update()
  assert sensor.native_value == 0.20
