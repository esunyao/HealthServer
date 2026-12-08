"""Validate visual estimates against the authorized, immutable meal baseline."""

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated

from pydantic import Field, model_validator

from ..integrations.mcp.context import CaptureContext
from .contract import ImageStage, StrictResultModel

Confidence = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]


class Estimate(StrictResultModel):
    item_id: int = Field(strict=True, ge=1)
    leftover_weight_grams: float = Field(strict=True, ge=0, allow_inf_nan=False)
    confidence: Confidence


class Portion(Estimate):
    estimated_consumed_ratio: Confidence


class Estimates(StrictResultModel):
    overall_confidence: Confidence
    no_after_meal_image_detected: bool = Field(strict=True)
    image_stages: list[ImageStage] = Field(min_length=1, max_length=10)
    item_portions: list[Estimate] = Field(max_length=100)

    @model_validator(mode="after")
    def check_evidence(self):
        after = any(i.stage == "after_meal" for i in self.image_stages)
        if (len({i.image_id for i in self.image_stages}) != len(self.image_stages)
                or len({i.item_id for i in self.item_portions}) != len(self.item_portions)
                or after == self.no_after_meal_image_detected or after != bool(self.item_portions)):
            raise ValueError("Inconsistent refinement evidence")
        return self


class RefinementResult(Estimates):
    item_portions: list[Portion] = Field(max_length=100)


def check_images(stages: list[ImageStage], context: CaptureContext) -> None:
    ids = {i.image_id for i in context.image_urls}
    if len(stages) != len(ids) or {i.image_id for i in stages} != ids:
        raise ValueError("Image stages must cover exactly the authorized images")


def refine(text: str, context: CaptureContext) -> RefinementResult:
    evidence = Estimates.model_validate_json(text)
    check_images(evidence.image_stages, context)
    weights = {i.item_id: i.serving_weight_g for i in context.existing_items}
    portions = []
    for item in evidence.item_portions:
        if item.item_id not in weights:
            raise ValueError("Unknown item in refinement")
        serving = Decimal(str(weights[item.item_id]))
        leftover = Decimal(str(item.leftover_weight_grams))
        if leftover > serving * Decimal("1.05"):
            raise ValueError("Leftover weight contradicts the serving baseline")
        bounded = min(leftover, serving)
        ratio = ((serving - bounded) / serving).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        portions.append(Portion(item_id=item.item_id, confidence=item.confidence,
                                leftover_weight_grams=float(bounded), estimated_consumed_ratio=float(ratio)))
    return RefinementResult(**evidence.model_dump(exclude={"item_portions"}), item_portions=portions)
