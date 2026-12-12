"""Exercise event selection without calling a booking service."""
from datetime import datetime, timedelta
from pathlib import Path

from jinja2 import Environment, StrictUndefined
import pytest
import yaml


@pytest.mark.parametrize("suffix", ["", "_by_rate"])
@pytest.mark.parametrize("booked", [0, 1, 2])
def test_only_book_affordable_events_below_the_daily_limit(suffix, booked):
  path = Path(__file__).resolve().parents[2] / "_docs" / "blueprints" / (
    f"octopus_energy_octoplus_join_weekend_happy_hour_event{suffix}.yaml"
  )
  blueprint = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
  template = Environment(undefined=StrictUndefined).from_string(
    blueprint["action"][0]["variables"]["selected_event_code"]
  )
  start = datetime.fromisoformat("2026-12-12T12:00:00+00:00")
  window = {"start": start, "end": start + timedelta(hours=1)}
  events = [
    {**window, "code": code, "token_cost": cost, "availability": capacity}
    for code, cost, capacity in [("unknown", None, "OPEN"), ("expensive", 4, "OPEN"),
                                 ("full", 1, "FULL"), ("affordable", 2, "OPEN")]
  ]
  attributes = {
    ("power", "available_events"): events,
    ("power", "events"): [window] * booked,
    ("today", "rates"): [{**window, "value_inc_vat": 25}],
    ("tomorrow", "rates"): [],
  }
  selected = template.render(
    state_attr=lambda entity, key: attributes[entity, key],
    power_up_events_entity="power", electricity_rates_current_day_entity="today",
    electricity_rates_next_day_entity="tomorrow", token_balance=3, event_selection="earliest",
    token_selection="highest", rate_selection="highest",
  ).strip()
  assert selected == ("affordable" if booked < 2 else "None")
