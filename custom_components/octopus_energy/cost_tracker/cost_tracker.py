from datetime import datetime
import logging

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.util.dt import as_local, as_utc, now, parse_datetime

from homeassistant.helpers.update_coordinator import (
  CoordinatorEntity
)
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
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfEnergy,
)

from homeassistant.util.unit_conversion import (
    EnergyConverter,
)

from ..const import (
  CONFIG_ACCOUNT_ID,
  CONFIG_COST_TRACKER_ENTITY_ACCUMULATIVE_VALUE,
  CONFIG_COST_TRACKER_MANUAL_RESET,
  CONFIG_COST_TRACKER_MPAN,
  CONFIG_COST_TRACKER_TARGET_ENTITY_ID,
  CONFIG_COST_TRACKER_NAME,
  DOMAIN,
)

from ..coordinators.electricity_rates import ElectricityRatesCoordinatorResult
from . import add_consumption
from ..cost_tracker import calculate_consumption_and_cost
from ..utils.rate_information import get_rate_index, get_unique_rates
from ..utils.attributes import dict_to_typed_dict
from ..utils.conversions import round_pounds
from .base import BaseCostTracker, _charge_start, _raw_cost, get_cost_tracker_unique_id
from ..config.cost_tracker import build_cost_tracker_unique_id

_LOGGER = logging.getLogger(__name__)


def _stored_cost(charges):
  return round_pounds(sum(map(_raw_cost, charges)))


