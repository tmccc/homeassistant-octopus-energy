import logging
from homeassistant.helpers import storage

from ..api_client.intelligent_dispatches import IntelligentDispatches

_LOGGER = logging.getLogger(__name__)

async def async_load_cached_intelligent_dispatches(hass, account_id: str, device_id: str, *, allow_account_cache: bool = True) -> IntelligentDispatches | None:
  store = storage.Store(hass, "1", f"octopus_energy.intelligent_dispatches_{device_id}")

  try:
    data = await store.async_load()
    if data is not None:
      _LOGGER.debug(f"Loaded cached intelligent dispatches data for device {device_id}")
      return IntelligentDispatches.from_dict(data)
  except Exception:
    _LOGGER.debug("Could not read the device dispatch cache", exc_info=True)

  if not allow_account_cache:
    return None

  store = storage.Store(hass, "1", f"octopus_energy.{account_id}_intelligent_dispatches")
  try:
    data = await store.async_load()
    if data is not None:
      _LOGGER.debug(f"Loaded cached intelligent dispatches data for account {account_id}")
      return IntelligentDispatches.from_dict(data)
  except Exception:
    _LOGGER.debug("Could not read the account dispatch cache", exc_info=True)
  return None
  
async def async_save_cached_intelligent_dispatches(hass, device_id: str, intelligent_dispatches: IntelligentDispatches):
  if intelligent_dispatches is not None:
    store = storage.Store(hass, "1", f"octopus_energy.intelligent_dispatches_{device_id}")
    await store.async_save(intelligent_dispatches.to_dict())
    _LOGGER.debug(f"Saved intelligent dispatches data for ({device_id})")
