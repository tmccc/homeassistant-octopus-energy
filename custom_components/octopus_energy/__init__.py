import asyncio
import logging
from functools import partial
from datetime import datetime, timedelta

import voluptuous as vol
import homeassistant.helpers.config_validation as cv

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device import async_entity_id_to_device
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.components.recorder import get_instance
from homeassistant.util.dt import (utcnow, as_local)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP
)
from homeassistant.helpers import (
  issue_registry as ir
)

from homeassistant.helpers.helper_integration import (
    async_remove_helper_config_entry_from_source_device,
)

from .api_client_home_pro import OctopusEnergyHomeProApiClient
from .coordinators.account import AccountCoordinatorResult, async_setup_account_info_coordinator
from .coordinators.intelligent_dispatches import IntelligentDispatchesCoordinatorResult, async_setup_intelligent_dispatches_coordinator
from .coordinators.intelligent_settings import async_setup_intelligent_settings_coordinator
from .coordinators.electricity_rates import async_setup_electricity_rates_coordinator
from .coordinators.power_up_down_sessions import async_setup_power_up_down_coordinators
from .statistics import get_statistic_ids_to_remove
from .intelligent import get_device_intelligent_features, mock_intelligent_devices
from .coordinators.heat_pump_configuration_and_status import HeatPumpCoordinatorResult, async_setup_heat_pump_coordinator
from .config.tariff_comparison import async_migrate_tariff_comparison_config

from .config.main import async_migrate_main_config
from .config.cost_tracker import async_migrate_cost_tracker_config, build_cost_tracker_unique_id
from .cost_tracker.base import get_cost_tracker_unique_id
from .customer_api_services import async_register_customer_api_services, get_account_client
from .refresh_all import async_refresh_all_account_data
from .utils import get_active_tariff, get_tariff_parts
from .utils.debug_overrides import async_get_account_debug_override, async_get_meter_debug_override
from .utils.error import api_exception_to_string
from .storage.account import async_load_cached_account, async_save_cached_account
from .storage.clear_cache import clear_cache_files
from .storage.intelligent_device import (
  async_load_cached_intelligent_devices,
  async_remember_intelligent_device_providers,
  async_save_cached_intelligent_devices,
  preserve_cached_intelligent_device_metadata,
)
from .storage.intelligent_dispatches import async_load_cached_intelligent_dispatches
from .storage.intelligent_dispatches_history import IntelligentDispatchesHistory, async_load_cached_intelligent_dispatches_history
from .api_client.intelligent_dispatches import IntelligentDispatches
from .discovery import DiscoveryManager
from .coordinators.intelligent_device import IntelligentDeviceCoordinatorResult, async_setup_intelligent_devices_coordinator

from .heat_pump import get_mock_heat_pump_id, mock_heat_pump_status_and_configuration
from .storage.heat_pump import async_load_cached_heat_pump, async_save_cached_heat_pump
from .utils.repairs import safe_repair_key
from .storage.heat_pump_ids import async_load_cached_heat_pump_ids, async_save_cached_heat_pump_ids

from .const import (
  CONFIG_COST_TRACKER_MPAN,
  CONFIG_COST_TRACKER_NAME,
  CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  CONFIG_DEFAULT_MINIMUM_DISPATCH_DURATION_IN_MINUTES,
  CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS,
  CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES,
  CONFIG_KIND,
  CONFIG_KIND_ACCOUNT,
  CONFIG_KIND_ROLLING_TARGET_RATE,
  CONFIG_KIND_TARIFF_COMPARISON,
  CONFIG_KIND_COST_TRACKER,
  CONFIG_KIND_TARGET_RATE,
  CONFIG_MAIN_HOME_PRO_ADDRESS,
  CONFIG_MAIN_HOME_PRO_API_KEY,
  CONFIG_MAIN_HOME_PRO_SETTINGS,
  CONFIG_MAIN_INTELLIGENT_ENFORCE_CAP,
  CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES,
  CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE,
  CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES,
  CONFIG_MAIN_INTELLIGENT_SETTINGS,
  CONFIG_MAIN_OLD_API_KEY,
  CONFIG_MAIN_PRICE_CAP_SETTINGS,
  CONFIG_VERSION,
  DATA_ACCOUNT_COORDINATOR,
  DATA_DISCOVERY_MANAGER,
  DATA_HEAT_PUMP_CONFIGURATION_AND_STATUS_KEY,
  DATA_HEAT_PUMP_IDS,
  DATA_HOME_PRO_CLIENT,
  DATA_INTELLIGENT_DEVICE_COORDINATOR,
  DATA_INTELLIGENT_DEVICES,
  DATA_INTELLIGENT_DISPATCHES,
  DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY,
  DOMAIN,

  CONFIG_MAIN_API_KEY,
  CONFIG_ACCOUNT_ID,
  CONFIG_MAIN_ELECTRICITY_PRICE_CAP,
  CONFIG_MAIN_GAS_PRICE_CAP,

  DATA_CLIENT,
  DATA_ELECTRICITY_RATES_COORDINATOR_KEY,
  DATA_ACCOUNT,
  REFRESH_RATE_IN_MINUTES_INTELLIGENT,
  REPAIR_ACCOUNT_NOT_FOUND,
  REPAIR_INVALID_API_KEY,
  REPAIR_TARGET_RATE_NOT_SUPPORTED,
  REPAIR_UNIQUE_RATES_CHANGED_KEY,
  REPAIR_UNKNOWN_INTELLIGENT_PROVIDER
)

ACCOUNT_PLATFORMS = ["sensor", "binary_sensor", "number", "switch", "text", "time", "event", "select", "climate", "water_heater", "calendar"]
COST_TRACKER_PLATFORMS = ["sensor"]
TARIFF_COMPARISON_PLATFORMS = ["event", "sensor"]

