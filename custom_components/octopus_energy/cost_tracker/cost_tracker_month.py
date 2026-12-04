from datetime import datetime, timedelta
import logging

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import as_local, now

from homeassistant.components.sensor import (
  RestoreSensor,
  SensorDeviceClass,
  SensorStateClass,
)

from homeassistant.helpers.event import (
  EventStateChangedData,
  async_track_state_change_event,
  async_track_entity_registry_updated_event,
  async_track_time_change,
)

from homeassistant.const import (
    Platform,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)

from ..const import (
  CONFIG_COST_TRACKER_MONTH_DAY_RESET,
  CONFIG_COST_TRACKER_NAME,
  CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  DOMAIN,
)

from . import accumulate_cost

from ..utils.attributes import dict_to_typed_dict
from .base import BaseCostTracker, get_cost_tracker_unique_id

_LOGGER = logging.getLogger(__name__)

class OctopusEnergyCostTrackerMonthSensor(RestoreSensor, BaseCostTracker):
  """Sensor for calculating the cost for a given sensor over the course of a month."""

  def __init__(self, hass: HomeAssistant, config_entry, config, device_entry, tracked_entity_unique_id: str, peak_type = None):
    """Init sensor."""
    # Pass coordinator to base class

    self._state = None
    self._config = config
    self._attributes = self._config.copy()
    self._attributes["total_consumption"] = 0
    self._attributes["accumulated_data"] = []
    self._last_reset = None
    self._tracked_entity_unique_id = tracked_entity_unique_id
    self._tracked_entity_id = None
    self._config_entry = config_entry
    self._peak_type = peak_type
    
    self._hass = hass
    name = get_cost_tracker_unique_id(config[CONFIG_COST_TRACKER_NAME], peak_type, "month")
    self.entity_id = generate_entity_id("sensor.{}", name, hass=hass)

    BaseCostTracker.__init__(self, hass, config[CONFIG_COST_TRACKER_TARGET_ENTITY_ID])

  @property
  def entity_registry_enabled_default(self) -> bool:
    """Return if the entity should be enabled when first added.

    This only applies when fist added to the entity registry.
    """
    return self._peak_type is None

  @property
  def unique_id(self):
    """The id of the sensor."""
    return get_cost_tracker_unique_id(self._config_entry.entry_id, self._peak_type, "month")
    
  @property
  def name(self):
    """Name of the sensor."""
    base_name = f"Octopus Energy Cost Tracker {self._config[CONFIG_COST_TRACKER_NAME]} Month"
    if self._peak_type is not None:
      return f"{base_name} ({self._peak_type})"

    return base_name
    

  @property
  def device_class(self):
    """The type of sensor"""
    return SensorDeviceClass.MONETARY
  
  @property
  def state_class(self):
    """The state class of sensor"""
    return SensorStateClass.TOTAL
  
  @property
  def native_unit_of_measurement(self):
    """The unit of measurement of sensor"""
    return "GBP"
  
  @property
  def icon(self):
    """Icon of the sensor."""
    return "mdi:currency-gbp"

  @property
  def extra_state_attributes(self):
    """Attributes of the sensor."""
    return self._attributes
  
  @property
  def native_value(self):
    """Determines the total cost of the tracked entity."""
    return self._state
  
  @property
  def last_reset(self):
    """Return the time when the sensor was last reset, if any."""
    return self._last_reset
  
  async def async_added_to_hass(self):
    """Call when entity about to be added to hass."""
    # If not None, we got an initial value.
    await super().async_added_to_hass()
    state = await self.async_get_last_state()
    last_sensor_state = await self.async_get_last_sensor_data()
    
    if state is not None and last_sensor_state is not None and self._state is None:
      self._state = None if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) else last_sensor_state.native_value
      self._attributes = dict_to_typed_dict(state.attributes)
      self._last_reset = self._attributes.pop("last_reset", None)
      # Make sure our attributes don't override any changed settings
      self._attributes.update(self._config)
    
      _LOGGER.debug(f'Restored {self.unique_id} state: {self._state}')

    self._reset_if_new_month(now())
    self.async_on_remove(async_track_time_change(self.hass, self._async_reset_at_midnight, hour=0, minute=0, second=0))

    registry = er.async_get(self.hass)
    self._tracked_entity_id = registry.async_get_entity_id(Platform.SENSOR, DOMAIN, self._tracked_entity_unique_id)
    if self._tracked_entity_id is None:
      _LOGGER.warning(f"Unable to find tracked cost sensor with unique ID '{self._tracked_entity_unique_id}'")
      return

    self.async_on_remove(
      async_track_state_change_event(
        self.hass, [self._tracked_entity_id], self._async_calculate_cost
      )
    )

    self.async_on_remove(
      async_track_entity_registry_updated_event(
        self.hass, [self._tracked_entity_id], self._async_update_tracked_entity
      )
    )

  async def _async_update_tracked_entity(self, event) -> None:
    data = event.data
    if data["action"] != "update":
      return

    if "entity_id" in data["changes"]:
      new_entity_id = data["entity_id"]
      _LOGGER.debug(f"Tracked entity for '{self.entity_id}' updated from '{self._tracked_entity_id}' to '{new_entity_id}'. Reloading...")
      await self._hass.config_entries.async_reload(self._config_entry.entry_id)

  async def _async_calculate_cost(self, event: Event[EventStateChangedData]):
    current = now()
    reset = self._reset_if_new_month(current)

    new_state = event.data["new_state"]
    if new_state is None or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
      if reset:
        self.async_write_ha_state()
      return
    
    _LOGGER.debug(f"Source entity updated for '{self.entity_id}'; Event: {event.data}")

    self._recalculate_cost(current, float(new_state.state), float(new_state.attributes["total_consumption"]))
  
  @callback
  async def async_reset_cost_tracker(self):
    """Resets the sensor"""
    self._state = 0
    self._attributes["accumulated_data"] = []
    self._attributes["total_consumption"] = 0

    self.async_write_ha_state()

  @callback
  async def async_adjust_accumulative_cost_tracker(self, date, consumption: float, cost: float):
    """Adjusts the sensor"""
    selected_date = None
    for data in self._attributes["accumulated_data"]:
      if data["start"].date() == date:
        selected_date = data["start"]

    if selected_date is None:
      raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="cost_tracker_invalid_date",
        translation_placeholders={ 
          "min_date": self._attributes["accumulated_data"][0]["start"].date(),
          "max_date": self._attributes["accumulated_data"][-1]["start"].date() 
        },
      )

    self._recalculate_cost(selected_date, cost, consumption)

  def _recalculate_cost(self, current: datetime, new_cost: float, new_consumption: float):
    result = accumulate_cost(current, self._attributes["accumulated_data"], new_cost, new_consumption)
        
    self._attributes["total_consumption"] = result.total_consumption
    self._attributes["accumulated_data"] = result.accumulative_data
    self._state = result.total_cost

    self.async_write_ha_state()

  def _reset_if_new_month(self, current: datetime):
    start_of_day = as_local(current).replace(hour=0, minute=0, second=0, microsecond=0)
    target_day = self._config.get(CONFIG_COST_TRACKER_MONTH_DAY_RESET, 1)
    if start_of_day.day < target_day:
      start_of_day = start_of_day.replace(day=1) - timedelta(days=1)
    period_start = start_of_day.replace(day=target_day)
    last_reset = self._last_reset
    if last_reset is None and self._attributes.get("accumulated_data"):
      last_reset = self._attributes["accumulated_data"][0]["start"]
    if last_reset is not None and last_reset < period_start:
      self._state = 0
      self._attributes["total_consumption"] = 0
      self._attributes["accumulated_data"] = []
    elif self._last_reset is not None:
      return False
    self._last_reset = period_start
    return True

  @callback
  def _async_reset_at_midnight(self, current: datetime):
    if self._reset_if_new_month(current):
      self.async_write_ha_state()
