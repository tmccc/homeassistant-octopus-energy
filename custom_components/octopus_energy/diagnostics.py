"""Diagnostics support."""
import copy
from datetime import datetime, timedelta
import logging
import re
from typing import Callable

from .utils.attributes import dict_to_typed_dict
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify
from homeassistant.util.dt import (now)

from .const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_COST_TRACKER_MPAN,
  CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  CONFIG_MAIN_API_KEY,
  CONFIG_MAIN_HOME_PRO_ADDRESS,
  CONFIG_MAIN_HOME_PRO_API_KEY,
  CONFIG_TARIFF_COMPARISON_MPAN_MPRN,
  DATA_ACCOUNT,
  DOMAIN,

  DATA_CLIENT
)
from .api_client import ApiException, OctopusEnergyApiClient, TimeoutException
from .heat_pump import get_mock_heat_pump_id, mock_heat_pump_status_and_configuration
from .utils.debug_overrides import AccountDebugOverride, async_get_account_debug_override

_LOGGER = logging.getLogger(__name__)
CONFIG_SENSITIVE = {
  CONFIG_ACCOUNT_ID, CONFIG_MAIN_API_KEY, CONFIG_MAIN_HOME_PRO_ADDRESS,
  CONFIG_MAIN_HOME_PRO_API_KEY, CONFIG_COST_TRACKER_MPAN, CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  CONFIG_TARIFF_COMPARISON_MPAN_MPRN,
}

async def async_get_device_consumption_data(client: OctopusEnergyApiClient, device_id: str):
  current: datetime = now()
  period_from = current - timedelta(minutes=120)
  period_to = current
  try:
    consumption_data = await client.async_get_smart_meter_consumption(
      device_id,
      period_from,
      period_to)
  
    if consumption_data is not None and len(consumption_data) > 0:
      return consumption_data[-1]
    
    return "Not available"
  
  except ApiException:
    return "Failed to retrieve"