from .api_client import ApiException, AuthenticationException, OctopusEnergyApiClient

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=1)

RUN_GRAPHQL_QUERY_MINIMUM_INTERVAL = timedelta(minutes=1)
REFRESH_ALL_MINIMUM_INTERVAL = timedelta(minutes=1)
REFRESH_ALL_EVENT = f"{DOMAIN}_refresh_all"
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

async def async_remove_config_entry_device(
  hass, config_entry, device_entry
) -> bool:
  """Remove a config entry from a device."""
  return True

async def async_migrate_entry(hass, config_entry):
  """Migrate old entry."""
  if (config_entry.version < CONFIG_VERSION):
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    new_data = dict(config_entry.data)
    title = config_entry.title
    unique_id = config_entry.unique_id

    # Move to reconfiguration from options
    if (config_entry.version <= 8 and new_data is not None and config_entry.options is not None):
      new_data.update(config_entry.options)

    if CONFIG_MAIN_API_KEY in new_data or CONFIG_MAIN_OLD_API_KEY in new_data or (CONFIG_KIND in new_data and new_data[CONFIG_KIND] == CONFIG_KIND_ACCOUNT):
      new_data = await async_migrate_main_config(config_entry.version, new_data)
      title = new_data[CONFIG_ACCOUNT_ID]
    elif CONFIG_KIND in new_data and new_data[CONFIG_KIND] == CONFIG_KIND_COST_TRACKER:
      new_data = await async_migrate_cost_tracker_config(config_entry.version, new_data, hass.config_entries.async_entries)

      if config_entry.version < 9:
        source_device = async_entity_id_to_device(hass, new_data[CONFIG_COST_TRACKER_TARGET_ENTITY_ID])
        if source_device is not None:
          async_remove_helper_config_entry_from_source_device(
            hass,
            helper_config_entry_id=config_entry.entry_id,
            source_device_id=source_device.id,
          )

      if config_entry.version < 12:
        unique_id = build_cost_tracker_unique_id(
          new_data[CONFIG_ACCOUNT_ID],
          new_data[CONFIG_COST_TRACKER_TARGET_ENTITY_ID],
          new_data[CONFIG_COST_TRACKER_MPAN]
        )

    elif CONFIG_KIND in new_data and new_data[CONFIG_KIND] == CONFIG_KIND_TARIFF_COMPARISON:
      new_data = await async_migrate_tariff_comparison_config(config_entry.version, new_data, hass.config_entries.async_entries)
    
    hass.config_entries.async_update_entry(config_entry, title=title, data=new_data, options={}, unique_id=unique_id, version=CONFIG_VERSION)

    _LOGGER.debug("Migration to version %s successful", config_entry.version)

  return True

async def _async_close_client(hass, account_id: str):
  if account_id in hass.data[DOMAIN]:
    if DATA_CLIENT in hass.data[DOMAIN][account_id]:
      _LOGGER.debug('Closing client...')
      client: OctopusEnergyApiClient = hass.data[DOMAIN][account_id][DATA_CLIENT]
      await client.async_close()
      _LOGGER.debug('Client closed.')

    if DATA_HOME_PRO_CLIENT in hass.data[DOMAIN][account_id]:
      _LOGGER.debug('Closing home pro client...')
      client: OctopusEnergyHomeProApiClient = hass.data[DOMAIN][account_id][DATA_HOME_PRO_CLIENT]
      await client.async_close()
      _LOGGER.debug('Home pro client closed.')

async def _async_release_account(hass, account_id):
  try:
    await _async_close_client(hass, account_id)
  finally:
    hass.data[DOMAIN].pop(account_id, None)

def _account_children(hass, account_id):
  return [
    child for child in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    if child.data.get(CONFIG_KIND) in (CONFIG_KIND_COST_TRACKER, CONFIG_KIND_TARIFF_COMPARISON)
    and child.data.get(CONFIG_ACCOUNT_ID) == account_id and child.disabled_by is None
  ]

def _missing_account_issue(hass, entry, *, missing: bool):
  key = f"missing_parent_account_{entry.entry_id}"
  if missing:
    ir.async_create_issue(hass, DOMAIN, key, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                          translation_key="missing_parent_account", translation_placeholders={"entry_title": entry.title})
  else:
    ir.async_delete_issue(hass, DOMAIN, key)

