from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.octopus_energy.const import DOMAIN, REPAIR_INTELLIGENT_DEVICE_REMOVED
from custom_components.octopus_energy.coordinators import intelligent_device
from custom_components.octopus_energy.intelligent import mock_intelligent_devices
from custom_components.octopus_energy.utils.repairs import safe_repair_key


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_first_device", [False, True])
async def test_removed_devices_raise_repairs_for_their_own_ids(monkeypatch, keep_first_device):
  current = datetime(2026, 12, 4, tzinfo=timezone.utc)
  devices = mock_intelligent_devices()
  new_devices = devices[:1] if keep_first_device else []
  previous = intelligent_device.IntelligentDeviceCoordinatorResult(current - timedelta(days=1), 1, devices)
  client = Mock(async_get_intelligent_devices=AsyncMock(return_value=new_devices))
  create_issue = Mock()
  monkeypatch.setattr(intelligent_device.ir, "async_create_issue", create_issue)
  monkeypatch.setattr(intelligent_device.ir, "async_delete_issue", Mock())
  hass = Mock()

  result = await intelligent_device.async_refresh_devices(hass, current, client, "A-TEST", devices, False, previous)

  assert result.devices == new_devices
  removed = devices[len(new_devices):]
  assert [call.args for call in create_issue.call_args_list] == [
    (hass, DOMAIN, safe_repair_key(REPAIR_INTELLIGENT_DEVICE_REMOVED, device.id)) for device in removed
  ]
