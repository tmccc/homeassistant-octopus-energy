"""Read-only customer billing, electricity supply and smart meter preferences."""

import re
from typing import NotRequired, TypedDict

from . import OctopusEnergyApiClient, RequestException, process_graphql_response


CUSTOMER_BILLING_QUERY = """
query CustomerBilling($accountNumber: String!, $statementLimit: Int!, $transactionLimit: Int!) {
  account(accountNumber: $accountNumber) {
    balance: balanceDetails(includeAllLedgers: true) { ...CustomerMoneyFields }
    statements: bills(first: $statementLimit) {
      pageInfo { hasNextPage }
      edges { node { id type: billType issued_date: issuedDate from_date: fromDate to_date: toDate } }
    }
    transactions(first: $transactionLimit, orderBy: POSTED_DATE_DESC, includeAllLedgers: true) {
      pageInfo { hasNextPage }
      edges {
        node {
          id
          type: __typename
          posted_date: postedDate
          title
          billing_document_identifier: billingDocumentIdentifier
          amount: amountDetails { ...CustomerMoneyFields }
          balance_after: balanceCarriedForwardDetails { ...CustomerMoneyFields }
          ... on Charge { is_export: isExport }
        }
      }
    }
  }
}

fragment CustomerMoneyFields on Money {
  amount_minor_units: amountAsMinorUnits
  currency: currencyDetails { code: iso4217CurrencyCode }
}
"""

ELECTRICITY_METER_STATUS_QUERY = """
query ElectricityMeterStatus($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    status
    consents { code value signed_at: signedAt }
    electricityAgreements(active: false) {
      valid_from: validFrom
      valid_to: validTo
      tariff { ... on TariffType { tariff_code: tariffCode product_code: productCode } }
      meter_point: meterPoint {
        mpan
        direction
        status
        is_on_supply: isOnSupply
        is_meter_reading_due: isMeterReadingDue
        last_validated_reading_date: lastValidatedReadingDate
        smart_start_date: smartStartDate
        latest_supply_period: latestSupplyPeriod {
          supply_start_at: supplyStartAt
          supply_end_at: supplyEndAt
        }
        smart_tariff_onboarding: smartTariffOnboarding {
          latest_status: latestStatus
          latest_terms_status: latestTermsStatus
          smart_tariff_code: smartTariffCode
          last_updated: lastUpdated
        }
      }
    }
  }
}
"""

SMART_METER_DATA_PREFERENCES_QUERY = """
query SmartMeterDataPreferences($accountNumber: String!) {
  preferences: smartMeterDataPreferences(accountNumber: $accountNumber) {
    reading_frequency: readingFrequency
    readings_analysis_consent_provided: readingsAnalysisConsentProvided
    readings_analysis_consent_updated_at: readingsAnalysisConsentUpdatedDatetime
  }
}
"""


class CustomerMoney(TypedDict):
  amount_minor_units: int
  currency: str


class CustomerStatement(TypedDict):
  id: str | None
  type: str | None
  issued_date: str | None
  from_date: str | None
  to_date: str | None


class CustomerTransaction(TypedDict):
  id: str | None
  type: str
  posted_date: str | None
  title: str | None
  billing_document_identifier: str | None
  amount: CustomerMoney
  balance_after: CustomerMoney
  is_export: NotRequired[bool | None]


class CustomerBilling(TypedDict):
  balance: CustomerMoney
  statements: list[CustomerStatement] | None
  transactions: list[CustomerTransaction] | None
  has_more_statements: bool | None
  has_more_transactions: bool | None


class SmartTariffOnboarding(TypedDict):
  latest_status: str | None
  latest_terms_status: str | None
  smart_tariff_code: str | None
  last_updated: str | None


class CustomerConsent(TypedDict):
  code: str
  value: str
  signed_at: str | None


class CustomerElectricityAgreement(TypedDict):
  valid_from: str | None
  valid_to: str | None
  tariff_code: str | None
  product_code: str | None


class CustomerElectricityMeterPoint(TypedDict):
  mpan: str
  direction: str | None
  status: str | None
  is_on_supply: bool
  is_meter_reading_due: bool
  last_validated_reading_date: str | None
  smart_start_date: str | None
  latest_supply_period: dict[str, str | None] | None
  smart_tariff_onboarding: SmartTariffOnboarding | None
  agreements: list[CustomerElectricityAgreement]


class CustomerElectricityStatus(TypedDict):
  account_status: str | None
  consents: list[CustomerConsent]
  meter_points: list[CustomerElectricityMeterPoint]


class SmartMeterDataPreferences(TypedDict):
  reading_frequency: str | None
  readings_analysis_consent_provided: bool | None
  readings_analysis_consent_updated_at: str | None


async def _async_query(client: OctopusEnergyApiClient, query: str, variables: dict, context: str) -> dict:
  response = await client.async_run_graphql_query(query, variables, target="kraken")
  if isinstance(response, dict):
    # The existing debug action returns GraphQL errors in the payload; customer actions report them as failures.
    process_graphql_response(response, "/v1/graphql/", context, False, [])
    if isinstance(response.get("data"), dict):
      return response["data"]
  raise RequestException(f"Failed to retrieve {context}", ["No query data returned"])