async def async_setup_entry(hass, entry):
  """This is called from the config flow."""
  hass.data.setdefault(DOMAIN, {})

  config = dict(entry.data)

  account_id = config[CONFIG_ACCOUNT_ID]

  if config[CONFIG_KIND] == CONFIG_KIND_ACCOUNT:
    hass.data[DOMAIN].setdefault(account_id, {})
    try:
      retry_heat_pump_ids, missing_heat_pumps = await async_setup_dependencies(hass, config, entry.entry_id)
      await hass.config_entries.async_forward_entry_setups(entry, ACCOUNT_PLATFORMS)
    except (Exception, asyncio.CancelledError):
      await _async_release_account(hass, account_id)
      raise

    async def async_close_connection(_) -> None:
      """Close client."""
      await _async_close_client(hass, account_id)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_close_connection)
    )

    account_data = hass.data[DOMAIN][account_id]
    if retry_heat_pump_ids or missing_heat_pumps:
      _track_heat_pump_startup_recovery(hass, entry, account_data, retry_heat_pump_ids, missing_heat_pumps)

    account_coordinator = account_data.get(DATA_ACCOUNT_COORDINATOR)
    if account_coordinator is not None:
      # Account refreshes must also run when no meter entities are available.
      entry.async_on_unload(account_coordinator.async_add_listener(lambda: None))

    device_coordinator = account_data.get(DATA_INTELLIGENT_DEVICE_COORDINATOR)
    if device_coordinator is not None:
      configured_device_features = {
        device.id: get_device_intelligent_features(device)
        for device in account_data[DATA_INTELLIGENT_DEVICES].devices
      }
      reload_pending = False

      def async_update_intelligent_device_entities():
        nonlocal reload_pending
        result = device_coordinator.data
        if (reload_pending or entry.state is not ConfigEntryState.LOADED
            or result is None or result.last_error is not None or not result.devices):
          return

        if not configured_device_features or any(
          device.id in configured_device_features
          and get_device_intelligent_features(device) != configured_device_features[device.id]
          for device in result.devices
        ):
          # Platforms create capability-dependent entities during entry setup.
          reload_pending = True
          hass.config_entries.async_schedule_reload(entry.entry_id)

      entry.async_on_unload(device_coordinator.async_add_listener(async_update_intelligent_device_entities))

    # If the main account has been reloaded, then reload all other entries to make sure they're referencing
    # the correct references (e.g. rate coordinators)
    for child in _account_children(hass, account_id):
      if child.state.recoverable and child.state is not ConfigEntryState.SETUP_IN_PROGRESS:
        hass.config_entries.async_schedule_reload(child.entry_id)

    if CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS in config and config[CONFIG_MAIN_AUTO_DISCOVER_COST_TRACKERS] == True:
      discovery_manager = DiscoveryManager(hass, account_id)
      entry.async_on_unload(await discovery_manager.async_setup())
      hass.data[DOMAIN][account_id][DATA_DISCOVERY_MANAGER] = discovery_manager
  
  elif (config[CONFIG_KIND] == CONFIG_KIND_TARGET_RATE or config[CONFIG_KIND] == CONFIG_KIND_ROLLING_TARGET_RATE):
    ir.async_create_issue(
      hass,
      DOMAIN,
      REPAIR_TARGET_RATE_NOT_SUPPORTED,
      is_fixable=False,
      severity=ir.IssueSeverity.ERROR,
      learn_more_url="https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/migrations/target_timeframes",
      translation_key="target_rate_not_supported",
    )
    
  elif config[CONFIG_KIND] == CONFIG_KIND_COST_TRACKER:
    if DOMAIN not in hass.data or account_id not in hass.data[DOMAIN] or DATA_ACCOUNT not in hass.data[DOMAIN][account_id]:
      if not any(parent.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT and parent.data.get(CONFIG_ACCOUNT_ID) == account_id
                 for parent in hass.config_entries.async_entries(DOMAIN, include_ignore=False)):
        _missing_account_issue(hass, entry, missing=True)
      raise ConfigEntryNotReady("Account has not been setup")
    _missing_account_issue(hass, entry, missing=False)
    await _async_migrate_cost_tracker_entities(hass, entry)
    
    now = utcnow()
    account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT]
    account_info = account_result.account if account_result is not None else None
    for point in account_info["electricity_meter_points"]:
      # We only care about points that have active agreements
      electricity_tariff = get_active_tariff(now, point["agreements"])
      if electricity_tariff is not None:
        for meter in point["meters"]:
          mpan = point["mpan"]
          serial_number = meter["serial_number"]
          previous_consumption_coordinator_key = DATA_ELECTRICITY_RATES_COORDINATOR_KEY.format(mpan, serial_number)
          if previous_consumption_coordinator_key not in hass.data[DOMAIN][account_id]:
            raise ConfigEntryNotReady(f"Electricity rates have not been setup for {mpan}/{serial_number}")

    await hass.config_entries.async_forward_entry_setups(entry, COST_TRACKER_PLATFORMS)
  
  elif config[CONFIG_KIND] == CONFIG_KIND_TARIFF_COMPARISON:
    if DOMAIN not in hass.data or account_id not in hass.data[DOMAIN] or DATA_ACCOUNT not in hass.data[DOMAIN][account_id]:
      if not any(parent.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT and parent.data.get(CONFIG_ACCOUNT_ID) == account_id
                 for parent in hass.config_entries.async_entries(DOMAIN, include_ignore=False)):
        _missing_account_issue(hass, entry, missing=True)
      raise ConfigEntryNotReady("Account has not been setup")
    _missing_account_issue(hass, entry, missing=False)
    
    now = utcnow()
    account_result = hass.data[DOMAIN][account_id][DATA_ACCOUNT]
    account_info = account_result.account if account_result is not None else None
    for point in account_info["electricity_meter_points"]:
      # We only care about points that have active agreements
      electricity_tariff = get_active_tariff(now, point["agreements"])
      if electricity_tariff is not None:
        for meter in point["meters"]:
          mpan = point["mpan"]
          serial_number = meter["serial_number"]
          previous_consumption_coordinator_key = DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY.format(mpan, serial_number)
          if previous_consumption_coordinator_key not in hass.data[DOMAIN][account_id]:
            raise ConfigEntryNotReady(f"Previous electricity consumption has not been setup for {mpan}/{serial_number}")
          
    for point in account_info["gas_meter_points"]:
      # We only care about points that have active agreements
      gas_tariff = get_active_tariff(now, point["agreements"])
      if gas_tariff is not None:
        for meter in point["meters"]:
          mprn = point["mprn"]
          serial_number = meter["serial_number"]
          previous_consumption_coordinator_key = DATA_PREVIOUS_CONSUMPTION_COORDINATOR_KEY.format(mprn, serial_number)
          if previous_consumption_coordinator_key not in hass.data[DOMAIN][account_id]:
            raise ConfigEntryNotReady(f"Previous gas consumption has not been setup for {mprn}/{serial_number}")

    await hass.config_entries.async_forward_entry_setups(entry, TARIFF_COMPARISON_PLATFORMS)
  
  entry.async_on_unload(entry.add_update_listener(options_update_listener))

  return True

