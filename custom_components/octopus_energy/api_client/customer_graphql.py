"""Build requests for documented UK Kraken customer operations."""

from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from graphql import GraphQLSyntaxError, parse, parse_type, print_ast
from graphql.language import (
  ArgumentNode,
  DocumentNode,
  FieldNode,
  NameNode,
  OperationDefinitionNode,
  OperationType,
  SelectionSetNode,
  VariableDefinitionNode,
  VariableNode,
)


@lru_cache(maxsize=1)
def load_customer_graphql_catalog() -> dict[str, Any]:
  """Load the bundled reference snapshot. Call in an executor from Home Assistant."""
  path = Path(__file__).with_name("customer_graphql_catalog.json")
  return json.loads(path.read_text(encoding="utf-8"))


def _parse_selection(selection: str) -> SelectionSetNode:
  try:
    document = parse(selection, no_location=True)
  except GraphQLSyntaxError as error:
    raise ValueError(f"Invalid GraphQL selection. {error.message}") from error

  definition = document.definitions[0]
  if (
    len(document.definitions) != 1
    or not isinstance(definition, OperationDefinitionNode)
    or definition.operation != OperationType.QUERY
    or not selection.lstrip().startswith("{")
  ):
    raise ValueError("Supply one GraphQL field selection enclosed in braces")
  return definition.selection_set


def _variable(name: str, type_expression: str) -> VariableDefinitionNode:
  try:
    variable_type = parse_type(type_expression, no_location=True)
  except GraphQLSyntaxError as error:
    raise ValueError(f"Invalid GraphQL variable type for {name!r}. {error.message}") from error
  return VariableDefinitionNode(variable=VariableNode(name=NameNode(value=name)), type=variable_type)


def build_customer_graphql_request(
  catalog: dict[str, Any],
  account_id: str,
  kind: str,
  operation: str,
  arguments: dict[str, Any],
  selection: str | None = None,
  selection_variables: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
  """Build a GraphQL operation, defaulting a required account number to the selected account."""
  metadata = catalog["operations"].get(kind, {}).get(operation)
  if metadata is None:
    raise ValueError(f"Unknown Octopus customer {kind} {operation!r}")

  available_arguments = metadata["arguments"]
  variables = dict(arguments)
  if available_arguments.get("accountNumber", {}).get("required"):
    variables.setdefault("accountNumber", account_id)

  unexpected = sorted(set(variables) - set(available_arguments), key=str)
  if unexpected:
    raise ValueError(f"Unknown GraphQL arguments for {operation!r}. {', '.join(map(str, unexpected))}")
  missing = [name for name, details in available_arguments.items() if details["required"] and variables.get(name) is None]
  if missing:
    raise ValueError(f"Required GraphQL arguments for {operation!r}. {', '.join(missing)}")

  field_selection = None
  if metadata["selection_required"]:
    if selection is None:
      raise ValueError(f"A GraphQL field selection is required for {operation!r}")
    field_selection = _parse_selection(selection)
  elif selection is not None or selection_variables:
    raise ValueError(f"The {operation!r} result does not take a GraphQL field selection")

  variable_definitions = [_variable(name, available_arguments[name]["type"]) for name in variables]
  root_arguments = [
    ArgumentNode(name=definition.variable.name, value=definition.variable)
    for definition in variable_definitions
  ]
  for name, details in (selection_variables or {}).items():
    if not isinstance(name, str) or not re.fullmatch(r"[_A-Za-z][_0-9A-Za-z]*", name) or name in variables:
      raise ValueError(f"Invalid or duplicate GraphQL selection variable name {name!r}")
    if not isinstance(details, dict) or set(details) != {"type", "value"} or not isinstance(details["type"], str):
      raise ValueError(f"GraphQL selection variable {name!r} needs a type and value")
    variable_definitions.append(_variable(name, details["type"]))
    variables[name] = details["value"]

  root_field = FieldNode(
    name=NameNode(value=operation), arguments=tuple(root_arguments), selection_set=field_selection,
  )
  definition = OperationDefinitionNode(
    operation=OperationType(kind),
    name=NameNode(value="HomeAssistantOctopusCustomerOperation"),
    variable_definitions=tuple(variable_definitions),
    selection_set=SelectionSetNode(selections=(root_field,)),
  )
  return print_ast(DocumentNode(definitions=(definition,))), variables
