import base64
from contextlib import asynccontextmanager
import logging
import json
import re
from typing import Any, List
from urllib.parse import urlsplit
import aiohttp
import asyncio
from asyncio import TimeoutError
from datetime import (datetime, timedelta, time, timezone)

from homeassistant.util.dt import (as_utc, now, as_local, parse_datetime, parse_date)
from pydantic import ValidationError
from yarl import URL

from ..const import INTEGRATION_USER_AGENT, INTELLIGENT_DEVICE_KIND_ELECTRIC_VEHICLE_CHARGERS

from ..utils import (
  is_day_night_tariff,
)

from .intelligent_device import IntelligentDevice
from .octoplus import RedeemOctoplusPointsResponse
from .scratchcard import OctoplusScratchcardResponse
from .intelligent_dispatches import DecimalReading, IntelligentDispatchItem, IntelligentDispatches
from .saving_sessions import JoinSavingSessionResponse, SavingSession, SavingSessionsResponse
from .wheel_of_fortune import WheelOfFortuneSpinsResponse
from .free_electricity_sessions import FreeElectricitySession, FreeElectricitySessionsResponse
from .heat_pump import HeatPumpResponse
from .intelligent_device_settings import IntelligentDeviceSettingPreferenceSchedule, IntelligentDeviceSettings
from .rest_api import async_execute_rest_operation

_LOGGER = logging.getLogger(__name__)

# Octopus rate limit token retrieval per account. A failed attempt does not
# update our token expiry, so without a cooldown every subsequent request
# attempts to retrieve a new token, which keeps the rate limit tripped.
MINIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES = 1
MAXIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES = 30
_TOKEN_AUTHENTICATION_ERROR_CODES = frozenset({"KT-CT-1139", "KT-CT-1143", "KT-CT-1134", "KT-CT-1135", "OE-0103"})
_TOKEN_EXPIRATION_ERROR_CODES = frozenset({"KT-CT-1120", "KT-CT-1124"})
_PERMISSION_ERROR_CODES = frozenset({"KT-CT-1111", "KT-CT-4177"})
_PROVIDER_ERROR_CODE = re.compile(r"(?:KT-[A-Z]{2}|OE)-[0-9]{4,6}")
_OCTOPUS_API_HOSTS = frozenset({"api.oegb-kraken.energy", "api.backend.octopus.energy", "api.octopus.energy"})

api_token_query = '''mutation {{
	obtainKrakenToken(input: {{ APIKey: "{api_key}" }}) {{
		token
    refreshToken
    refreshExpiresIn
	}}
}}'''

api_token_refresh_query = '''mutation {{
	obtainKrakenToken(input: {{ refreshToken: "{refresh_token}" }}) {{
		token
    refreshToken
    refreshExpiresIn
	}}
}}'''

account_query = '''query {{
  octoplusAccountInfo(accountNumber: "{account_id}") {{
    enrollmentStatus
  }}
  properties(accountNumber: "{account_id}") {{
      id
      occupancyPeriods {{
              effectiveFrom
              effectiveTo
            }}
    }}
  account(accountNumber: "{account_id}") {{
    
    electricityAgreements(active: true) {{
			meterPoint {{
				mpan
				direction
				meters(includeInactive: false) {{
          activeFrom
          activeTo
          makeAndType
					serialNumber
          makeAndType
          meterType
          smartExportElectricityMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
          smartImportElectricityMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
				}}
				agreements(includeInactive: true) {{
					validFrom
					validTo
          tariff {{
            ... on TariffType {{
              productCode
              tariffCode
            }}
          }}
				}}
			}}
    }}
    gasAgreements(active: true) {{
			meterPoint {{
				mprn
				meters(includeInactive: false) {{
          activeFrom
          activeTo
					serialNumber
          consumptionUnits
          modelName
          mechanism
          smartGasMeter {{
						deviceId
            manufacturer
            model
            firmwareVersion
					}}
				}}
				agreements(includeInactive: true) {{
					validFrom
					validTo
					tariff {{
						tariffCode
            productCode
					}}
				}}
			}}
    }}
  }}
}}'''

electricity_meter_readings_query = '''
query ElectricityMeterReadings($accountNumber: String!, $limit: Int!) {
  account(accountNumber: $accountNumber) {
    electricityAgreements(active: true) {
      meterPoint {
        mpan
        direction
        meters(includeInactive: false) {
          serial_number: serialNumber
          readings(first: $limit) {
            pageInfo { hasNextPage }
            edges {
              node {
                read_at: readAt
                reading_source: readingSource
                reading_type: readingType
                registers {
                  identifier
                  name
                  value
                  is_quarantined: isQuarantined
                }
              }
            }
          }
        }
      }
    }
  }
}
'''

live_consumption_query = '''query {{
	smartMeterTelemetry(
    deviceId: "{device_id}"
    grouping: HALF_HOURLY 
		start: "{period_from}"
		end: "{period_to}"
	) {{
    readAt
    consumption
		consumptionDelta
    demand
    export
	}}
}}'''

intelligent_dispatches_query = '''query {{
  devices(accountNumber: "{account_id}", deviceId: "{device_id}") {{
		id
    status {{
      currentState
      ... on SmartFlexVehicleStatus {{
        stateOfCharge {{
          value
          timestamp
        }}
      }}
      ... on SmartFlexChargePointStatus {{
        stateOfCharge {{
          value
          timestamp
        }}
      }}
    }}
  }}
  flexPlannedDispatches(deviceId:"{device_id}") {{
    start
    end
    type
    energyAddedKwh
  }}
	completedDispatches(accountNumber: "{account_id}") {{
		start
		end
    delta
    meta {{
			source
      location
		}}
	}}
}}'''

intelligent_device_query = '''query IntelligentDevices($accountNumber: String!) {
  devices(accountNumber: $accountNumber) {
    id
    deviceType
    status {
      currentState
    }
    capabilities {
      __typename
      capabilitySupport {
        supportType
      }
    }
    __typename
    ... on SmartFlexVehicle {
      make
      model
      vehicleBatterySize
    }
    ... on SmartFlexChargePoint {
      make
      model
      chargePointPowerOutput
    }
  }
}'''

# Include registered devices even while smart charging is disabled or unavailable.
REGISTERED_SMARTFLEX_STATES = frozenset({
  "SETUP_COMPLETE",
  "SMART_CONTROL_CAPABLE",
  "SMART_CONTROL_IN_PROGRESS",
  "BOOSTING",
  "SMART_CONTROL_OFF",
  "SMART_CONTROL_NOT_AVAILABLE",
  "LOST_CONNECTION",
})
SMARTFLEX_AUTH_STATES = frozenset({
  "AUTHENTICATION_PENDING",
  "AUTHENTICATION_FAILED",
  "AUTHENTICATION_COMPLETE",
})

intelligent_settings_query = '''query {{
  devices(accountNumber: "{account_id}", deviceId: "{device_id}") {{
		id
    status {{
      isSuspended
    }}
    preferences {{
      targetType
      unit
      mode
      schedules {{
        dayOfWeek
        time
        min
        max
        upperLimit
      }}
    }}
	}}
}}'''

intelligent_settings_mutation = '''mutation {{
  setDevicePreferences(input: {{
    deviceId: "{device_id}"
    mode: CHARGE
    unit: PERCENTAGE
    schedules: [{schedules}]
  }}) {{
    id
  }}
}}'''

intelligent_settings_mutation_schedule = '''{{
  dayOfWeek: {day_of_week}
  time: "{target_time}"
  max: "{target_percentage}"
}}'''

intelligent_turn_on_bump_charge_mutation = '''mutation {{
	updateBoostCharge(input: {{
    deviceId: "{device_id}"
    action: BOOST
  }}) {{
    id
  }}
}}'''

intelligent_turn_off_bump_charge_mutation = '''mutation {{
	updateBoostCharge(input: {{
    deviceId: "{device_id}"
    action: CANCEL
  }}) {{
    id
  }}
}}'''

intelligent_turn_on_smart_charge_mutation = '''mutation {{
  updateDeviceSmartControl(input: {{
    deviceId: "{device_id}"
    action: UNSUSPEND
  }}) {{
    id
  }}
}}'''

intelligent_turn_off_smart_charge_mutation = '''mutation {{
  updateDeviceSmartControl(input: {{
    deviceId: "{device_id}"
    action: SUSPEND
  }}) {{
    id
  }}
}}'''

intelligent_set_charging_duration_capped_mutation = '''mutation {{
  updateIsChargingDurationCapped(input: {{
    deviceId: "{device_id}"
    enabled: {enabled}
  }}) {{
    id
  }}
}}'''

octoplus_points_query = '''query octoplus_points {
	loyaltyPointLedgers {
		balanceCarriedForward
  }
}'''

backend_octoplus_scratchcard_query = '''query getActiveScratchcardDataV1($accountNumber: String!) {
  octoplusActiveScratchcardData(accountNumber: $accountNumber) {
    activeSession {
      startsAt
      endsAt
      externalReference
    }
    scratchcard {
      externalReference
      status
      offer {
        slug
        featureDisplayText
      }
      prize {
        __typename
      }
    }
  }
}'''

backend_octoplus_saving_session_join_mutation = '''mutation JoinSavingSession($input: JoinSavingSessionsEventInput!) {
  joinSavingSessionsEvent(input: $input) {
    joinedEventCodes
  }
}'''

backend_octoplus_saving_session_query = '''query {{
	savingSessions {{
    events(includeDev: false) {{
			id
      code
			rewardPerKwhInOctoPoints
			startAt
			endAt
      devEvent
      targetRegion {{
        regionId
      }}
      eventType
      capacityStatus
      tokenCost
		}}
		account(accountNumber: "{account_id}") {{
      signedUpMeterPoint {{
        regionId
      }}
			hasJoinedCampaign
      tokenBalance
			joinedEvents {{
				eventId
				startAt
				endAt
        rewardGivenInOctoPoints
        eventType
			}}
		}}
	}}
}}'''

backend_redeem_weekend_happy_hour_mutation = '''mutation BookWeekendHappyHour($input: BookSavingSessionsWeekendHappyHourEventInput!) {
  bookSavingSessionsWeekendHappyHourEvent(input: $input) {
    bookedEvent {
      eventId
    }
  }
}'''

backend_wheel_of_fortune_query = '''query {{
  electricity: wheelOfFortuneSpinsAllowed(fuelType:ELECTRICITY, accountNumber: "{account_id}") {{
    spinsAllowed
  }}
  gas: wheelOfFortuneSpinsAllowed(fuelType:GAS, accountNumber: "{account_id}") {{
    spinsAllowed
  }}
}}'''