async def async_get_diagnostics(client: OctopusEnergyApiClient, account_id: str, existing_account_info: dict, account_debug_override: AccountDebugOverride | None, get_entity_info: Callable[[dict], dict]):
  _LOGGER.info('Retrieving account details for diagnostics...')

  if existing_account_info is None:
    try:
      account_info = await client.async_get_account(account_id)
    except ApiException:
      account_info = None
  else:
    account_info = copy.deepcopy(existing_account_info)

  redacted_mappings = {account_id: "A"}
  redacted_mapping_count = 1

  if account_info is not None:
    if account_info.get("id"):
      redacted_mappings[account_info["id"]] = "A"
    for index, property_id in enumerate(account_info.get("property_ids", []), start=1):
      redacted_mappings[str(property_id)] = f"property_{index}"

  points_length = account_info is not None and len(account_info["electricity_meter_points"])
  if account_info is not None and points_length > 0:
    for point_index in range(points_length):
      meters_length = len(account_info["electricity_meter_points"][point_index]["meters"])
      for meter_index in range(meters_length):

        try:
          consumptions = await client.async_get_electricity_consumption(account_info["electricity_meter_points"][point_index]["mpan"], account_info["electricity_meter_points"][point_index]["meters"][meter_index]["serial_number"], page_size=52)
          account_info["electricity_meter_points"][point_index]["meters"][meter_index]["latest_consumption_data"] = consumptions if consumptions is not None else "Not available"
        except TimeoutException:
          account_info["electricity_meter_points"][point_index]["meters"][meter_index]["latest_consumption_data"] = "timed out"
        except ApiException:
          account_info["electricity_meter_points"][point_index]["meters"][meter_index]["latest_consumption_data"] = "Failed to retrieve"

        device_id  = account_info["electricity_meter_points"][point_index]["meters"][meter_index]["device_id"]
        if device_id is not None and device_id != "":
          redacted_mappings[str(device_id)] = f"meter_{redacted_mapping_count}"
          account_info["electricity_meter_points"][point_index]["meters"][meter_index]["latest_device_consumption"] = await async_get_device_consumption_data(client, device_id)
        
        redacted_mappings[f"{account_info["electricity_meter_points"][point_index]["meters"][meter_index]["serial_number"]}"] = redacted_mapping_count
        account_info["electricity_meter_points"][point_index]["meters"][meter_index]["serial_number"] = redacted_mapping_count
        redacted_mapping_count += 1
        
        account_info["electricity_meter_points"][point_index]["meters"][meter_index] = async_redact_data(account_info["electricity_meter_points"][point_index]["meters"][meter_index], { "device_id" })
      
      redacted_mappings[f"{account_info["electricity_meter_points"][point_index]["mpan"]}"] = redacted_mapping_count
      account_info["electricity_meter_points"][point_index]["mpan"] = redacted_mapping_count
      redacted_mapping_count += 1

  points_length = account_info is not None and len(account_info["gas_meter_points"])
  if account_info is not None and points_length > 0:
    for point_index in range(points_length):
      meters_length = len(account_info["gas_meter_points"][point_index]["meters"])
      for meter_index in range(meters_length):
        
        try:
          consumptions = await client.async_get_gas_consumption(account_info["gas_meter_points"][point_index]["mprn"], account_info["gas_meter_points"][point_index]["meters"][meter_index]["serial_number"], page_size=52)
          account_info["gas_meter_points"][point_index]["meters"][meter_index]["latest_consumption_data"] = consumptions if consumptions is not None else "Not available"
        except TimeoutException:
          account_info["gas_meter_points"][point_index]["meters"][meter_index]["latest_consumption_data"] = "timed out"
        except ApiException:
          account_info["gas_meter_points"][point_index]["meters"][meter_index]["latest_consumption_data"] = "Failed to retrieve"

        device_id  = account_info["gas_meter_points"][point_index]["meters"][meter_index]["device_id"]
        if device_id is not None and device_id != "":
          redacted_mappings[str(device_id)] = f"meter_{redacted_mapping_count}"
          account_info["gas_meter_points"][point_index]["meters"][meter_index]["latest_device_consumption"] = await async_get_device_consumption_data(client, device_id)

        redacted_mappings[f"{account_info["gas_meter_points"][point_index]["meters"][meter_index]["serial_number"]}"] = redacted_mapping_count
        account_info["gas_meter_points"][point_index]["meters"][meter_index]["serial_number"] = redacted_mapping_count
        redacted_mapping_count += 1

        account_info["gas_meter_points"][point_index]["meters"][meter_index] = async_redact_data(account_info["gas_meter_points"][point_index]["meters"][meter_index], { "device_id" })

      redacted_mappings[f"{account_info["gas_meter_points"][point_index]["mprn"]}"] = redacted_mapping_count
      account_info["gas_meter_points"][point_index]["mprn"] = redacted_mapping_count
      redacted_mapping_count += 1

  intelligent_devices_dict = []
  try:
    intelligent_devices = await client.async_get_intelligent_devices(account_id)
  except ApiException:
    intelligent_devices = []
  for index, intelligent_device in enumerate(intelligent_devices or [], start=1):
    redacted_mappings[str(intelligent_device.id)] = f"intelligent_device_{index}"
    intelligent_device_dict = intelligent_device.to_dict()
    intelligent_device_dict["id"] = "**REDACTED**"
    try:
      intelligent_settings = await client.async_get_intelligent_settings(account_id, intelligent_device.id)
      intelligent_device_dict["settings"] = intelligent_settings.dict() if intelligent_settings is not None else None
    except ApiException:
      intelligent_device_dict["settings"] = "Failed to retrieve"

    intelligent_devices_dict.append(intelligent_device_dict)
  
  mock_heat_pump = account_debug_override.mock_heat_pump if account_debug_override is not None else False

  heat_pumps = {}
  if mock_heat_pump:
    heat_pump_id = get_mock_heat_pump_id()
    redacted_mappings[str(heat_pump_id)] = "heat_pump_1"
    heat_pumps["heat_pump_1"] = mock_heat_pump_status_and_configuration().dict()
  else:
    try:
      heat_pump_ids = await client.async_get_heat_pump_ids(account_id, account_info.get("property_ids", [])) if account_info is not None else []
    except ApiException:
      heat_pump_ids = []
    for index, heat_pump_id in enumerate(heat_pump_ids or [], start=1):
      key = f"heat_pump_{index}"
      redacted_mappings[str(heat_pump_id)] = key
      try:
        heat_pump = await client.async_get_heat_pump_configuration_and_status(account_id, heat_pump_id)
        heat_pumps[key] = async_redact_data(heat_pump.dict(), {"serialNumber"}) if heat_pump is not None else "Not found"
      except ApiException:
        heat_pumps[key] = "Failed to retrieve"

  if account_info is not None:
    account_info = async_redact_data(account_info, {"id", "property_ids"})

  identifiers = {key.casefold(): str(value) for key, value in redacted_mappings.items() if key}
  for key, value in tuple(identifiers.items()):
    identifiers.setdefault(slugify(key), value)
  id_pattern = re.compile("|".join(
    re.escape(key) if not key.isdecimal() else rf"(?<![0-9]){re.escape(key)}(?![0-9])"
    for key in sorted(filter(None, identifiers), key=len, reverse=True)
  ), re.IGNORECASE)

  def replace_ids(value):
    if isinstance(value, str):
      value = id_pattern.sub(lambda match: identifiers[match.group(0).casefold()], value)
    elif isinstance(value, dict):
      value = {replace_ids(key): replace_ids(item) for key, item in value.items()}
    elif isinstance(value, list):
      value = [replace_ids(item) for item in value]
    return value

  return replace_ids({
    "timestamp_captured": now(),
    "account": account_info,
    "using_cached_account_data": existing_account_info is not None,
    "entities": get_entity_info(redacted_mappings),
    "intelligent_devices": intelligent_devices_dict,
    "heat_pumps": heat_pumps,
  })

