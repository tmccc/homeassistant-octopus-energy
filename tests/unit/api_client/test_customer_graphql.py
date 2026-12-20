"""Tests for the documented GraphQL request builder."""

from graphql import parse
from graphql.language import OperationType
import pytest

from custom_components.octopus_energy.api_client.customer_graphql import (
  build_customer_graphql_request,
  load_customer_graphql_catalog,
)


CATALOG = {
  "operations": {
    "query": {
      "account": {
        "selection_required": True,
        "arguments": {"accountNumber": {"type": "String!", "required": True}},
      },
      "scalar": {"selection_required": False, "arguments": {}},
    },
    "mutation": {
      "updateFixture": {
        "selection_required": True,
        "arguments": {
          "input": {"type": "FixtureInput!", "required": True},
          "optional": {"type": "[ID!]", "required": False},
        },
      },
    },
  },
}


def test_account_and_nested_selection_variables():
  query, variables = build_customer_graphql_request(
    CATALOG, "A-TEST", "query", "account", {},
    "{ firstBills: bills(first: $limit) { ... on BillConnectionType { nodes { id } } } }",
    {"limit": {"type": "Int!", "value": 3}},
  )
  operation, = parse(query).definitions

  assert variables == {"accountNumber": "A-TEST", "limit": 3}
  assert operation.operation == OperationType.QUERY
  assert [definition.variable.name.value for definition in operation.variable_definitions] == ["accountNumber", "limit"]
  account, = operation.selection_set.selections
  assert account.name.value == "account"
  assert [argument.name.value for argument in account.arguments] == ["accountNumber"]
  assert account.selection_set.selections[0].alias.value == "firstBills"


@pytest.mark.parametrize(("kind", "name"), [("query", "octoplusRewards"), ("mutation", "joinOctoplusCampaign")])
@pytest.mark.parametrize("arguments", [{}, {"accountNumber": None}, {"accountNumber": "A-EXPLICIT"}])
def test_catalog_operations_leave_optional_account_number_in_the_callers_control(kind, name, arguments):
  catalog = load_customer_graphql_catalog()
  argument_schema = catalog["operations"][kind][name]["arguments"]
  assert argument_schema["accountNumber"] == {"type": "String", "required": False}
  arguments = {**{key: "fixture" for key, detail in argument_schema.items() if detail["required"]}, **arguments}
  query, variables = build_customer_graphql_request(catalog, "A-SELECTED", kind, name, arguments, "{ __typename }")
  operation, = parse(query).definitions
  field, = operation.selection_set.selections

  assert variables == arguments
  assert [definition.variable.name.value for definition in (operation.variable_definitions or ())] == list(arguments)
  assert [argument.name.value for argument in (field.arguments or ())] == list(arguments)


def test_required_account_number_uses_explicit_value_and_rejects_explicit_null():
  _, variables = build_customer_graphql_request(
    CATALOG, "A-SELECTED", "query", "account", {"accountNumber": "A-EXPLICIT"}, "{ number }",
  )
  assert variables == {"accountNumber": "A-EXPLICIT"}
  with pytest.raises(ValueError, match="Required GraphQL arguments.*accountNumber"):
    build_customer_graphql_request(CATALOG, "A-SELECTED", "query", "account", {"accountNumber": None}, "{ number }")


def test_mutation_uses_structured_inputs_and_omits_unsupplied_arguments():
  inputs = {"secret": "fixture string containing } mutation {"}
  query, variables = build_customer_graphql_request(
    CATALOG, "A-TEST", "mutation", "updateFixture", {"input": inputs}, "{ success }",
  )
  operation, = parse(query).definitions

  assert operation.operation == OperationType.MUTATION
  assert query.count("updateFixture") == 1
  assert "optional" not in query
  assert inputs["secret"] not in query
  assert variables == {"input": inputs}


@pytest.mark.parametrize("selection", [
  "query { status }",
  "mutation { change }",
  "{ status } mutation { change }",
  "{ status } fragment Other on AccountType { id }",
  "{ status } extra",
])
def test_selection_cannot_inject_another_operation(selection):
  with pytest.raises(ValueError, match="GraphQL selection|GraphQL field selection"):
    build_customer_graphql_request(CATALOG, "A-TEST", "query", "account", {}, selection)


