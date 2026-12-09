"""Manual refresh should fetch through coordinator timers and report failures."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import pytest
import pytest_asyncio

from custom_components.octopus_energy import async_setup
from custom_components.octopus_energy.api_client import ConnectionException
from custom_components.octopus_energy.api_client.intelligent_dispatches import IntelligentDispatches
from custom_components.octopus_energy.const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  DATA_ACCOUNT,
  DATA_REFRESH_COORDINATORS,
  DOMAIN,
)
from custom_components.octopus_energy.coordinators.account import (
  AccountCoordinatorResult,
  async_refresh_account,
)
from custom_components.octopus_energy.coordinators.electricity_rates import (
  ElectricityRatesCoordinatorResult,
  async_refresh_electricity_rates_data,
)
from custom_components.octopus_energy.coordinators.gas_rates import (
  GasRatesCoordinatorResult,
  async_refresh_gas_rates_data,
)
from custom_components.octopus_energy.coordinators.intelligent_dispatches import (
  IntelligentDispatchesCoordinatorResult,
  async_retrieve_intelligent_dispatches,
)
from custom_components.octopus_energy.coordinators.previous_consumption_and_rates import (
  PreviousConsumptionCoordinatorResult,
  async_fetch_consumption_and_rates,
)
from custom_components.octopus_energy.refresh_all import async_refresh_all_account_data
from custom_components.octopus_energy.storage.intelligent_dispatches_history import IntelligentDispatchesHistory
from custom_components.octopus_energy.utils import Tariff
from unit import create_rate_data


@pytest_asyncio.fixture
async def hass(tmp_path):
  instance = HomeAssistant(str(tmp_path))
  instance.config_entries = ConfigEntries(instance, {})
  await instance.config_entries.async_initialize()
  if hasattr(dr, "async_setup"):
    dr.async_setup(instance)
  await dr.async_load(instance)
  await er.async_load(instance)
  instance.auth = await auth_manager_from_config(instance, [], [])
  assert await async_setup(instance, {})
  yield instance
  await instance.async_stop(force=True)


class DummyCoordinator:
  """A small coordinator that obeys its result's timer like the real ones."""

  def __init__(self, previous, replacement=None):
    self.data = previous
    self.replacement = replacement
    self.last_update_success = True
    self.calls = 0

  async def async_refresh(self):
    self.calls += 1
    if self.data.next_refresh <= datetime.now(timezone.utc):
      self.data = self.replacement or SimpleNamespace(last_error=None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
  ("prior_error", "request_count", "expected_status"),
  [
    (None, 1, "unchanged"),
    (RuntimeError("upstream failed"), 1, "failed"),
    (None, 20, "failed"),
  ],
)
async def test_refresh_all_reports_recent_dispatches_without_hiding_errors(
    prior_error, request_count, expected_status):
  checked_at = datetime.now(timezone.utc)
  request_time = checked_at
  account_info = {"id": "A-ONE"}
  previous = IntelligentDispatchesCoordinatorResult(
    checked_at - timedelta(seconds=1),
    1,
    IntelligentDispatches("SMART_CONTROL_IN_PROGRESS", [], []),
    IntelligentDispatchesHistory([]),
    request_count,
    checked_at,
    last_error=prior_error,
  )
  original_due = previous.next_refresh
  client = Mock(async_get_intelligent_dispatches=AsyncMock())

  class DispatchCoordinator:
    data = previous

    async def refresh_dispatches(self):
      self.data = await async_retrieve_intelligent_dispatches(
        request_time, client, account_info, None,
        self.data, False, True, True,
      )

  coordinator = DispatchCoordinator()
  account_data = {
    DATA_REFRESH_COORDINATORS: [(2, "intelligent_dispatches", coordinator)],
  }

  # A prior manual request can already have hit the same cooldown.
  for _ in range(2):
    result = await async_refresh_all_account_data(account_data)
    assert result["results"] == [{"category": "intelligent_dispatches", "status": expected_status}]
    assert result["counts"]["failed"] == (expected_status == "failed")
  if expected_status == "unchanged":
    account_info = None
    request_time = checked_at + timedelta(minutes=2)
    prior_cooldown = coordinator.data
    result = await async_refresh_all_account_data(account_data)
    assert coordinator.data is prior_cooldown
    assert result["results"] == [{"category": "intelligent_dispatches", "status": "failed"}]
  assert coordinator.data.last_error is not None
  assert previous.next_refresh == original_due
  client.async_get_intelligent_dispatches.assert_not_awaited()


def account_entry(account_id):
  return SimpleNamespace(
    entry_id=f"entry-{account_id}",
    state=ConfigEntryState.LOADED,
    data={CONFIG_KIND: CONFIG_KIND_ACCOUNT, CONFIG_ACCOUNT_ID: account_id},
  )