backend_wheel_of_fortune_mutation = '''mutation {{
  spinWheelOfFortune(input: {{ accountNumber: "{account_id}", fuelType: {fuel_type} }}) {{
    prize {{
      value
    }}
  }}
}}'''

redeem_octoplus_points_account_credit_mutation = '''mutation {{
  redeemLoyaltyPointsForAccountCredit(input: {{
    accountNumber: "{account_id}",
    points: {points}
  }}) {{
    pointsRedeemed
  }}
}}
'''

backend_heat_pump_set_zone_mode_without_setpoint_mutation = '''
mutation {{
  heatPumpSetZoneMode(accountNumber: "{account_id}", euid: "{euid}", operationParameters: {{
    zone: {zone_id},
    mode: {zone_mode}
  }}) {{
    transactionId
  }}
}}
'''

backend_heat_pump_set_zone_mode_with_setpoint_mutation = '''
mutation {{
  heatPumpSetZoneMode(accountNumber: "{account_id}", euid: "{euid}", operationParameters: {{
    zone: {zone_id},
    mode: {zone_mode},
    setpointInCelsius: {target_temperature}
  }}) {{
    transactionId
  }}
}}
'''

backend_heat_pump_boost_zone_mutation = '''
mutation {{
  heatPumpSetZoneMode(accountNumber: "{account_id}", euid: "{euid}", operationParameters: {{
    zone: {zone_id},
    mode: BOOST,
    setpointInCelsius: {target_temperature},
    endAt: "{end_at}"
  }}) {{
    transactionId
  }}
}}
'''

backend_heat_pump_update_flow_temp_config_mutation = '''
mutation {{
  heatPumpUpdateFlowTemperatureConfiguration(
    accountNumber: "{account_id}"
    euid: "{euid}"
    flowTemperatureInput: {{
      useWeatherCompensation: {weather_comp_enabled}, 
      flowTemperature: {{
        value: "{fixed_flow_temperature}", 
        unit: DEGREES_CELSIUS
      }}, 
      weatherCompensationValues: {{
        minimum: {{
          value: "{weather_comp_min_temperature}", 
          unit: DEGREES_CELSIUS
        }}, 
        maximum: {{
          value: "{weather_comp_max_temperature}", 
          unit: DEGREES_CELSIUS
        }}
      }}
    }}
  ) {{
    transactionIds {{
      transactionId
    }}
  }}
}}
'''

backend_heat_pump_status_and_config_query = '''
query {{
  heatPumpControllerStatus(accountNumber: "{account_id}", euid: "{euid}") {{
    sensors {{
      code
      connectivity {{
        online
        retrievedAt
      }}
      telemetry {{
        temperatureInCelsius
        humidityPercentage
        voltage
        retrievedAt
      }}
    }}
    zones {{
      zone 
      telemetry {{
        setpointInCelsius
        mode
        relaySwitchedOn
        heatDemand
        retrievedAt
      }}
    }}
  }}
  heatPumpLivePerformance(accountNumber: "{account_id}", euid: "{euid}") {{
    coefficientOfPerformance
    outdoorTemperature {{
      value
      unit
    }}
    heatOutput {{
      value
      unit
    }}
    powerInput {{
      value
      unit
    }}
    readAt
  }}
  heatPumpControllerConfiguration(accountNumber: "{account_id}", euid: "{euid}") {{
    controller {{
      state
      heatPumpTimezone
      connected
    }}
    heatPump {{
      serialNumber
      model
      hardwareVersion
      maxWaterSetpoint
      minWaterSetpoint
      heatingFlowTemperature {{
        currentTemperature {{
          value
          unit
        }}
        allowableRange {{
          minimum {{
            value
            unit
          }}
          maximum {{
            value
            unit
          }}
        }}
      }}
      weatherCompensation {{
        enabled
        currentRange {{
          minimum {{
            value
            unit
          }}
          maximum {{
            value
            unit
          }}
        }}
      }}
    }}
    zones {{
      configuration {{
        code
        zoneType
        enabled
        displayName
        primarySensor
        currentOperation {{
          mode
          setpointInCelsius
          action
          end
        }}
        callForHeat
        heatDemand
        emergency
        sensors {{
          ... on ADCSensorConfiguration {{
            code
            displayName
            type
            enabled
          }}
          ... on ZigbeeSensorConfiguration {{
            code
            displayName
            type
            firmwareVersion
            boostEnabled
          }}
        }}
      }}
    }}
  }}
  heatPumpLifetimePerformance(accountNumber: "{account_id}", euid: "{euid}") {{
    seasonalCoefficientOfPerformance
    heatOutput {{
      value
      unit
    }}
    energyInput {{
      value
      unit
    }}
    readAt
  }}
}}
'''

backend_heat_pump_ids_query = '''
query {{
  heatPumpControllersAtLocation(accountNumber: "{account_id}", propertyId: "{property_id}") {{
    controller {{
      euid
    }}
  }}
}}
'''

backend_heat_pump_set_hush_mode_mutation = '''
mutation {{
  heatPumpSetHushMode(accountNumber: "{account_id}" euid: "{euid}" hushModeEnabled: {is_enabled}) {{
    transactionId
  }}
}}
'''

power_down_event_types = ["TURN_DOWN"]
power_up_event_types = ["TURN_UP", "WEEKEND_HAPPY_HOUR"]

integration_context_header = "Ha-Integration-Context"

# Not a fan of this, but no other way to identify this type of tariff. Hopefully OE don't change their tariff structure
intelligent_tariffs = [
  "IOG-SMB",
]

def get_valid_from(rate):
  return rate["valid_from"]

def get_start(rate):
  return (rate["start"].timestamp(), rate["start"].fold)
    
def rates_to_thirty_minute_increments(data, period_from: datetime, period_to: datetime, tariff_code: str, price_cap: float = None, favour_direct_debit_rates = True):
  """Process the collection of rates to ensure they're in 30 minute periods"""
  starting_period_from = period_from
  results = []
  if ("results" in data):
    items = data["results"]
    items.sort(key=get_valid_from)

    # We need to normalise our data into 30 minute increments so that all of our rates across all tariffs are the same and it's 
    # easier to calculate our target rate sensors
    for item in items:

      if ("payment_method" in item and
          item["payment_method"] is not None and
          (
            (item["payment_method"].lower() == "direct_debit" and favour_direct_debit_rates != True) or
            (item["payment_method"].lower() != "direct_debit" and favour_direct_debit_rates != False)
          )):
        continue

      value_inc_vat = float(item["value_inc_vat"])

      is_capped = False
      if (price_cap is not None and value_inc_vat > price_cap):
        value_inc_vat = price_cap
        is_capped = True

      if "valid_from" in item and item["valid_from"] is not None:
        valid_from = as_utc(parse_datetime(item["valid_from"]))

        # If we're on a fixed rate, then our current time could be in the past so we should go from
        # our target period from date otherwise we could be adjusting times quite far in the past
        if (valid_from < starting_period_from):
          valid_from = starting_period_from
      else:
        valid_from = starting_period_from

      # Some rates don't have end dates, so we should treat this as our period to target
      if "valid_to" in item and item["valid_to"] is not None:
        target_date = as_utc(parse_datetime(item["valid_to"]))

        # Cap our target date to our end period
        if (target_date > period_to):
          target_date = period_to
      else:
        target_date = period_to
      
      while valid_from < target_date:
        valid_to = valid_from + timedelta(minutes=30)
        results.append({
          "value_inc_vat": value_inc_vat,
          "start": valid_from,
          "end": valid_to,
          "tariff_code": tariff_code,
          "is_capped": is_capped
        })

        valid_from = valid_to
        starting_period_from = valid_to
    
  return results

def get_standing_charge(data: list, tariff_code: str, favour_direct_debit_rates: bool):
  for item in data:
    if ("payment_method" in item and
        item["payment_method"] is not None and
        (
          (item["payment_method"].lower() == "direct_debit" and favour_direct_debit_rates != True) or
          (item["payment_method"].lower() != "direct_debit" and favour_direct_debit_rates != False)
        )):
      continue

    return {
      "start": parse_datetime(item["valid_from"]) if "valid_from" in item and item["valid_from"] is not None else None,
      "end": parse_datetime(item["valid_to"]) if "valid_to" in item and item["valid_to"] is not None else None,
      "value_inc_vat": float(item["value_inc_vat"]),
      "tariff_code": tariff_code,
    }
  
  return None

class ApiException(Exception): ...

class ServerException(ApiException): ...

class ConnectionException(ServerException): ...

class TimeoutException(ApiException): ...

class RequestException(ApiException):
  errors: list[str]

  def __init__(self, message: str, errors: list[str]):
    super().__init__(message)
    self.errors = errors

class AuthenticationException(RequestException): ...

class PermissionException(RequestException): ...

class IntelligentBoostChargeException(RequestException):
  refusal_reason: str | None

  def __init__(self, message: str, errors: list[str], refusal_reason: str | None):
    super().__init__(message, errors)
    self.refusal_reason = refusal_reason

def process_boost_charge_refusal(reason: str):
  if reason == "BC_DEVICE_NOT_YET_LIVE":
    return "Device is not yet live"
  if reason == "BC_DEVICE_RETIRED":
    return "Device is retired"
  if reason == "BC_DEVICE_SUSPENDED":
    return "Device is suspended"
  if reason == "BC_DEVICE_DISCONNECTED":
    return "Device is disconnected"
  if reason == "BC_DEVICE_NOT_AT_HOME":
    return "Device is not at home"
  if reason == "BC_BOOST_CHARGE_IN_PROGRESS":
    return "Boost charge already in progress"
  if reason == "BC_DEVICE_FULLY_CHARGED":
    return "Device is already fully charged"
  
  return None

def _graphql_error_codes(data: dict) -> set[str]:
  """Extract public Kraken error codes without exposing response contents."""
  errors = data.get("errors")
  if not isinstance(errors, list):
    return set()
  return {
    code for error in errors
    if isinstance(error, dict) and isinstance(extensions := error.get("extensions"), dict)
    and isinstance(code := extensions.get("errorCode"), str) and _PROVIDER_ERROR_CODE.fullmatch(code)
  }