@pytest.mark.parametrize("selection_variables", [
  {"accountNumber": {"type": "String!", "value": "unexpected"}},
  {"bad)": {"type": "String!", "value": True}},
  {"flag": {"type": "Boolean!) { rootField }", "value": True}},
  {"flag": {"type": "Boolean!"}},
])
def test_invalid_selection_variables_are_rejected(selection_variables):
  with pytest.raises(ValueError, match="GraphQL selection variable|GraphQL variable type"):
    build_customer_graphql_request(
      CATALOG, "A-TEST", "query", "account", {}, "{ status }", selection_variables,
    )


def test_required_and_unknown_arguments_and_operation_types():
  with pytest.raises(ValueError, match="Required GraphQL arguments.*input"):
    build_customer_graphql_request(CATALOG, "A-TEST", "mutation", "updateFixture", {}, "{ success }")
  with pytest.raises(ValueError, match="Unknown GraphQL arguments.*unexpected"):
    build_customer_graphql_request(CATALOG, "A-TEST", "query", "account", {"unexpected": True}, "{ status }")
  with pytest.raises(ValueError, match="Unknown Octopus customer query"):
    build_customer_graphql_request(CATALOG, "A-TEST", "query", "updateFixture", {})


def test_scalar_and_object_selections():
  query, variables = build_customer_graphql_request(CATALOG, "A-TEST", "query", "scalar", {})
  operation, = parse(query).definitions
  assert operation.selection_set.selections[0].selection_set is None
  assert not variables
  with pytest.raises(ValueError, match="does not take"):
    build_customer_graphql_request(CATALOG, "A-TEST", "query", "scalar", {}, "{ status }")
  with pytest.raises(ValueError, match="selection is required"):
    build_customer_graphql_request(CATALOG, "A-TEST", "query", "account", {})


def test_snapshot_exposes_customer_query_and_mutation_with_typed_arguments():
  catalog = load_customer_graphql_catalog()
  operations = catalog["operations"]
  assert operations["query"]["account"]["arguments"]["accountNumber"] == {"type": "String!", "required": True}
  for kind, entries in operations.items():
    assert entries
    for name, operation in entries.items():
      arguments = {argument: "fixture" for argument in operation["arguments"]}
      selection = "{ __typename }" if operation["selection_required"] else None
      document, _ = build_customer_graphql_request(catalog, "A-TEST", kind, name, arguments, selection)
      definition, = parse(document).definitions
      assert definition.operation.value == kind
      assert definition.selection_set.selections[0].name.value == name


@pytest.mark.parametrize(("kind", "name", "arguments"), [
  ("query", "inkMessage", {"trackingCode": "fixture"}),
  ("query", "inkMessage", {"messageRelayId": "fixture"}),
  ("mutation", "createOnSiteJobsAppointment", {
    "appointmentBookingSessionId": "fixture", "slotId": "slot", "comments": "doorbell",
  }),
  ("mutation", "createOnSiteJobsAppointmentWithDate", {
    "appointmentBookingSessionId": "fixture", "preferredDate": "2027-01-08",
  }),
  ("mutation", "createOnSiteJobsAppointmentWithDate", {
    "requestId": "fixture", "appointmentBookingDetails": {}, "preferredDate": "2027-01-08",
  }),
])
def test_customer_message_and_appointment_arguments(kind, name, arguments):
  document, variables = build_customer_graphql_request(
    load_customer_graphql_catalog(), "A-TEST", kind, name, arguments, "{ __typename }",
  )
  operation, = parse(document).definitions
  field, = operation.selection_set.selections
  assert field.name.value == name
  assert {arg.name.value for arg in field.arguments} == arguments.keys()
  assert variables == arguments


def test_configure_export_requires_explicit_meter_input():
  catalog = load_customer_graphql_catalog()
  arguments = {"input": {"deviceId": "fixture-device", "exportMpan": "fixture-mpan"}}
  document, variables = build_customer_graphql_request(
    catalog, "A-TEST", "mutation", "configureExport", arguments, "{ requestReference }",
  )
  assert "$input: ConfigureExportInput!" in document
  assert variables == arguments
  with pytest.raises(ValueError, match="Required GraphQL arguments.*input"):
    build_customer_graphql_request(catalog, "A-TEST", "mutation", "configureExport", {}, "{ requestReference }")