async def _async_migrate_cost_tracker_entities(hass, entry):
  old_ids = {
    get_cost_tracker_unique_id(entry.data[CONFIG_COST_TRACKER_NAME], peak, period):
      get_cost_tracker_unique_id(entry.entry_id, peak, period)
    for period in (None, "week", "month") for peak in (None, "peak", "off_peak", "standard")
  }

  def migrate(entity):
    if entity.domain != "sensor" or entity.platform != DOMAIN:
      return None
    if entity.unique_id in old_ids and old_ids[entity.unique_id] != entity.unique_id:
      return {"new_unique_id": old_ids[entity.unique_id]}
    return None

  await er.async_migrate_entries(hass, entry.entry_id, migrate)

def _async_get_device_by_identifier(
  device_registry: dr.DeviceRegistry,
  identifier: tuple[str, str],
  config_entry_id: str | None = None
) -> dr.DeviceEntry | None:
  """Retrieve a device by identifier with backward compatibility for older Home Assistant cores."""
  if hasattr(device_registry, "async_get_device_by_identifier") and config_entry_id is not None:
    return device_registry.async_get_device_by_identifier(identifier, config_entry_id)
  return device_registry.async_get_device(identifiers={identifier})

def _async_remove_account_device(device_registry, device, entry_id):
  if device is None or entry_id not in device.config_entries:
    return
  if device.config_entries == {entry_id}:
    device_registry.async_remove_device(device.id)
  else:
    device_registry.async_update_device(device.id, remove_config_entry_id=entry_id)

