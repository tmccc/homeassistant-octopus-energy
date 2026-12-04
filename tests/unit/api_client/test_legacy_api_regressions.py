"""Regression tests for established Octopus features and their provider schemas."""

import json

from graphql import build_schema, parse, validate
import pytest

from custom_components.octopus_energy.api_client import (
  RequestException,
  backend_octoplus_saving_session_join_mutation,
  backend_redeem_weekend_happy_hour_mutation,
  intelligent_device_query,
)
from custom_components.octopus_energy.heat_pump import mock_heat_pump_status_and_configuration

from .test_graphql_transport import mock_client, response


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "query", "root"), [
  ("async_join_octoplus_saving_session", backend_octoplus_saving_session_join_mutation, "joinSavingSessionsEvent"),
  ("async_redeem_weekend_happy_hour", backend_redeem_weekend_happy_hour_mutation, "bookSavingSessionsWeekendHappyHourEvent"),
])
async def test_event_code_is_sent_only_as_a_graphql_variable(monkeypatch, method, query, root):
  client, session = mock_client(monkeypatch, authenticated=True)
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": {root: {}}}))
  operation = getattr(client, method)

  invalid = await operation("A-FIXTURE0", "   ")
  assert not invalid.is_successful and invalid.errors
  session.post.assert_not_called()

  joined = await operation("A-FIXTURE0", "EVENT-TEST-01")
  assert joined.is_successful
  payload = session.post.call_args.kwargs["json"]
  assert payload == {"query": query, "variables": {"input": {"accountNumber": "A-FIXTURE0", "eventCode": "EVENT-TEST-01"}}}
  assert "EVENT-TEST-01" not in query and "A-FIXTURE0" not in query
  definition, = parse(query).definitions
  field, = definition.selection_set.selections
  assert field.name.value == root


def test_intelligent_device_query_works_without_retired_catalog_fields():
  schema = build_schema("""
    scalar Decimal
    type Query { devices(accountNumber: String!): [SmartFlexDeviceInterface!] }
    interface SmartFlexDeviceInterface { id: ID!, provider: String!, deviceType: String!, status: DeviceStatus! }
    type DeviceStatus { current: String! }
    type SmartFlexVehicle implements SmartFlexDeviceInterface {
      id: ID!, provider: String!, deviceType: String!, status: DeviceStatus!
      make: String, model: String, vehicleBatterySize: Decimal
    }
    type SmartFlexChargePoint implements SmartFlexDeviceInterface {
      id: ID!, provider: String!, deviceType: String!, status: DeviceStatus!
      make: String, model: String, chargePointPowerOutput: Decimal
    }
  """)
  assert validate(schema, parse(intelligent_device_query)) == []


@pytest.mark.asyncio
async def test_intelligent_device_uses_direct_capacity_and_charging_power(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  common = {"provider": "FIXTURE", "make": "Fixture", "model": "Test", "deviceType": "ELECTRIC_VEHICLES", "status": {"current": "LIVE"}}
  devices = [
    {**common, "id": "vehicle", "__typename": "SmartFlexVehicle", "vehicleBatterySize": "74.25"},
    {**common, "id": "charger", "__typename": "SmartFlexChargePoint", "chargePointPowerOutput": "7.4"},
    {**common, "id": "unknown", "__typename": "SmartFlexVehicle", "vehicleBatterySize": None},
    {**common, "id": "offline", "__typename": "SmartFlexVehicle", "status": {"current": "RETIRED"}},
  ]
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": {"devices": devices}}))

  vehicle, charger, unknown = await client.async_get_intelligent_devices("A-FIXTURE0")
  assert (vehicle.id, vehicle.vehicleBatterySizeInKwh, vehicle.chargePointPowerInKw) == ("vehicle", 74.25, None)
  assert (charger.id, charger.vehicleBatterySizeInKwh, charger.chargePointPowerInKw) == ("charger", None, 7.4)
  assert (unknown.id, unknown.vehicleBatterySizeInKwh) == ("unknown", None)


@pytest.mark.asyncio
async def test_heat_pump_accepts_schema_nullable_and_fractional_values(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  data = mock_heat_pump_status_and_configuration().model_dump()
  config = data["heatPumpControllerConfiguration"]
  config["controller"].pop("heatPumpTimezone")
  config["heatPump"].update(maxWaterSetpoint=55.5, minWaterSetpoint=None)
  config["heatPump"]["heatingFlowTemperature"]["currentTemperature"]["value"] = None
  config["zones"][0]["configuration"]["currentOperation"]["end"] = None
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": data}))

  result = await client.async_get_heat_pump_configuration_and_status("A-FIXTURE0", "fixture-euid")
  parsed = result.heatPumpControllerConfiguration
  assert parsed.controller.heatPumpTimezone is None
  assert parsed.heatPump.maxWaterSetpoint == 55.5 and parsed.heatPump.minWaterSetpoint is None
  assert parsed.heatPump.heatingFlowTemperature.currentTemperature.value is None
  assert parsed.zones[0].configuration.currentOperation.end is None


@pytest.mark.asyncio
async def test_heat_pump_maps_unexpected_provider_payloads_to_an_api_error(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  data = mock_heat_pump_status_and_configuration().model_dump()
  data["heatPumpControllerConfiguration"]["heatPump"]["maxWaterSetpoint"] = "fixture-invalid-value"
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": data}))

  with pytest.raises(RequestException, match="returned invalid heat pump data") as failure:
    await client.async_get_heat_pump_configuration_and_status("A-FIXTURE0", "fixture-euid")
  assert "fixture-invalid-value" not in str(failure.value)
