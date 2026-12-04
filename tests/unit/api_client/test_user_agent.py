"""Tests for the fork's outbound HTTP user-agent attribution."""

import json
from pathlib import Path

import pytest

from custom_components.octopus_energy import const
from custom_components.octopus_energy.api_client import OctopusEnergyApiClient


@pytest.mark.asyncio
async def test_user_agent_identifies_the_fork_and_manifest_release():
  manifest = json.loads(Path(const.__file__).with_name("manifest.json").read_text(encoding="utf-8"))
  api = OctopusEnergyApiClient("fixture")

  assert const.INTEGRATION_VERSION == manifest["version"]
  try:
    session = await api._create_client_session()
    assert session.headers["User-Agent"] == f"tmccc-ha-octopus-energy/{manifest['version']}"
  finally:
    await api.async_close()
