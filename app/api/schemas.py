"""Pydantic request/response schemas with strict Decimal scale validation."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
import uuid

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.db.models import (
    Buyer,
    BuyerType,
    FlowerType,
    FreshnessRisk,
    HarvestLot,
    ObservedCondition,
    Order,
    OrderStatus,
    RecoveryProposal,
    RecoveryProposalStatus,
    StorageCondition,
    TriggerReason,
    VisionClarity,
)

_KG_QUANTUM = Decimal("0.001")
_INR_QUANTUM = Decimal("0.01")


def _parse_strict_decimal(v: Any) -> Decimal:
    if isinstance(v, bool) or v is None:
        raise ValueError("Boolean or null is not a valid decimal number")
    if isinstance(v, Decimal):
        dec = v
    elif isinstance(v, (int, float, str)):
        try:
            dec = Decimal(str(v))
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal value: {v!r}") from exc
    else:
        raise ValueError(f"Unsupported decimal type: {type(v).__name__}")
    if not dec.is_finite():
        raise ValueError("Decimal value must be finite")
    return dec


def _check_kg_scale(dec: Decimal) -> Decimal:
    q = dec.quantize(_KG_QUANTUM)
    if q != dec:
        raise ValueError("Weight value exceeds 3 decimal places (0.001 kg precision)")
    return q


def _check_inr_scale(dec: Decimal) -> Decimal:
    q = dec.quantize(_INR_QUANTUM)
    if q != dec:
        raise ValueError("Currency value exceeds 2 decimal places (0.01 INR precision)")
    return q


KgDecimal = Annotated[
    Decimal,
    BeforeValidator(_parse_strict_decimal),
    AfterValidator(_check_kg_scale),
]
InrDecimal = Annotated[
    Decimal,
    BeforeValidator(_parse_strict_decimal),
    AfterValidator(_check_inr_scale),
]


class HarvestCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: uuid.UUID
    flower_type: FlowerType
    total_kg: KgDecimal = Field(gt=Decimal("0"))
    storage_condition: StorageCondition = StorageCondition.AMBIENT
    harvested_at: datetime | None = None
    district: str | None = Field(default=None, max_length=128)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    min_acceptable_price_per_kg: InrDecimal = Field(
        default=Decimal("0.00"), ge=Decimal("0")
    )
    fallback_net_per_kg: InrDecimal = Field(default=Decimal("0.00"), ge=Decimal("0"))


class BuyerHarvestLotResponse(BaseModel):
    """Buyer-facing harvest lot representation that omits private farmer pricing."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    client_request_id: uuid.UUID
    flower_type: FlowerType
    total_kg: Decimal
    available_kg: Decimal
    reserved_kg: Decimal
    confirmed_sold_kg: Decimal
    pending_external_offer_kg: Decimal
    harvested_at: datetime
    storage_condition: StorageCondition
    district: str | None
    lat: float | None
    lng: float | None
    version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_lot(cls, lot: HarvestLot) -> BuyerHarvestLotResponse:
        return cls(
            id=lot.id,
            workspace_id=lot.workspace_id,
            client_request_id=lot.client_request_id,
            flower_type=FlowerType(lot.flower_type),
            total_kg=lot.total_kg,
            available_kg=lot.available_kg,
            reserved_kg=lot.reserved_kg,
            confirmed_sold_kg=lot.confirmed_sold_kg,
            pending_external_offer_kg=lot.pending_external_offer_kg,
            harvested_at=lot.harvested_at,
            storage_condition=StorageCondition(lot.storage_condition),
            district=lot.district,
            lat=lot.lat,
            lng=lot.lng,
            version=lot.version,
            created_at=lot.created_at,
            updated_at=lot.updated_at,
        )


