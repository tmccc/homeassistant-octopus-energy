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
import pytest
import pytest_asyncio

from custom_components import octopus_energy
from custom_components.octopus_energy import config_flow
from custom_components.octopus_energy.api_client import AuthenticationException, ConnectionException, ServerException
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
  DATA_INTELLIGENT_DEVICES,
  DOMAIN,
)
from custom_components.octopus_energy.coordinators import account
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
  client.async_get_intelligent_devices.assert_awaited_once_with(ACCOUNT)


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
