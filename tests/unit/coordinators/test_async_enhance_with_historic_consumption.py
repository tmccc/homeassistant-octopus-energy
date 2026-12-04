from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest import mock
import pytest

from custom_components.octopus_energy.api_client import OctopusEnergyApiClient
from custom_components.octopus_energy.coordinators.previous_consumption_and_rates import PreviousConsumptionCoordinatorResult, async_enhance_with_historic_consumption
from tests.integration import create_consumption_data, create_rate_data

def uk_midnight(day):
  return datetime.fromisoformat(day).replace(tzinfo=ZoneInfo("Europe/London")).astimezone(timezone.utc)


@pytest.mark.asyncio
async def test_when_data_last_updated_is_equal_to_previous_data_then_existing_data_returned():
  # Arrange
  current = uk_midnight("2024-09-18")
  data = PreviousConsumptionCoordinatorResult(
    current - timedelta(days=1),
    1,
    create_consumption_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18")
    ),
    create_rate_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18"),
      [1, 2]
    ),
    10.1
  )
  previous_data = PreviousConsumptionCoordinatorResult(
    current - timedelta(days=1),
    1,
    create_consumption_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18")
    ),
    create_rate_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18"),
      [1, 2]
    ),
    10.1
  )
  identifier = "identifier"
  serial_number = "serial_number"

  load_called = False
  async def async_load_historic_consumptions(identifer, serial_number, is_weekday):
    nonlocal load_called
    load_called = True
    return []
  
  save_called = False
  async def async_save_historic_consumptions(identifer, serial_number, is_weekday, consumption):
    nonlocal save_called
    save_called = True
    return None
  
  get_electricity_consumption_called = False
  async def async_mocked_get_electricity_consumption(*args, **kwargs):
    nonlocal get_electricity_consumption_called
    get_electricity_consumption_called = True
    requested_client, identifer, serial_number, period_from, period_to = args
    return create_consumption_data(period_from, period_to)

  # Act
  with mock.patch.multiple(OctopusEnergyApiClient, async_get_electricity_consumption=async_mocked_get_electricity_consumption):
    client = OctopusEnergyApiClient("NOT_REAL")
    
    result = await async_enhance_with_historic_consumption(
      current,
      client,
      data,
      previous_data,
      identifier,
      serial_number,
      async_load_historic_consumptions,
      async_save_historic_consumptions
    )

    # Assert
    assert result is not None
    assert result == data

    assert save_called == False
    assert load_called == False
    assert get_electricity_consumption_called == False

