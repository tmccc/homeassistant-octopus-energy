import pytest
from datetime import datetime

from custom_components.octopus_energy.statistics import get_statistic_ids_to_remove

def get_account_info():
  return {
    "electricity_meter_points": [
      {
        "mpan": 'Elec-MPAN',
        "agreements": [
          {
            "start": "2023-08-01T00:00:00+01:00",
            "end": "2023-08-14T00:00:00+01:00",
            "tariff_code": "E-1R-SUPER-GREEN-24M-21-07-30-C",
            "product_code": "SUPER-GREEN-24M-21-07-30"
          }
        ],
        "meters": [
          {
            "serial_number": 'Elec-SN',
            "is_export": True,
          }
        ]
      }
    ],
    "gas_meter_points": [
      {
        "mprn": 'Gas-MPRN',
        "agreements": [
          {
            "start": "2023-08-13T00:00:00+01:00",
            "end": "2023-09-01T00:00:00+01:00",
            "tariff_code": "G-1R-SUPER-GREEN-24M-21-07-30-C",
            "product_code": "SUPER-GREEN-24M-21-07-30"
          }
        ],
        "meters": [
          {
            "serial_number": 'Gas-SN'
          }
        ]
      }
    ]
  }

def test_when_account_info_is_none_then_empty_list_returned():
  # Arrange
  now = datetime.strptime("2023-08-13T00:00:00+01:00", "%Y-%m-%dT%H:%M:%S%z")
  account_info = None

  # Act
  result = get_statistic_ids_to_remove(now, account_info)

  # Assert
  assert len(result) == 0

def test_when_all_meters_have_valid_tariff_then_empty_list_returned():
  # Arrange
  now = datetime.strptime("2023-08-13T00:00:00+01:00", "%Y-%m-%dT%H:%M:%S%z")
  account_info = get_account_info()

  # Act
  result = get_statistic_ids_to_remove(now, account_info)

  # Assert
  assert len(result) == 0

def expected_series(base):
  return {f"{base}{suffix}" for suffix in ("", "_off_peak", "_standard", "_peak")}


@pytest.mark.parametrize("export", [False, True])
def test_inactive_electricity_meter_removes_only_its_cost_and_consumption_series(export):
  now = datetime.fromisoformat("2023-08-15T00:00:00+01:00")
  account = get_account_info()
  account["electricity_meter_points"][0]["meters"][0]["is_export"] = export

  export_suffix = "_export" if export else ""
  base = f"octopus_energy:electricity_elec-sn_elec-mpan{export_suffix}_previous_accumulative"
  expected = expected_series(f"{base}_consumption") | expected_series(f"{base}_cost")
  if export:
    expected.add("octopus_energy:electricity_elec-sn_elec-mpan_previous_accumulative_cost")
  assert set(get_statistic_ids_to_remove(now, account)) == expected


def test_inactive_gas_meter_includes_kwh_and_leaves_active_electricity_alone():
  now = datetime.fromisoformat("2023-08-12T00:00:00+01:00")
  base = "octopus_energy:gas_gas-sn_gas-mprn_previous_accumulative"
  expected = expected_series(f"{base}_consumption") | expected_series(f"{base}_consumption_kwh") | expected_series(f"{base}_cost")

  assert set(get_statistic_ids_to_remove(now, get_account_info())) == expected