async def async_setup_dependencies(hass, config, entry_id: str | None = None):
  """Setup the coordinator and api client which will be shared by various entities"""
  account_id = config[CONFIG_ACCOUNT_ID]

  # Delete legacy issues
  ir.async_delete_issue(hass, DOMAIN, f"intelligent_manual_service_{account_id}")
  ir.async_delete_issue(hass, DOMAIN, REPAIR_UNIQUE_RATES_CHANGED_KEY.format(account_id))
  ir.async_delete_issue(hass, DOMAIN, REPAIR_ACCOUNT_NOT_FOUND.format(account_id))
  ir.async_delete_issue(hass, DOMAIN, REPAIR_INVALID_API_KEY.format(account_id))

  electricity_price_cap = None
  if (CONFIG_MAIN_PRICE_CAP_SETTINGS in config and CONFIG_MAIN_ELECTRICITY_PRICE_CAP in config[CONFIG_MAIN_PRICE_CAP_SETTINGS]):
    electricity_price_cap = config[CONFIG_MAIN_PRICE_CAP_SETTINGS][CONFIG_MAIN_ELECTRICITY_PRICE_CAP]

  gas_price_cap = None
  if (CONFIG_MAIN_PRICE_CAP_SETTINGS in config and CONFIG_MAIN_GAS_PRICE_CAP in config[CONFIG_MAIN_PRICE_CAP_SETTINGS]):
    gas_price_cap = config[CONFIG_MAIN_PRICE_CAP_SETTINGS][CONFIG_MAIN_GAS_PRICE_CAP]

  favour_direct_debit_rates = True
  if CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES in config:
    favour_direct_debit_rates = config[CONFIG_MAIN_FAVOUR_DIRECT_DEBIT_RATES]

  _LOGGER.info(f'electricity_price_cap: {electricity_price_cap}')
  _LOGGER.info(f'gas_price_cap: {gas_price_cap}')

  # Close any existing clients, as our new client may have changed
  await _async_close_client(hass, account_id)
  client = OctopusEnergyApiClient(
    config[CONFIG_MAIN_API_KEY], electricity_price_cap, gas_price_cap,
    favour_direct_debit_rates=favour_direct_debit_rates,
    session_factory=partial(async_create_clientsession, hass),
  )
  hass.data[DOMAIN][account_id][DATA_CLIENT] = client

  if (CONFIG_MAIN_HOME_PRO_SETTINGS in config and
      CONFIG_MAIN_HOME_PRO_ADDRESS in config[CONFIG_MAIN_HOME_PRO_SETTINGS] and
      config[CONFIG_MAIN_HOME_PRO_SETTINGS][CONFIG_MAIN_HOME_PRO_ADDRESS] is not None):
    home_pro_client = OctopusEnergyHomeProApiClient(config[CONFIG_MAIN_HOME_PRO_SETTINGS][CONFIG_MAIN_HOME_PRO_ADDRESS], config[CONFIG_MAIN_HOME_PRO_SETTINGS][CONFIG_MAIN_HOME_PRO_API_KEY] if CONFIG_MAIN_HOME_PRO_API_KEY in config[CONFIG_MAIN_HOME_PRO_SETTINGS] else None)
    hass.data[DOMAIN][account_id][DATA_HOME_PRO_CLIENT] = home_pro_client
  
  # Delete any issues that may have been previously raised
  ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_UNIQUE_RATES_CHANGED_KEY, account_id))
  ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_ACCOUNT_NOT_FOUND, account_id))

  account_error = None
  try:
    ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_INVALID_API_KEY, account_id))
    account_info = await client.async_get_account(config[CONFIG_ACCOUNT_ID])
    if (account_info is None):
      raise ConfigEntryNotReady(f"Failed to retrieve account information")
    await async_save_cached_account(hass, account_id, account_info)
  except Exception as e:
    if isinstance(e, ApiException) == False:
      raise

    if isinstance(e, AuthenticationException):
      ir.async_create_issue(
        hass,
        DOMAIN,
        safe_repair_key(REPAIR_INVALID_API_KEY, account_id),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="invalid_api_key",
        translation_placeholders={ "account_id": account_id },
      )
      raise ConfigEntryAuthFailed(api_exception_to_string(e)) from e
    else:
      account_info = await async_load_cached_account(hass, account_id)
      if (account_info is None):
        raise ConfigEntryNotReady(f"Failed to retrieve account information: {api_exception_to_string(e)}")
      else:
        _LOGGER.warning(f"Using cached account information for {account_id} during startup. This data will be updated automatically when available.")
        account_error = e

  hass.data[DOMAIN][account_id][DATA_ACCOUNT] = AccountCoordinatorResult(
    utcnow(), 2 if account_error is not None else 1, account_info, account_error,
    startup_cache=account_error is not None,
  )

  device_registry = dr.async_get(hass)
  now = utcnow()

  if account_info is not None and len(account_info["gas_meter_points"]) > 0:
    for point in account_info["gas_meter_points"]:
      mprn = point["mprn"]
      for meter in point["meters"]:
        serial_number = meter["serial_number"]

        tariff = get_active_tariff(now, point["agreements"])
        if tariff is None:
          gas_device = _async_get_device_by_identifier(device_registry, (DOMAIN, f"gas_{serial_number}_{mprn}"), entry_id)
          if gas_device is not None:
            _LOGGER.debug(f'Removed gas device {serial_number}/{mprn} due to no active tariff')
            _async_remove_account_device(device_registry, gas_device, entry_id)

        # Remove gas meter devices which had incorrect identifier
        gas_device = _async_get_device_by_identifier(device_registry, (DOMAIN, f"electricity_{serial_number}_{mprn}"), entry_id)
        if gas_device is not None:
          _async_remove_account_device(device_registry, gas_device, entry_id)

  account_debug_override = await async_get_account_debug_override(hass, account_id)
  for point in account_info["electricity_meter_points"]:
    mpan = point["mpan"]
    electricity_tariff = get_active_tariff(now, point["agreements"])

    for meter in point["meters"]:  
      serial_number = meter["serial_number"]
      
      if electricity_tariff is None:
        _LOGGER.debug(f'Removed electricity device {serial_number}/{mpan} due to no active tariff')
        electricity_device = _async_get_device_by_identifier(device_registry, (DOMAIN, f"electricity_{serial_number}_{mpan}"), entry_id)
        if electricity_device is not None:
          _async_remove_account_device(device_registry, electricity_device, entry_id)

  should_mock_intelligent_data = account_debug_override.mock_intelligent_controls if account_debug_override is not None else False
  if should_mock_intelligent_data:
    # Pick the first meter if we're mocking our intelligent data
    for point in account_info["electricity_meter_points"]:
      tariff = get_active_tariff(now, point["agreements"])
      if tariff is not None:
        for meter in point["meters"]:
          break

  await async_register_intelligent_devices(hass, config, now, account_id, should_mock_intelligent_data)

  for point in account_info["electricity_meter_points"]:
    # We only care about points that have active agreements
    electricity_tariff = get_active_tariff(now, point["agreements"])
    if electricity_tariff is not None:
      for meter in point["meters"]:
        mpan = point["mpan"]
        serial_number = meter["serial_number"]
        is_export_meter = meter["is_export"]
        is_smart_meter = meter["is_smart_meter"]
        override = await async_get_meter_debug_override(hass, mpan, serial_number)
        tariff_override = override.tariff if override is not None else None
        intelligent_rate_mode = (config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_RATE_MODE] 
                                 if CONFIG_MAIN_INTELLIGENT_SETTINGS in config and CONFIG_MAIN_INTELLIGENT_RATE_MODE in config[CONFIG_MAIN_INTELLIGENT_SETTINGS] 
                                 else CONFIG_MAIN_INTELLIGENT_RATE_MODE_PLANNED_AND_STARTED_DISPATCHES)
        
        minimum_dispatch_duration_in_minutes = (config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES] 
                                 if CONFIG_MAIN_INTELLIGENT_SETTINGS in config and CONFIG_MAIN_INTELLIGENT_MINIMUM_DISPATCH_DURATION_IN_MINUTES in config[CONFIG_MAIN_INTELLIGENT_SETTINGS] 
                                 else CONFIG_DEFAULT_MINIMUM_DISPATCH_DURATION_IN_MINUTES)
        
        enforce_intelligent_cap = (config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_ENFORCE_CAP]
                                   if CONFIG_MAIN_INTELLIGENT_SETTINGS in config and CONFIG_MAIN_INTELLIGENT_ENFORCE_CAP in config[CONFIG_MAIN_INTELLIGENT_SETTINGS]
                                   else False)

        await async_setup_electricity_rates_coordinator(hass,
                                                        account_id,
                                                        mpan,
                                                        serial_number,
                                                        is_smart_meter,
                                                        is_export_meter,
                                                        intelligent_rate_mode,
                                                        tariff_override,
                                                        minimum_dispatch_duration_in_minutes,
                                                        enforce_intelligent_cap)

  retry_heat_pump_ids = False
  missing_heat_pumps = set()
  mock_heat_pump = account_debug_override.mock_heat_pump if account_debug_override is not None else False
  if mock_heat_pump:
    _LOGGER.info("Mocking heat pump configuration and status")
    heat_pump_id = get_mock_heat_pump_id()
    await async_setup_heat_pump_coordinator(hass, account_id, heat_pump_id, True)

    key = DATA_HEAT_PUMP_CONFIGURATION_AND_STATUS_KEY.format(heat_pump_id)
    try:
      hass.data[DOMAIN][account_id][key] = HeatPumpCoordinatorResult(now, 1, heat_pump_id, mock_heat_pump_status_and_configuration())
      await async_save_cached_heat_pump(hass, account_id, heat_pump_id, hass.data[DOMAIN][account_id][key].data)
    except Exception:
      _LOGGER.warning(f"Failed to retrieve mocked heat pump information for {account_id} during startup. Loading from cache.")
      hass.data[DOMAIN][account_id][key] = HeatPumpCoordinatorResult(now, 1, heat_pump_id, await async_load_cached_heat_pump(hass, account_id, heat_pump_id))
  elif "property_ids" in account_info:
    heat_pump_ids = []
    try:
      heat_pump_ids = await client.async_get_heat_pump_ids(account_id, account_info["property_ids"])
      await async_save_cached_heat_pump_ids(hass, account_id, heat_pump_ids)
    except Exception:
      _LOGGER.warning(f"Failed to retrieve heat pump information for {account_id} during startup. Loading from cache.")
      heat_pump_ids = await async_load_cached_heat_pump_ids(hass, account_id)
      retry_heat_pump_ids = True

    if heat_pump_ids is None:
      heat_pump_ids = []

    hass.data[DOMAIN][account_id][DATA_HEAT_PUMP_IDS] = heat_pump_ids
    for heat_pump_id in heat_pump_ids:
      await async_setup_heat_pump_coordinator(hass, account_id, heat_pump_id, False)

      key = DATA_HEAT_PUMP_CONFIGURATION_AND_STATUS_KEY.format(heat_pump_id)
      try:
        heat_pump = await client.async_get_heat_pump_configuration_and_status(account_id, heat_pump_id)
      except Exception:
        heat_pump = None

      if heat_pump is None:
        heat_pump = await async_load_cached_heat_pump(hass, account_id, heat_pump_id)
      else:
        await async_save_cached_heat_pump(hass, account_id, heat_pump_id, heat_pump)
      if heat_pump is None:
        missing_heat_pumps.add(heat_pump_id)
      hass.data[DOMAIN][account_id][key] = HeatPumpCoordinatorResult(now, 1, heat_pump_id, heat_pump)

  await async_setup_account_info_coordinator(hass, account_id, entry_id)

  await async_setup_power_up_down_coordinators(hass, account_id)
  return retry_heat_pump_ids, missing_heat_pumps