ignored_attributes = [
  "mpan", "mprn", "serial_number", "friendly_name", "icon", "unit_of_measurement",
  "device_class", "state_class", "account_id", "device_id", "intelligent_device_id", "euid",
]

async def _async_get_entry_diagnostics(hass, entry, device=None):
  config = dict(entry.data)
  account_id = config[CONFIG_ACCOUNT_ID]
  account = hass.data.get(DOMAIN, {}).get(account_id, {})
  client = account.get(DATA_CLIENT)
  redacted_config = async_redact_data(config, CONFIG_SENSITIVE)
  if client is None:
    return {"config_entry": redacted_config, "account": "Not loaded"}
  account_result = account.get(DATA_ACCOUNT)
  account_info = account_result.account if account_result is not None else None
  account_debug_override = await async_get_account_debug_override(hass, account_id)

  def get_entity_info(_redacted_mappings):
    entities = {}
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
      if entity.platform != DOMAIN or (device is not None and entity.device_id != device.id):
        continue
      state = hass.states.get(entity.entity_id)
      details = {
        "last_updated": state.last_updated if state is not None else None,
        "last_changed": state.last_changed if state is not None else None,
      }
      if device is not None:
        details["state"] = state.state if state is not None else None
        details["attributes"] = dict_to_typed_dict(state.attributes, ignored_attributes) if state is not None else None
      entities[entity.unique_id] = details
    return entities

  diagnostics = await async_get_diagnostics(client, account_id, account_info, account_debug_override, get_entity_info)
  return {**diagnostics, "config_entry": redacted_config}

async def async_get_device_diagnostics(hass, entry, device):
  """Return diagnostics for a device in the requested config entry."""
  return await _async_get_entry_diagnostics(hass, entry, device)

async def async_get_config_entry_diagnostics(hass, entry):
  """Return diagnostics for the requested config entry."""
  return await _async_get_entry_diagnostics(hass, entry)
