"""Account setup, service authorization and entity migration regressions."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

from homeassistant import loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame, issue_registry as ir
from homeassistant.helpers.storage import Store
import pytest
import pytest_asyncio

from custom_components import octopus_energy
from custom_components.octopus_energy import config_flow
from custom_components.octopus_energy.api_client import AuthenticationException, ConnectionException, ServerException
from custom_components.octopus_energy.api_client.intelligent_device import IntelligentDevice
from custom_components.octopus_energy.const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_COST_TRACKER_NAME,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_KIND_COST_TRACKER,
  CONFIG_MAIN_API_KEY,
  CONFIG_VERSION,
  DATA_ACCOUNT,
  DATA_ACCOUNT_COORDINATOR,
  DATA_CLIENT,
  DATA_INTELLIGENT_DEVICE_COORDINATOR,
  DATA_INTELLIGENT_DEVICES,
  DOMAIN,
)
from custom_components.octopus_energy.coordinators import account, intelligent_device
from custom_components.octopus_energy.cost_tracker.base import get_cost_tracker_unique_id


ACCOUNT = "A-FIXTURE0"
EMPTY_ACCOUNT = {"electricity_meter_points": [], "gas_meter_points": []}


@pytest_asyncio.fixture
async def hass(tmp_path, monkeypatch):
  instance = HomeAssistant(str(tmp_path))
  loader.async_setup(instance)
  monkeypatch.setattr(frame._hass, "hass", instance)
  instance.config_entries = ConfigEntries(instance, {})
  await instance.config_entries.async_initialize()
  if hasattr(dr, "async_setup"):
    dr.async_setup(instance)
  await dr.async_load(instance)
  await er.async_load(instance)
  await ir.async_load(instance)
  instance.auth = await auth_manager_from_config(instance, [], [])
  assert await octopus_energy.async_setup(instance, {})
  yield instance
  await instance.async_stop(force=True)


def config_entry(hass, kind, **data):
  entry = ConfigEntry(
    domain=DOMAIN, title="Fixture", source="user", version=CONFIG_VERSION, minor_version=1,
    data={CONFIG_KIND: kind, CONFIG_ACCOUNT_ID: ACCOUNT, **data}, options={},
    discovery_keys=MappingProxyType({}), subentries_data=None, unique_id=None,
  )
  entry.supports_unload = True
  entry.supports_remove_device = True
  hass.config_entries._entries[entry.entry_id] = entry
  return entry


async def setup_entry(hass, monkeypatch, entry):
  # Keep Home Assistant's state transition and the integration's setup path real.
  monkeypatch.setattr(ConfigEntry, "async_migrate", AsyncMock(return_value=True))
  monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", AsyncMock())
  package = Path(octopus_energy.__file__).parent
  manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
  integration = loader.Integration(hass, octopus_energy.__name__, package, manifest, {path.name for path in package.iterdir()})
  hass.data[loader.DATA_INTEGRATIONS][DOMAIN] = integration
  async with entry.setup_lock:
    await entry.async_setup(hass, integration=integration)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["clear_all_cache_files", "purge_invalid_external_statistic_ids"])
async def test_non_admin_cannot_clear_cache_or_purge_statistics(hass, monkeypatch, action):
  await hass.auth.async_create_user("Administrator", group_ids=[GROUP_ID_ADMIN])
  user = await hass.auth.async_create_user("Regular user", group_ids=[GROUP_ID_USER])
  clear_cache = Mock(return_value=0)
  find_statistics = Mock(return_value=[])
  monkeypatch.setattr(octopus_energy, "clear_cache_files", clear_cache)
  monkeypatch.setattr(octopus_energy, "get_statistic_ids_to_remove", find_statistics)

  with pytest.raises(Unauthorized):
    await hass.services.async_call(DOMAIN, action, blocking=True, context=Context(user_id=user.id))

  clear_cache.assert_not_called()
  find_statistics.assert_not_called()


@pytest.mark.asyncio
async def test_account_setup_retry_closes_and_removes_client(hass, monkeypatch):
  client = SimpleNamespace(
    async_get_account=AsyncMock(side_effect=ConnectionException("fixture connection interruption")),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})

  await setup_entry(hass, monkeypatch, entry)

  assert entry.state is ConfigEntryState.SETUP_RETRY
  assert DATA_CLIENT not in hass.data[DOMAIN].get(ACCOUNT, {})
  client.async_get_account.assert_awaited_once_with(ACCOUNT)
  client.async_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_account_loads_without_intelligent_devices_when_the_api_and_cache_are_unavailable(hass, monkeypatch):
  client = SimpleNamespace(
    async_get_account=AsyncMock(return_value=EMPTY_ACCOUNT),
    async_get_intelligent_devices=AsyncMock(side_effect=ServerException("fixture device query outage")),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  for coordinator in (
    "async_setup_account_info_coordinator", "async_setup_power_up_down_coordinators", "async_setup_intelligent_devices_coordinator",
  ):
    monkeypatch.setattr(octopus_energy, coordinator, AsyncMock())
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})
  assert await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT) is None

  await setup_entry(hass, monkeypatch, entry)

  assert entry.state is ConfigEntryState.LOADED
  assert hass.data[DOMAIN][ACCOUNT][DATA_INTELLIGENT_DEVICES].devices == []
  assert hass.data[DOMAIN][ACCOUNT][DATA_CLIENT] is client
  client.async_get_intelligent_devices.assert_awaited_once_with(ACCOUNT, known_device_ids=frozenset())


@pytest.mark.asyncio
async def test_first_intelligent_device_is_discovered_saved_and_reloads_once(hass, monkeypatch):
  device = IntelligentDevice(
    "fixture-vehicle", None, "Tesla", "Model 3", 50, None, "ELECTRIC_VEHICLES",
    capabilities=frozenset({"FlexSuspendDeviceCapability"}),
  )
  client = SimpleNamespace(
    async_get_account=AsyncMock(return_value=EMPTY_ACCOUNT),
    async_get_intelligent_devices=AsyncMock(side_effect=[[], [device]]),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  reload = Mock()
  monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})

  await setup_entry(hass, monkeypatch, entry)

  runtime = hass.data[DOMAIN][ACCOUNT]
  coordinator = runtime[DATA_INTELLIGENT_DEVICE_COORDINATOR]
  assert coordinator._unsub_refresh is not None
  assert runtime[DATA_INTELLIGENT_DEVICES].devices == []
  current = runtime[DATA_INTELLIGENT_DEVICES].next_refresh + timedelta(minutes=1)
  monkeypatch.setattr(intelligent_device, "now", lambda: current)
  await coordinator.async_refresh()
  await coordinator.async_refresh()

  assert runtime[DATA_INTELLIGENT_DEVICES].devices == [device]
  cached, = await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT)
  assert cached.to_dict() == device.to_dict()
  assert client.async_get_intelligent_devices.await_count == 2
  reload.assert_called_once_with(entry.entry_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("capabilities, expect_reload", [
  ({"FlexSuspendDeviceCapability", "FlexReauthenticateDeviceCapability"}, False),
  ({"FlexUpdatePreferencesCapability"}, True),
])
async def test_device_capabilities_are_cached_and_reload_only_if_controls_change(hass, monkeypatch, capabilities, expect_reload):
  old = IntelligentDevice("fixture-vehicle", "TESLA", "Tesla", "Model 3", 50, None, "ELECTRIC_VEHICLES")
  live = IntelligentDevice(
    old.id, None, old.make, old.model, 50, None, old.device_type,
    capabilities=frozenset({"FlexSuspendDeviceCapability"}),
  )
  refreshed = IntelligentDevice(
    old.id, None, old.make, old.model, 50, None, old.device_type,
    capabilities=frozenset(capabilities),
  )
  await octopus_energy.async_save_cached_intelligent_devices(hass, ACCOUNT, [old])
  client = SimpleNamespace(
    async_get_account=AsyncMock(return_value=EMPTY_ACCOUNT),
    async_get_intelligent_devices=AsyncMock(side_effect=[[live], [refreshed]]),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  reload = Mock()
  monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})

  await setup_entry(hass, monkeypatch, entry)

  cached, = await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT)
  assert entry.state is ConfigEntryState.LOADED
  client.async_get_intelligent_devices.assert_awaited_once_with(ACCOUNT, known_device_ids=frozenset({old.id}))
  assert cached.provider == "TESLA"
  assert cached.capabilities == {"FlexSuspendDeviceCapability"}

  runtime = hass.data[DOMAIN][ACCOUNT]
  current = runtime[DATA_INTELLIGENT_DEVICES].next_refresh + timedelta(minutes=1)
  monkeypatch.setattr(intelligent_device, "now", lambda: current)
  await runtime[DATA_INTELLIGENT_DEVICE_COORDINATOR].async_refresh()
  await runtime[DATA_INTELLIGENT_DEVICE_COORDINATOR].async_refresh()

  cached, = await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT)
  assert cached.provider == "TESLA"
  assert cached.capabilities == capabilities
  if expect_reload:
    reload.assert_called_once_with(entry.entry_id)
  else:
    reload.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("reinitialise", [False, True])
async def test_device_provider_survives_absence_from_active_roster(hass, monkeypatch, reinitialise):
  old = IntelligentDevice("fixture-vehicle", "TESLA", "Tesla", "Model 3", 50, None, "ELECTRIC_VEHICLES")
  live = IntelligentDevice(old.id, None, old.make, old.model, 50, None, old.device_type, capabilities=frozenset())
  returned = IntelligentDevice(old.id, None, old.make, old.model, 50, None, old.device_type, capabilities=frozenset())
  await octopus_energy.async_save_cached_intelligent_devices(hass, ACCOUNT, [old])
  client = SimpleNamespace(
    async_get_account=AsyncMock(return_value=EMPTY_ACCOUNT),
    async_get_intelligent_devices=AsyncMock(side_effect=[[live], [], [returned]]),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})
  await setup_entry(hass, monkeypatch, entry)
  runtime = hass.data[DOMAIN][ACCOUNT]
  coordinator = runtime[DATA_INTELLIGENT_DEVICE_COORDINATOR]

  current = runtime[DATA_INTELLIGENT_DEVICES].next_refresh + timedelta(minutes=1)
  monkeypatch.setattr(intelligent_device, "now", lambda: current)
  await coordinator.async_refresh()

  assert runtime[DATA_INTELLIGENT_DEVICES].devices == []
  assert await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT) == []
  current = runtime[DATA_INTELLIGENT_DEVICES].next_refresh + timedelta(minutes=1)
  if reinitialise:
    await octopus_energy.async_register_intelligent_devices(hass, dict(entry.data), current, ACCOUNT, False)
  else:
    await coordinator.async_refresh()

  assert returned.provider == "TESLA"
  assert runtime[DATA_INTELLIGENT_DEVICES].devices == [returned]
  cached, = await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT)
  assert cached.provider == "TESLA"
  assert client.async_get_intelligent_devices.await_args.kwargs["known_device_ids"] == {old.id}


@pytest.mark.asyncio
async def test_failed_provider_migration_preserves_previous_roster_on_disk(hass, monkeypatch):
  old = IntelligentDevice("fixture-vehicle", "TESLA", "Tesla", "Model 3", 50, None, "ELECTRIC_VEHICLES")
  await octopus_energy.async_save_cached_intelligent_devices(hass, ACCOUNT, [old])
  save = Store.async_save

  async def omit_provider_write(store, data):
    if not store.key.endswith("_intelligent_device_providers"):
      await save(store, data)

  monkeypatch.setattr(Store, "async_save", omit_provider_write)
  client = SimpleNamespace(
    async_get_account=AsyncMock(return_value=EMPTY_ACCOUNT),
    async_get_intelligent_devices=AsyncMock(return_value=[]),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})

  await setup_entry(hass, monkeypatch, entry)

  assert hass.data[DOMAIN][ACCOUNT][DATA_INTELLIGENT_DEVICES].devices == []
  cached, = await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT)
  assert cached.id == old.id
  assert cached.provider == old.provider

  # The first write failed, but a later successful poll can finish migration
  # before replacing the stale active roster with the current empty one.
  monkeypatch.setattr(Store, "async_save", save)
  runtime = hass.data[DOMAIN][ACCOUNT]
  coordinator = runtime[DATA_INTELLIGENT_DEVICE_COORDINATOR]
  current = runtime[DATA_INTELLIGENT_DEVICES].next_refresh + timedelta(minutes=1)
  monkeypatch.setattr(intelligent_device, "now", lambda: current)
  await coordinator.async_refresh()

  assert runtime[DATA_INTELLIGENT_DEVICES].devices == []
  assert await octopus_energy.async_load_cached_intelligent_devices(hass, ACCOUNT) == []
  provider_store = Store(hass, 1, f"octopus_energy.{ACCOUNT}_intelligent_device_providers")
  assert await provider_store.async_load() == {old.id: old.provider}

  returned = IntelligentDevice(old.id, None, old.make, old.model, 50, None, old.device_type)
  client.async_get_intelligent_devices.return_value = [returned]
  current = runtime[DATA_INTELLIGENT_DEVICES].next_refresh + timedelta(minutes=1)
  await coordinator.async_refresh()

  assert returned.provider == old.provider
  assert runtime[DATA_INTELLIGENT_DEVICES].devices == [returned]


@pytest.mark.asyncio
async def test_startup_account_cache_retries_soon_and_persists_live_recovery(hass, monkeypatch):
  live_account = {**EMPTY_ACCOUNT, "snapshot": "new"}
  client = SimpleNamespace(
    async_get_account=AsyncMock(side_effect=[ConnectionException("fixture outage"), live_account]),
    async_get_intelligent_devices=AsyncMock(return_value=[]),
    async_close=AsyncMock(),
  )
  await octopus_energy.async_save_cached_account(hass, ACCOUNT, EMPTY_ACCOUNT)
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})

  await setup_entry(hass, monkeypatch, entry)

  runtime = hass.data[DOMAIN][ACCOUNT]
  cached = runtime[DATA_ACCOUNT]
  assert cached.account == EMPTY_ACCOUNT
  assert isinstance(cached.last_error, ConnectionException)
  assert cached.next_refresh <= cached.last_evaluated + timedelta(minutes=1)
  monkeypatch.setattr(account, "now", lambda: cached.next_refresh)

  await runtime[DATA_ACCOUNT_COORDINATOR].async_refresh()

  assert runtime[DATA_ACCOUNT].account == live_account
  assert runtime[DATA_ACCOUNT].last_error is None
  assert await octopus_energy.async_load_cached_account(hass, ACCOUNT) == live_account


@pytest.mark.asyncio
@pytest.mark.parametrize("discovery_failed", [False, True])
async def test_startup_heat_pump_retry_caches_recovered_data_before_reload(hass, monkeypatch, discovery_failed):
  euid = "fixture-heat-pump"
  heat_pump = octopus_energy.mock_heat_pump_status_and_configuration()
  client = SimpleNamespace(
    async_get_account=AsyncMock(return_value={**EMPTY_ACCOUNT, "property_ids": ["fixture-property"]}),
    async_get_intelligent_devices=AsyncMock(return_value=[]),
    async_get_heat_pump_ids=AsyncMock(return_value=[euid]),
    async_get_heat_pump_configuration_and_status=AsyncMock(return_value=heat_pump),
    async_close=AsyncMock(),
  )
  if discovery_failed:
    client.async_get_heat_pump_ids.side_effect = [ServerException("fixture outage"), [euid]]
  else:
    client.async_get_heat_pump_configuration_and_status.side_effect = [None, heat_pump]
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  cancel_retry = Mock()
  schedule_retry = Mock(return_value=cancel_retry)
  monkeypatch.setattr(octopus_energy, "async_track_time_interval", schedule_retry)
  reload = Mock()
  monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})

  await setup_entry(hass, monkeypatch, entry)
  assert entry.state is ConfigEntryState.LOADED
  assert await octopus_energy.async_load_cached_heat_pump(hass, ACCOUNT, euid) is None
  schedule_retry.assert_called_once()
  retry = schedule_retry.call_args.args[1]

  await retry(None)

  assert await octopus_energy.async_load_cached_heat_pump(hass, ACCOUNT, euid) == heat_pump
  assert await octopus_energy.async_load_cached_heat_pump_ids(hass, ACCOUNT) == [euid]
  cancel_retry.assert_called_once()
  reload.assert_called_once_with(entry.entry_id)


async def setup_account_reauth(hass, monkeypatch):
  client = SimpleNamespace(
    async_get_account=AsyncMock(side_effect=[EMPTY_ACCOUNT, AuthenticationException("fixture auth failure", []), EMPTY_ACCOUNT]),
    async_get_intelligent_devices=AsyncMock(return_value=[]),
    async_close=AsyncMock(),
  )
  monkeypatch.setattr(octopus_energy, "OctopusEnergyApiClient", Mock(return_value=client))
  monkeypatch.setattr(octopus_energy, "async_setup_power_up_down_coordinators", AsyncMock())
  monkeypatch.setattr(octopus_energy, "async_setup_intelligent_devices_coordinator", AsyncMock())
  entry = config_entry(hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "fixture-key"})
  await setup_entry(hass, monkeypatch, entry)
  assert entry.state is ConfigEntryState.LOADED
  runtime = hass.data[DOMAIN][ACCOUNT]
  current = runtime[DATA_ACCOUNT].last_evaluated + timedelta(days=1)
  monkeypatch.setattr(account, "now", lambda: current)
  return entry, runtime[DATA_ACCOUNT_COORDINATOR]


def auth_flows(hass, entry):
  return list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.asyncio
@pytest.mark.parametrize("external_reauth_uses_same_entry", [False, True])
async def test_recovery_only_dismisses_runtime_reauth_for_its_own_entry(hass, monkeypatch, external_reauth_uses_same_entry):
  entry, coordinator = await setup_account_reauth(hass, monkeypatch)
  external_entry = entry if external_reauth_uses_same_entry else config_entry(
    hass, CONFIG_KIND_ACCOUNT, **{CONFIG_MAIN_API_KEY: "other-fixture-key", CONFIG_ACCOUNT_ID: "A-OTHER000"},
  )
  external_entry.async_start_reauth(hass)
  await hass.async_block_till_done()
  external_flow, = auth_flows(hass, external_entry)

  await coordinator.async_refresh()
  await hass.async_block_till_done()
  if not external_reauth_uses_same_entry:
    runtime_flow, = auth_flows(hass, entry)
    assert runtime_flow["context"][account.ACCOUNT_REFRESH_REAUTH] is True
    issue = ir.async_get(hass).async_get_issue("homeassistant", f"config_entry_reauth_{DOMAIN}_{entry.entry_id}")
    assert issue.data["flow_id"] == runtime_flow["flow_id"]
  else:
    assert auth_flows(hass, entry) == [external_flow]

  await coordinator.async_refresh()
  await hass.async_block_till_done()

  if not external_reauth_uses_same_entry:
    assert auth_flows(hass, entry) == []
    assert ir.async_get(hass).async_get_issue("homeassistant", f"config_entry_reauth_{DOMAIN}_{entry.entry_id}") is None
  assert auth_flows(hass, external_entry) == [external_flow]


@pytest.mark.asyncio
async def test_pending_runtime_reauth_does_not_open_after_account_recovers(hass, monkeypatch):
  entry, coordinator = await setup_account_reauth(hass, monkeypatch)
  flows = hass.config_entries.flow
  create_flow = flows.async_create_flow
  starting = asyncio.Event()
  resume = asyncio.Event()

  async def delay_creation(*args, **kwargs):
    starting.set()
    await resume.wait()
    return await create_flow(*args, **kwargs)

  monkeypatch.setattr(flows, "async_create_flow", delay_creation)
  try:
    await coordinator.async_refresh()
    await asyncio.wait_for(starting.wait(), 3)
    await coordinator.async_refresh()
  finally:
    resume.set()
  await hass.async_block_till_done()

  assert auth_flows(hass, entry) == []
  assert ir.async_get(hass).async_get_issue("homeassistant", f"config_entry_reauth_{DOMAIN}_{entry.entry_id}") is None


@pytest.mark.asyncio
async def test_recovery_does_not_interrupt_credentials_submitted_to_a_runtime_prompt(hass, monkeypatch):
  entry, coordinator = await setup_account_reauth(hass, monkeypatch)
  started = asyncio.Event()
  resume = asyncio.Event()

  async def validate(account_id, key):
    started.set()
    await resume.wait()
    return "invalid_auth"

  monkeypatch.setattr(config_flow, "async_validate_account_credentials", validate)
  await coordinator.async_refresh()
  await hass.async_block_till_done()
  flow, = auth_flows(hass, entry)
  user_step = asyncio.create_task(hass.config_entries.flow.async_configure(flow["flow_id"], {CONFIG_MAIN_API_KEY: "replacement"}))
  try:
    await asyncio.wait_for(started.wait(), 3)
    await coordinator.async_refresh()
    assert auth_flows(hass, entry)[0]["flow_id"] == flow["flow_id"]
  finally:
    resume.set()
    result = await user_step

  assert result["errors"][CONFIG_MAIN_API_KEY] == "invalid_auth"


@pytest.mark.asyncio
async def test_cost_tracker_migrates_to_entry_key_and_preserves_existing_entity_id(hass, monkeypatch):
  name = "EV usage"
  entry = config_entry(hass, CONFIG_KIND_COST_TRACKER, **{CONFIG_COST_TRACKER_NAME: name})
  registry = er.async_get(hass)
  old_unique_id = get_cost_tracker_unique_id(name, "peak", "month")
  existing = registry.async_get_or_create(
    "sensor", DOMAIN, old_unique_id, config_entry=entry, suggested_object_id="my_existing_ev_cost",
  )
  hass.data[DOMAIN] = {ACCOUNT: {DATA_ACCOUNT: SimpleNamespace(account=EMPTY_ACCOUNT)}}

  await setup_entry(hass, monkeypatch, entry)

  assert entry.state is ConfigEntryState.LOADED
  new_unique_id = get_cost_tracker_unique_id(entry.entry_id, "peak", "month")
  assert registry.async_get_entity_id("sensor", DOMAIN, new_unique_id) == existing.entity_id
  assert registry.async_get_entity_id("sensor", DOMAIN, old_unique_id) is None
  assert registry.async_get(existing.entity_id).id == existing.id