class HarvestLotResponse(BuyerHarvestLotResponse):
    """Farmer-facing harvest lot representation including private pricing and inspection fields."""

    min_acceptable_price_per_kg: Decimal
    fallback_net_per_kg: Decimal
    vision_gate1_is_flower: bool | None = None
    vision_gate2_clarity: VisionClarity | None = None
    observed_condition: ObservedCondition | None = None
    visual_notes_en: str | None = None
    visual_notes_bn: str | None = None
    weather_temp_c: float | None = None
    weather_humidity_pct: float | None = None
    weather_rain_mm: float | None = None
    freshness_risk: FreshnessRisk | None = None
    risk_assumptions_json: dict[str, Any] | list[Any] | None = None

    @classmethod
    def from_orm_lot(cls, lot: HarvestLot) -> HarvestLotResponse:
        return cls(
            id=lot.id,
            workspace_id=lot.workspace_id,
            client_request_id=lot.client_request_id,
            flower_type=FlowerType(lot.flower_type),
            total_kg=lot.total_kg,
            available_kg=lot.available_kg,
            reserved_kg=lot.reserved_kg,
            confirmed_sold_kg=lot.confirmed_sold_kg,
            pending_external_offer_kg=lot.pending_external_offer_kg,
            harvested_at=lot.harvested_at,
            storage_condition=StorageCondition(lot.storage_condition),
            district=lot.district,
            lat=lot.lat,
            lng=lot.lng,
            min_acceptable_price_per_kg=lot.min_acceptable_price_per_kg,
            fallback_net_per_kg=lot.fallback_net_per_kg,
            vision_gate1_is_flower=lot.vision_gate1_is_flower,
            vision_gate2_clarity=(
                VisionClarity(lot.vision_gate2_clarity)
                if lot.vision_gate2_clarity is not None
                else None
            ),
            observed_condition=(
                ObservedCondition(lot.observed_condition)
                if lot.observed_condition is not None
                else None
            ),
            visual_notes_en=lot.visual_notes_en,
            visual_notes_bn=lot.visual_notes_bn,
            weather_temp_c=lot.weather_temp_c,
            weather_humidity_pct=lot.weather_humidity_pct,
            weather_rain_mm=lot.weather_rain_mm,
            freshness_risk=(
                FreshnessRisk(lot.freshness_risk)
                if lot.freshness_risk is not None
                else None
            ),
            risk_assumptions_json=lot.risk_assumptions_json,
            version=lot.version,
            created_at=lot.created_at,
            updated_at=lot.updated_at,
        )


class HarvestInspectionResponse(BaseModel):
    """Response contract for `POST /api/harvests/{lot_id}/inspect` (BR02 Vision + BR03 Risk)."""

    harvest_lot: HarvestLotResponse
    vision_gate1_is_flower: bool | None
    vision_gate2_clarity: VisionClarity
    observed_condition: ObservedCondition
    detected_flower_type: FlowerType | None
    flower_name_bn: str
    lot_flower_mismatch: bool
    visual_notes_en: str
    visual_notes_bn: str
    abstained: bool
    abstention_reason: str | None = None
    visual_cues: list[str] = Field(default_factory=list)
    provider_model: str
    provider_latency_ms: float
    freshness_risk: FreshnessRisk
    weather_temp_c: float | None = None
    weather_humidity_pct: float | None = None
    weather_rain_mm: float | None = None
    risk_summary_en: str
    risk_summary_bn: str
    risk_assumptions: dict[str, Any]


class BuyerCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    buyer_type: BuyerType
    phone: str | None = Field(default=None, max_length=32)
    flower_type: FlowerType
    price_per_kg: InrDecimal = Field(ge=Decimal("0"))
    variable_cost_per_kg: InrDecimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    fixed_trip_cost: InrDecimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    distance_km: float | None = Field(default=None, ge=0.0)
    max_capacity_kg: KgDecimal = Field(gt=Decimal("0"))
    remaining_capacity_kg: KgDecimal | None = Field(default=None, ge=Decimal("0"))
    deadline_at: datetime
    expires_at: datetime
    auto_match_authorized: bool = False
    is_active: bool = True


class BuyerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    price_per_kg: InrDecimal | None = Field(default=None, ge=Decimal("0"))
    variable_cost_per_kg: InrDecimal | None = Field(default=None, ge=Decimal("0"))
    fixed_trip_cost: InrDecimal | None = Field(default=None, ge=Decimal("0"))
    remaining_capacity_kg: KgDecimal | None = Field(default=None, ge=Decimal("0"))
    deadline_at: datetime | None = None
    expires_at: datetime | None = None
    auto_match_authorized: bool | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _reject_explicit_nulls(self) -> BuyerUpdateRequest:
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"Field '{field_name}' cannot be null")
        return self


