from datetime import datetime, timedelta
import logging
from typing import List

from homeassistant.util.dt import (utcnow)
from homeassistant.exceptions import ServiceValidationError

from homeassistant.const import (
    UnitOfTemperature,
    PRECISION_HALVES,
    ATTR_TEMPERATURE,
    STATE_OFF,
    STATE_ON
)
from homeassistant.core import HomeAssistant, callback

from homeassistant.util.dt import (now)
from homeassistant.helpers.update_coordinator import (
  CoordinatorEntity
)
from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
    STATE_HEAT_PUMP,
    STATE_HIGH_DEMAND,
    STATE_ELECTRIC
)

from .base import (BaseOctopusEnergyHeatPumpSensor)
from ..utils.attributes import dict_to_typed_dict
from ..api_client.heat_pump import ConfigurationZone, HeatPump, Sensor, Zone
from ..coordinators.heat_pump_configuration_and_status import HeatPumpCoordinatorResult
from ..api_client import OctopusEnergyApiClient
from ..const import DEFAULT_BOOST_TEMPERATURE_WATER, DOMAIN

_LOGGER = logging.getLogger(__name__)

OE_TO_HA_STATE = {
    "AUTO": STATE_HEAT_PUMP,
    "BOOST": STATE_HIGH_DEMAND,
    "ON": STATE_ELECTRIC,
    "OFF": STATE_OFF,
}

HA_TO_OE_STATE = {
    STATE_HEAT_PUMP: "AUTO",
    STATE_HIGH_DEMAND: "BOOST",
    STATE_ELECTRIC: "ON",
    STATE_OFF: "OFF",
}

_NATIVE_TEMPERATURES = hasattr(WaterHeaterEntity, "native_current_temperature")