async def call_service(hass, account_id=None, context=None):
  return await hass.services.async_call(
    DOMAIN,
    "refresh_all_data",
    {CONFIG_ACCOUNT_ID: account_id} if account_id else {},
    blocking=True,
    return_response=True,
    context=context,
  )


@pytest.mark.asyncio
async def test_refresh_service_is_admin_only_scoped_and_rate_limited(hass, monkeypatch):
  entries = [account_entry("A-ONE"), account_entry("A-TWO")]
  monkeypatch.setattr(ConfigEntries, "async_entries", lambda self, domain, include_ignore=False: entries)
  due = datetime.now(timezone.utc) + timedelta(hours=1)
  first = DummyCoordinator(SimpleNamespace(next_refresh=due, last_error=None))
  second = DummyCoordinator(SimpleNamespace(next_refresh=due, last_error=None))
  hass.data[DOMAIN] = {
    "A-ONE": {DATA_REFRESH_COORDINATORS: [(0, "account", first)]},
    "A-TWO": {DATA_REFRESH_COORDINATORS: [(0, "account", second)]},
  }
  events = []
  hass.bus.async_listen(f"{DOMAIN}_refresh_all", events.append)
  admin = await hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
  user = await hass.auth.async_create_user("User", group_ids=[GROUP_ID_USER])

  with pytest.raises(Unauthorized):
    await call_service(hass, "A-ONE", Context(user_id=user.id))
  assert first.calls == second.calls == 0

  response = await call_service(hass, "A-ONE", Context(user_id=admin.id))
  assert response["dashboard_refresh_requested"] is True
  assert len(response["accounts"]) == 1
  assert response["accounts"][0]["account_id"] == "A-ONE"
  assert response["accounts"][0]["counts"]["refreshed"] == 1
  assert first.calls == 1 and second.calls == 0
  await hass.async_block_till_done()
  assert len(events) == 1

  with pytest.raises(ServiceValidationError, match="refreshed recently"):
    await call_service(hass, "A-ONE", Context(user_id=admin.id))
  assert first.calls == 1

  other = await call_service(hass, "A-TWO", Context(user_id=admin.id))
  assert other["accounts"][0]["account_id"] == "A-TWO"
  assert second.calls == 1
  with pytest.raises(ServiceValidationError, match="No matching loaded"):
    await call_service(hass, "A-MISSING", Context(user_id=admin.id))


@pytest.mark.asyncio
async def test_refresh_service_awaits_derived_sensor_update_before_dashboard_event(hass, monkeypatch):
  entry = account_entry("A-ONE")
  monkeypatch.setattr(ConfigEntries, "async_entries", lambda self, domain, include_ignore=False: [entry])
  due = datetime.now(timezone.utc) + timedelta(hours=1)
  coordinator = DummyCoordinator(SimpleNamespace(next_refresh=due, last_error=None))
  hass.data[DOMAIN] = {"A-ONE": {DATA_REFRESH_COORDINATORS: [(0, "account", coordinator)]}}

  def registry_entity(entity_id, unique_id, *, platform=DOMAIN, disabled_by=None):
    return SimpleNamespace(
      entity_id=entity_id,
      unique_id=unique_id,
      domain=entity_id.split(".", 1)[0],
      platform=platform,
      disabled_by=disabled_by,
    )

  usage = registry_entity("sensor.test_previous_accumulative_consumption", "test_previous_accumulative_consumption")
  baseline = registry_entity("sensor.test_baseline", "test_baseline")
  unrelated = registry_entity("sensor.test_current_rate", "test_current_rate")
  wrong_platform = registry_entity("sensor.other_previous_accumulative_cost", "other_previous_accumulative_cost", platform="other")
  disabled = registry_entity("sensor.disabled_previous_accumulative_cost", "disabled_previous_accumulative_cost", disabled_by="user")
  no_state = registry_entity("sensor.missing_previous_accumulative_cost", "missing_previous_accumulative_cost")
  wrong_domain = registry_entity("binary_sensor.test_previous_accumulative_cost", "test_previous_accumulative_cost")
  entities = [usage, baseline, unrelated, wrong_platform, disabled, no_state, wrong_domain]
  monkeypatch.setattr(er, "async_entries_for_config_entry", lambda registry, entry_id: entities if entry_id == entry.entry_id else [])
  for entity in entities:
    if entity is not no_state:
      hass.states.async_set(entity.entity_id, "on")

  timeline = []
  update_started = asyncio.Event()
  release_update = asyncio.Event()

  async def update_entity(call):
    timeline.append(("update_started", call.data["entity_id"]))
    update_started.set()
    await release_update.wait()
    timeline.append(("update_finished", call.data["entity_id"]))

  hass.services.async_register("homeassistant", "update_entity", update_entity)
  hass.bus.async_listen(f"{DOMAIN}_refresh_all", lambda event: timeline.append(("dashboard_event", None)))

  refresh_task = asyncio.create_task(call_service(hass, "A-ONE"))
  await asyncio.wait_for(update_started.wait(), 2)
  assert not refresh_task.done()
  assert not any(item[0] == "dashboard_event" for item in timeline)
  release_update.set()
  result = await refresh_task
  await hass.async_block_till_done()

  assert timeline == [
    ("update_started", [usage.entity_id, baseline.entity_id]),
    ("update_finished", [usage.entity_id, baseline.entity_id]),
    ("dashboard_event", None),
  ]
  assert result["accounts"][0]["derived_sensors_refreshed"] == 2