class OctopusEnergyCostTrackerSensor(CoordinatorEntity, RestoreSensor, BaseCostTracker):
  """Sensor for calculating the cost for a given sensor."""

  def __init__(self, hass: HomeAssistant, coordinator, config_entry, config, device_entry, peak_type = None):
    """Init sensor."""
    # Pass coordinator to base class
    CoordinatorEntity.__init__(self, coordinator)

    self._state = None
    self._config_entry = config_entry
    self._config = config
    self._attributes = self._config.copy()
    self._attributes["is_tracking"] = True
    self._attributes["tracked_charges"] = []
    self._attributes["untracked_charges"] = []
    self._last_reset = None
    self._peak_type = peak_type
    
    self._hass = hass
    name = get_cost_tracker_unique_id(config[CONFIG_COST_TRACKER_NAME], peak_type)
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
    return get_cost_tracker_unique_id(
      self._config_entry.entry_id,
      self._peak_type,
    )
    
  @property
  def name(self):
    """Name of the sensor."""
    base_name = f"Octopus Energy Cost Tracker {self._config[CONFIG_COST_TRACKER_NAME]}"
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

    self._reset_if_new_day(now())
    if not self._config.get(CONFIG_COST_TRACKER_MANUAL_RESET):
      self.async_on_remove(async_track_time_change(self.hass, self._async_reset_at_midnight, hour=0, minute=0, second=0))

    self.async_on_remove(
        async_track_state_change_event(
            self.hass, [self._config[CONFIG_COST_TRACKER_TARGET_ENTITY_ID]], self._async_calculate_cost
        )
    )

    self.async_on_remove(
      async_track_entity_registry_updated_event(
        self.hass, [self._config[CONFIG_COST_TRACKER_TARGET_ENTITY_ID]], self._async_update_tracked_entity
      )
    )

  async def _async_update_tracked_entity(self, event) -> None:
    data = event.data
    if data["action"] != "update":
      return

    if "entity_id" in data["changes"]:
      new_entity_id = data["entity_id"]
      if new_entity_id != self._config[CONFIG_COST_TRACKER_TARGET_ENTITY_ID]:
        self._hass.config_entries.async_update_entry(
            self._config_entry,
            data={
              **self._config_entry.data,
              CONFIG_COST_TRACKER_TARGET_ENTITY_ID: new_entity_id,
            },
            unique_id=build_cost_tracker_unique_id(
              self._config[CONFIG_ACCOUNT_ID],
              new_entity_id,
              self._config[CONFIG_COST_TRACKER_MPAN]
            )
        )
        _LOGGER.debug(f"Tracked entity for '{self.entity_id}' updated from '{self._config[CONFIG_COST_TRACKER_TARGET_ENTITY_ID]}' to '{new_entity_id}'. Reloading...")
        await self._hass.config_entries.async_reload(self._config_entry.entry_id)

  async def _async_calculate_cost(self, event: Event[EventStateChangedData]):
    new_state = event.data["new_state"]
    old_state = event.data["old_state"]
    _LOGGER.debug(f"State updated for '{self._config[CONFIG_COST_TRACKER_TARGET_ENTITY_ID]}' for '{self.unique_id}': new_state: {new_state}; old_state: {old_state}")
    if new_state is None or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) or old_state is None or old_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
      return
    
    _LOGGER.debug(f'event: {event.data}')

    current = now()
    reset = self._reset_if_new_day(current)
    rates_result: ElectricityRatesCoordinatorResult = self.coordinator.data if self.coordinator is not None and self.coordinator.data is not None else None

    new_last_reset = None
    if "last_reset" in new_state.attributes and new_state.attributes["last_reset"] is not None:
      if isinstance(new_state.attributes["last_reset"], datetime):
        new_last_reset = new_state.attributes["last_reset"]
      else:
        new_last_reset = parse_datetime(new_state.attributes["last_reset"])

    old_last_reset = None
    if "last_reset" in old_state.attributes and old_state.attributes["last_reset"] is not None:
      if isinstance(old_state.attributes["last_reset"], datetime):
        old_last_reset = old_state.attributes["last_reset"]
      else:
        old_last_reset = parse_datetime(old_state.attributes["last_reset"])

    new_value = float(new_state.state)
    new_value = EnergyConverter.convert(new_value, new_state.attributes["unit_of_measurement"], UnitOfEnergy.KILO_WATT_HOUR) if "unit_of_measurement" in new_state.attributes else new_value
    old_value = None if old_state.state is None or old_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN) else float(old_state.state)
    old_value = EnergyConverter.convert(old_value, old_state.attributes["unit_of_measurement"], UnitOfEnergy.KILO_WATT_HOUR) if "unit_of_measurement" in old_state.attributes else old_value

    tracked, untracked = (self._attributes.get(key, []) or [] for key in ("tracked_charges", "untracked_charges"))
    is_manual_reset = self._config.get(CONFIG_COST_TRACKER_MANUAL_RESET, False)
    preserved = None
    if not is_manual_reset:
      active_tracked, retained_tracked = self._split_daily_charges(current, tracked)
      active_untracked, retained_untracked = self._split_daily_charges(current, untracked)
      tracked, untracked = active_tracked, active_untracked
      if retained_tracked or retained_untracked:
        # A tracker changing from manual to daily can have both old and current rows.
        # Retain the old part of its published total without re-pricing historical charges.
        cost = _stored_cost(retained_tracked) if self._state is None else float(self._state) - _stored_cost(tracked)
        total = self._attributes.get("total_consumption")
        if total is None:
          consumption = sum(charge["consumption"] for charge in retained_tracked + retained_untracked)
        else:
          consumption = total - sum(charge["consumption"] for charge in tracked + untracked)
        preserved = (retained_tracked, retained_untracked, cost, consumption)

    consumption_data = add_consumption(current,
                                       tracked,
                                       untracked,
                                       new_value,
                                       old_value,
                                       new_last_reset,
                                       old_last_reset,
                                       self._config[CONFIG_COST_TRACKER_ENTITY_ACCUMULATIVE_VALUE],
                                       self._attributes["is_tracking"] if "is_tracking" in self._attributes else True,
                                       is_manual_reset,
                                       new_state.attributes["state_class"] if "state_class" in new_state.attributes else None)
    
    
    _LOGGER.debug(f"Consumption calculated for '{self.unique_id}': {consumption_data}")

    if (consumption_data is not None and rates_result is not None and rates_result.rates is not None):
      self._recalculate_cost(current, consumption_data.tracked_consumption_data, consumption_data.untracked_consumption_data,
                             rates_result.rates, preserved=preserved)
    elif reset:
      self.async_write_ha_state()

  @callback
  async def async_update_cost_tracker_config(self, is_tracking_enabled: bool):
    """Toggle tracking on/off"""
    self._attributes["is_tracking"] = is_tracking_enabled

    self.async_write_ha_state()
  
  @callback
  async def async_reset_cost_tracker(self):
    """Resets the sensor"""
    self._clear_period("tracked_charges", "untracked_charges")
    self.async_write_ha_state()
    _LOGGER.debug(f"Cost tracker '{self.unique_id}' manually reset")

  @callback
  async def async_adjust_cost_tracker(self, datetime, consumption: float):
    """Adjusts the sensor"""
    target = as_utc(datetime)
    charges = self._attributes["tracked_charges"]
    selected_index = next((index for index, charge in enumerate(charges)
                           if as_utc(charge["start"]) <= target < as_utc(charge["end"])), None)
    if selected_index is None:
      raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="cost_tracker_invalid_date",
        translation_placeholders={ 
          "min_date": charges[0]["start"].date() if charges else as_local(target).date(),
          "max_date": charges[-1]["end"].date() if charges else as_local(target).date(),
        },
      )

    rates_result: ElectricityRatesCoordinatorResult = self.coordinator.data if self.coordinator is not None and self.coordinator.data is not None else None
    if rates_result is None or not rates_result.rates:
      raise ServiceValidationError("Tariff rates are unavailable for this cost tracker")

    updated_charges = charges.copy()
    updated_charges[selected_index] = {**charges[selected_index], "consumption": consumption}
    self._recalculate_cost(now(), updated_charges, self._attributes["untracked_charges"], rates_result.rates)
    _LOGGER.debug(f"Cost tracker '{self.unique_id}' manually adjusted")

  def _recalculate_cost(self, current: datetime, tracked_consumption_data: list, untracked_consumption_data: list,
                        rates: list, *, preserved=None):
    target_rate = None
    if self._peak_type is not None:
      unique_rates = get_unique_rates(current, rates)
      unique_rate_index = get_rate_index(len(unique_rates), self._peak_type)
      if unique_rate_index is None:
        self._state = None
        self.async_write_ha_state()
        return
      target_rate = unique_rates[unique_rate_index]

    preserve_prices_before = None
    if self._config.get(CONFIG_COST_TRACKER_MANUAL_RESET):
      preserve_prices_before = as_utc(as_local(current).replace(hour=0, minute=0, second=0, microsecond=0))

    tracked_result = calculate_consumption_and_cost(
      tracked_consumption_data,
      rates,
      0,
      None, # We want to always recalculate
      0,
      target_rate=target_rate,
      preserve_prices_before=preserve_prices_before,
    )

    untracked_result = calculate_consumption_and_cost(
      untracked_consumption_data,
      rates,
      0,
      None, # We want to always recalculate
      0,
      target_rate=target_rate,
      preserve_prices_before=preserve_prices_before,
    )

    _LOGGER.debug(f"Cost calculated for '{self.unique_id}'; tracked_result: {tracked_result}; untracked_result: {untracked_result}")

    if tracked_result is not None and untracked_result is not None:
      tracked, untracked = tracked_result["charges"], untracked_result["charges"]
      consumption = tracked_result["total_consumption"] + untracked_result["total_consumption"]
      cost = tracked_result["total_cost"]
      if preserved is not None:
        old_tracked, old_untracked, old_cost, old_consumption = preserved
        tracked = old_tracked + tracked
        untracked = old_untracked + untracked
        cost = round_pounds(old_cost + cost)
        consumption += old_consumption

      self._attributes["tracked_charges"] = tracked
      self._attributes["untracked_charges"] = untracked
      self._attributes["total_consumption"] = consumption
      self._state = cost

      self._attributes = dict_to_typed_dict(self._attributes)
      self.async_write_ha_state()

  def _reset_if_new_day(self, current: datetime):
    start_of_day = as_local(current).replace(hour=0, minute=0, second=0, microsecond=0)
    if not self._config.get(CONFIG_COST_TRACKER_MANUAL_RESET):
      return self._start_period(current, start_of_day, "tracked_charges", "untracked_charges")
    if isinstance(self._last_reset, datetime):
      return False

    earliest = min((charge["start"] for key in ("tracked_charges", "untracked_charges")
                    for charge in self._attributes.get(key, [])), key=as_utc, default=start_of_day)
    self._last_reset = as_local(earliest).replace(hour=0, minute=0, second=0, microsecond=0)
    return True

  @staticmethod
  def _split_daily_charges(current: datetime, charges: list):
    today, retained = [], []
    now_utc = as_utc(current)
    today_date = as_local(current).date()
    for charge in charges:
      start = _charge_start(charge)
      target = today if start is not None and start <= now_utc and as_local(start).date() == today_date else retained
      target.append(charge)
    return today, retained

  @callback
  def _async_reset_at_midnight(self, current: datetime):
    if self._reset_if_new_day(current):
      self.async_write_ha_state()
