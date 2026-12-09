class IntelligentDevice:
  def __init__(
    self,
    id: str,
    provider: str | None,
    make: str | None,
    model: str | None,
    vehicleBatterySizeInKwh: float | None,
    chargePointPowerInKw: float | None,
    device_type: str,
    *,
    capabilities: frozenset[str] | None = None,
  ):
    self.id = id
    self.provider = provider
    self.make = make
    self.model = model
    self.vehicleBatterySizeInKwh = vehicleBatterySizeInKwh
    self.chargePointPowerInKw = chargePointPowerInKw
    self.device_type = device_type
    self.capabilities = capabilities

  def to_dict(self):
    data = {
      "id": self.id,
      "provider": self.provider,
      "make": self.make,
      "model": self.model,
      "vehicleBatterySizeInKwh": self.vehicleBatterySizeInKwh,
      "chargePointPowerInKw": self.chargePointPowerInKw,
      "device_type": self.device_type,
    }
    if self.capabilities is not None:
      data["capabilities"] = sorted(self.capabilities)
    return data