@pytest.mark.asyncio
async def test_refresh_forces_account_when_coordinator_has_not_primed_data():
  checked_at = datetime.now(timezone.utc)
  account = {"electricity_meter_points": [], "gas_meter_points": []}
  previous = AccountCoordinatorResult(checked_at, 1, account)
  original_due = previous.next_refresh
  client = Mock(async_get_account=AsyncMock(return_value=account), async_get_product=AsyncMock())
  runtime = {DATA_ACCOUNT: previous}

  class AccountCoordinator:
    data = None
    last_update_success = True

    async def async_refresh(self):
      refreshed = await async_refresh_account(
        checked_at + timedelta(minutes=1), client, "A-ONE", runtime[DATA_ACCOUNT],
        lambda: None, lambda: None, lambda *args: None,
        lambda *args: None, lambda *args: None, lambda *args: None,
      )
      runtime[DATA_ACCOUNT] = refreshed
      self.data = refreshed

  coordinator = AccountCoordinator()
  runtime[DATA_REFRESH_COORDINATORS] = [(0, "account", coordinator)]

  result = await async_refresh_all_account_data(runtime)

  client.async_get_account.assert_awaited_once_with("A-ONE")
  assert result["results"] == [{"category": "account", "status": "refreshed"}]
  assert runtime[DATA_ACCOUNT].last_evaluated > previous.last_evaluated
  assert previous.next_refresh == original_due


@pytest.mark.asyncio
async def test_refresh_forces_consumption_and_preserves_cached_values_on_failure():
  checked_at = datetime.now(timezone.utc)
  cached = [{"start": checked_at - timedelta(days=1), "end": checked_at - timedelta(days=1, minutes=-30), "value": 1.25}]
  previous = PreviousConsumptionCoordinatorResult(checked_at, 1, cached, [], None)
  original_due = previous.next_refresh
  client = Mock(async_get_electricity_consumption=AsyncMock(return_value=[]))

  class ConsumptionCoordinator:
    data = previous
    last_update_success = True

    async def async_refresh(self):
      self.data = await async_fetch_consumption_and_rates(
        self.data, checked_at + timedelta(minutes=1),
        {"electricity_meter_points": [], "gas_meter_points": []},
        client, "1234567890000", "SERIAL", True, True, lambda *_: None,
      )

  coordinator = ConsumptionCoordinator()
  runtime = {DATA_REFRESH_COORDINATORS: [(4, "previous_consumption", coordinator)]}
  result = await async_refresh_all_account_data(runtime)
  client.async_get_electricity_consumption.assert_awaited_once()
  assert result["results"] == [{"category": "previous_consumption", "status": "refreshed"}]
  assert coordinator.data.consumption == cached
  assert previous.next_refresh == original_due

  failed_client = Mock(async_get_electricity_consumption=AsyncMock(side_effect=ConnectionException("offline")))
  after_failure = DummyCoordinator(SimpleNamespace(next_refresh=checked_at + timedelta(hours=1), last_error=None))

  class FailingConsumptionCoordinator:
    data = previous
    last_update_success = True

    async def async_refresh(self):
      self.data = await async_fetch_consumption_and_rates(
        self.data, checked_at + timedelta(minutes=2),
        {"electricity_meter_points": [], "gas_meter_points": []},
        failed_client, "1234567890000", "SERIAL", True, True, lambda *_: None,
      )

  failing = FailingConsumptionCoordinator()
  runtime = {DATA_REFRESH_COORDINATORS: [
    (4, "previous_consumption", failing), (5, "independent", after_failure),
  ]}
  result = await async_refresh_all_account_data(runtime)
  failed_client.async_get_electricity_consumption.assert_awaited_once()
  assert result["results"] == [
    {"category": "previous_consumption", "status": "failed"},
    {"category": "independent", "status": "refreshed"},
  ]
  assert failing.data.consumption == cached
  assert failing.data.last_error is not None
  assert previous.next_refresh == original_due