def _track_heat_pump_startup_recovery(hass, entry, account_data, retry_ids, missing_ids):
  account_id = entry.data[CONFIG_ACCOUNT_ID]
  retry_lock = asyncio.Lock()

  def entry_is_current():
    return entry.state is ConfigEntryState.LOADED and hass.data[DOMAIN].get(account_id) is account_data

  async def async_retry_heat_pump_startup(_):
    nonlocal retry_ids
    if not entry_is_current() or retry_lock.locked():
      return

    async with retry_lock:
      client = account_data[DATA_CLIENT]
      if retry_ids:
        try:
          ids = await client.async_get_heat_pump_ids(account_id, account_data[DATA_ACCOUNT].account.get("property_ids", []))
        except ApiException:
          return

        await async_save_cached_heat_pump_ids(hass, account_id, ids)
        existing_ids = set(account_data.get(DATA_HEAT_PUMP_IDS, []))
        missing_ids.intersection_update(ids)
        missing_ids.update(set(ids) - existing_ids)
        retry_ids = False

      recovered = False
      for euid in tuple(missing_ids):
        try:
          heat_pump = await client.async_get_heat_pump_configuration_and_status(account_id, euid)
        except ApiException:
          continue

        if heat_pump is not None:
          await async_save_cached_heat_pump(hass, account_id, euid, heat_pump)
          missing_ids.remove(euid)
          recovered = True

      if recovered or not missing_ids:
        cancel_retry()
      if recovered and entry_is_current():
        hass.config_entries.async_schedule_reload(entry.entry_id)

  cancel_retry = async_track_time_interval(hass, async_retry_heat_pump_startup, timedelta(minutes=5))
  entry.async_on_unload(cancel_retry)

async def options_update_listener(hass, entry):
  """Handle options update."""
  await hass.config_entries.async_reload(entry.entry_id)

async def async_remove_entry(hass, entry):
  _missing_account_issue(hass, entry, missing=False)
  kind = entry.data.get(CONFIG_KIND)
  if kind == CONFIG_KIND_ACCOUNT:
    for child in _account_children(hass, entry.data[CONFIG_ACCOUNT_ID]):
      _missing_account_issue(hass, child, missing=True)
  elif kind in (CONFIG_KIND_TARGET_RATE, CONFIG_KIND_ROLLING_TARGET_RATE):
    if not any(other.entry_id != entry.entry_id and
               other.data.get(CONFIG_KIND) in (CONFIG_KIND_TARGET_RATE, CONFIG_KIND_ROLLING_TARGET_RATE)
               and other.disabled_by is None
               for other in hass.config_entries.async_entries(DOMAIN, include_ignore=False)):
      ir.async_delete_issue(hass, DOMAIN, REPAIR_TARGET_RATE_NOT_SUPPORTED)

async def async_unload_entry(hass, entry):
    """Unload a config entry."""

    unload_ok = False
    if entry.data[CONFIG_KIND] == CONFIG_KIND_ACCOUNT:
      account_id = entry.data[CONFIG_ACCOUNT_ID]
      unloaded_children = []
      for child in _account_children(hass, account_id):
        if child.state is ConfigEntryState.LOADED:
          if not await hass.config_entries.async_unload(child.entry_id):
            for previous in unloaded_children:
              hass.config_entries.async_schedule_reload(previous.entry_id)
            return False
          unloaded_children.append(child)
      unload_ok = await hass.config_entries.async_unload_platforms(entry, ACCOUNT_PLATFORMS)
      if unload_ok:
        await _async_release_account(hass, account_id)
      else:
        for child in unloaded_children:
          hass.config_entries.async_schedule_reload(child.entry_id)

    elif entry.data[CONFIG_KIND] == CONFIG_KIND_TARIFF_COMPARISON:
      unload_ok = await hass.config_entries.async_unload_platforms(entry, TARIFF_COMPARISON_PLATFORMS)
    
    elif entry.data[CONFIG_KIND] == CONFIG_KIND_COST_TRACKER:
      unload_ok = await hass.config_entries.async_unload_platforms(entry, COST_TRACKER_PLATFORMS)

    elif entry.data[CONFIG_KIND] in (CONFIG_KIND_TARGET_RATE, CONFIG_KIND_ROLLING_TARGET_RATE):
      unload_ok = True

    return unload_ok