@pytest.mark.asyncio
@pytest.mark.parametrize("include_historic_weekday_data,include_historic_weekend_data",[
  (True, False),
  (False, True),
])
async def test_when_data_last_updated_is_not_equal_to_previous_data_then_new_data_returned(include_historic_weekday_data: bool, include_historic_weekend_data: bool):
  # Arrange
  current = uk_midnight("2024-09-18")
  data = PreviousConsumptionCoordinatorResult(
    current - timedelta(days=1),
    1,
    create_consumption_data(
      uk_midnight("2024-09-15"),
      uk_midnight("2024-09-18")
    ),
    create_rate_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18"),
      [1, 2]
    ),
    10.1
  )
  previous_data = PreviousConsumptionCoordinatorResult(
    current - timedelta(days=2),
    1,
    create_consumption_data(
      uk_midnight("2024-09-15"),
      uk_midnight("2024-09-18")
    ),
    create_rate_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18"),
      [1, 2]
    ),
    10.1,
    historic_weekday_consumption=create_consumption_data(uk_midnight("2024-08-01"), uk_midnight("2024-08-02")) if include_historic_weekday_data else None,
    historic_weekend_consumption=create_consumption_data(uk_midnight("2024-08-01"), uk_midnight("2024-08-02")) if include_historic_weekend_data else None
  )
  identifier = "identifier"
  serial_number = "serial_number"

  load_weekday_called = False
  load_weekend_called = False
  async def async_load_historic_consumptions(identifer, serial_number, is_weekday):
    nonlocal load_weekday_called, load_weekend_called
    if is_weekday:
      load_weekday_called = True
    else:
      load_weekend_called = True
    return create_consumption_data(uk_midnight("2024-08-01"), uk_midnight("2024-08-02"))
  
  saved_weekday_consumptions: list = []
  saved_weekend_consumptions: list = []
  save_weekday_called = False
  save_weekend_called = False
  async def async_save_historic_consumptions(identifer, serial_number, is_weekday, consumptions):
    nonlocal saved_weekday_consumptions, saved_weekend_consumptions, save_weekday_called, save_weekend_called
    if is_weekday:
      saved_weekday_consumptions = consumptions
      save_weekday_called = True
    else:
      saved_weekend_consumptions = consumptions
      save_weekend_called = True
    return None
  
  requested_consumptions = []
  get_electricity_consumption_called = False
  async def async_mocked_get_electricity_consumption(*args, **kwargs):
    nonlocal requested_consumptions, get_electricity_consumption_called
    get_electricity_consumption_called = True
    requested_client, identifer, serial_number, period_from, period_to = args
    requested_consumptions.append({ "start": period_from, "end": period_to })
    return create_consumption_data(period_from, period_to)
  
  expected_missing_weekday_times = [
    { "start": uk_midnight("2024-09-13"), "end": uk_midnight("2024-09-14") },
    { "start": uk_midnight("2024-09-12"), "end": uk_midnight("2024-09-13") },
    { "start": uk_midnight("2024-09-11"), "end": uk_midnight("2024-09-12") },
    { "start": uk_midnight("2024-09-10"), "end": uk_midnight("2024-09-11") },
    { "start": uk_midnight("2024-09-09"), "end": uk_midnight("2024-09-10") },
    { "start": uk_midnight("2024-09-06"), "end": uk_midnight("2024-09-07") },
    { "start": uk_midnight("2024-09-05"), "end": uk_midnight("2024-09-06") },
    { "start": uk_midnight("2024-09-04"), "end": uk_midnight("2024-09-05") },
    { "start": uk_midnight("2024-09-03"), "end": uk_midnight("2024-09-04") },
    { "start": uk_midnight("2024-09-02"), "end": uk_midnight("2024-09-03") },
    { "start": uk_midnight("2024-08-30"), "end": uk_midnight("2024-08-31") },
    { "start": uk_midnight("2024-08-29"), "end": uk_midnight("2024-08-30") },
    { "start": uk_midnight("2024-08-28"), "end": uk_midnight("2024-08-29") },
  ]
  
  expected_missing_weekend_times = [
    { "start": uk_midnight("2024-09-14"), "end": uk_midnight("2024-09-15") },
    { "start": uk_midnight("2024-09-08"), "end": uk_midnight("2024-09-09") },
    { "start": uk_midnight("2024-09-07"), "end": uk_midnight("2024-09-08") },
    { "start": uk_midnight("2024-09-01"), "end": uk_midnight("2024-09-02") },
    { "start": uk_midnight("2024-08-31"), "end": uk_midnight("2024-09-01") },
    { "start": uk_midnight("2024-08-25"), "end": uk_midnight("2024-08-26") },
    { "start": uk_midnight("2024-08-24"), "end": uk_midnight("2024-08-25") },
  ]

  # Act
  with mock.patch.multiple(OctopusEnergyApiClient, async_get_electricity_consumption=async_mocked_get_electricity_consumption):
    client = OctopusEnergyApiClient("NOT_REAL")
    
    result = await async_enhance_with_historic_consumption(
      current,
      client,
      data,
      previous_data,
      identifier,
      serial_number,
      async_load_historic_consumptions,
      async_save_historic_consumptions
    )

    # Assert
    assert save_weekday_called == True
    assert save_weekend_called == True
    assert load_weekday_called == (include_historic_weekday_data == False)
    assert load_weekend_called == (include_historic_weekend_data == False)
    assert get_electricity_consumption_called == True

    assert requested_consumptions is not None
    
    # Check for missing weekdays
    for i in range(len(expected_missing_weekday_times)):
      assert requested_consumptions[i]["start"] == expected_missing_weekday_times[i]["start"]
      assert requested_consumptions[i]["end"] == expected_missing_weekday_times[i]["end"]

    # Check for weekend days
    for i in range(len(expected_missing_weekend_times)):
      assert requested_consumptions[i + len(expected_missing_weekday_times)]["start"] == expected_missing_weekend_times[i]["start"]
      assert requested_consumptions[i + len(expected_missing_weekday_times)]["end"] == expected_missing_weekend_times[i]["end"]

    assert result is not None
    assert result.historic_weekday_consumption is not None
    assert len(result.historic_weekday_consumption) == 48 * 15
    expected_missing_weekday_times.sort(key=lambda x: (x["start"].timestamp(), x["start"].fold))

    expected_weekday_times = expected_missing_weekday_times + [
      { "start": uk_midnight("2024-09-16"), "end": uk_midnight("2024-09-17") },
      { "start": uk_midnight("2024-09-17"), "end": uk_midnight("2024-09-18") }
    ]

    for i in range(len(expected_weekday_times)):
      current_start = expected_weekday_times[i]["start"]
      for j in range(48):
        assert result.historic_weekday_consumption[(i * 48) + j]["start"] == current_start
        assert result.historic_weekday_consumption[(i * 48) + j]["end"] == current_start + timedelta(minutes=30)
        current_start = current_start + timedelta(minutes=30)

    assert result.historic_weekend_consumption is not None
    assert len(result.historic_weekend_consumption) == 48 * 8
    expected_missing_weekend_times.sort(key=lambda x: (x["start"].timestamp(), x["start"].fold))

    expected_weekend_times = expected_missing_weekend_times + [
      { "start": uk_midnight("2024-09-15"), "end": uk_midnight("2024-09-16") }
    ]

    for i in range(len(expected_weekend_times)):
      current_start = expected_weekend_times[i]["start"]
      for j in range(48):
        assert result.historic_weekend_consumption[(i * 48) + j]["start"] == current_start
        assert result.historic_weekend_consumption[(i * 48) + j]["end"] == current_start + timedelta(minutes=30)
        current_start = current_start + timedelta(minutes=30)

    assert saved_weekday_consumptions == result.historic_weekday_consumption
    assert saved_weekend_consumptions == result.historic_weekend_consumption
    