@pytest.mark.asyncio
async def test_force_rates_requeries_even_when_cached_spans_cover_the_period():
  checked_at = datetime(2023, 7, 14, 10, 30, tzinfo=timezone.utc)
  start = datetime(2023, 7, 13, 0, tzinfo=timezone.utc)
  end = datetime(2023, 7, 16, 0, tzinfo=timezone.utc)
  tariff = Tariff("FIXED", "E-1R-FIXED-A")
  cached_rates = create_rate_data(start, end, [10], tariff.code)
  changed_rates = create_rate_data(start, end, [12], tariff.code)
  previous = ElectricityRatesCoordinatorResult(checked_at, 1, cached_rates)
  client = Mock(async_get_electricity_rates=AsyncMock(return_value=changed_rates))
  arguments = (
    checked_at, client, {}, "1234567890000", "SERIAL", True, False,
    previous, None, lambda *_: None,
  )

  ordinary = await async_refresh_electricity_rates_data(*arguments, tariff_override=tariff)
  assert ordinary is previous
  client.async_get_electricity_rates.assert_not_awaited()

  forced = await async_refresh_electricity_rates_data(
    *arguments, tariff_override=tariff, force_refresh=True,
  )
  client.async_get_electricity_rates.assert_awaited_once()
  sent_start, sent_end = client.async_get_electricity_rates.await_args.args[-2:]
  assert (sent_start, sent_end) == (start, end)
  assert forced.rates[0]["value_inc_vat"] == 12


@pytest.mark.asyncio
async def test_force_electricity_rates_keeps_cached_slots_missing_from_api_response():
  checked_at = datetime(2023, 7, 14, 10, 30, tzinfo=timezone.utc)
  start = datetime(2023, 7, 13, 0, tzinfo=timezone.utc)
  end = datetime(2023, 7, 16, 0, tzinfo=timezone.utc)
  tariff = Tariff("FIXED", "E-1R-FIXED-A")
  cached = create_rate_data(start, end, [10], tariff.code)
  changed = {**cached[7], "value_inc_vat": 12}
  client = Mock(async_get_electricity_rates=AsyncMock(return_value=[changed]))
  previous = ElectricityRatesCoordinatorResult(checked_at, 1, cached)

  result = await async_refresh_electricity_rates_data(
    checked_at, client, {}, "1234567890000", "SERIAL", True, False,
    previous, None, lambda *_: None,
    tariff_override=tariff, force_refresh=True,
  )

  client.async_get_electricity_rates.assert_awaited_once()
  assert client.async_get_electricity_rates.await_args.args[-2:] == (start, end)
  assert [rate["start"] for rate in result.rates] == [rate["start"] for rate in cached]
  assert [rate["value_inc_vat"] for rate in result.rates] == [
    12 if index == 7 else 10 for index in range(len(cached))
  ]


@pytest.mark.asyncio
async def test_force_gas_rates_keeps_cached_slots_missing_from_api_response():
  checked_at = datetime(2023, 7, 14, 10, 30, tzinfo=timezone.utc)
  start = datetime(2023, 7, 13, 0, tzinfo=timezone.utc)
  end = datetime(2023, 7, 16, 0, tzinfo=timezone.utc)
  tariff_code = "G-1R-FIXED-A"
  cached = create_rate_data(start, end, [10], tariff_code)
  changed = {**cached[7], "value_inc_vat": 12}
  client = Mock(async_get_gas_rates=AsyncMock(return_value=[changed]))
  previous = GasRatesCoordinatorResult(checked_at, 1, cached)
  account = {"gas_meter_points": [{
    "mprn": "1234567890",
    "meters": [{"serial_number": "SERIAL"}],
    "agreements": [{
      "start": "2023-07-01T00:00:00+00:00",
      "end": "2023-08-01T00:00:00+00:00",
      "tariff_code": tariff_code,
      "product_code": "FIXED",
    }],
  }]}

  result = await async_refresh_gas_rates_data(
    checked_at, client, account, "1234567890", "SERIAL", previous,
    lambda *_: None, force_refresh=True,
  )

  client.async_get_gas_rates.assert_awaited_once()
  assert client.async_get_gas_rates.await_args.args[-2:] == (start, end)
  assert [rate["start"] for rate in result.rates] == [rate["start"] for rate in cached]
  assert [rate["value_inc_vat"] for rate in result.rates] == [
    12 if index == 7 else 10 for index in range(len(cached))
  ]