class BuyerResponse(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    buyer_type: BuyerType
    is_synthetic_demo: bool
    phone: str | None
    flower_type: FlowerType
    price_per_kg: Decimal
    variable_cost_per_kg: Decimal
    fixed_trip_cost: Decimal
    distance_km: float | None
    max_capacity_kg: Decimal
    remaining_capacity_kg: Decimal
    deadline_at: datetime
    expires_at: datetime
    auto_match_authorized: bool
    is_active: bool
    version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_buyer(cls, buyer: Buyer) -> BuyerResponse:
        return cls(
            id=buyer.id,
            workspace_id=buyer.workspace_id,
            name=buyer.name,
            buyer_type=BuyerType(buyer.buyer_type),
            is_synthetic_demo=buyer.is_synthetic_demo,
            phone=buyer.phone,
            flower_type=FlowerType(buyer.flower_type),
            price_per_kg=buyer.price_per_kg,
            variable_cost_per_kg=buyer.variable_cost_per_kg,
            fixed_trip_cost=buyer.fixed_trip_cost,
            distance_km=buyer.distance_km,
            max_capacity_kg=buyer.max_capacity_kg,
            remaining_capacity_kg=buyer.remaining_capacity_kg,
            deadline_at=buyer.deadline_at,
            expires_at=buyer.expires_at,
            auto_match_authorized=buyer.auto_match_authorized,
            is_active=buyer.is_active,
            version=buyer.version,
            created_at=buyer.created_at,
            updated_at=buyer.updated_at,
        )


class OrderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    harvest_lot_id: uuid.UUID
    buyer_id: uuid.UUID
    quantity_kg: KgDecimal = Field(gt=Decimal("0"))
    expected_lot_version: int | None = Field(default=None, ge=1)
    expected_buyer_version: int | None = Field(default=None, ge=1)


class OrderResponse(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    harvest_lot_id: uuid.UUID
    buyer_id: uuid.UUID
    quantity_kg: Decimal
    unit_price: Decimal
    fixed_trip_cost: Decimal
    variable_cost_per_kg: Decimal
    expected_net_inr: Decimal
    status: OrderStatus
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_order(cls, order: Order) -> OrderResponse:
        return cls(
            id=order.id,
            workspace_id=order.workspace_id,
            harvest_lot_id=order.harvest_lot_id,
            buyer_id=order.buyer_id,
            quantity_kg=order.quantity_kg,
            unit_price=order.unit_price,
            fixed_trip_cost=order.fixed_trip_cost,
            variable_cost_per_kg=order.variable_cost_per_kg,
            expected_net_inr=order.expected_net_inr,
            status=OrderStatus(order.status),
            expires_at=order.expires_at,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )


class RecoveryProposalResponse(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    harvest_lot_id: uuid.UUID
    trigger_reason: TriggerReason
    unallocated_kg: Decimal
    status: RecoveryProposalStatus | Literal["expired"]
    allocations_json: list[dict[str, Any]]
    total_net_inr: Decimal
    fallback_remaining_kg: Decimal
    fallback_net_inr: Decimal
    confirmed_revenue_inr: Decimal
    projected_standing_net_inr: Decimal
    unconfirmed_external_offer_net_inr: Decimal
    explanation_en: str | None
    explanation_bn: str | None
    explanation_hi: str | None
    expires_at: datetime
    created_at: datetime
    trace: dict[str, Any] | None = None

    @classmethod
    def from_orm_proposal(
        cls,
        proposal: RecoveryProposal,
        *,
        trace: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> RecoveryProposalResponse:
        from app.optimizer.explain import (
            extract_proposal_metrics,
            resolve_effective_proposal_status,
            resolve_proposal_explanations,
        )

        # Resolve effective status ONCE per response so status, revenue fields,
        # and trilingual explanations can never diverge at expiry boundaries.
        eff_status = resolve_effective_proposal_status(proposal, now=now)
        metrics = extract_proposal_metrics(proposal)
        explanations = resolve_proposal_explanations(
            proposal, effective_status=eff_status
        )

        if eff_status == "approved_executed":
            confirmed = metrics.standing_net_inr
            projected_standing = Decimal("0.00")
            external_pending = metrics.external_net_inr
        elif eff_status == "awaiting_farmer_approval":
            confirmed = Decimal("0.00")
            projected_standing = metrics.standing_net_inr
            external_pending = metrics.external_net_inr
        else:
            # Rejected, stale, expired, or infeasible proposals carry zero confirmed,
            # projected, or active external pending revenue.
            confirmed = Decimal("0.00")
            projected_standing = Decimal("0.00")
            external_pending = Decimal("0.00")

        api_status: RecoveryProposalStatus | Literal["expired"] = (
            "expired" if eff_status == "expired" else RecoveryProposalStatus(eff_status)
        )

        return cls(
            id=proposal.id,
            workspace_id=proposal.workspace_id,
            harvest_lot_id=proposal.harvest_lot_id,
            trigger_reason=TriggerReason(proposal.trigger_reason),
            unallocated_kg=proposal.unallocated_kg,
            status=api_status,
            allocations_json=proposal.allocations_json,
            total_net_inr=proposal.total_net_inr,
            fallback_remaining_kg=proposal.fallback_remaining_kg,
            fallback_net_inr=proposal.fallback_net_inr,
            confirmed_revenue_inr=confirmed,
            projected_standing_net_inr=projected_standing,
            unconfirmed_external_offer_net_inr=external_pending,
            explanation_en=explanations.explanation_en,
            explanation_bn=explanations.explanation_bn,
            explanation_hi=explanations.explanation_hi,
            expires_at=proposal.expires_at,
            created_at=proposal.created_at,
            trace=trace,
        )


class OrderCancelResponse(BaseModel):
    order: OrderResponse
    harvest_lot: HarvestLotResponse | BuyerHarvestLotResponse
    recovery_proposal_id: uuid.UUID
    recovery_proposal: RecoveryProposalResponse | None = None


class ProposeRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trigger_reason: Literal["manual_recheck", "surplus_risk"] = "manual_recheck"
    include_external_contacts: bool = True


class ApproveRecoveryResponse(BaseModel):
    proposal: RecoveryProposalResponse
    harvest_lot: HarvestLotResponse
    orders: list[OrderResponse]
    confirmed_revenue_inr: Decimal
    pending_external_offer_net_inr: Decimal


class HarvestVoiceDraftSchema(BaseModel):
    """Editable harvest creation draft extracted from farmer voice input."""

    flower_type: FlowerType | None = None
    total_kg: Decimal | None = None
    storage_condition: StorageCondition | None = None
    district: str | None = None
    min_acceptable_price_per_kg: Decimal | None = None
    fallback_net_per_kg: Decimal | None = None


class VoiceConfirmationAudioSchema(BaseModel):
    """Spoken Bengali TTS confirmation returned alongside text confirmation."""

    mime_type: str
    container: Literal["mp3", "wav"]
    audio_base64: str
    byte_length: int
    provider_name: str
    provider_model: str
    voice: str
    latency_ms: float


class VoiceSTTExtractResponse(BaseModel):
    """Response contract for `POST /api/voice/stt-extract` (BR01 draft-only intake)."""

    transcript: str
    detected_language: Literal["bn", "hi", "en", "mixed"]
    stt_provider: str
    stt_model: str
    stt_detected_language_code: str | None = None
    fallback_used: bool
    fallback_reason: str | None = None
    fallback_adopted: bool | None = None
    extraction_model: str
    audio_container: str
    audio_duration_seconds: float | None = None
    audio_byte_length: int
    container_mismatch_corrected: bool
    draft: HarvestVoiceDraftSchema
    quantity_unit_mentioned: bool
    missing_required_fields: list[str] = Field(default_factory=list)
    optional_recommended_fields: list[str] = Field(default_factory=list)
    ambiguity_flags: list[str] = Field(default_factory=list)
    ready_for_confirmation: bool
    confirmation_text_bn: str
    confirmation_text_en: str
    tts_status: Literal["ok", "unavailable", "skipped"]
    confirmation_audio: VoiceConfirmationAudioSchema | None = None
    stt_latency_ms: float
    fallback_stt_latency_ms: float | None = None
    extraction_latency_ms: float
    total_latency_ms: float
    requires_farmer_confirmation: Literal[True] = True
    persisted: Literal[False] = False


class VoiceTTSRequest(BaseModel):
    """Request contract for `POST /api/voice/tts` (BR12 Bengali/Hindi audio with text fallback)."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: uuid.UUID | None = None
    text: str | None = Field(default=None, max_length=2000)
    language: Literal["bn-IN", "hi-IN"] = "bn-IN"
    container: Literal["mp3", "wav"] = "mp3"

    @model_validator(mode="after")
    def _validate_exclusive_source(self) -> VoiceTTSRequest:
        cleaned = self.text.strip() if self.text is not None else None
        if self.text is not None and not cleaned:
            raise ValueError("text must be non-empty when provided.")
        self.text = cleaned
        if self.proposal_id is not None and self.text is not None:
            raise ValueError("Provide either `proposal_id` or `text`, not both.")
        if self.proposal_id is None and self.text is None:
            raise ValueError("Provide either `proposal_id` or non-empty `text`.")
        return self


class VoiceTTSResponse(BaseModel):
    """Response contract for `POST /api/voice/tts` with guaranteed text fallback."""

    proposal_id: uuid.UUID | None = None
    proposal_status: RecoveryProposalStatus | Literal["expired"] | None = None
    language: Literal["bn-IN", "hi-IN"]
    text: str
    spoken_text: str
    tts_status: Literal["ok", "unavailable"]
    fallback_to_text: bool
    fallback_reason: str | None = None
    audio: VoiceConfirmationAudioSchema | None = None
