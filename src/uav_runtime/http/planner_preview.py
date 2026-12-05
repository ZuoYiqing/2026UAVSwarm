"""Versioned, non-authorizing HTTP envelope for planner previews."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, get_args
from uuid import uuid4

from uav_runtime.agent.planner import MissionIntent, PLAN_BLOCKED, PlanResult, TemplateAgentPlanner

if TYPE_CHECKING:
    from uav_runtime.http.intent_resolution import PreviewIntentResolution
    from uav_runtime.http.local_model_preview import LocalPreviewModel, ModelSelection


IntentSource = Literal["explicit", "rules", "local_model", "none"]
PlanSource = Literal["template", "algorithm", "none"]
FallbackReason = Literal["model_unavailable", "model_invalid_output", "model_abstained", "model_low_confidence"]

PLAN_PREVIEW_CONTRACT_VERSION = "1.0"


@dataclass(frozen=True, slots=True)
class PlanPreviewProvenance:
    """Supplied by the producer that actually ran, never by the HTTP caller."""

    intent_source: IntentSource
    plan_source: PlanSource
    fallback_reason: FallbackReason | None = None

    def __post_init__(self) -> None:
        if self.intent_source not in ("explicit", "rules", "local_model", "none"):
            raise ValueError("invalid_preview_intent_source")
        if self.plan_source not in ("template", "algorithm", "none"):
            raise ValueError("invalid_preview_plan_source")
        if self.intent_source == "none" and self.plan_source != "none":
            raise ValueError("preview_plan_requires_resolved_intent")
        if self.fallback_reason is not None:
            if self.fallback_reason not in get_args(FallbackReason):
                raise ValueError("invalid_preview_fallback_reason")
            if self.intent_source not in ("rules", "none"):
                raise ValueError("invalid_preview_fallback_intent_source")

    @classmethod
    def after_model_fallback(
        cls,
        *,
        intent_source: Literal["rules", "none"],
        plan_source: PlanSource,
        reason: FallbackReason,
    ) -> PlanPreviewProvenance:
        """For an actual downgrade, require its cause even if no plan results."""
        if reason is None:
            raise ValueError("preview_fallback_reason_required")
        return cls(intent_source=intent_source, plan_source=plan_source, fallback_reason=reason)


def serialize_plan_preview(result: PlanResult, provenance: PlanPreviewProvenance) -> dict[str, Any]:
    if (result.plan is None) != (provenance.plan_source == "none"):
        raise ValueError("preview_plan_source_mismatch")
    return {
        **result.to_dict(),
        "contract_version": PLAN_PREVIEW_CONTRACT_VERSION,
        "intent_source": provenance.intent_source,
        "plan_source": provenance.plan_source,
        "fallback_reason": provenance.fallback_reason,
        "execution_authorized": False,
    }


@dataclass(frozen=True, slots=True)
class PreparedPlanPreview:
    body: dict[str, Any]
    mission_type: str | None
    selection: ModelSelection | None

    def response(self) -> dict[str, Any]:
        # Diagnostics never enter a persisted plan body or event.
        if self.selection is not None and self.selection.attempts:
            return {**self.body, "model_diagnostics": self.selection.diagnostics()}
        return self.body


class _DiscardPreviewAudit:
    def append(self, _event: dict[str, Any]) -> None:
        pass


def _stateless_template_planner() -> TemplateAgentPlanner:
    # The live route supplies its normal planner factory explicitly.
    return TemplateAgentPlanner(audit=_DiscardPreviewAudit())


def prepare_plan_preview(
    objective: str,
    *,
    mission_type: str = "",
    source: str = "ground_station",
    profile: str = "standard",
    dry_run: bool = True,
    resolution: PreviewIntentResolution | None = None,
    preview_model: LocalPreviewModel | None = None,
    planner_factory: Callable[[], TemplateAgentPlanner] = _stateless_template_planner,
) -> PreparedPlanPreview:
    """Make one preview without a vehicle registry, state store, or action adapter."""
    selection = preview_model.select(objective, resolution) if preview_model and resolution else None
    model_resolution = selection.resolution if selection else None
    if model_resolution is not None:
        resolution = model_resolution
    resolved_type = resolution.mission_type if resolution is not None else mission_type
    if resolution is not None and not resolution.supports_template_outline():
        planned = PlanResult(
            result=PLAN_BLOCKED,
            failure_reason=("intent_not_representable_by_template" if resolution.status == "resolved"
                            else "unsupported_mission_type"),
            plan=None,
            validation_summary={"step_count": 0, "blocked_steps": 0},
            policy_summary={"checked_steps": 0, "denied_steps": 0, "require_confirm_steps": 0},
        )
    else:
        intent = MissionIntent(
            intent_id=f"intent-http-{uuid4().hex[:10]}",
            mission_type=resolved_type or "",
            source=source,
            objective=objective,
            constraints=resolution.bindings() if resolution is not None else {},
            requested_profile=profile,
            dry_run=True if resolution is not None else dry_run,
        )
        planned = planner_factory().plan(intent)
    result = serialize_plan_preview(planned, PlanPreviewProvenance(
        intent_source=("local_model" if model_resolution is not None
                       else resolution.intent_source if resolution is not None else "explicit"),
        plan_source="template" if planned.plan is not None else "none",
        fallback_reason=selection.fallback_reason if selection is not None else None,
    ))
    if resolution is not None:
        semantic = resolution.to_dict()
        result["intent_resolution"] = semantic
        if result["plan"] is not None:
            result["plan"]["preview_binding"] = {
                "steps_are_outline": True, "catalog": semantic["catalog"], "bindings": semantic["bindings"],
            }
            result["plan"]["explanation"] += " The steps are a template outline, not a target-specific route."
    return PreparedPlanPreview(result, resolved_type, selection)
