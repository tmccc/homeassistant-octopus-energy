"""Regression tests for established Octopus features and their provider schemas."""

from datetime import datetime, timezone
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
@pytest.mark.parametrize(("method", "query", "root", "confirmation"), [
  ("async_join_octoplus_saving_session", backend_octoplus_saving_session_join_mutation,
   "joinSavingSessionsEvent", {"joinedEventCodes": ["EVENT-TEST-01"]}),
  ("async_redeem_weekend_happy_hour", backend_redeem_weekend_happy_hour_mutation,
   "bookSavingSessionsWeekendHappyHourEvent", {"bookedEvent": {"eventId": "EVENT-ID"}}),
])
async def test_event_code_is_sent_only_as_a_graphql_variable(monkeypatch, method, query, root, confirmation):
  client, session = mock_client(monkeypatch, authenticated=True)
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": {root: {}}}))
  operation = getattr(client, method)

  invalid = await operation("A-FIXTURE0", "   ")
  assert not invalid.is_successful and invalid.errors
  session.post.assert_not_called()

  unconfirmed = await operation("A-FIXTURE0", "EVENT-TEST-01")
  assert not unconfirmed.is_successful

  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": {root: confirmation}}))
  joined = await operation("A-FIXTURE0", "EVENT-TEST-01")
  assert joined.is_successful
  payload = session.post.call_args.kwargs["json"]
  assert payload == {"query": query, "variables": {"input": {"accountNumber": "A-FIXTURE0", "eventCode": "EVENT-TEST-01"}}}
  assert "EVENT-TEST-01" not in query and "A-FIXTURE0" not in query
  definition, = parse(query).definitions
  field, = definition.selection_set.selections
  assert field.name.value == root


@pytest.mark.asyncio
@pytest.mark.parametrize("redeemed,success", [(None, False), (0, False), (8, True)])
async def test_points_redemption_requires_confirmation(monkeypatch, redeemed, success):
  client, session = mock_client(monkeypatch, authenticated=True)
  data = {"redeemLoyaltyPointsForAccountCredit": {"pointsRedeemed": redeemed}}
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": data}))

  result = await client.async_redeem_octoplus_points_into_account_credit("A-FIXTURE0", 8)

  assert result.is_successful is success


