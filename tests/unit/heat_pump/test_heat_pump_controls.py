from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from homeassistant.components.climate import HVACMode, PRESET_BOOST, PRESET_NONE
from homeassistant.components.water_heater import STATE_HEAT_PUMP, STATE_HIGH_DEMAND
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.dt import utcnow

from custom_components.octopus_energy.api_client import RequestException
from custom_components.octopus_energy import water_heater
from custom_components.octopus_energy.heat_pump import mock_heat_pump_status_and_configuration
from custom_components.octopus_energy.heat_pump.water_heater import OctopusEnergyHeatPumpWaterHeater
from custom_components.octopus_energy.heat_pump.zone import OctopusEnergyHeatPumpZone


def build(entity_class, zone_type):
  response = mock_heat_pump_status_and_configuration()
  config = response.heatPumpControllerConfiguration
  zone = next(item for item in config.zones if item.configuration.zoneType == zone_type)
  telemetry = next(item.telemetry for item in response.heatPumpControllerStatus.zones if item.zone == zone.configuration.code)
  client = Mock(async_set_heat_pump_zone_mode=AsyncMock(), async_boost_heat_pump_zone=AsyncMock())
  coordinator = Mock(data=SimpleNamespace(data=response, last_retrieved=utcnow()))
  entity = entity_class(Mock(), coordinator, client, "A-TEST", "PUMP", config.heatPump, zone, False)
  entity.async_write_ha_state = Mock()
  return entity, client, telemetry


@pytest.mark.asyncio
async def test_failed_climate_boost_preserves_preset_and_the_next_setpoint_is_normal():
  entity, client, _ = build(OctopusEnergyHeatPumpZone, "HEAT")
  entity._attr_hvac_mode = HVACMode.AUTO
  entity._attr_preset_mode = PRESET_NONE
  client.async_boost_heat_pump_zone.side_effect = RequestException("Boost rejected", [])

  with pytest.raises(RequestException, match="Boost rejected"):
    await entity.async_set_preset_mode(PRESET_BOOST)

  assert entity.preset_mode == PRESET_NONE
  assert entity._end_timestamp is None
  entity.async_write_ha_state.assert_not_called()
  await entity.async_set_temperature(temperature=21)
  client.async_boost_heat_pump_zone.assert_awaited_once()
  assert client.async_set_heat_pump_zone_mode.await_args.args[-2:] == ("AUTO", 21)


@pytest.mark.asyncio
async def test_failed_water_boost_preserves_operation_and_rejects_an_out_of_range_setting():
  entity, client, _ = build(OctopusEnergyHeatPumpWaterHeater, "WATER")
  entity._attr_current_operation = STATE_HEAT_PUMP
  client.async_boost_heat_pump_zone.side_effect = RequestException("Boost rejected", [])

  with pytest.raises(RequestException, match="Boost rejected"):
    await entity.async_set_operation_mode(STATE_HIGH_DEMAND)
  with pytest.raises(ServiceValidationError):
    await entity.async_set_temperature(temperature=85)

  assert entity.current_operation == STATE_HEAT_PUMP
  assert entity._end_timestamp is None
  client.async_set_heat_pump_zone_mode.assert_not_awaited()
  await entity.async_set_temperature(temperature=50)
  assert client.async_set_heat_pump_zone_mode.await_args.args[-2:] == ("AUTO", 50)


@pytest.mark.parametrize(("entity_class", "zone_type", "mode_attr"), [
  (OctopusEnergyHeatPumpZone, "HEAT", "hvac_mode"),
  (OctopusEnergyHeatPumpWaterHeater, "WATER", "current_operation"),
])
def test_unrecognized_heat_pump_modes_clear_the_mode_without_interrupting_update(entity_class, zone_type, mode_attr):
  entity, _, telemetry = build(entity_class, zone_type)
  telemetry.mode = "HOLIDAY"

  entity._handle_coordinator_update()

  assert getattr(entity, mode_attr) is None
  entity.async_write_ha_state.assert_called_once()


def test_water_heater_zone_registration_preserves_legacy_entity_when_order_changes(monkeypatch):
  response = mock_heat_pump_status_and_configuration()
  config = response.heatPumpControllerConfiguration
  original = next(item for item in config.zones if item.configuration.zoneType == "WATER")
  additional = original.model_copy(deep=True)
  additional.configuration.code = "additional"
  additional.configuration.displayName = "Additional zone"
  config.zones = [additional, original]

  legacy_entity_id = "water_heater.custom_name"
  registry = Mock()
  registry.async_get_entity_id.side_effect = lambda domain, platform, unique_id: (
    legacy_entity_id if unique_id == "octopus_energy_heat_pump_PUMP" else None
  )
  registry.async_get.return_value.original_name = f"Zone ({original.configuration.displayName}) Heat Pump (PUMP)"
  monkeypatch.setattr(water_heater.er, "async_get", lambda hass: registry)
  monkeypatch.setattr(water_heater.entity_platform, "async_get_current_platform", Mock())

  entities = water_heater.setup_heat_pump_sensors(Mock(), Mock(), "A-TEST", "PUMP", response, Mock(), False)

  assert [entity.unique_id for entity in entities] == [
    "octopus_energy_heat_pump_PUMP_additional", f"octopus_energy_heat_pump_PUMP_{original.configuration.code}",
  ]
  registry.async_update_entity.assert_called_once_with(legacy_entity_id, new_unique_id=entities[1].unique_id)
