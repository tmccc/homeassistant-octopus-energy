from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import ServiceCall, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.restore_state import RestoreEntity

from custom_components.octopus_energy.api_client.octoplus import RedeemOctoplusPointsResponse
from custom_components.octopus_energy.api_client.saving_sessions import JoinSavingSessionResponse
from custom_components.octopus_energy.home_pro.screen_text import OctopusEnergyHomeProScreenText
from custom_components.octopus_energy.octoplus.points import OctopusEnergyOctoplusPoints
from custom_components.octopus_energy.octoplus.power_up_events import OctopusEnergyOctoplusPowerUpEvents
from custom_components.octopus_energy.octoplus.saving_sessions_events import OctopusEnergyOctoplusSavingSessionEvents
from custom_components.octopus_energy.utils.entity_services import async_entity_method


@pytest.mark.asyncio
async def test_failed_redemption_reports_provider_failure_without_refresh():
  client = Mock(async_redeem_octoplus_points_into_account_credit=AsyncMock(return_value=RedeemOctoplusPointsResponse(False, [])))
  entity = OctopusEnergyOctoplusPoints(Mock(), client, "A-TEST")
  entity._attributes = {"redeemable_points": 40}
  entity.async_refresh_points = AsyncMock()

  with pytest.raises(ServiceValidationError, match="could not redeem"):
    await entity.async_redeem_points_into_account_credit(8)

  entity.async_refresh_points.assert_not_awaited()


@pytest.mark.asyncio
async def test_octoplus_counter_restores_from_a_legacy_state_without_sensor_data(monkeypatch):
  monkeypatch.setattr(RestoreEntity, "async_added_to_hass", AsyncMock())
  entity = OctopusEnergyOctoplusPoints(Mock(), Mock(), "A-TEST")
  entity.async_get_last_state = AsyncMock(return_value=State("sensor.points", "40"))

  await entity.async_added_to_hass()

  assert entity.native_value == 40


@pytest.mark.asyncio
@pytest.mark.parametrize(("entity_class", "method", "client_method"), [
  (OctopusEnergyOctoplusSavingSessionEvents, "async_join_saving_session_event", "async_join_octoplus_saving_session"),
  (OctopusEnergyOctoplusPowerUpEvents, "async_join_weekend_happy_hour_event", "async_redeem_weekend_happy_hour"),
])
async def test_session_join_with_no_error_detail_reports_a_validation_error(entity_class, method, client_method):
  client = SimpleNamespace(**{client_method: AsyncMock(return_value=JoinSavingSessionResponse(False, []))})
  entity = entity_class(Mock(), client, "A-TEST")

  with pytest.raises(ServiceValidationError, match="could not join"):
    await getattr(entity, method)("EVENT")


@pytest.mark.asyncio
async def test_entity_action_dispatch_has_a_clear_error_for_an_unsupported_explicit_target():
  handler = async_entity_method("async_example")
  unsupported = SimpleNamespace(entity_id="switch.unsupported")
  supported = SimpleNamespace(entity_id="switch.supported", async_example=AsyncMock(return_value={"success": True}))
  hass = Mock()

  with pytest.raises(ServiceValidationError, match="switch.unsupported does not support switch.example"):
    await handler(unsupported, ServiceCall(hass, "switch", "example", {"entity_id": ["switch.unsupported"]}))
  assert await handler(unsupported, ServiceCall(hass, "switch", "example", {"area_id": ["area"]})) is None
  assert await handler(supported, ServiceCall(hass, "switch", "example", {"entity_id": ["switch.supported"], "flag": True})) == {"success": True}
  supported.async_example.assert_awaited_once_with(flag=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_state", [STATE_UNAVAILABLE, STATE_UNKNOWN, "Saved text"])
async def test_home_pro_screen_preserves_valid_text_when_the_device_rejects_a_change(monkeypatch, stored_state):
  monkeypatch.setattr(RestoreEntity, "async_added_to_hass", AsyncMock())
  client = Mock(async_set_screen=AsyncMock(side_effect=TimeoutError))
  entity = OctopusEnergyHomeProScreenText(Mock(), "A-TEST", client)
  entity.async_get_last_state = AsyncMock(return_value=State("text.screen", stored_state))
  entity.async_write_ha_state = Mock()
  await entity.async_added_to_hass()

  with pytest.raises(TimeoutError):
    await entity.async_set_value("New text")

  assert entity.native_value == ("Saved text" if stored_state == "Saved text" else None)
  entity.async_write_ha_state.assert_not_called()


@pytest.mark.asyncio
async def test_octoplus_event_registers_listener_cleanup_on_removal():
  hass = Mock()
  hass.bus.async_listen.return_value = unsubscribe = Mock()
  entity = OctopusEnergyOctoplusPowerUpEvents(hass, Mock(), "A-TEST")
  entity.async_on_remove = Mock()
  await entity.async_added_to_hass()

  entity.async_on_remove.assert_called_once_with(unsubscribe)