@pytest.mark.asyncio
async def test_account_accepts_nullable_graphql_fields(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  agreement = {"validFrom": None, "validTo": None, "tariff": None}
  data = {
    "octoplusAccountInfo": None,
    "properties": None,
    "account": {
      "electricityAgreements": [{"meterPoint": {"mpan": "fixture-mpan", "agreements": [agreement]}}],
      "gasAgreements": [{"meterPoint": {"mprn": "fixture-mprn", "agreements": [agreement]}}],
    },
  }
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": data}))

  account = await client.async_get_account("A-FIXTURE0")

  assert account["octoplus_enrolled"] is False and account["property_ids"] == []
  for fuel in ("electricity", "gas"):
    assert account[f"{fuel}_meter_points"][0]["agreements"] == [
      {"start": None, "end": None, "product_code": None, "tariff_code": None},
    ]


def test_property_mapping_only_includes_current_occupancies_once(monkeypatch):
  client, _ = mock_client(monkeypatch, authenticated=True)
  monkeypatch.setattr("custom_components.octopus_energy.api_client.now", lambda: datetime(2026, 12, 4, tzinfo=timezone.utc))
  current = {"effectiveFrom": "2026-12-01T00:00:00Z", "effectiveTo": "2026-12-05T00:00:00Z"}
  properties = [
    {"id": "current", "occupancyPeriods": [current, current]},
    {"id": "expired", "occupancyPeriods": [{"effectiveTo": "2026-12-04T00:00:00Z"}]},
    {"id": "future", "occupancyPeriods": [{"effectiveFrom": "2026-12-05T00:00:00Z", "effectiveTo": None}]},
    {"id": "open", "occupancyPeriods": [{"effectiveTo": None}]},
  ]

  assert client.map_properties(properties) == ["current", "open"]


def test_intelligent_device_query_works_without_deprecated_device_fields():
  schema = build_schema("""
    scalar Decimal
    type Query { devices(accountNumber: String!): [SmartFlexDeviceInterface!] }
    interface SmartFlexDeviceInterface {
      id: ID!, deviceType: String!, status: DeviceStatus!, capabilities: [FlexDeviceCapabilityInterface!]
    }
    type DeviceStatus { currentState: String! }
    interface FlexDeviceCapabilityInterface { capabilitySupport: FlexCapabilitySupportInterface! }
    interface FlexCapabilitySupportInterface { supportType: String! }
    type SmartFlexVehicle implements SmartFlexDeviceInterface {
      id: ID!, deviceType: String!, status: DeviceStatus!, capabilities: [FlexDeviceCapabilityInterface!]
      make: String, model: String, vehicleBatterySize: Decimal
    }
    type SmartFlexChargePoint implements SmartFlexDeviceInterface {
      id: ID!, deviceType: String!, status: DeviceStatus!, capabilities: [FlexDeviceCapabilityInterface!]
      make: String, model: String, chargePointPowerOutput: Decimal
    }
  """)
  assert validate(schema, parse(intelligent_device_query)) == []


@pytest.mark.asyncio
async def test_intelligent_device_uses_direct_capacity_and_charging_power(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  common = {
    "make": "Fixture", "model": "Test", "deviceType": "ELECTRIC_VEHICLES",
    "status": {"currentState": "SMART_CONTROL_IN_PROGRESS"},
    "capabilities": [
      {"__typename": "FlexSuspendDeviceCapability", "capabilitySupport": {"supportType": "FLEX_SERVICE"}},
      {"__typename": "FlexUpdatePreferencesCapability", "capabilitySupport": {"supportType": "THIRD_PARTY_SERVICE"}},
    ],
  }
  devices = [
    {**common, "id": "vehicle", "__typename": "SmartFlexVehicle", "vehicleBatterySize": "74.25"},
    {**common, "id": "charger", "__typename": "SmartFlexChargePoint", "chargePointPowerOutput": "7.4"},
    {**common, "id": "unknown", "__typename": "SmartFlexVehicle", "vehicleBatterySize": None, "capabilities": None},
  ]
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": {"devices": devices}}))

  vehicle, charger, unknown = await client.async_get_intelligent_devices("A-FIXTURE0")
  assert (vehicle.id, vehicle.vehicleBatterySizeInKwh, vehicle.chargePointPowerInKw) == ("vehicle", 74.25, None)
  assert vehicle.provider is None
  assert vehicle.capabilities == {"FlexSuspendDeviceCapability"}
  assert (charger.id, charger.vehicleBatterySizeInKwh, charger.chargePointPowerInKw) == ("charger", None, 7.4)
  assert (unknown.id, unknown.vehicleBatterySizeInKwh, unknown.capabilities) == ("unknown", None, None)


@pytest.mark.asyncio
async def test_intelligent_device_discovery_keeps_registered_vehicles_during_temporary_states(monkeypatch):
  client, session = mock_client(monkeypatch, authenticated=True)
  registered = [
    "SETUP_COMPLETE", "SMART_CONTROL_CAPABLE", "SMART_CONTROL_IN_PROGRESS", "BOOSTING",
    "SMART_CONTROL_OFF", "SMART_CONTROL_NOT_AVAILABLE", "LOST_CONNECTION",
  ]
  unregistered = ["AUTHENTICATION_PENDING", "TEST_CHARGE_IN_PROGRESS", "PENDING_RETIREMENT", "RETIRED"]
  devices = [
    {
      "id": state, "__typename": "SmartFlexVehicle", "deviceType": "ELECTRIC_VEHICLES",
      "status": {"currentState": state}, "capabilities": [],
    }
    for state in registered + unregistered
  ]
  session.post.return_value.__aenter__.return_value = response(200, json.dumps({"data": {"devices": devices}}))

  result = await client.async_get_intelligent_devices("A-FIXTURE0")

  assert [device.id for device in result] == registered

  result = await client.async_get_intelligent_devices(
    "A-FIXTURE0", known_device_ids=frozenset({"AUTHENTICATION_PENDING", "PENDING_RETIREMENT", "RETIRED"}),
  )
  assert [device.id for device in result] == registered + ["AUTHENTICATION_PENDING"]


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