def _account(data: dict) -> dict:
  if not isinstance(data.get("account"), dict):
    raise RequestException("Failed to read Octopus customer account", ["No account data returned"])
  return data["account"]


def _money(money: object) -> CustomerMoney:
  if not isinstance(money, dict):
    raise RequestException("Invalid Octopus money data", ["Expected a money object"])

  amount = money.get("amount_minor_units")
  if type(amount) is not int and not (isinstance(amount, str) and re.fullmatch(r"[+-]?[0-9]+", amount)):
    raise RequestException("Invalid Octopus money amount", ["Expected integer minor units"])
  try:
    amount_in_minor_units = int(amount)
  except ValueError as error:
    raise RequestException("Invalid Octopus money amount", ["Expected integer minor units"]) from error

  currency = money.get("currency")
  code = currency.get("code") if isinstance(currency, dict) else None
  if not isinstance(code, str) or re.fullmatch(r"[A-Z]{3}", code) is None:
    raise RequestException("Invalid Octopus money currency", ["Expected a three-letter currency code"])
  return {"amount_minor_units": amount_in_minor_units, "currency": code}


def _billing_page(connection: object) -> tuple[list[dict] | None, bool | None]:
  if connection is None:
    return None, None
  invalid = "Octopus Energy returned an invalid billing page"
  if not isinstance(connection, dict):
    raise RequestException(invalid, [])
  edges = connection.get("edges")
  if edges is None:
    return None, None
  if not isinstance(edges, list):
    raise RequestException(invalid, [])

  nodes = []
  for edge in edges:
    if edge is None:
      continue
    if not isinstance(edge, dict):
      raise RequestException(invalid, [])
    node = edge.get("node")
    if node is not None:
      if not isinstance(node, dict):
        raise RequestException(invalid, [])
      nodes.append(node)

  page = connection.get("pageInfo")
  if page is None:
    return nodes, None
  if not isinstance(page, dict):
    raise RequestException(invalid, [])
  has_next_page = page.get("hasNextPage")
  if has_next_page is not None and not isinstance(has_next_page, bool):
    raise RequestException(invalid, [])
  return nodes, has_next_page


async def async_get_customer_billing(
  client: OctopusEnergyApiClient, account_id: str, statement_limit: int = 10, transaction_limit: int = 10,
) -> CustomerBilling:
  """Return account balance and one page of issued bills and transactions."""
  if any(type(limit) is not int or not 1 <= limit <= 50 for limit in (statement_limit, transaction_limit)):
    raise ValueError("Statement and transaction limits must be integers between 1 and 50")
  account = _account(await _async_query(client, CUSTOMER_BILLING_QUERY, {
    "accountNumber": account_id,
    "statementLimit": statement_limit,
    "transactionLimit": transaction_limit,
  }, "customer billing"))
  balance = _money(account.get("balance"))
  statements, has_more_statements = _billing_page(account.get("statements"))
  try:
    transactions, has_more_transactions = _billing_page(account.get("transactions"))
    if transactions is not None:
      transactions = [
        {**transaction, "amount": _money(transaction.get("amount")), "balance_after": _money(transaction.get("balance_after"))}
        for transaction in transactions
      ]
  except RequestException:
    # Returning a subset would make the transaction page look complete.
    transactions, has_more_transactions = None, None

  return {
    "balance": balance,
    "statements": statements,
    "transactions": transactions,
    "has_more_statements": has_more_statements,
    "has_more_transactions": has_more_transactions,
  }


async def async_get_electricity_meter_status(
  client: OctopusEnergyApiClient, account_id: str, mpan: str | None = None,
) -> CustomerElectricityStatus:
  """Return the reported status and active or pending agreements of each meter point."""
  account = _account(await _async_query(
    client, ELECTRICITY_METER_STATUS_QUERY, {"accountNumber": account_id}, "electricity meter status",
  ))
  meter_points: dict[str, CustomerElectricityMeterPoint] = {}
  for agreement in account.get("electricityAgreements") or []:
    meter_point = (agreement or {}).get("meter_point")
    if meter_point is None or (mpan is not None and meter_point["mpan"] != mpan):
      continue

    meter = meter_points.setdefault(meter_point["mpan"], {**meter_point, "agreements": []})
    tariff = agreement.get("tariff") or {}
    meter["agreements"].append({
      "valid_from": agreement.get("valid_from"),
      "valid_to": agreement.get("valid_to"),
      "tariff_code": tariff.get("tariff_code"),
      "product_code": tariff.get("product_code"),
    })

  return {
    "account_status": account.get("status"),
    "consents": account.get("consents") or [],
    "meter_points": list(meter_points.values()),
  }


async def async_get_smart_meter_data_preferences(
  client: OctopusEnergyApiClient, account_id: str,
) -> SmartMeterDataPreferences | None:
  """Return Octopus's recorded reading frequency and optional analysis consent."""
  data = await _async_query(
    client, SMART_METER_DATA_PREFERENCES_QUERY, {"accountNumber": account_id}, "smart meter data preferences",
  )
  return data.get("preferences")