@pytest.mark.asyncio
@pytest.mark.parametrize("include_historic_weekday_data,include_historic_weekend_data",[
  (True, False),
  (False, True),
])
async def test_when_no_data_is_missing_then_consumption_data_is_not_saved(include_historic_weekday_data: bool, include_historic_weekend_data: bool):
  # Arrange
  current = uk_midnight("2024-09-18")

  existing_weekday_consumption_data = (
    create_consumption_data(uk_midnight("2024-08-28"), uk_midnight("2024-08-31")) +
    create_consumption_data(uk_midnight("2024-09-02"), uk_midnight("2024-09-07")) +
    create_consumption_data(uk_midnight("2024-09-09"), uk_midnight("2024-09-14")) +
    create_consumption_data(uk_midnight("2024-09-16"), uk_midnight("2024-09-18"))
  )

  existing_weekend_consumption_data = (
    create_consumption_data(uk_midnight("2024-08-24"), uk_midnight("2024-08-26")) +
    create_consumption_data(uk_midnight("2024-08-31"), uk_midnight("2024-09-02")) +
    create_consumption_data(uk_midnight("2024-09-07"), uk_midnight("2024-09-09")) +
    create_consumption_data(uk_midnight("2024-09-14"), uk_midnight("2024-09-16"))
  )

  data = PreviousConsumptionCoordinatorResult(
    current - timedelta(days=1),
    1,
    create_consumption_data(
      uk_midnight("2024-09-15"),
      uk_midnight("2024-09-18")
    ),
    create_rate_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18"),
      [1, 2]
    ),
    10.1,
    historic_weekday_consumption=existing_weekday_consumption_data if include_historic_weekday_data else None,
    historic_weekend_consumption=existing_weekend_consumption_data if include_historic_weekend_data else None
  )
  previous_data = PreviousConsumptionCoordinatorResult(
    current - timedelta(days=2),
    1,
    create_consumption_data(
      uk_midnight("2024-09-15"),
      uk_midnight("2024-09-18")
    ),
    create_rate_data(
      uk_midnight("2024-09-17"),
      uk_midnight("2024-09-18"),
      [1, 2]
    ),
    10.1,
    historic_weekday_consumption=existing_weekday_consumption_data if include_historic_weekday_data else None,
    historic_weekend_consumption=existing_weekend_consumption_data if include_historic_weekend_data else None
  )
  identifier = "identifier"
  serial_number = "serial_number"

  load_weekday_called = False
  load_weekend_called = False
  async def async_load_historic_consumptions(identifer, serial_number, is_weekday):
    nonlocal load_weekday_called, load_weekend_called
    if is_weekday:
      load_weekday_called = True
    else:
      load_weekend_called = True
    return create_consumption_data(uk_midnight("2024-08-01"), uk_midnight("2024-08-02"))
  
  save_weekday_called = False
  save_weekend_called = False
  async def async_save_historic_consumptions(identifer, serial_number, is_weekday, consumptions):
    nonlocal save_weekday_called, save_weekend_called
    if is_weekday:
      save_weekday_called = True
    else:
      save_weekend_called = True
    return None
  
  requested_consumptions = []
  get_electricity_consumption_called = False
  async def async_mocked_get_electricity_consumption(*args, **kwargs):
    nonlocal requested_consumptions, get_electricity_consumption_called
    get_electricity_consumption_called = True
    requested_client, identifer, serial_number, period_from, period_to = args
    requested_consumptions.append({ "start": period_from, "end": period_to })
    return create_consumption_data(period_from, period_to)

  # Act
  with mock.patch.multiple(OctopusEnergyApiClient, async_get_electricity_consumption=async_mocked_get_electricity_consumption):
    client = OctopusEnergyApiClient("NOT_REAL")
    
    result = await async_enhance_with_historic_consumption(
      current,
      client,
      data,
      previous_data,
      identifier,
      serial_number,
      async_load_historic_consumptions,
      async_save_historic_consumptions
    )

    # Assert
    assert save_weekday_called == (include_historic_weekday_data == False)
    assert save_weekend_called == (include_historic_weekend_data == False)
    assert load_weekday_called == (include_historic_weekday_data == False)
    assert load_weekend_called == (include_historic_weekend_data == False)
    assert get_electricity_consumption_called == True

    assert requested_consumptions is not None
    assert len(requested_consumptions) == (13 if include_historic_weekday_data == False else 0) + (7 if include_historic_weekend_data == False else 0)

    assert result.historic_weekday_consumption is not None
    assert len(result.historic_weekday_consumption) == 48 * 15

    expected_weekday_times = [
      { "start": uk_midnight("2024-08-28"), "end": uk_midnight("2024-08-29") },
      { "start": uk_midnight("2024-08-29"), "end": uk_midnight("2024-08-30") },
      { "start": uk_midnight("2024-08-30"), "end": uk_midnight("2024-08-31") },
      { "start": uk_midnight("2024-09-02"), "end": uk_midnight("2024-09-03") },
      { "start": uk_midnight("2024-09-03"), "end": uk_midnight("2024-09-04") },
      { "start": uk_midnight("2024-09-04"), "end": uk_midnight("2024-09-05") },
      { "start": uk_midnight("2024-09-05"), "end": uk_midnight("2024-09-06") },
      { "start": uk_midnight("2024-09-06"), "end": uk_midnight("2024-09-07") },
      { "start": uk_midnight("2024-09-09"), "end": uk_midnight("2024-09-10") },
      { "start": uk_midnight("2024-09-10"), "end": uk_midnight("2024-09-11") },
      { "start": uk_midnight("2024-09-11"), "end": uk_midnight("2024-09-12") },
      { "start": uk_midnight("2024-09-12"), "end": uk_midnight("2024-09-13") },
      { "start": uk_midnight("2024-09-13"), "end": uk_midnight("2024-09-14") },
      { "start": uk_midnight("2024-09-16"), "end": uk_midnight("2024-09-17") },
      { "start": uk_midnight("2024-09-17"), "end": uk_midnight("2024-09-18") },
    ]

    for i in range(len(expected_weekday_times)):
      current_start = expected_weekday_times[i]["start"]
      for j in range(48):
        assert result.historic_weekday_consumption[(i * 48) + j]["start"] == current_start
        assert result.historic_weekday_consumption[(i * 48) + j]["end"] == current_start + timedelta(minutes=30)
        current_start = current_start + timedelta(minutes=30)

    assert result.historic_weekend_consumption is not None
    assert len(result.historic_weekend_consumption) == 48 * 8

    expected_weekend_times = [
      { "start": uk_midnight("2024-08-24"), "end": uk_midnight("2024-08-25") },
      { "start": uk_midnight("2024-08-25"), "end": uk_midnight("2024-08-26") },
      { "start": uk_midnight("2024-08-31"), "end": uk_midnight("2024-09-01") },
      { "start": uk_midnight("2024-09-01"), "end": uk_midnight("2024-09-02") },
      { "start": uk_midnight("2024-09-07"), "end": uk_midnight("2024-09-08") },
      { "start": uk_midnight("2024-09-08"), "end": uk_midnight("2024-09-09") },
      { "start": uk_midnight("2024-09-14"), "end": uk_midnight("2024-09-15") },
      { "start": uk_midnight("2024-09-15"), "end": uk_midnight("2024-09-16") },
    ]

    for i in range(len(expected_weekend_times)):
      current_start = expected_weekend_times[i]["start"]
      for j in range(48):
        assert result.historic_weekend_consumption[(i * 48) + j]["start"] == current_start
        assert result.historic_weekend_consumption[(i * 48) + j]["end"] == current_start + timedelta(minutes=30)
        current_start = current_start + timedelta(minutes=30)