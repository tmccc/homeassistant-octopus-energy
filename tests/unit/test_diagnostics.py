import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.octopus_energy.api_client.intelligent_device import IntelligentDevice
from custom_components.octopus_energy import diagnostics
from custom_components.octopus_energy.api_client import ServerException
from custom_components.octopus_energy.const import (
  CONFIG_ACCOUNT_ID, CONFIG_MAIN_HOME_PRO_ADDRESS, CONFIG_MAIN_HOME_PRO_API_KEY,
  CONFIG_MAIN_HOME_PRO_SETTINGS, DATA_ACCOUNT, DATA_CLIENT, DOMAIN,
  CONFIG_TARIFF_COMPARISON_MPAN_MPRN,
)
from custom_components.octopus_energy.diagnostics import async_get_diagnostics


@pytest.mark.asyncio
async def test_diagnostics_redacts_intelligent_device_id():
  client = Mock()
  client.async_get_intelligent_devices = AsyncMock(return_value=[
    IntelligentDevice(
      "device-secret",
      "OCTOPUS",
      "make",
      "model",
      60.0,
      None,
      "ELECTRIC_VEHICLES",
    ),
  ])
  client.async_get_intelligent_settings = AsyncMock(return_value=None)
  client.async_get_heat_pump_ids = AsyncMock(return_value=[])

  result = await async_get_diagnostics(
    client,
    "account-id",
    {
      "id": "account-id",
      "property_ids": [],
      "electricity_meter_points": [],
      "gas_meter_points": [],
    },
    None,
    lambda _redacted_mappings: {},
  )

  assert result["intelligent_devices"] == [{
    "id": "**REDACTED**",
    "provider": "OCTOPUS",
    "make": "make",
    "model": "model",
    "vehicleBatterySizeInKwh": 60.0,
    "chargePointPowerInKw": None,
    "device_type": "ELECTRIC_VEHICLES",
    "settings": None,
  }]


@pytest.mark.asyncio
async def test_diagnostics_scopes_entities_and_redacts_account_and_home_pro_data(monkeypatch):
  first = "A-PERSONAL"
  entry = SimpleNamespace(entry_id="entry-one", data={
    CONFIG_ACCOUNT_ID: first,
    CONFIG_TARIFF_COMPARISON_MPAN_MPRN: "private-meter-point",
    CONFIG_MAIN_HOME_PRO_SETTINGS: {
      CONFIG_MAIN_HOME_PRO_ADDRESS: "https://home-pro-private.invalid",
      CONFIG_MAIN_HOME_PRO_API_KEY: "private-home-pro-key",
    },
  })
  client = Mock(
    async_get_intelligent_devices=AsyncMock(side_effect=ServerException()),
    async_get_heat_pump_ids=AsyncMock(return_value=["private-heat-pump"]),
    async_get_heat_pump_configuration_and_status=AsyncMock(return_value=Mock(
      **{"dict.return_value": {"euid": "private-heat-pump", "heatPumpControllerConfiguration": {
        "heatPump": {"serialNumber": "private-heat-pump-serial"},
      }}},
    )),
  )
  account = {"id": first, "property_ids": ["private-property"], "electricity_meter_points": [], "gas_meter_points": []}
  hass = Mock(data={DOMAIN: {first: {DATA_CLIENT: client, DATA_ACCOUNT: SimpleNamespace(account=account)}}})
  hass.states.get.return_value = None
  mock_reg = Mock()
  reg_entries = Mock(return_value=[SimpleNamespace(platform=DOMAIN, device_id=None, entity_id="sensor.test",
                                                  unique_id="octopus_energy_a_personal_private_heat_pump")])
  monkeypatch.setattr(diagnostics.er, "async_get", Mock(return_value=mock_reg))
  monkeypatch.setattr(diagnostics.er, "async_entries_for_config_entry", reg_entries)
  monkeypatch.setattr(diagnostics, "async_get_account_debug_override", AsyncMock(return_value=None))

  result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

  reg_entries.assert_called_once_with(mock_reg, "entry-one")
  assert len(result["entities"]) == 1
  assert result["heat_pumps"] == {"heat_pump_1": {"euid": "heat_pump_1", "heatPumpControllerConfiguration": {
    "heatPump": {"serialNumber": "**REDACTED**"},
  }}}
  assert result["intelligent_devices"] == []
  serialised = json.dumps(result, default=str).lower()
  for identifier in (first.lower(), "a_personal", "private_heat_pump", "private-heat-pump",
                     "private-property", "home-pro-private.invalid", "private-home-pro-key", "private-meter-point"):
    assert identifier not in serialised
