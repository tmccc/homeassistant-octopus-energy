from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
import voluptuous as vol

from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.octopus_energy import async_setup
from custom_components.octopus_energy.api_client import TimeoutException
from custom_components.octopus_energy.const import DATA_CLIENT, DOMAIN


@pytest_asyncio.fixture
async def registration():
  client = Mock(async_get_electricity_meter_readings=AsyncMock(return_value=[]))
  hass = Mock(data={DOMAIN: {"A-TEST": {DATA_CLIENT: client}}})
  assert await async_setup(hass, {})
  service = next(
    call for call in hass.services.async_register.call_args_list
    if call.args[:2] == (DOMAIN, "get_electricity_meter_readings")
  )
  assert service.kwargs["supports_response"] is SupportsResponse.ONLY
  return service.args[2], service.kwargs["schema"], client


@pytest.mark.asyncio
async def test_service_uses_the_selected_account_and_default_limit(registration):
  service, schema, client = registration
  result = await service(Mock(data=schema({"account_id": "A-TEST", "mpan": "1234567890000"})))
  assert result == {"meters": []}
  client.async_get_electricity_meter_readings.assert_awaited_once_with("A-TEST", 10, "1234567890000")


@pytest.mark.parametrize("limit", [0, 51])
def test_service_rejects_an_out_of_bounds_limit(registration, limit):
  _, schema, _ = registration
  with pytest.raises(vol.Invalid):
    schema({"account_id": "A-TEST", "limit": limit})


@pytest.mark.asyncio
async def test_service_rejects_an_unknown_account_without_calling_octopus(registration):
  service, schema, client = registration
  with pytest.raises(ServiceValidationError, match="Could not find an account"):
    await service(Mock(data=schema({"account_id": "A-UNKNOWN"})))
  client.async_get_electricity_meter_readings.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_reports_an_api_timeout(registration):
  service, schema, client = registration
  client.async_get_electricity_meter_readings.side_effect = TimeoutException()
  with pytest.raises(HomeAssistantError, match="did not respond in a timely manner"):
    await service(Mock(data=schema({"account_id": "A-TEST"})))
