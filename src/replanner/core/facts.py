from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field


class Breakdown(BaseModel):
    kind: Literal["breakdown"] = "breakdown"
    station: str
    from_day: int
    days: float = Field(ge=0, le=30)
    loss_share: float = Field(gt=0, le=1)
    firm: bool = True


class BomChange(BaseModel):
    kind: Literal["bom_change"] = "bom_change"
    product: str
    remove_material: str
    add_material: str
    qty_per_unit: float = Field(gt=0, le=100)
    effective_day: int


class SupplierDelay(BaseModel):
    kind: Literal["supplier_delay"] = "supplier_delay"
    supplier: str
    arrival_from: int
    arrival_to: int | None = None
    delay_days: int = Field(ge=1, le=30)


class QualityHold(BaseModel):
    kind: Literal["quality_hold"] = "quality_hold"
    material: str
    qty: int = Field(gt=0)
    day: int


class YieldDrop(BaseModel):
    kind: Literal["yield_drop"] = "yield_drop"
    station: str
    product: str | None = None
    scrap: float = Field(gt=0, lt=1)
    from_day: int
    to_day: int


class OrderNote(BaseModel):
    kind: Literal["order_note"] = "order_note"
    order_id: str
    change: Literal["new_rush", "quantity", "due_date", "cancelled", "other"]
    qty: int | None = None
    due_day: int | None = None


Fact = Annotated[
    Union[Breakdown, BomChange, SupplierDelay, QualityHold, YieldDrop, OrderNote],
    Field(discriminator="kind"),
]


class HeardFact(BaseModel):
    fact: Fact
    heard_day: int
    message_id: str = ""
    status: Literal["active", "check", "needs_review", "rejected"] = "active"

    @property
    def used(self) -> bool:
        return self.status in ("active", "check")
