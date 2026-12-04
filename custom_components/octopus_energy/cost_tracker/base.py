from homeassistant.helpers.device import async_entity_id_to_device


def get_cost_tracker_unique_id(tracker_id: str, peak_type=None, period=None):
  base_name = f"octopus_energy_cost_tracker_{tracker_id}"
  if period is not None:
    base_name = f"{base_name}_{period}"
  return f"{base_name}_{peak_type}" if peak_type is not None else base_name


class BaseCostTracker:
  def __init__(self, hass, source_entity_id: str):

    self.device_entry = async_entity_id_to_device(
      hass,
      source_entity_id,
    )
