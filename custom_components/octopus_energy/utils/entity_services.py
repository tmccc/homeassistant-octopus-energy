"""Route platform actions to the entities that implement them."""

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.service import remove_entity_service_fields


def async_entity_method(method_name: str):
  async def invoke(entity: Entity, call: ServiceCall):
    method = getattr(entity, method_name, None)
    if method is not None:
      return await method(**remove_entity_service_fields(call))

    targets = call.data.get(ATTR_ENTITY_ID) or []
    if isinstance(targets, str):
      targets = [targets]
    if entity.entity_id in targets:
      raise ServiceValidationError(f"{entity.entity_id} does not support {call.domain}.{call.service}")

  return invoke
