"""Advance an offline plan through the Runtime's in-process dry_run lifecycle."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from uav_runtime.agent.lifecycle import PlanApproval, PlanExecutionController
from uav_runtime.agent.planner import MissionPlan, MissionPlanStep


class StepReceipts:
    def append(self, event):
        if event["type"] in (
            "agent_plan_step_started", "agent_plan_step_succeeded", "agent_plan_step_failed"
        ):
            print(json.dumps({
                "type": "outcome",
                "step_id": event["step_id"],
                "status": event["status"],
                "reason_code": event["reason"],
            }))


def main():
    request = json.load(sys.stdin)
    source = request["plan"]
    plan = MissionPlan(
        plan_id=source["plan_id"],
        intent_id=source["intent_id"],
        mission_type=source["mission_type"],
        steps=[MissionPlanStep(**step) for step in source["steps"]],
        status="draft",
        explanation="Offline candidate dry run",
        created_at="",
    )
    controller = PlanExecutionController(audit=StepReceipts())
    controller.load_plan(plan)
    controller.approve_plan(plan, PlanApproval.create(
        plan_id=plan.plan_id, operator_id=request["operator_id"], decision="approve"
    ))
    result = controller.start_execution(plan, mode="dry_run")
    print(json.dumps({
        "type": "result",
        "result": result["result"],
        "reason_code": result["failure_reason"],
    }))


if __name__ == "__main__":
    main()
