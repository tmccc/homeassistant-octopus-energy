from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.core import Context, HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
import voluptuous as vol

from custom_components.octopus_energy import async_setup
from custom_components.octopus_energy.api_client import TimeoutException
from custom_components.octopus_energy.const import DATA_CLIENT, DOMAIN


@pytest_asyncio.fixture
async def registration(tmp_path):
  client = Mock(async_get_electricity_meter_readings=AsyncMock(return_value=[]))
  hass = HomeAssistant(str(tmp_path))
  if hasattr(dr, "async_setup"):
    dr.async_setup(hass)
  await dr.async_load(hass)
  hass.auth = await auth_manager_from_config(hass, [], [])
  hass.data[DOMAIN] = {"A-TEST": {DATA_CLIENT: client}}
  assert await async_setup(hass, {})
  assert hass.services.supports_response(DOMAIN, "get_electricity_meter_readings") is SupportsResponse.ONLY
  yield hass, client
  await hass.async_stop(force=True)


async def call(hass, data=None, context=None):
  return await hass.services.async_call(
    DOMAIN, "get_electricity_meter_readings", data, blocking=True, return_response=True, context=context,
  )


@pytest.mark.asyncio
async def test_service_uses_the_selected_account_and_default_limit(registration):
  hass, client = registration
  admin = await hass.auth.async_create_user("Administrator", group_ids=[GROUP_ID_ADMIN])
  other_client = Mock(async_get_electricity_meter_readings=AsyncMock())
  hass.data[DOMAIN]["A-OTHER"] = {DATA_CLIENT: other_client}
  result = await call(hass, {"account_id": "A-TEST", "mpan": "1234567890000"}, Context(user_id=admin.id))
  assert result == {"meters": []}
  client.async_get_electricity_meter_readings.assert_awaited_once_with("A-TEST", 10, "1234567890000")
  other_client.async_get_electricity_meter_readings.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 51])
async def test_service_rejects_an_out_of_bounds_limit(registration, limit):
  hass, client = registration
  with pytest.raises(vol.Invalid):
    await call(hass, {"limit": limit})
  client.async_get_electricity_meter_readings.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_rejects_an_unknown_account_without_calling_octopus(registration):
  hass, client = registration
  with pytest.raises(ServiceValidationError, match="Could not find an account"):
    await call(hass, {"account_id": "A-UNKNOWN"})
  client.async_get_electricity_meter_readings.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_reports_an_api_timeout(registration):
  hass, client = registration
  client.async_get_electricity_meter_readings.side_effect = TimeoutException()
  with pytest.raises(HomeAssistantError, match="did not respond in a timely manner"):
    await call(hass)


@pytest.mark.asyncio
async def test_service_defaults_to_single_account_for_home_assistant_automations(registration):
  hass, client = registration
  assert await call(hass, {"limit": 1}, Context()) == {"meters": []}
  client.async_get_electricity_meter_readings.assert_awaited_once_with("A-TEST", 1, None)


@pytest.mark.asyncio
async def test_service_rejects_non_admin_without_calling_octopus(registration):
  hass, client = registration
  await hass.auth.async_create_user("Administrator", group_ids=[GROUP_ID_ADMIN])
  user = await hass.auth.async_create_user("Regular user", group_ids=[GROUP_ID_USER])
  assert not user.is_admin
  with pytest.raises(Unauthorized):
    await call(hass, {"account_id": "A-TEST"}, Context(user_id=user.id))
  client.async_get_electricity_meter_readings.assert_not_awaited()
