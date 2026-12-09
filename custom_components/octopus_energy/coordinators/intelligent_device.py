import logging
from datetime import datetime, timedelta

from homeassistant.util.dt import (now)
from homeassistant.helpers.update_coordinator import (
  DataUpdateCoordinator
)

from homeassistant.helpers import issue_registry as ir

from ..const import (
  COORDINATOR_REFRESH_IN_SECONDS,
  DATA_INTELLIGENT_DEVICES,
  DOMAIN,

  DATA_CLIENT,
  DATA_INTELLIGENT_DEVICE_COORDINATOR,
  REFRESH_RATE_IN_MINUTES_INTELLIGENT_DEVICE,
  REPAIR_INTELLIGENT_DEVICE_ADDED,
  REPAIR_INTELLIGENT_DEVICE_CHANGED,
  REPAIR_INTELLIGENT_DEVICE_NOT_FOUND,
  REPAIR_INTELLIGENT_DEVICE_REMOVED,
)

from ..api_client import ApiException, OctopusEnergyApiClient
from . import BaseCoordinatorResult, register_refresh_coordinator
from ..api_client.intelligent_device import IntelligentDevice
from ..intelligent import mock_intelligent_devices
from ..storage.intelligent_device import (
  async_remember_intelligent_device_providers,
  async_save_cached_intelligent_devices,
  preserve_cached_intelligent_device_metadata,
)
from ..utils.repairs import safe_repair_key

_LOGGER = logging.getLogger(__name__)

class IntelligentDeviceCoordinatorResult(BaseCoordinatorResult):
  devices: list[IntelligentDevice]

  def __init__(self, last_evaluated: datetime, request_attempts: int, devices: list[IntelligentDevice], last_error: Exception | None = None, *, startup_cache: bool = False):
    super().__init__(last_evaluated, request_attempts, 0 if startup_cache else REFRESH_RATE_IN_MINUTES_INTELLIGENT_DEVICE, None, last_error)
    self.devices = devices
    self.startup_cache = startup_cache

async def async_refresh_devices(
  hass,
  current: datetime,
  client: OctopusEnergyApiClient,
  account_id: str,
  current_intelligent_devices: list[IntelligentDevice],
  mock_intelligent_data: bool,
  previous_request: IntelligentDeviceCoordinatorResult,
  known_providers: dict[str, str] | None = None,
):
  if (current >= previous_request.next_refresh):

    # Delete legacy issues
    ir.async_delete_issue(hass, DOMAIN, REPAIR_INTELLIGENT_DEVICE_NOT_FOUND.format(account_id))

    try:
      if mock_intelligent_data:
        devices = mock_intelligent_devices()
      else:
        known_device_ids = frozenset(known_providers or {}) | frozenset(device.id for device in previous_request.devices)
        devices = await client.async_get_intelligent_devices(
          account_id, known_device_ids=known_device_ids,
        )
        preserve_cached_intelligent_device_metadata(devices, previous_request.devices, known_providers)

      # Check if new devices have been added
      for device in devices:
        device_present = False
        for current_device in current_intelligent_devices:
          if device.id == current_device.id:
            device_present = True
            break

        if device_present == False:
          ir.async_create_issue(
            hass,
            DOMAIN,
            safe_repair_key(REPAIR_INTELLIGENT_DEVICE_ADDED, device.id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="intelligent_device_added",
            translation_placeholders={ "account_id": account_id },
          )
        else:
          ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_INTELLIGENT_DEVICE_ADDED, device.id))

      # Check if devices have been removed
      for current_device in current_intelligent_devices:
        # Delete legacy issues
        ir.async_delete_issue(hass, DOMAIN, REPAIR_INTELLIGENT_DEVICE_CHANGED.format(current_device.id))
        device_present = False
        for device in devices:
          if device.id == current_device.id:
            device_present = True
            break

        if device_present == False:
          ir.async_create_issue(
            hass,
            DOMAIN,
            safe_repair_key(REPAIR_INTELLIGENT_DEVICE_REMOVED, current_device.id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="intelligent_device_removed",
            translation_placeholders={ "account_id": account_id },
          )
        else:
          ir.async_delete_issue(hass, DOMAIN, safe_repair_key(REPAIR_INTELLIGENT_DEVICE_REMOVED, current_device.id))

      return IntelligentDeviceCoordinatorResult(current, 1, devices)
    except Exception as e:
      if isinstance(e, ApiException) == False:
        raise
      
      result = IntelligentDeviceCoordinatorResult(
        previous_request.last_evaluated,
        previous_request.request_attempts + 1,
        previous_request.devices,
        last_error=e,
        startup_cache=previous_request.startup_cache,
      )
      
      if (result.request_attempts == 2):
        _LOGGER.warning(f'Failed to retrieve intelligent device information - using cached version. See diagnostics sensor for more information.')
      
      return result

  return previous_request

async def async_setup_intelligent_devices_coordinator(
  hass, account_id: str, intelligent_devices: list[IntelligentDevice], mock_intelligent_data: bool, *,
  known_providers: dict[str, str], provider_metadata_saved: bool,
):
  async def async_update_intelligent_devices_data():
    """Fetch data from API endpoint."""
    nonlocal known_providers, provider_metadata_saved
    account_data = hass.data[DOMAIN][account_id]
    client: OctopusEnergyApiClient = account_data[DATA_CLIENT]
    previous = account_data[DATA_INTELLIGENT_DEVICES]

    result = await async_refresh_devices(
      hass,
      now(),
      client,
      account_id,
      intelligent_devices,
      mock_intelligent_data,
      previous,
      known_providers,
    )
    if hass.data.get(DOMAIN, {}).get(account_id) is account_data and account_data.get(DATA_CLIENT) is client:
      account_data[DATA_INTELLIGENT_DEVICES] = result
      if result is not previous and result.last_error is None and not mock_intelligent_data:
        if not provider_metadata_saved:
          known_providers, provider_metadata_saved = await async_remember_intelligent_device_providers(
            hass, account_id, previous.devices, known_providers=known_providers,
          )
        if (provider_metadata_saved and hass.data.get(DOMAIN, {}).get(account_id) is account_data
            and account_data.get(DATA_CLIENT) is client):
          await async_save_cached_intelligent_devices(hass, account_id, result.devices)
    return result

  hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DEVICE_COORDINATOR] = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name=f"update_intelligent_devices_{account_id}",
    update_method=async_update_intelligent_devices_data,
    # The result controls the API request schedule independently of the poll interval.
    update_interval=timedelta(seconds=COORDINATOR_REFRESH_IN_SECONDS),
    always_update=True
  )
  register_refresh_coordinator(hass, account_id, "intelligent_devices", hass.data[DOMAIN][account_id][DATA_INTELLIGENT_DEVICE_COORDINATOR], 1)