async def async_setup(hass, config):
  """Set up is called when Home Assistant is loading our component."""
  async_register_customer_api_services(hass)

  last_refresh_all_at: dict[str, datetime] = {}

  async def refresh_all_data(call):
    """Fetch all loaded Octopus account sources immediately."""
    requested_account = call.data.get(CONFIG_ACCOUNT_ID)
    entries = [
      entry for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
      if entry.state is ConfigEntryState.LOADED
      and entry.data.get(CONFIG_KIND) == CONFIG_KIND_ACCOUNT
      and (requested_account is None or entry.data.get(CONFIG_ACCOUNT_ID) == requested_account)
    ]
    if not entries:
      raise ServiceValidationError("No matching loaded Octopus account was found")

    current = utcnow()
    for entry in entries:
      account_id = entry.data[CONFIG_ACCOUNT_ID]
      last = last_refresh_all_at.get(account_id)
      if last is not None and current < last + REFRESH_ALL_MINIMUM_INTERVAL:
        raise ServiceValidationError(
          f"This account was refreshed recently. Try again after "
          f"{as_local(last + REFRESH_ALL_MINIMUM_INTERVAL).isoformat()}"
        )
    for entry in entries:
      last_refresh_all_at[entry.data[CONFIG_ACCOUNT_ID]] = current

    accounts = []
    for entry in entries:
      account_id = entry.data[CONFIG_ACCOUNT_ID]
      account_data = hass.data.get(DOMAIN, {}).get(account_id)
      if account_data is None:
        accounts.append({"account_id": account_id, "error": "Account data is unavailable"})
        continue
      result = await async_refresh_all_account_data(account_data)
      registry = er.async_get(hass)
      related_entries = [entry, *_account_children(hass, account_id)]
      derived_entities = [
        entity.entity_id
        for related_entry in related_entries
        for entity in er.async_entries_for_config_entry(registry, related_entry.entry_id)
        if entity.domain == "sensor"
        and entity.platform == DOMAIN
        and entity.disabled_by is None
        and ("_previous_accumulative_" in entity.unique_id or entity.unique_id.endswith("_baseline"))
        and hass.states.get(entity.entity_id) is not None
      ]
      if derived_entities:
        try:
          await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": derived_entities}, blocking=True,
          )
          result["derived_sensors_refreshed"] = len(derived_entities)
        except Exception as error:
          _LOGGER.warning("Manual refresh of derived Octopus sensors failed (%s)", type(error).__name__)
          result["derived_sensors_refreshed"] = 0
          result["derived_sensor_error"] = type(error).__name__
      accounts.append({"account_id": account_id, **result})

    # Trigger-based template dashboards can listen for this event and fetch
    # their own account, billing and enrolment data. The event is asynchronous.
    hass.bus.async_fire(REFRESH_ALL_EVENT)
    return {"accounts": accounts, "dashboard_refresh_requested": True}

  async_register_admin_service(
    hass,
    DOMAIN,
    "refresh_all_data",
    refresh_all_data,
    schema=vol.Schema({vol.Optional(CONFIG_ACCOUNT_ID): cv.string}),
    supports_response=SupportsResponse.OPTIONAL,
  )

  async def purge_invalid_external_statistic_ids(call):
    """Handle the service call."""
    account_points = {"electricity_meter_points": {}, "gas_meter_points": {}}
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
      if entry.state is not ConfigEntryState.LOADED or entry.data.get(CONFIG_KIND) != CONFIG_KIND_ACCOUNT:
        continue
      result = hass.data.get(DOMAIN, {}).get(entry.data[CONFIG_ACCOUNT_ID], {}).get(DATA_ACCOUNT)
      if result is None or result.account is None:
        continue
      for field, identifier in (("electricity_meter_points", "mpan"), ("gas_meter_points", "mprn")):
        for point in result.account[field]:
          points = account_points[field]
          merged = points.setdefault(point[identifier], {identifier: point[identifier], "agreements": [], "meters": []})
          merged["agreements"].extend(point["agreements"])
          merged["meters"].extend(point["meters"])
    external_statistic_ids_to_remove = set(get_statistic_ids_to_remove(
      utcnow(), {field: list(points.values()) for field, points in account_points.items()},
    ))
    if external_statistic_ids_to_remove:
      get_instance(hass).async_clear_statistics(sorted(external_statistic_ids_to_remove))

  async_register_admin_service(hass, DOMAIN, "purge_invalid_external_statistic_ids", purge_invalid_external_statistic_ids)

  async def clear_all_cache_files(call):
    """Handle the service call."""
    cleared_files = await hass.async_add_executor_job(clear_cache_files, hass)
    _LOGGER.debug(f"Cleared the following cache files: {cleared_files}")

  async_register_admin_service(hass, DOMAIN, "clear_all_cache_files", clear_all_cache_files)

  last_graphql_query_at: datetime | None = None

  async def run_graphql_query(call):
    """Handle the service call."""
    nonlocal last_graphql_query_at

    current = utcnow()
    if last_graphql_query_at is not None and (last_graphql_query_at + RUN_GRAPHQL_QUERY_MINIMUM_INTERVAL) > current:
      raise ServiceValidationError(f"This service can only be called once every minute. Please try again after {as_local((last_graphql_query_at + RUN_GRAPHQL_QUERY_MINIMUM_INTERVAL)).isoformat()}")

    client = get_account_client(hass, call.data[CONFIG_ACCOUNT_ID])
    last_graphql_query_at = current

    try:
      return await client.async_run_graphql_query(call.data["query"], call.data.get("variables"), call.data["target"])
    except ApiException as error:
      raise HomeAssistantError(api_exception_to_string(error)) from error

  async_register_admin_service(
    hass,
    DOMAIN,
    "run_graphql_query",
    run_graphql_query,
    schema=vol.Schema({
      vol.Required(CONFIG_ACCOUNT_ID): cv.string,
      vol.Required("query"): cv.string,
      vol.Optional("variables"): dict,
      vol.Optional("target", default="octopus"): vol.In(["octopus", "kraken"]),
    }),
    supports_response=SupportsResponse.ONLY
  )

  # Return boolean to indicate that initialization was successful.
  return True

