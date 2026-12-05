import assert from "node:assert/strict";
import test from "node:test";
import { lightweightPose, lightweightRoute } from "../src/lightweight-route.js";
import { createParentMessageHandler } from "../src/parent-bridge.js";

const payload = (target_ids, extra = {}) => ({
  version: "1.0", execution_authorized: false, intent_source: "local_model",
  replay_id: "test-replay", scene_id: "simple_recon_v0_1", map_version: "simple_recon_v0_1-map-1",
  catalog_id: "simple_recon_v0_1-entities-v1", target_ids, ...extra,
});

test("lightweight replay uses only catalog target positions and preserves ordered IDs", () => {
  const route = lightweightRoute(payload(["demo-area-001", "target-001"], { north_m: 500 }));
  assert.deepEqual(route.targets.map(({ id, position }) => [id, position]), [
    ["demo-area-001", { eastM: -16, northM: 33, upM: -0 }],
    ["target-001", { eastM: 15, northM: 30, upM: -0 }],
  ]);
  assert.deepEqual(route.legs.filter(l => l.phase === "approach").map(l => l.waypointId), ["demo-area-001", "target-001"]);
  const arrival = route.legs.find(l => l.phase === "visit");
  assert.deepEqual(lightweightPose(route, arrival.startMs).position, { eastM: -16, northM: 33, upM: 12 });
});

test("local visual replay ascends vertically, moves smoothly, returns and stops", () => {
  const route = lightweightRoute(payload(["target-001"]));
  assert.deepEqual(lightweightPose(route, 1050).position, { eastM: 0, northM: 0, upM: 6 });
  const moving = route.legs.find(l => l.phase === "approach");
  assert.deepEqual(lightweightPose(route, (moving.startMs + moving.endMs) / 2).position, {
    eastM: 7.5, northM: 15, upM: 12,
  });
  assert.equal(lightweightPose(route, route.durationMs).phase, "finished");
  assert.deepEqual(lightweightPose(route, route.durationMs + 1000).position, { eastM: 0, northM: 0, upM: 0 });
});

test("empty, reference, unknown, duplicate, conflicting and mismatched bindings fail closed", () => {
  for (const ids of [[], ["building-001"], ["not-in-catalog"], ["target-001", "target-001"],
    ["demo-sector-001", "demo-sector-002"], ["target-001", "building-001"], [13]]) {
    assert.equal(lightweightRoute(payload(ids)), null);
  }
  for (const invalid of [{ scene_id: "city" }, { map_version: "other" }, { catalog_id: "other" },
    { version: "2.0" }, { execution_authorized: true }, { execution_authorized: undefined },
    { intent_source: "none" }, { replay_id: "" }]) {
    assert.equal(lightweightRoute(payload(["target-001"], invalid)), null);
  }
  assert.equal(lightweightRoute(payload(["demo-area-001"], { intent_source: "rules" })).source, "rules");
});

test("dedicated bridge accepts only its authorized parent and rejects LIVE, demo and SITL messages", () => {
  const source = {}, origin = "http://127.0.0.1:5178", accepted = [];
  const post = createParentMessageHandler({
    parentWindow: source, selfWindow: {}, expectedOrigin: origin, allowedOrigins: new Set([origin]),
    onLightweightSimulation: value => (accepted.push(value), true), onError: assert.fail,
  });
  const message = { type: "uav-swarm/lightweight-simulation", payload: payload(["target-001"]) };
  assert.equal(post({ origin, source: {}, data: message }), false);
  assert.equal(post({ origin: "http://localhost:5178", source, data: message }), false);
  for (const type of ["vehicle-snapshot", "use-demo", "use-live", "plan-preview", "select-vehicle"]) {
    assert.equal(post({ origin, source, data: { type: "uav-swarm/" + type } }), false);
  }
  assert.equal(post({ origin, source, data: message }), true);
  assert.equal(post({ origin, source, data: { ...message, payload: null } }), true);
  assert.deepEqual(accepted, [message.payload, null]);
});