class OctopusEnergyHeatPumpWaterHeater(CoordinatorEntity, BaseOctopusEnergyHeatPumpSensor, WaterHeaterEntity):
  """Sensor for interacting with a heat pump water heater zone."""

  _attr_supported_features = (
    WaterHeaterEntityFeature.ON_OFF
    | WaterHeaterEntityFeature.TARGET_TEMPERATURE
    | WaterHeaterEntityFeature.OPERATION_MODE
  )

  _attr_operation_list = [STATE_ELECTRIC, STATE_OFF, STATE_HEAT_PUMP, STATE_HIGH_DEMAND]
  _attr_current_operation = None
  # Home Assistant 2026.11 renamed the temperature unit and values to native_*
  # (the old names stop working in 2027.11)
  if _NATIVE_TEMPERATURES:
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
  else:
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
  _current_temperature: float | None = None
  _target_temperature: float | None = None
  _attr_precision = PRECISION_HALVES

  def __init__(self, hass: HomeAssistant, coordinator, client: OctopusEnergyApiClient, account_id: str, heat_pump_id: str, heat_pump: HeatPump, zone: ConfigurationZone, is_mocked: bool):
    """Init sensor."""
    self._zone = zone
    self._account_id = account_id
    self._client = client
    self._is_mocked = is_mocked
    self._end_timestamp = None

    minimum = heat_pump.minWaterSetpoint if heat_pump.minWaterSetpoint is not None else 40
    maximum = heat_pump.maxWaterSetpoint if heat_pump.maxWaterSetpoint is not None else 60
    self._attr_min_temp, self._attr_max_temp = (minimum, maximum) if 0 < minimum <= maximum else (40, 60)

    # Pass coordinator to base class
    CoordinatorEntity.__init__(self, coordinator)
    BaseOctopusEnergyHeatPumpSensor.__init__(self, hass, heat_pump_id, heat_pump, "water_heater")

    self._state = None
    self._last_updated = None

  @property
  def native_current_temperature(self) -> float | None:
    """Return the current temperature."""
    return self._current_temperature

  @property
  def native_target_temperature(self) -> float | None:
    """Return the target temperature."""
    return self._target_temperature

  if not _NATIVE_TEMPERATURES:
    current_temperature = native_current_temperature
    target_temperature = native_target_temperature

  @property
  def unique_id(self):
    """The id of the sensor."""
    return f"octopus_energy_heat_pump_{self._heat_pump_id}_{self._zone.configuration.code}"
    
  @property
  def name(self):
    """Name of the sensor."""
    return f"Zone ({self._zone.configuration.displayName}) Heat Pump ({self._heat_pump_id})"
  
  @callback
  def _handle_coordinator_update(self) -> None:
    """Retrieve the previous rate."""

    current = now()
    result: HeatPumpCoordinatorResult = self.coordinator.data if self.coordinator is not None and self.coordinator.data is not None else None    
    if (result is not None and 
        result.data is not None and 
        result.data.heatPumpControllerStatus is not None and
        result.data.heatPumpControllerStatus.zones and
        (self._last_updated is None or self._last_updated < result.last_retrieved)):
      _LOGGER.debug(f"Updating OctopusEnergyHeatPumpWaterHeater for '{self._heat_pump_id}/{self._zone.configuration.code}'")

      zones: List[Zone] = result.data.heatPumpControllerStatus.zones
      for zone in zones:
        if zone.telemetry is not None and zone.zone == self._zone.configuration.code:

          self._attr_current_operation = OE_TO_HA_STATE.get(zone.telemetry.mode)
          if self._attr_current_operation is None and zone.telemetry.mode is not None:
            _LOGGER.warning("Unknown water heater mode: %s", zone.telemetry.mode)

          self._target_temperature = None
          if zone.telemetry.setpointInCelsius is not None and zone.telemetry.setpointInCelsius > 0:
            self._target_temperature = zone.telemetry.setpointInCelsius

          if result.data.heatPumpControllerStatus.sensors and self._zone.configuration.primarySensor:
            sensors: List[Sensor] = result.data.heatPumpControllerStatus.sensors
            for sensor in sensors:
              if sensor.code == self._zone.configuration.primarySensor and sensor.telemetry is not None:
                self._current_temperature = sensor.telemetry.temperatureInCelsius
                self._attr_current_humidity = sensor.telemetry.humidityPercentage

          if result.data.heatPumpControllerConfiguration is not None and result.data.heatPumpControllerConfiguration.zones:
            configs: List[ConfigurationZone] = result.data.heatPumpControllerConfiguration.zones
            for config in configs:
              if config.configuration is not None and config.configuration.code == self._zone.configuration.code and config.configuration.currentOperation is not None:
                self._end_timestamp = datetime.fromisoformat(config.configuration.currentOperation.end) if config.configuration.currentOperation.end is not None else None
      
      self._last_updated = current

    self._attributes = dict_to_typed_dict(self._attributes)
    super()._handle_coordinator_update()

  async def async_set_operation_mode(self, operation_mode: str):
    """Set new target operation mode."""
    if operation_mode == STATE_HIGH_DEMAND:
      await self.async_boost_water_heater(1, 0)
      return

    zone_mode = self._get_zone_mode(operation_mode)
    try:
      await self._client.async_set_heat_pump_zone_mode(self._account_id, self._heat_pump_id, self._zone.configuration.code, zone_mode, None)
    except Exception as e:
      if self._is_mocked:
        _LOGGER.warning(f'Suppress async_set_operation_mode error due to mocking mode: {e}')
      else:
        raise

    self._attr_current_operation = operation_mode
    self._end_timestamp = None
    self.async_write_ha_state()

  async def async_turn_on(self):
    """Turn the entity on."""
    await self.async_set_operation_mode(STATE_ELECTRIC)

  async def async_turn_off(self):
    """Turn the entity off."""
    await self.async_set_operation_mode(STATE_OFF)

  async def async_set_temperature(self, **kwargs) -> None:
    """Set new target temperature."""
    target_temperature = kwargs[ATTR_TEMPERATURE]
    self._validate_target_temperature(target_temperature)
    zone_mode = self._get_zone_mode(self._attr_current_operation)
    if zone_mode == "BOOST" and self._end_timestamp is None:
      raise ServiceValidationError("The end time of the active water heater boost is unknown")
    try:
      if zone_mode == "BOOST":
        await self._client.async_boost_heat_pump_zone(self._account_id, self._heat_pump_id, self._zone.configuration.code, self._end_timestamp, target_temperature)
      else:
        await self._client.async_set_heat_pump_zone_mode(self._account_id, self._heat_pump_id, self._zone.configuration.code, zone_mode, target_temperature)
    except Exception as e:
      if self._is_mocked:
        _LOGGER.warning(f'Suppress async_set_temperature error due to mocking mode: {e}')
      else:
        raise

    self._target_temperature = target_temperature
    self.async_write_ha_state()

  @callback
  async def async_boost_water_heater(self, hours: int, minutes: int, target_temperature: float | None = None):
    """Boost the water heater"""

    end_timestamp = utcnow() + timedelta(hours=hours, minutes=minutes)
    boost_temperature = target_temperature if target_temperature is not None else self._target_temperature
    if boost_temperature is None:
      boost_temperature = min(self._attr_max_temp, max(self._attr_min_temp, DEFAULT_BOOST_TEMPERATURE_WATER))
    self._validate_target_temperature(boost_temperature)

    try:
      await self._client.async_boost_heat_pump_zone(
        self._account_id,
        self._heat_pump_id,
        self._zone.configuration.code,
        end_timestamp,
        boost_temperature
      )
    except Exception as e:
      if self._is_mocked:
        _LOGGER.warning(f'Suppress async_boost_water_heater error due to mocking mode: {e}')
      else:
        raise

    self._end_timestamp = end_timestamp
    self._attr_current_operation = STATE_HIGH_DEMAND
    self.async_write_ha_state()

  def _validate_target_temperature(self, target_temperature: float) -> None:
    if not self._attr_min_temp <= target_temperature <= self._attr_max_temp:
      raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="invalid_target_temperature",
        translation_placeholders={
          "min_temperature": self._attr_min_temp,
          "max_temperature": self._attr_max_temp,
        },
      )

  @staticmethod
  def _get_zone_mode(operation_mode):
    if operation_mode not in HA_TO_OE_STATE:
      raise ServiceValidationError("The water heater operation mode is unknown")
    return HA_TO_OE_STATE[operation_mode]