async def async_register_intelligent_devices(hass, config: dict, now: datetime, account_id: str, should_mock_intelligent_data: bool):
  intelligent_manual_service_enabled = True
  device_error = None
  known_providers = {}
  provider_metadata_saved = True
  client: OctopusEnergyApiClient = hass.data[DOMAIN][account_id][DATA_CLIENT]

  if should_mock_intelligent_data:
    # Load from cache to make sure everything works as intended
    intelligent_devices = await async_load_cached_intelligent_devices(hass, account_id)
    if intelligent_devices is None or len(intelligent_devices) < 1:
      intelligent_devices = mock_intelligent_devices()
  else:
    cached_devices = await async_load_cached_intelligent_devices(hass, account_id)
    known_providers, provider_metadata_saved = await async_remember_intelligent_device_providers(
      hass, account_id, cached_devices,
    )
    known_device_ids = frozenset(known_providers) | frozenset(device.id for device in (cached_devices or []))
    try:
      intelligent_devices = await client.async_get_intelligent_devices(
        account_id, known_device_ids=known_device_ids,
      )
      preserve_cached_intelligent_device_metadata(intelligent_devices, cached_devices, known_providers)
    except Exception as e:
      if isinstance(e, ApiException) == False:
        raise

      if cached_devices is not None:
        _LOGGER.warning(f"Using cached intelligent device information for {account_id} during startup. This data will be updated automatically when available.")
      intelligent_devices = cached_devices or []
      device_error = e

  hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DEVICES] = IntelligentDeviceCoordinatorResult(
    now, 2 if device_error is not None else 1, intelligent_devices, device_error,
    startup_cache=device_error is not None,
  )
  hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES] = dict()

  if (CONFIG_MAIN_INTELLIGENT_SETTINGS not in config or
      CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES not in config[CONFIG_MAIN_INTELLIGENT_SETTINGS] or
      config[CONFIG_MAIN_INTELLIGENT_SETTINGS][CONFIG_MAIN_INTELLIGENT_MANUAL_DISPATCHES] == False):
    intelligent_manual_service_enabled = False

  if device_error is None and not should_mock_intelligent_data and provider_metadata_saved:
    await async_save_cached_intelligent_devices(hass, account_id, intelligent_devices)

  await async_setup_intelligent_devices_coordinator(
    hass, account_id, intelligent_devices, should_mock_intelligent_data,
    known_providers=known_providers, provider_metadata_saved=provider_metadata_saved,
  )

  for intelligent_device in intelligent_devices:
    # An older account-wide cache does not identify the device it belongs to.
    cached_dispatches = await async_load_cached_intelligent_dispatches(
      hass, account_id, intelligent_device.id, allow_account_cache=len(intelligent_devices) == 1,
    )
    intelligent_dispatches_history = await async_load_cached_intelligent_dispatches_history(hass, intelligent_device.id)
    
    if cached_dispatches is not None:
      hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] = IntelligentDispatchesCoordinatorResult(
        now - timedelta(hours=1),
        1,
        cached_dispatches,
        intelligent_dispatches_history,
        0,
        now - timedelta(hours=1)
      )
    else:
      hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] = None

    intelligent_features = get_device_intelligent_features(intelligent_device) if intelligent_device is not None else None
    if intelligent_features is not None:
      # Delete legacy issue
      if intelligent_device.provider is not None:
        ir.async_delete_issue(hass, DOMAIN, REPAIR_UNKNOWN_INTELLIGENT_PROVIDER.format(intelligent_device.provider))
      if intelligent_features.is_default_features == True:
        ir.async_create_issue(
          hass,
          DOMAIN,
          REPAIR_UNKNOWN_INTELLIGENT_PROVIDER.format(intelligent_device.provider),
          is_fixable=False,
          severity=ir.IssueSeverity.WARNING,
          learn_more_url="https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/repairs/unknown_intelligent_provider",
          translation_key="unknown_intelligent_provider",
          translation_placeholders={ "account_id": account_id, "provider": intelligent_device.provider },
        )

      intelligent_repair_key = safe_repair_key("intelligent_manual_service_{}", account_id)
      if intelligent_features.planned_dispatches_supported and intelligent_manual_service_enabled == False:
        ir.async_create_issue(
          hass,
          DOMAIN,
          intelligent_repair_key,
          is_fixable=False,
          severity=ir.IssueSeverity.WARNING,
          learn_more_url="https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/account/#manually-refresh-intelligent-dispatches",
          translation_key="intelligent_manual_service",
          translation_placeholders={ "account_id": account_id, "polling_time": REFRESH_RATE_IN_MINUTES_INTELLIGENT },
        )
      else:
        ir.async_delete_issue(hass, DOMAIN, intelligent_repair_key)

        # Need to set initial data otherwise our rates won't update properly until an initial result has been requested
        if hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] is None:
          hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DISPATCHES][intelligent_device.id] = IntelligentDispatchesCoordinatorResult(
            now - timedelta(hours=1),
            1,
            IntelligentDispatches(None, [], []),
            IntelligentDispatchesHistory([]),
            0,
            now - timedelta(hours=1)
          )

    await async_setup_intelligent_dispatches_coordinator(
      hass,
      account_id,
      intelligent_device.id,
      should_mock_intelligent_data,
      intelligent_manual_service_enabled,
      intelligent_features.planned_dispatches_supported if intelligent_features is not None else True
    )

    await async_setup_intelligent_settings_coordinator(hass, account_id, intelligent_device.id, should_mock_intelligent_data)
