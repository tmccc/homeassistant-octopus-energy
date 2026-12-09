import logging

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import storage

from ..api_client.intelligent_device import IntelligentDevice

_LOGGER = logging.getLogger(__name__)

async def async_load_cached_intelligent_devices(hass, account_id: str) -> list[IntelligentDevice] | None:
  store = storage.Store(hass, "1", f"octopus_energy.{account_id}_intelligent_devices")

  try:
    data = await store.async_load()
    if data is not None:
      _LOGGER.debug(f"Loaded cached intelligent device data for {account_id}")
      devices = []
      for item in data:
        capabilities = item.get("capabilities")
        devices.append(IntelligentDevice(
          item["id"],
          item.get("provider"),
          item["make"],
          item["model"],
          item["vehicleBatterySizeInKwh"],
          item["chargePointPowerInKw"],
          item["device_type"],
          capabilities=frozenset(capabilities) if capabilities is not None else None,
        ))

      return devices
  except:
    return []


async def async_remember_intelligent_device_providers(
  hass, account_id: str, cached_devices: list[IntelligentDevice] | None,
  *, known_providers: dict[str, str] | None = None,
) -> tuple[dict[str, str], bool]:
  """Keep provider metadata independently of the latest active device list."""
  from_roster = {device.id: device.provider for device in (cached_devices or []) if device.provider}
  store = storage.Store[dict[str, str]](
    hass, 1, f"octopus_energy.{account_id}_intelligent_device_providers", private=True, atomic_writes=True,
  )
  providers = (known_providers or {}) | from_roster
  try:
    stored = await store.async_load()
    if isinstance(stored, dict):
      providers = {
        device_id: provider for device_id, provider in stored.items()
        if isinstance(device_id, str) and isinstance(provider, str) and provider
      } | providers
    if not providers or providers == stored:
      return providers, True

    await store.async_save(providers)
    # Store logs disk write failures. Verify the migration before replacing the
    # old roster, which may be the only other copy of a provider.
    if await store.async_load() == providers:
      return providers, True
  except (HomeAssistantError, OSError):
    pass

  _LOGGER.warning("Could not save Intelligent Octopus provider metadata. Keeping the previous device cache.")
  return providers, False


def preserve_cached_intelligent_device_metadata(
  devices: list[IntelligentDevice], cached_devices: list[IntelligentDevice] | None,
  known_providers: dict[str, str] | None = None,
) -> None:
  cached_by_id = {device.id: device for device in (cached_devices or [])}
  known_providers = known_providers or {}
  for device in devices:
    cached = cached_by_id.get(device.id)
    if device.provider is None:
      device.provider = (cached.provider if cached is not None else None) or known_providers.get(device.id)
    if cached is not None and device.capabilities is None:
      device.capabilities = cached.capabilities
  
async def async_save_cached_intelligent_devices(hass, account_id: str, intelligent_devices: list[IntelligentDevice]):
  if intelligent_devices is not None:
    store = storage.Store(hass, "1", f"octopus_energy.{account_id}_intelligent_devices")
    await store.async_save(list(map(lambda x: x.to_dict(), intelligent_devices)))
    _LOGGER.debug(f"Saved intelligent device data for ({account_id})")