def process_graphql_response(
  data: Any, url: str, request_context: str, ignore_errors: bool,
  accepted_error_codes: list[str], *, redact_errors: bool = False,
):
  if "graphql" not in url:
    return data
  if not isinstance(data, dict):
    raise RequestException("Octopus Energy returned an invalid GraphQL response", [])
  if ignore_errors and (
    ("data" not in data and "errors" not in data)
    or (data.get("data") is not None and not isinstance(data["data"], dict))
  ):
    raise RequestException("Octopus Energy returned an invalid GraphQL response", [])
  if "errors" not in data:
    return data

  graphql_errors = data["errors"]
  if not isinstance(graphql_errors, list) or not graphql_errors or any(
    not isinstance(error, dict)
    or not isinstance(error.get("message"), str)
    or (error.get("extensions") is not None and not isinstance(error["extensions"], dict))
    for error in graphql_errors
  ):
    raise RequestException("Octopus Energy returned an invalid GraphQL error response", [])
  if ignore_errors:
    return data

  _LOGGER.warning("Octopus Energy returned GraphQL errors (%s)", request_context)
  if redact_errors:
    codes = _graphql_error_codes(data)
    details = f" ({', '.join(sorted(codes))})" if codes else ""
    if codes & _TOKEN_AUTHENTICATION_ERROR_CODES:
      raise AuthenticationException(f"Octopus Energy authentication failed{details}", [])
    if "KT-CT-11334" in codes:
      raise PermissionException(f"Octopus Energy account user API access is not enabled{details}", [])
    if "KT-CT-1199" in codes:
      raise RequestException(f"Octopus Energy rate-limited token retrieval{details}", [])
    raise RequestException(f"Octopus Energy rejected the authentication request{details}", [])

  errors = [error["message"].strip(".,!") for error in graphql_errors]
  errors_as_string = ", ".join(errors)
  for error in graphql_errors:
    extensions = error.get("extensions") or {}
    code = extensions.get("errorCode")
    if isinstance(code, str) and code in _TOKEN_AUTHENTICATION_ERROR_CODES:
      raise AuthenticationException(f"Authentication failed - {errors_as_string}. See logs for more details.", errors)
    if code in accepted_error_codes:
      return None
    if isinstance(code, str) and code in _PERMISSION_ERROR_CODES:
      raise PermissionException(f"Octopus Energy denied permission - {errors_as_string}", errors)
    if "boostChargeRefusalReasons" in extensions:
      refusal_reason = process_boost_charge_refusal(extensions["boostChargeRefusalReasons"])
      raise IntelligentBoostChargeException(f"Boost failed - {refusal_reason} - {errors_as_string}. See logs for more details.", errors, refusal_reason)

  raise RequestException(f"Failed - {errors_as_string}. See logs for more details.", errors)

def calculate_token_retrieval_cooldown(failure_count: int) -> timedelta:
  """Calculates how long to wait before attempting to retrieve a new token, based on
  the number of consecutive failures we've had while attempting to retrieve one"""
  if (failure_count < 1):
    return timedelta(minutes=0)

  minutes = MINIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES * (2 ** (failure_count - 1))
  return timedelta(minutes=min(minutes, MAXIMUM_TOKEN_RETRIEVAL_COOLDOWN_IN_MINUTES))

