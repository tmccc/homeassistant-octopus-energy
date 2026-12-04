import pytest

from homeassistant.util import dt


@pytest.fixture(autouse=True)
def restore_time_zone():
  """Isolate tests that change Home Assistant's process-wide time zone."""
  original = dt.DEFAULT_TIME_ZONE
  yield
  dt.set_default_time_zone(original)