class OctopusEnergyApiClient:

  def __init__(self, api_key, electricity_price_cap = None, gas_price_cap = None, timeout_in_seconds = 20, favour_direct_debit_rates = True, *, session_factory=None):
    if (api_key is None):
      raise Exception('API KEY is not set')

    self._api_key = api_key
    self._base_url = 'https://api.oegb-kraken.energy'
    self._backend_base_url = 'https://api.backend.octopus.energy'

    self._graphql_token = None
    self._graphql_expiration = None
    self._graphql_refresh_token = None
    self._graphql_refresh_expiration = None

    self._product_tracker_cache = dict()
    self._tariff_links_cache = dict()

    self._electricity_price_cap = electricity_price_cap
    self._gas_price_cap = gas_price_cap
    self._favour_direct_debit_rates = favour_direct_debit_rates

    self._session_factory = session_factory
    self._timeout = aiohttp.ClientTimeout(total=60, sock_connect=timeout_in_seconds, sock_read=timeout_in_seconds)
    self._default_headers = { "user-agent": INTEGRATION_USER_AGENT }

    self._session = None
    self._is_api_key_invalid = False
    self._token_retrieval_failures = 0
    self._token_retrieval_cooldown_until = None

    # Use asyncio locks for async methods
    self._session_lock = asyncio.Lock()
    self._refresh_token_lock = asyncio.Lock()
    self._tariff_link_lock = asyncio.Lock()

  async def async_close(self):
    async with self._session_lock:
      if self._session is not None:
        if self._session_factory is None:
          await self._session.close()
        else:
          # Home Assistant owns the shared connector.
          self._session.detach()

  async def _create_client_session(self):
    if self._session is not None:
      return self._session
    
    async with self._session_lock:
      if self._session is not None:
        return self._session
      
      if self._session_factory is not None:
        self._session = self._session_factory(timeout=self._timeout)
      else:
        self._session = aiohttp.ClientSession(timeout=self._timeout, headers=self._default_headers, skip_auto_headers=['User-Agent'])
      return self._session

  @asynccontextmanager
  async def __async_request(self, method, url, **kwargs):
    """Normalize connection and response-body failures for all HTTP requests."""
    try:
      session = await self._create_client_session()
      if self._session_factory is not None:
        # HA supplies its own default User-Agent, so identify this integration per request.
        kwargs["headers"] = {**self._default_headers, **kwargs.get("headers", {})}
      async with getattr(session, method)(url, **kwargs) as response:
        yield response
    except TimeoutError:
      raise  # Callers retain their API timeout handling.
    except (aiohttp.ClientError, OSError):
      raise ConnectionException("Could not reach the Octopus Energy API") from None

  async def async_refresh_token(self):
    """Refresh user token"""
    if (self._graphql_expiration is not None and (self._graphql_expiration - timedelta(minutes=5)) > now()):
      return

    async with self._refresh_token_lock:
      if self._is_api_key_invalid:
        _LOGGER.debug("API key has previously been marked as invalid - skipping refresh")
        raise AuthenticationException("API key has previously been marked as invalid - skipping refresh", [])

      # Check that our token wasn't refreshed while waiting for the lock
      if (self._graphql_expiration is not None and (self._graphql_expiration - timedelta(minutes=5)) > now()):
        return

      if (self._token_retrieval_cooldown_until is not None and self._token_retrieval_cooldown_until > now()):
        msg = f"Token retrieval is in cooldown until {self._token_retrieval_cooldown_until} after {self._token_retrieval_failures} consecutive failure(s) - skipping refresh"
        _LOGGER.debug(msg)
        raise ServerException(msg)

      if (self._graphql_refresh_expiration is not None and self._graphql_refresh_expiration < now()):
        _LOGGER.debug("Refresh token expired - clearing")
        self._graphql_refresh_token = None
        self._graphql_refresh_expiration = None

      used_refresh_token = self._graphql_refresh_token is not None
      try:
        try:
          await self.__async_fetch_token()
        except AuthenticationException:
          if used_refresh_token:
            _LOGGER.debug("Failed to refresh auth token using refresh token, attempting to use original API key")
            self._graphql_refresh_token = None
            self._graphql_refresh_expiration = None
            
            try:
              await self.__async_fetch_token()
            except AuthenticationException:
              _LOGGER.error("Failed to refresh auth token using original API key")
              self._is_api_key_invalid = True
              raise
          else:
            _LOGGER.error("Failed to refresh auth token using original API key")
            self._is_api_key_invalid = True
            raise

      except ApiException:
        if not self._is_api_key_invalid:
          self._token_retrieval_failures += 1
          self._token_retrieval_cooldown_until = now() + calculate_token_retrieval_cooldown(self._token_retrieval_failures)
          _LOGGER.debug("Token retrieval failed %s consecutive times; cooling down until %s", self._token_retrieval_failures, self._token_retrieval_cooldown_until)
        raise

      self._token_retrieval_failures = 0
      self._token_retrieval_cooldown_until = None

  async def __async_fetch_token(self):
    payload = { "query": api_token_query.format(api_key=self._api_key) if self._graphql_refresh_token is None else api_token_refresh_query.format(refresh_token=self._graphql_refresh_token) }
    headers = { integration_context_header: "refresh-token" }
    body = await self.__async_post_graphql(self._base_url, payload, headers, redact_errors=True)
    try:
      token_data = body["data"]["obtainKrakenToken"]
      token = token_data["token"]
      refresh_token = token_data["refreshToken"]
      if not isinstance(token, str) or not isinstance(refresh_token, str) or not refresh_token:
        raise ValueError
      expiration = self.__decode_jwt_expiry(token)
      refresh_expiration = datetime.fromtimestamp(token_data["refreshExpiresIn"], tz=timezone.utc)
    except (IndexError, KeyError, TypeError, ValueError, OverflowError, OSError):
      message = "Octopus Energy returned an invalid authentication response"
      if self._graphql_expiration is None or self._graphql_expiration < now():
        raise ServerException(message) from None
      _LOGGER.warning(message)
      return

    self._graphql_token = token
    self._graphql_refresh_token = refresh_token
    self._graphql_expiration = expiration
    self._graphql_refresh_expiration = refresh_expiration

  def __decode_jwt_expiry(self, token: str):
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload))
    return datetime.fromtimestamp(claims["exp"], tz=timezone.utc)

  def map_electricity_meters(self, meter_point):
    is_export = (meter_point["meterPoint"]["direction"] == 'EXPORT') \
      if "meterPoint" in meter_point and "direction" in meter_point["meterPoint"] and meter_point["meterPoint"]["direction"] is not None \
      else None
    meters = list(
      map(lambda m: {
        "active_from": parse_date(m["activeFrom"]) if m["activeFrom"] is not None else None,
        "active_to": parse_date(m["activeTo"]) if m["activeTo"] is not None else None,
        "serial_number": m["serialNumber"],
        "is_export": is_export if is_export is not None else m["smartExportElectricityMeter"] is not None,
        "is_smart_meter": f'{m["meterType"]}'.startswith("S1") or f'{m["meterType"]}'.startswith("S2"),
        "device_id": m["smartImportElectricityMeter"]["deviceId"] if m["smartImportElectricityMeter"] is not None else None,
        "manufacturer": m["smartImportElectricityMeter"]["manufacturer"] 
          if m["smartImportElectricityMeter"] is not None 
          else m["smartExportElectricityMeter"]["manufacturer"] 
          if m["smartExportElectricityMeter"] is not None
          else m["makeAndType"],
        "model": m["smartImportElectricityMeter"]["model"] 
          if m["smartImportElectricityMeter"] is not None 
          else m["smartExportElectricityMeter"]["model"] 
          if m["smartExportElectricityMeter"] is not None
          else None,
        "firmware": m["smartImportElectricityMeter"]["firmwareVersion"] 
          if m["smartImportElectricityMeter"] is not None 
          else m["smartExportElectricityMeter"]["firmwareVersion"] 
          if m["smartExportElectricityMeter"] is not None
          else None
        },
        meter_point["meterPoint"]["meters"]
        if "meterPoint" in meter_point and "meters" in meter_point["meterPoint"] and meter_point["meterPoint"]["meters"] is not None
        else []
      )
    )

    meters.sort(key=lambda meter: meter["active_from"], reverse=True)

    return {
      "mpan": meter_point["meterPoint"]["mpan"],
      "meters": meters,
      "agreements": list(map(lambda a: {
        "start": a["validFrom"],
        "end": a["validTo"],
        "tariff_code": (a.get("tariff") or {}).get("tariffCode"),
        "product_code": (a.get("tariff") or {}).get("productCode"),
      }, 
      meter_point["meterPoint"]["agreements"]
      if "meterPoint" in meter_point and "agreements" in meter_point["meterPoint"] and meter_point["meterPoint"]["agreements"] is not None
      else []
    ))
  }

  def map_gas_meters(self, meter_point):
    meters = list(
      map(lambda m: {
        "active_from": parse_date(m["activeFrom"]) if m["activeFrom"] is not None else None,
        "active_to": parse_date(m["activeTo"]) if m["activeTo"] is not None else None,
        "serial_number": m["serialNumber"],
        "consumption_units": m["consumptionUnits"],
        "is_smart_meter": m["mechanism"] == "S1" or m["mechanism"] == "S2",
        "device_id": m["smartGasMeter"]["deviceId"] if m["smartGasMeter"] is not None else None,
        "manufacturer": m["smartGasMeter"]["manufacturer"] 
          if m["smartGasMeter"] is not None 
          else m["modelName"],
        "model": m["smartGasMeter"]["model"] 
          if m["smartGasMeter"] is not None 
          else None,
        "firmware": m["smartGasMeter"]["firmwareVersion"] 
          if m["smartGasMeter"] is not None 
          else None
      },
      meter_point["meterPoint"]["meters"]
      if "meterPoint" in meter_point and "meters" in meter_point["meterPoint"] and meter_point["meterPoint"]["meters"] is not None
      else []
      )
    )

    meters.sort(key=lambda meter: meter["active_from"], reverse=True)

    return {
      "mprn": meter_point["meterPoint"]["mprn"],
      "meters": meters,
      "agreements": list(map(lambda a: {
          "start": a["validFrom"],
          "end": a["validTo"],
          "tariff_code": (a.get("tariff") or {}).get("tariffCode"),
          "product_code": (a.get("tariff") or {}).get("productCode"),
        },
        meter_point["meterPoint"]["agreements"]
        if "meterPoint" in meter_point and "agreements" in meter_point["meterPoint"] and meter_point["meterPoint"]["agreements"] is not None
        else []
      ))
    }
  
  def map_properties(self, properties):
    current = now()
    property_ids = []
    for property in properties or []:
      if not property:
        continue
      for period in property.get("occupancyPeriods") or []:
        if not period:
          continue
        start = period.get("effectiveFrom")
        end = period.get("effectiveTo")
        if (start is None or parse_datetime(start) <= current) and (end is None or current < parse_datetime(end)):
          property_ids.append(property["id"])
          break
    return list(dict.fromkeys(property_ids))

  async def async_check_headers(self):
    """Checks the headers are set correctly"""
    try:
      request_context = "test-headers"
      url = f'http://httpbin.org/headers'
      headers = { "Authorization": f"TEST", integration_context_header: request_context }
      async with self.__async_request("get", url, headers=headers) as response:

        text = await response.text()
        response_body = json.loads(text)

        integration_context_header_present = integration_context_header in response_body['headers'] and response_body['headers'][integration_context_header] == request_context
        authorization_header_present = 'Authorization' in response_body['headers'] and response_body['headers']['Authorization'] == 'TEST'
        user_agent_header_present = 'User-Agent' in response_body['headers'] and response_body['headers']['User-Agent'] == self._default_headers['user-agent']
        
        _LOGGER.debug(f'integration_context_header_present: {integration_context_header_present}; authorization_header_present: {authorization_header_present}; user_agent_header_present: {user_agent_header_present}')
        _LOGGER.debug(f'Header response: {text}')

        return (
          integration_context_header_present and
          authorization_header_present and
          user_agent_header_present
        )
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
    return None
    
  async def async_get_account(self, account_id):
    """Get the user's account"""
    await self.async_refresh_token()

    try:
      request_context = "get-account"
      url = f'{self._base_url}/v1/graphql/'
      # Get account response
      payload = { "query": account_query.format(account_id=account_id) }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as account_response:
        body = await self.__async_read_response__(account_response, url)
        data = (body or {}).get("data") or {}
        account = data.get("account")
        if account is not None:
          return {
            "id": account_id,
            "octoplus_enrolled": (data.get("octoplusAccountInfo") or {}).get("enrollmentStatus") == "ENROLLED",
            "property_ids": self.map_properties(data.get("properties")),
            "electricity_meter_points": [self.map_electricity_meters(point) for point in account.get("electricityAgreements") or [] if point],
            "gas_meter_points": [self.map_gas_meters(point) for point in account.get("gasAgreements") or [] if point],
          }
        else:
          _LOGGER.error("Failed to retrieve account")
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  async def async_get_electricity_meter_readings(self, account_id: str, limit: int, mpan: str | None = None) -> list[dict]:
    """Get one page of cumulative register readings per active electricity meter."""
    await self.async_refresh_token()
    payload = {
      "query": electricity_meter_readings_query,
      "variables": { "accountNumber": account_id, "limit": limit },
    }
    headers = { "Authorization": self._graphql_token, integration_context_header: "electricity-meter-readings" }
    body = await self.__async_post_graphql(self._base_url, payload, headers)
    data = body.get("data")
    account = data.get("account") if isinstance(data, dict) else None
    if account is None:
      raise RequestException("Failed to retrieve electricity meter readings", ["No account data returned"])

    invalid = "Octopus Energy returned invalid electricity meter readings"
    if not isinstance(account, dict):
      raise RequestException(invalid, [])
    meters = {}
    for agreement in self.__nullable_graphql_objects(account.get("electricityAgreements"), invalid):
      point = agreement.get("meterPoint")
      if point is None:
        continue
      if not isinstance(point, dict) or not isinstance(point.get("mpan"), str) or not point["mpan"]:
        raise RequestException(invalid, [])
      point_mpan = point["mpan"]
      if mpan is not None and point_mpan != mpan:
        continue
      for meter in self.__nullable_graphql_objects(point.get("meters"), invalid):
        serial_number = meter.get("serial_number")
        if not isinstance(serial_number, str) or not serial_number:
          raise RequestException(invalid, [])
        readings, has_more = self.__parse_electricity_meter_readings(meter.get("readings"), invalid)
        key = (point_mpan, serial_number)
        meters[key] = {
          "mpan": point_mpan,
          "direction": point.get("direction"),
          "serial_number": serial_number,
          "readings": readings,
          "has_more": has_more,
        }

    return list(meters.values())

  @staticmethod
  def __nullable_graphql_objects(values, error_message):
    if values is None:
      return []
    if not isinstance(values, list):
      raise RequestException(error_message, [])
    objects = [value for value in values if value is not None]
    if any(not isinstance(value, dict) for value in objects):
      raise RequestException(error_message, [])
    return objects

  def __parse_electricity_meter_readings(self, connection, error_message):
    if connection is None:
      return None, None
    if not isinstance(connection, dict):
      raise RequestException(error_message, [])
    edges = connection.get("edges")
    if edges is None:
      return None, None

    readings = []
    for edge in self.__nullable_graphql_objects(edges, error_message):
      node = edge.get("node")
      if node is not None:
        if not isinstance(node, dict):
          raise RequestException(error_message, [])
        readings.append(node)

    page_info = connection.get("pageInfo")
    if page_info is None:
      return readings, None
    if not isinstance(page_info, dict):
      raise RequestException(error_message, [])
    has_more = page_info.get("hasNextPage")
    if has_more is not None and not isinstance(has_more, bool):
      raise RequestException(error_message, [])
    return readings, has_more

  async def async_run_rest_operation(
    self, operation: str, path_parameters: dict, query_parameters: dict, *, max_pages: int = 1,
  ) -> dict:
    """Read a documented UK REST operation using the configured client."""
    session = await self._create_client_session()
    return await async_execute_rest_operation(
      session, self._api_key, operation, path_parameters, query_parameters, max_pages=max_pages,
    )

  async def async_run_graphql_query(self, query: str, variables: dict | None = None, target: str = "octopus"):
    """Run a GraphQL operation and return the provider's response envelope.

    `target` determines which graphql endpoint the query is sent to - "octopus" for the standard api, or "kraken" for the backend api.
    """
    await self.async_refresh_token()

    if target == "octopus":
      base_url = self._backend_base_url
    elif target == "kraken":
      base_url = self._base_url
    else:
      raise ValueError(f"Unknown target '{target}' - expected 'octopus' or 'kraken'")

    payload = { "query": query }
    if variables is not None:
      payload["variables"] = variables
    headers = { "Authorization": f"{self._graphql_token}" }
    return await self.__async_post_graphql(base_url, payload, headers, ignore_errors=True)

  async def __async_post_graphql(self, base_url, payload, headers, *, ignore_errors=False, redact_errors=False):
    url = f'{base_url}/v1/graphql/'
    try:
      async with self.__async_request("post", url, json=payload, headers=headers, timeout=self._timeout, allow_redirects=False) as response:
        return await self.__async_read_response__(
          response, url, ignore_errors=ignore_errors, redact_errors=redact_errors, not_found_is_empty=False,
        )
    except TimeoutError:
      raise TimeoutException("Octopus Energy API request timed out") from None

  async def async_get_heat_pump_ids(self, account_id: str, property_ids: list[str]):
    """Get the user's heat pump ids"""
    await self.async_refresh_token()

    try:
      request_context = "heatpump-ids"
      url = f'{self._backend_base_url}/v1/graphql/'
      
      heat_pump_ids = []
      for (property_id) in property_ids:
        payload = { "query": backend_heat_pump_ids_query.format(account_id=account_id, property_id=property_id) }
        headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
        async with self.__async_request("post", url, json=payload, headers=headers) as heat_pump_response:
          response = await self.__async_read_response__(heat_pump_response, url)

          if (response is not None
              and "data" in response
              and "heatPumpControllersAtLocation" in response["data"]):
            
            heat_pump_ids.extend(list(
              map(
                lambda controller: controller["controller"]["euid"],
                response["data"]["heatPumpControllersAtLocation"]
              )
            ))

      return heat_pump_ids

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_heat_pump_configuration_and_status(self, account_id: str, euid: str):
    """Get a heat pump configuration and status"""
    await self.async_refresh_token()

    try:
      request_context = "heatpump-configuration"
      url = f'{self._backend_base_url}/v1/graphql/'
      payload = {
        "query": backend_heat_pump_status_and_config_query.format(
          account_id=account_id,
          euid=euid,
        )
      }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as heat_pump_response:
        response = await self.__async_read_response__(heat_pump_response, url)
        data = response.get("data") if response is not None else None
        if isinstance(data, dict) and HeatPumpResponse.model_fields.keys() <= data.keys():
          try:
            return HeatPumpResponse.model_validate(data)
          except ValidationError:
            raise RequestException("Octopus Energy returned invalid heat pump data", []) from None

      return None

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_set_heat_pump_hush_mode(self, account_id: str, euid: str, is_enabled: bool):
    """Get a heat pump configuration and status"""
    await self.async_refresh_token()

    try:
      request_context = "heatpump-hush-mode"
      url = f'{self._backend_base_url}/v1/graphql/'
      payload = {
        "query": backend_heat_pump_set_hush_mode_mutation.format(
          account_id=account_id,
          euid=euid,
          is_enabled=str(is_enabled).lower()
        )
      }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as heat_pump_response:
        await self.__async_read_response__(heat_pump_response, url)

      return None

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_set_heat_pump_flow_temp_config(self, account_id: str, euid: str, weather_comp_enabled: bool, weather_comp_min_temperature: float, weather_comp_max_temperature: float, fixed_flow_temperature: float):
    """Sets the flow temperature for a given heat pump zone"""
    await self.async_refresh_token()

    try:
      request_context = "set-heatpump-flow-temp"
      url = f'{self._backend_base_url}/v1/graphql/'
      query = backend_heat_pump_update_flow_temp_config_mutation.format(account_id=account_id, euid=euid, weather_comp_enabled=str(weather_comp_enabled).lower(), weather_comp_min_temperature=weather_comp_min_temperature, weather_comp_max_temperature=weather_comp_max_temperature, fixed_flow_temperature=fixed_flow_temperature) 
      payload = { "query": query }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as heat_pump_response:
        await self.__async_read_response__(heat_pump_response, url)
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_set_heat_pump_zone_mode(self, account_id: str, euid: str, zone_id: str, zone_mode: str, target_temperature: float | None):
    """Sets the mode for a given heat pump zone"""
    await self.async_refresh_token()

    try:
      request_context = "set-heatpump-mode"
      url = f'{self._backend_base_url}/v1/graphql/'
      query = (backend_heat_pump_set_zone_mode_with_setpoint_mutation.format(account_id=account_id, euid=euid, zone_id=zone_id, zone_mode=zone_mode, target_temperature=target_temperature) 
               if target_temperature is not None 
               else backend_heat_pump_set_zone_mode_without_setpoint_mutation.format(account_id=account_id, euid=euid, zone_id=zone_id, zone_mode=zone_mode))
      payload = { "query": query }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as heat_pump_response:
        await self.__async_read_response__(heat_pump_response, url)
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
  async def async_boost_heat_pump_zone(self, account_id: str, euid: str, zone_id: str, end_datetime: datetime, target_temperature: float):
    """Boost a given heat pump zone"""
    await self.async_refresh_token()

    try:
      request_context = "set-heatpump-boost"
      url = f'{self._backend_base_url}/v1/graphql/'
      query = backend_heat_pump_boost_zone_mutation.format(account_id=account_id, euid=euid, zone_id=zone_id, end_at=end_datetime.isoformat(sep="T"), target_temperature=target_temperature) 
      payload = { "query": query }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as heat_pump_response:
        await self.__async_read_response__(heat_pump_response, url)
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_saving_sessions(self, account_id: str) -> SavingSessionsResponse:
    """Get the user's seasons savings"""
    await self.async_refresh_token()

    try:
      request_context = "saving-sessions"
      url = f'{self._backend_base_url}/v1/graphql/'
      payload = { "query": backend_octoplus_saving_session_query.format(account_id=account_id) }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as account_response:
        response_body = await self.__async_read_response__(account_response, url)

        if (response_body is not None and "data" in response_body):

          available_power_down_events = []
          available_power_up_events = []
          joined_power_down_events = []
          joined_power_up_events = []

          for ev in response_body["data"]["savingSessions"]["events"]:
            saving_session_event = SavingSession(ev["id"],
                                                 ev["code"],
                                                 as_utc(parse_datetime(ev["startAt"])),
                                                 as_utc(parse_datetime(ev["endAt"])),
                                                 ev["rewardPerKwhInOctoPoints"],
                                                 list(map(lambda gsp: f"{gsp['regionId']}", ev["targetRegion"]))
                                                 if "targetRegion" in ev and ev["targetRegion"] is not None
                                                 else None,
                                                 ev["capacityStatus"],
                                                 int(ev["tokenCost"]) if "tokenCost" in ev and ev["tokenCost"] is not None else None)
            if ev["eventType"] in power_down_event_types:
              available_power_down_events.append(saving_session_event)
            elif ev["eventType"] in power_up_event_types and saving_session_event.availability is not None:
              available_power_up_events.append(saving_session_event)

          for ev in response_body["data"]["savingSessions"]["account"]["joinedEvents"]:
            saving_session_event = SavingSession(ev["eventId"],
                                                 None,
                                                 as_utc(parse_datetime(ev["startAt"])),
                                                 as_utc(parse_datetime(ev["endAt"])),
                                                 ev["rewardGivenInOctoPoints"],
                                                 None,
                                                 None)
            if ev["eventType"] in power_down_event_types:
              joined_power_down_events.append(saving_session_event)
            elif ev["eventType"] in power_up_event_types:
              joined_power_up_events.append(saving_session_event)

          return SavingSessionsResponse(available_power_down_events,
                                        joined_power_down_events,
                                        available_power_up_events,
                                        joined_power_up_events,
                                        f"{response_body["data"]["savingSessions"]["account"]["signedUpMeterPoint"]["regionId"]}"
                                        if "signedUpMeterPoint" in response_body["data"]["savingSessions"]["account"] and response_body["data"]["savingSessions"]["account"]["signedUpMeterPoint"] is not None and "regionId" in response_body["data"]["savingSessions"]["account"]["signedUpMeterPoint"]
                                        else None,
                                        int(response_body["data"]["savingSessions"]["account"]["tokenBalance"]))
        else:
          _LOGGER.error("Failed to retrieve saving sessions")
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  async def async_get_free_electricity_sessions(self, account_id: str) -> FreeElectricitySessionsResponse:
    """Get the user's free electricity sessions"""

    try:
      request_context = "free-electricity-sessions"
      url = f'https://oe-api.davidskendall.co.uk/free_electricity.json'
      payload = { }
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)

        if (response_body is not None and "data" in response_body):
          sessions = []
          for item in response_body["data"]:
            if "is_test" in item and item["is_test"] == True:
              continue

            sessions.append(FreeElectricitySession(
              item["id"],
              item["code"],
              as_utc(parse_datetime(item["start"])),
              as_utc(parse_datetime(item["end"]))))

          return FreeElectricitySessionsResponse(sessions)
        else:
          _LOGGER.error("Failed to retrieve free electricity sessions")
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  async def async_get_octoplus_scratchcard(self, account_id: str) -> OctoplusScratchcardResponse:
    """Get the account's active Octoplus scratchcard data."""
    await self.async_refresh_token()

    try:
      request_context = "octoplus-scratchcard"
      url = f'{self._backend_base_url}/v1/graphql/'
      payload = {
        "query": backend_octoplus_scratchcard_query,
        "variables": {"accountNumber": account_id},
      }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        data = response_body.get("data") if response_body is not None else None
        scratchcard_data = data.get("octoplusActiveScratchcardData") if data is not None else None
        if scratchcard_data is not None and "activeSession" in scratchcard_data and "scratchcard" in scratchcard_data:
          return OctoplusScratchcardResponse.model_validate(scratchcard_data)
        raise RequestException("Failed to retrieve Octoplus scratchcard data", [])
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_octoplus_points(self):
    """Get the user's octoplus points"""
    await self.async_refresh_token()

    try:
      request_context = "octoplus-points"
      url = f'{self._base_url}/v1/graphql/'
      # Get account response
      payload = { "query": octoplus_points_query }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as account_response:
        response_body = await self.__async_read_response__(account_response, url)

        if (response_body is not None and "data" in response_body and "loyaltyPointLedgers" in response_body["data"] and len(response_body["data"]["loyaltyPointLedgers"]) > 0):
          return int(response_body["data"]["loyaltyPointLedgers"][0]["balanceCarriedForward"])
        else:
          _LOGGER.error("Failed to retrieve octopoints")
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  async def async_redeem_weekend_happy_hour(self, account_id: str, event_code: str) -> JoinSavingSessionResponse:
    """Redeem a weekend happy hour"""
    return await self.__async_join_event(
      account_id, event_code, backend_redeem_weekend_happy_hour_mutation, "redeem-weekend-happy-hour",
    )
  
  async def async_join_octoplus_saving_session(self, account_id: str, event_code: str) -> JoinSavingSessionResponse:
    """Join a saving session"""
    return await self.__async_join_event(
      account_id, event_code, backend_octoplus_saving_session_join_mutation, "join-saving-session",
    )

  async def __async_join_event(self, account_id, event_code, query, request_context) -> JoinSavingSessionResponse:
    if not isinstance(event_code, str) or not event_code.strip() or not event_code.isprintable():
      return JoinSavingSessionResponse(False, ["An Octopus event code is required"])

    await self.async_refresh_token()
    payload = {
      "query": query,
      "variables": {"input": {"accountNumber": account_id, "eventCode": event_code}},
    }
    headers = {"Authorization": self._graphql_token, integration_context_header: request_context}

    try:
      body = await self.__async_post_graphql(self._backend_base_url, payload, headers)
    except RequestException as error:
      return JoinSavingSessionResponse(False, error.errors or [str(error)])

    data = (body or {}).get("data") or {}
    if request_context == "redeem-weekend-happy-hour":
      booking = data.get("bookSavingSessionsWeekendHappyHourEvent") or {}
      confirmed = bool((booking.get("bookedEvent") or {}).get("eventId"))
    else:
      registration = data.get("joinSavingSessionsEvent") or {}
      confirmed = event_code in (registration.get("joinedEventCodes") or [])
    return JoinSavingSessionResponse(confirmed, [] if confirmed else ["Octopus did not confirm the event registration"])
    
  async def async_redeem_octoplus_points_into_account_credit(self, account_id: str, points_to_redeem: int) -> RedeemOctoplusPointsResponse:
    """Redeem octoplus points"""
    await self.async_refresh_token()

    try:
      request_context = "redeem-octoplus-points"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": redeem_octoplus_points_account_credit_mutation.format(account_id=account_id, points=points_to_redeem) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as redemption_response:
        try:
          body = await self.__async_read_response__(redemption_response, url)
          data = (body or {}).get("data") or {}
          redemption = data.get("redeemLoyaltyPointsForAccountCredit") or {}
          points_redeemed = redemption.get("pointsRedeemed")
          if type(points_redeemed) is int and points_redeemed > 0:
            return RedeemOctoplusPointsResponse(True, [])
          return RedeemOctoplusPointsResponse(False, ["Octopus did not confirm any points were redeemed"])
        except RequestException as e:
          return RedeemOctoplusPointsResponse(False, e.errors)
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_smart_meter_consumption(self, device_id: str, period_from: datetime, period_to: datetime):
    """Get the user's smart meter consumption"""
    await self.async_refresh_token()

    try:
      request_context = "home-mini-consumption"
      url = f'{self._base_url}/v1/graphql/'

      payload = { "query": live_consumption_query.format(device_id=device_id, period_from=period_from.strftime("%Y-%m-%dT%H:%M:%S%z"), period_to=period_to.strftime("%Y-%m-%dT%H:%M:%S%z")) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as live_consumption_response:
        response_body = await self.__async_read_response__(live_consumption_response, url)

        if (response_body is not None and "data" in response_body and "smartMeterTelemetry" in response_body["data"] and response_body["data"]["smartMeterTelemetry"] is not None and len(response_body["data"]["smartMeterTelemetry"]) > 0):
          return list(map(lambda mp: {
            "total_consumption": float(mp["consumption"]) / 1000 if "consumption" in mp and mp["consumption"] is not None else None,
            "total_export": float(mp["export"]) / 1000 if "export" in mp and mp["export"] is not None else None,
            "consumption": float(mp["consumptionDelta"]) / 1000 if "consumptionDelta" in mp and mp["consumptionDelta"] is not None else 0,
            "demand": float(mp["demand"]) if "demand" in mp and mp["demand"] is not None else None,
            "start": parse_datetime(mp["readAt"]),
            "end": parse_datetime(mp["readAt"]) + timedelta(minutes=30)
          }, response_body["data"]["smartMeterTelemetry"]))
        else:
          _LOGGER.debug(f"Failed to retrieve smart meter consumption data - device_id: {device_id}; period_from: {period_from}; period_to: {period_to}")
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    return None

  async def async_get_electricity_standard_rates(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime): 
    """Get the current standard rates"""
    results = []

    try:
      request_context = "electricity-rates"
      auth = aiohttp.BasicAuth(self._api_key, '')
      page = 1
      has_more_rates = True
      while has_more_rates:
        url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/standard-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&page={page}'
        headers = { integration_context_header: request_context }
        async with self.__async_request("get", url, auth=auth, headers=headers) as response:
          data = await self.__async_read_response__(response, url)
          if data is None:
            return None
          else:
            results = results + rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
            has_more_rates = "next" in data and data["next"] is not None
            if has_more_rates:
              page = page + 1
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
    results.sort(key=get_start)
    return results

  async def async_get_electricity_day_night_rates(self, product_code: str, tariff_code: str, is_smart_meter: bool, period_from: datetime, period_to: datetime):
    """Get the current day and night rates"""
    results = []

    try:
      request_context = "electricity-rates"
      auth = aiohttp.BasicAuth(self._api_key, '')
      url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/day-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if data is None:
          return None
        else:
          # Normalise the rates to be in 30 minute increments and remove any rates that fall outside of our day period 
          day_rates = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
          for rate in day_rates:
            if self.__is_night_rate(rate, is_smart_meter, product_code) == False:
              results.append(rate)

      url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/night-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if data is None:
          return None

        # Normalise the rates to be in 30 minute increments and remove any rates that fall outside of our night period 
        night_rates = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
        for rate in night_rates:
          if self.__is_night_rate(rate, is_smart_meter, product_code) == True:
            results.append(rate)
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

    # Because we retrieve our day and night periods separately over a 2 day period, we need to sort our rates 
    results.sort(key=get_start)

    return results

  async def async_get_electricity_rates(self, product_code: str, tariff_code: str, is_smart_meter: bool, period_from: datetime, period_to: datetime):
    """Get the current rates"""
    
    rate_links = await self._async_get_tariff_code_rate_links(product_code, tariff_code)
    if (rate_links is not None):
      results = []

      for rate_link in rate_links:
        try:
          rate_url = URL(rate_link)
          trusted = (rate_url.scheme == "https" and rate_url.origin() == URL(self._base_url).origin()
                     and rate_url.user is None and rate_url.password is None)
        except (TypeError, ValueError):
          trusted = False
        if not trusted:
          raise RequestException("Octopus returned an invalid electricity rate URL", [])

        try:
          request_context = "electricity-rates"
          auth = aiohttp.BasicAuth(self._api_key, '')
          page = 1
          has_more_rates = True
          while has_more_rates:
            url = str(rate_url.update_query(
              period_from=period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              period_to=period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              page=page,
            ))
            headers = { integration_context_header: request_context }
            async with self.__async_request("get", url, auth=auth, headers=headers, allow_redirects=False) as response:
              data = await self.__async_read_response__(response, url)
              if data is None:
                return None
              else:
                thirty_minute_rates = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._electricity_price_cap, self._favour_direct_debit_rates)
                for rate in thirty_minute_rates:
                  is_night_rate = self.__is_night_rate(rate, is_smart_meter, product_code)
                  if (("day-unit-rates" not in rate_url.path and "night-unit-rates" not in rate_url.path) or
                      (is_night_rate == True and "night-unit-rates" in rate_url.path) or
                      (is_night_rate == False and "day-unit-rates" in rate_url.path)):
                    results.append(rate)
                has_more_rates = "next" in data and data["next"] is not None
                if has_more_rates:
                  page = page + 1
        
        except TimeoutError:
          _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
          raise TimeoutException()
        
      results.sort(key=get_start)
      return results
    
    _LOGGER.debug(f"Failed to retrieve rate links for tariff code: {tariff_code}; product code: {product_code}. Falling back to old way of determining tariffs")

    if is_day_night_tariff(tariff_code):
      return await self.async_get_electricity_day_night_rates(product_code, tariff_code, is_smart_meter, period_from, period_to)
    else:
      return await self.async_get_electricity_standard_rates(product_code, tariff_code, period_from, period_to)
      
  async def async_get_electricity_consumption(self, mpan: str, serial_number: str, period_from: datetime | None = None, period_to: datetime | None = None, page_size: int | None = None):
    """Get the current electricity consumption"""

    try:
      request_context = "electricity-consumption"
      auth = aiohttp.BasicAuth(self._api_key, '')

      query_params = []
      if period_from is not None:
        query_params.append(f'period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')
      
      if period_to is not None:
        query_params.append(f'period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')

      if page_size is not None:
        query_params.append(f'page_size={page_size}')

      query_string = '&'.join(query_params)
      
      url = f"{self._base_url}/v1/electricity-meter-points/{mpan}/meters/{serial_number}/consumption{f'?{query_string}' if len(query_string) > 0 else ''}"
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data):
          data = data["results"]
          results = []
          for item in data:
            item = self.__process_consumption(item)

            # For some reason, the end point sometimes returns slightly more data than we requested, so we need to filter out the results
            if (period_from is None or as_utc(item["start"]) >= period_from) and (period_to is None or as_utc(item["end"]) <= period_to):
              results.append(item)
            else:
              _LOGGER.debug(f'Skipping gas consumption item due to outside requested scope - period_from: {period_from}; period_to: {period_to}; item: {item}; mpan: {mpan}; serial_number: {serial_number}')
          
          results.sort(key=self.__get_interval_end)
          return results
        
        return None
        
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_gas_rates(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the gas rates"""
    results = []

    try:
      request_context = "gas-rates"
      auth = aiohttp.BasicAuth(self._api_key, '')
      url = f'{self._base_url}/v1/products/{product_code}/gas-tariffs/{tariff_code}/standard-unit-rates?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if data is None:
          return None
        else:
          results = rates_to_thirty_minute_increments(data, period_from, period_to, tariff_code, self._gas_price_cap, self._favour_direct_debit_rates)

      return results
    
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_gas_consumption(self, mprn: str, serial_number: str, period_from: datetime | None = None, period_to: datetime | None = None, page_size: int | None = None):
    """Get the current gas rates"""
    
    try:
      request_context = "gas-consumption"
      auth = aiohttp.BasicAuth(self._api_key, '')

      query_params = []
      if period_from is not None:
        query_params.append(f'period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')
      
      if period_to is not None:
        query_params.append(f'period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}')

      if page_size is not None:
        query_params.append(f'page_size={page_size}')

      query_string = '&'.join(query_params)

      url = f"{self._base_url}/v1/gas-meter-points/{mprn}/meters/{serial_number}/consumption{f'?{query_string}' if len(query_string) > 0 else ''}"
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data):
          data = data["results"]
          results = []
          for item in data:
            item = self.__process_consumption(item)

            # For some reason, the end point sometimes returns slightly more data than we requested, so we need to filter out the results
            if (period_from is None or as_utc(item["start"]) >= period_from) and (period_to is None or as_utc(item["end"]) <= period_to): 
              results.append(item)
            else:
              _LOGGER.debug(f'Skipping gas consumption item due to outside requested scope - period_from: {period_from}; period_to: {period_to}; item: {item}; mprn: {mprn}; serial_number: {serial_number}')

          results.sort(key=self.__get_interval_end)
          return results
        
        return None
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
    
  def _get_rate_links(self, links: list):
    result = []
    for link in links:
      if "rel" in link and link["rel"] in ["standard_unit_rates", "day_unit_rates", "night_unit_rates"] and link["href"] is not None:
        result.append(link["href"])
    
    return result

  def _get_rate_links_for_code(self, tariff: dict):
    links = []
    code = None
    if "direct_debit_monthly" in tariff and "links" in tariff["direct_debit_monthly"]:
      code = tariff["direct_debit_monthly"]["code"]
      links.extend(self._get_rate_links(tariff["direct_debit_monthly"]["links"]))
    elif "varying" in tariff and "links" in tariff["varying"]:
      code = tariff["varying"]["code"]
      links.extend(self._get_rate_links(tariff["varying"]["links"]))

    return (code, links)
    
  async def _async_get_tariff_code_rate_links(self, product_code: str, tariff_code: str) -> list[str] | None:
    async with self._tariff_link_lock:

      if tariff_code in self._tariff_links_cache:
        _LOGGER.debug(f"Found cached rate links for tariff code: {tariff_code}")
        return self._tariff_links_cache[tariff_code]

      try:
        request_context = "get-product-info"
        auth = aiohttp.BasicAuth(self._api_key, '')
        url = f'{self._base_url}/v1/products/{product_code}'
        headers = { integration_context_header: request_context }
        async with self.__async_request("get", url, auth=auth, headers=headers) as response:
          result = await self.__async_read_response__(response, url)

          if (result is not None):
            if ("single_register_electricity_tariffs" in result):
              for tariff in result["single_register_electricity_tariffs"]:
                (code, links) = self._get_rate_links_for_code(result["single_register_electricity_tariffs"][tariff])
                if (code is not None):
                  self._tariff_links_cache[code] = links

            if ("dual_register_electricity_tariffs" in result):
              for tariff in result["dual_register_electricity_tariffs"]:
                (code, links) = self._get_rate_links_for_code(result["dual_register_electricity_tariffs"][tariff])
                if (code is not None):
                  self._tariff_links_cache[code] = links

            if ("four_rate_ev_electricity_tariffs" in result):
              for tariff in result["four_rate_ev_electricity_tariffs"]:
                (code, links) = self._get_rate_links_for_code(result["four_rate_ev_electricity_tariffs"][tariff])
                if (code is not None):
                  self._tariff_links_cache[code] = links

            return self._tariff_links_cache[tariff_code] if tariff_code in self._tariff_links_cache else None
      except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()

  async def async_get_product(self, product_code: str):
    """Get all products"""

    async with self._tariff_link_lock:
      try:
        request_context = "get-product-info"
        auth = aiohttp.BasicAuth(self._api_key, '')
        url = f'{self._base_url}/v1/products/{product_code}'
        headers = { integration_context_header: request_context }
        async with self.__async_request("get", url, auth=auth, headers=headers) as response:
          result = await self.__async_read_response__(response, url)
          return result
      except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()

  async def async_get_electricity_standing_charge(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the electricity standing charges"""
    result = None

    try:
      request_context = "electricity-standing-charge"
      auth = aiohttp.BasicAuth(self._api_key, '')
      url = f'{self._base_url}/v1/products/{product_code}/electricity-tariffs/{tariff_code}/standing-charges?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data and len(data["results"]) > 0):
          result = get_standing_charge(data["results"], tariff_code, self._favour_direct_debit_rates)

      return result
    except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()

  async def async_get_gas_standing_charge(self, product_code: str, tariff_code: str, period_from: datetime, period_to: datetime):
    """Get the gas standing charges"""
    result = None

    try:
      request_context = "gas-standing-charge"
      auth = aiohttp.BasicAuth(self._api_key, '')
      url = f'{self._base_url}/v1/products/{product_code}/gas-tariffs/{tariff_code}/standing-charges?period_from={period_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}&period_to={period_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'
      headers = { integration_context_header: request_context }
      async with self.__async_request("get", url, auth=auth, headers=headers) as response:
        data = await self.__async_read_response__(response, url)
        if (data is not None and "results" in data and len(data["results"]) > 0):
          result = get_standing_charge(data["results"], tariff_code, self._favour_direct_debit_rates)

      return result
    except TimeoutError:
        _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
        raise TimeoutException()
  
  async def async_get_intelligent_dispatches(self, account_id: str, device_id: str):
    """Get the user's intelligent dispatches"""
    await self.async_refresh_token()

    try:
      request_context = "intelligent-dispatches"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_dispatches_query.format(account_id=account_id, device_id=device_id) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url, accepted_error_codes=['KT-CT-4340'])
        _LOGGER.debug(f'async_get_intelligent_dispatches: {response_body}')

        current_state = None
        state_of_charge = None
        if (response_body is not None and "data" in response_body and "devices" in response_body["data"]):
          for device in response_body["data"]["devices"]:
            if device["id"] == device_id:
              current_state = device["status"]["currentState"]
              if ("stateOfCharge" in device["status"] and device["status"]["stateOfCharge"] is not None):
                state_of_charge = DecimalReading.model_validate(device["status"]["stateOfCharge"])

        if (response_body is not None and "data" in response_body):
          planned_dispatches = list(map(lambda ev: IntelligentDispatchItem(
              as_utc(parse_datetime(ev["start"])),
              as_utc(parse_datetime(ev["end"])),
              float(ev["energyAddedKwh"]) if "energyAddedKwh" in ev and ev["energyAddedKwh"] is not None else None,
              ev["type"] if "type" in ev else None,
              None
            ), response_body["data"]["flexPlannedDispatches"]
            if "flexPlannedDispatches" in response_body["data"] and response_body["data"]["flexPlannedDispatches"] is not None
            else [])
          )

          completed_dispatches = list(map(lambda ev: IntelligentDispatchItem(
              as_utc(parse_datetime(ev["start"])),
              as_utc(parse_datetime(ev["end"])),
              float(ev["delta"]) if "delta" in ev and ev["delta"] is not None else None,
              ev["meta"]["source"] if "meta" in ev and "source" in ev["meta"] else None,
              ev["meta"]["location"] if "meta" in ev and "location" in ev["meta"] else None,
            ), response_body["data"]["completedDispatches"]
            if "completedDispatches" in response_body["data"] and response_body["data"]["completedDispatches"] is not None
            else [])
          )

          planned_dispatches.sort(key=lambda x: x.start)
          completed_dispatches.sort(key=lambda x: x.start)

          return IntelligentDispatches(
            current_state,
            planned_dispatches,
            completed_dispatches,
            state_of_charge=state_of_charge
          )
        else:
          _LOGGER.error("Failed to retrieve intelligent dispatches")
      
      return None
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  async def async_get_intelligent_settings(self, account_id: str, device_id: str):
    """Get the user's intelligent settings"""
    await self.async_refresh_token()

    try:
      request_context = "intelligent-settings"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_settings_query.format(account_id=account_id, device_id=device_id) }
      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_get_intelligent_settings: {response_body}')

        _LOGGER.debug(f'Intelligent Settings: {response_body}')
        if (response_body is not None and "data" in response_body and "devices" in response_body["data"]):

          devices = list(response_body["data"]["devices"])
          if len(devices) == 1:
            return IntelligentDeviceSettings.model_validate(devices[0])
        else:
          _LOGGER.error("Failed to retrieve intelligent settings")
      
      return None

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  def __ready_time_to_time__(self, time_str: str) -> time:
    if time_str is not None:
      parts = time_str.split(':')
      if len(parts) != 3:
        raise Exception(f"Unexpected number of parts in '{time_str}'")
      
      return time(int(parts[0]), int(parts[1]), int(parts[2]))

    return None
  
  async def async_update_intelligent_car_target_percentage(
      self, 
      account_id: str,
      device_id: str,
      target_percentage: int
    ):
    """Update a user's intelligent car target percentage"""
    await self.async_refresh_token()

    settings = await self.async_get_intelligent_settings(account_id, device_id)
    if (settings is None):
      raise Exception('Failed to retrieve intelligent settings')

    new_schedules = []
    for schedule in settings.preferences.schedules:
      schedule.max = target_percentage
      new_schedules.append(schedule)

    try:
      request_context = "set-intelligent-target-perc"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_settings_mutation.format(
          device_id=device_id,
          schedules=self.__intelligent_settings_schedules__(new_schedules)
        )
      }

      _LOGGER.debug(f'Payload for intelligent settings mutation: {payload}')

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_update_intelligent_car_target_percentage: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_update_intelligent_car_target_time(
      self,
      account_id: str,
      device_id: str,
      target_time: time,
    ):
    """Update a user's intelligent car target time"""
    await self.async_refresh_token()
    
    settings = await self.async_get_intelligent_settings(account_id, device_id)
    if (settings is None):
      raise Exception('Failed to retrieve intelligent settings')

    new_schedules = []
    for schedule in settings.preferences.schedules:
      schedule.time = target_time
      new_schedules.append(schedule)

    try:
      request_context = "set-intelligent-target-time"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_settings_mutation.format(
          device_id=device_id,
          schedules=self.__intelligent_settings_schedules__(new_schedules)
        )
      }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_update_intelligent_car_target_time: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  def __intelligent_settings_schedules__(self, schedules: List[IntelligentDeviceSettingPreferenceSchedule]) -> str:
    return ", ".join(list(map(lambda schedule: intelligent_settings_mutation_schedule
                    .format(day_of_week=schedule.dayOfWeek,
                            target_percentage=schedule.max,
                            target_time=schedule.time.strftime("%H:%M")), schedules)))

  async def async_turn_on_intelligent_bump_charge(
      self, device_id: str,
    ):
    """Turn on an intelligent bump charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-bump"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_on_bump_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_on_intelligent_bump_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_turn_off_intelligent_bump_charge(
      self, device_id: str,
    ):
    """Turn off an intelligent bump charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-bump"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_off_bump_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_off_intelligent_bump_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_turn_on_intelligent_smart_charge(
      self, device_id: str,
    ):
    """Turn on an intelligent smart charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-smart"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_on_smart_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_on_intelligent_smart_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_turn_off_intelligent_smart_charge(
      self, device_id: str,
    ):
    """Turn off an intelligent smart charge"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-smart"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_turn_off_smart_charge_mutation.format(
        device_id=device_id,
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_turn_off_intelligent_smart_charge: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_set_intelligent_charging_duration_capped(
      self, device_id: str, is_enabled: bool,
    ):
    """Enable or disable the charging duration cap for an intelligent device"""
    await self.async_refresh_token()

    try:
      request_context = "set-intelligent-charging-duration-capped"
      url = f'{self._base_url}/v1/graphql/'
      payload = { "query": intelligent_set_charging_duration_capped_mutation.format(
        device_id=device_id,
        enabled=str(is_enabled).lower(),
      ) }

      headers = { "Authorization": f"JWT {self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_set_intelligent_charging_duration_capped: {response_body}')
    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  async def async_get_intelligent_devices(
    self, account_id: str, *, known_device_ids: frozenset[str] = frozenset(),
  ) -> list[IntelligentDevice]:
    """Get registered intelligent vehicles and chargers with their device properties."""
    await self.async_refresh_token()
    payload = {"query": intelligent_device_query, "variables": {"accountNumber": account_id}}
    headers = {"Authorization": f"JWT {self._graphql_token}", integration_context_header: "get-intelligent-device"}
    response = await self.__async_post_graphql(self._base_url, payload, headers)
    data = response.get("data") or {}
    invalid = "Octopus Energy returned invalid intelligent devices"
    if not isinstance(data, dict):
      raise RequestException(invalid, [])

    result = []
    for device in self.__nullable_graphql_objects(data.get("devices"), invalid):
      if device.get("deviceType") != "ELECTRIC_VEHICLES":
        continue
      device_type = device.get("__typename")
      if device_type not in ("SmartFlexVehicle", "SmartFlexChargePoint"):
        continue
      device_id = device.get("id")
      status = device.get("status")
      state = status.get("currentState") if isinstance(status, dict) else None
      if not isinstance(device_id, str):
        raise RequestException(invalid, [])
      if not isinstance(state, str):
        _LOGGER.debug("Skipping an Intelligent Octopus device without a reported state")
        continue
      if state not in REGISTERED_SMARTFLEX_STATES and not (
        state in SMARTFLEX_AUTH_STATES and device_id in known_device_ids
      ):
        _LOGGER.debug("Skipping an Intelligent Octopus device in state %s", state)
        continue
      is_charger = device_type == "SmartFlexChargePoint"
      battery_size = None if is_charger else device.get("vehicleBatterySize")
      charge_power = device.get("chargePointPowerOutput") if is_charger else None
      try:
        # Third party capabilities are managed by the provider's own app.
        raw_capabilities = device["capabilities"]
        capabilities = None if raw_capabilities is None else frozenset(
          capability["__typename"] for capability in self.__nullable_graphql_objects(raw_capabilities, invalid)
          if capability["capabilitySupport"]["supportType"] == "FLEX_SERVICE"
        )
        result.append(IntelligentDevice(
          device_id, None, device.get("make"), device.get("model"),
          float(battery_size) if battery_size is not None else None,
          float(charge_power) if charge_power is not None else None,
          INTELLIGENT_DEVICE_KIND_ELECTRIC_VEHICLE_CHARGERS if is_charger else device["deviceType"],
          capabilities=capabilities,
        ))
      except (KeyError, TypeError, ValueError):
        raise RequestException(invalid, []) from None
    return result

  async def async_get_wheel_of_fortune_spins(self, account_id: str) -> WheelOfFortuneSpinsResponse:
    """Get the user's wheel of fortune spins"""
    await self.async_refresh_token()

    try:
      request_context = "wheel-of-fortune"
      url = f'{self._backend_base_url}/v1/graphql/'
      payload = { "query": backend_wheel_of_fortune_query.format(account_id=account_id) }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_get_wheel_of_fortune_spins: {response_body}')

        if (response_body is not None and "data" in response_body and
            "electricity" in response_body["data"] and
            "gas" in response_body["data"]):
          
          spins = response_body["data"]
          return WheelOfFortuneSpinsResponse(
            int(spins["electricity"]["spinsAllowed"]) if "electricity" in spins and "spinsAllowed" in spins["electricity"] else 0,
            int(spins["gas"]["spinsAllowed"]) if "gas" in spins and "spinsAllowed" in spins["gas"] else 0
          )
        else:
          _LOGGER.error("Failed to retrieve wheel of fortune spins")
      
      return None

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()
  
  async def async_spin_wheel_of_fortune(self, account_id: str, is_electricity: bool) -> int | None:
    """Get the user's wheel of fortune spins"""
    await self.async_refresh_token()

    try:
      request_context = "spin-wheel-of-fortune"
      url = f'{self._backend_base_url}/v1/graphql/'
      payload = { "query": backend_wheel_of_fortune_mutation.format(account_id=account_id, fuel_type="ELECTRICITY" if is_electricity == True else "GAS") }
      headers = { "Authorization": f"{self._graphql_token}", integration_context_header: request_context }
      async with self.__async_request("post", url, json=payload, headers=headers) as response:
        response_body = await self.__async_read_response__(response, url)
        _LOGGER.debug(f'async_spin_wheel_of_fortune: {response_body}')

        if (response_body is not None and 
            "data" in response_body and
            response_body["data"] is not None and
            "spinWheelOfFortune" in response_body["data"] and
            response_body["data"]["spinWheelOfFortune"] is not None):
          
          spin = response_body["data"]["spinWheelOfFortune"]
          if ("prize" in spin and
              spin["prize"] is not None and
              "value" in spin["prize"] and
              spin["prize"]["value"] is not None):
            return int(spin["prize"]["value"])

          # The prize value is optional, so the spin can be successful without one
          return None
        else:
          _LOGGER.error("Failed to spin wheel of fortune")
          raise RequestException("Failed to spin wheel of fortune - no spin result was returned", [])

    except TimeoutError:
      _LOGGER.warning(f'Failed to connect. Timeout of {self._timeout} exceeded.')
      raise TimeoutException()

  def __get_interval_end(self, item):
    return (item["end"].timestamp(), item["end"].fold)

  def __is_night_rate(self, rate, is_smart_meter: bool, product_code: str):
    # Normally the economy seven night rate is between 12am and 7am UK time
    # https://octopus.energy/help-and-faqs/articles/what-is-an-economy-7-meter-and-tariff/
    # However, if a smart meter is being used then the times are between 12:30am and 7:30am UTC time
    # https://octopus.energy/help-and-faqs/articles/what-happens-to-my-economy-seven-e7-tariff-when-i-have-a-smart-meter-installed/

    is_intelligent_tariff = False
    for intelligent_tariff in intelligent_tariffs:
      if intelligent_tariff in product_code:
        is_intelligent_tariff = True
        break

    if is_intelligent_tariff:
      is_night_rate = self.__is_between_times(rate, "23:30:00", "05:30:00", False)
    elif is_smart_meter:
        is_night_rate = self.__is_between_times(rate, "00:30:00", "07:30:00", True)
    else:
        is_night_rate = self.__is_between_times(rate, "00:00:00", "07:00:00", False)
    return is_night_rate

  def __is_between_times(self, rate, target_from_time, target_to_time, use_utc):
    """Determines if a current rate is between two times"""
    rate_local_valid_from = as_local(rate["start"])
    rate_local_valid_to = as_local(rate["end"])

    if use_utc:
        rate_utc_valid_from = as_utc(rate["start"])
        # We need to convert our times into local time to account for BST to ensure that our rate is valid between the target times.
        from_date_time: datetime = as_local(parse_datetime(rate_utc_valid_from.strftime(f"%Y-%m-%dT{target_from_time}Z")))
        to_date_time: datetime = as_local(parse_datetime(rate_utc_valid_from.strftime(f"%Y-%m-%dT{target_to_time}Z")))
    else:
        # We need to convert our times into local time to account for BST to ensure that our rate is valid between the target times.
        # We use the rate's own UTC offset (rather than "now"'s) so this stays correct when "now" and the rate fall on different sides of a DST change.
        rate_offset = rate_local_valid_from.strftime('%z')
        from_date_time: datetime = as_local(parse_datetime(rate_local_valid_from.strftime(f"%Y-%m-%dT{target_from_time}{rate_offset}")))
        to_date_time: datetime = as_local(parse_datetime(rate_local_valid_from.strftime(f"%Y-%m-%dT{target_to_time}{rate_offset}")))

    if from_date_time > to_date_time:
      to_date_time = to_date_time + timedelta(days=1)

    is_valid = rate_local_valid_from >= from_date_time and rate_local_valid_from < to_date_time
    if not is_valid:
      from_date_time = from_date_time - timedelta(days=1)
      to_date_time = to_date_time - timedelta(days=1)

      is_valid = rate_local_valid_from >= from_date_time and rate_local_valid_from < to_date_time

    _LOGGER.debug('is_valid: %s; from_date_time: %s; to_date_time: %s; rate_local_valid_from: %s; rate_local_valid_to: %s', is_valid, from_date_time, to_date_time, rate_local_valid_from, rate_local_valid_to)

    return is_valid

  def __process_consumption(self, item):
    return {
      "consumption": float(item["consumption"]),
      "start": as_utc(parse_datetime(item["interval_start"])),
      "end": as_utc(parse_datetime(item["interval_end"]))
    }

  def __reset_graphql_tokens(self, *, include_refresh: bool = False):
    self._graphql_token = None
    self._graphql_expiration = None
    if include_refresh:
      self._graphql_refresh_token = None
      self._graphql_refresh_expiration = None

  async def __async_read_response__(
    self, response, url, ignore_errors=False, accepted_error_codes=None, *,
    redact_errors=False, not_found_is_empty=True,
  ):
    """Decode a successful response and classify upstream failures."""
    request_context = response.request_info.headers.get(integration_context_header, "Unknown")
    status = response.status
    address = urlsplit(url)
    is_octopus = address.scheme == "https" and address.hostname in _OCTOPUS_API_HOSTS

    if status >= 500:
      raise ServerException(f"Octopus Energy API server error (HTTP {status})")
    if status in (401, 403):
      # CloudFront can use 403 for an upstream outage as well as a failed authorization.
      if status == 403:
        try:
          text = await response.text()
        except UnicodeError:
          text = ""
        if "The request could not be satisfied" in text and "cloudfront" in text.lower():
          raise ServerException("Octopus Energy API server error (HTTP 403)")
      if status == 401 and is_octopus:
        self.__reset_graphql_tokens(include_refresh=True)
        raise AuthenticationException("Octopus Energy authentication failed (HTTP 401)", [])
      raise PermissionException(f"Upstream API denied permission (HTTP {status})", [])
    if status == 404 and not_found_is_empty:
      return None
    graphql_validation_error = (
      status == 400 and is_octopus and address.path.rstrip("/").endswith("/graphql")
      and not redact_errors
    )
    if not 200 <= status < 300 and not graphql_validation_error:
      raise RequestException(f"Octopus Energy API request failed (HTTP {status})", [])

    try:
      data = json.loads(await response.text())
    except (ValueError, RecursionError):
      if graphql_validation_error:
        raise RequestException(f"Octopus Energy API request failed (HTTP {status})", []) from None
      raise RequestException("Octopus Energy API returned invalid JSON", []) from None

    if graphql_validation_error and (
      not isinstance(data, dict) or not isinstance(data.get("errors"), list) or not data["errors"]
    ):
      raise RequestException(f"Octopus Energy API request failed (HTTP {status})", [])

    if is_octopus and address.path.rstrip("/").endswith("/graphql") and isinstance(data, dict):
      if _graphql_error_codes(data) & _TOKEN_EXPIRATION_ERROR_CODES:
        self.__reset_graphql_tokens()

    return process_graphql_response(
      data, url, request_context, ignore_errors, accepted_error_codes or [], redact_errors=redact_errors,
    )
