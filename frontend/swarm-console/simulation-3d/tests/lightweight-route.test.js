import assert from "node:assert/strict";
import test from "node:test";
import { applyLightweightPose, lightweightPose, lightweightRoute } from "../src/lightweight-route.js";
import { createParentMessageHandler } from "../src/parent-bridge.js";
import { DemoVehicleFeed } from "../src/demo-vehicle-feed.js";
import { RECON_SCENE } from "../src/scene-alignment.js";
import { hasUsableLiveSnapshot } from "../src/vehicle-snapshot-state.js";
import { publicSnapshot } from "./fixtures/public-snapshot.js";

const payload = (target_ids, extra = {}) => ({
  version: "1.0", execution_authorized: false, intent_source: "local_model",
  replay_id: "test-replay", scene_id: "qinglan_city_v1", map_version: "qinglan-city-1",
  catalog_id: "qinglan-city-entities-v1", target_ids, ...extra,
});

test("lightweight replay uses only catalog target positions and preserves ordered IDs", () => {
  const ids = ["qinglan-campus-control-tower", "qinglan-riverside-stadium"];
  const route = lightweightRoute(payload(ids, { north_m: 500 }));
  assert.deepEqual(route.targets.map(({ id, position }) => [id, position]), [
    ["qinglan-campus-control-tower", { eastM: 14, northM: 18, upM: 48 }],
    ["qinglan-riverside-stadium", { eastM: 680, northM: -55, upM: 1 }],
  ]);
  assert.deepEqual(route.legs.filter(l => l.phase === "approach").map(l => l.waypointId), ids);
  const arrival = route.legs.find(l => l.phase === "visit");
  assert.deepEqual(lightweightPose(route, arrival.startMs).position, { eastM: 14, northM: 18, upM: 65.35 });
});

test("local visual replay ascends vertically, moves smoothly, returns and stops", () => {
  const route = lightweightRoute(payload(["qinglan-campus-control-tower"]));
  assert.deepEqual(lightweightPose(route, 1050).position, { eastM: 0, northM: -145, upM: 32.85 });
  const moving = route.legs.find(l => l.phase === "approach");
  assert.deepEqual(lightweightPose(route, (moving.startMs + moving.endMs) / 2).position, {
    eastM: 7, northM: -63.5, upM: 65.35,
  });
  assert.equal(lightweightPose(route, route.durationMs).phase, "finished");
  assert.ok(Math.abs(lightweightPose(route, route.durationMs + 1000).position.upM - 0.35) < 1e-10);
  assert.equal(lightweightPose(route, route.durationMs).position.northM, -145);
});

test("empty, reference, unknown, duplicate, recon and mismatched bindings fail closed", () => {
  for (const ids of [[], ["qinglan-river-reference"], ["not-in-catalog"], ["qinglan-campus-runway", "qinglan-campus-runway"],
    ["target-001"], ["demo-area-001"], ["qinglan-campus-runway", "qinglan-river-reference"], [13]]) {
    assert.equal(lightweightRoute(payload(ids)), null);
  }
  for (const invalid of [{ scene_id: "city" }, { map_version: "other" }, { catalog_id: "other" },
    { version: "2.0" }, { execution_authorized: true }, { execution_authorized: undefined },
    { intent_source: "none" }, { replay_id: "" }]) {
    assert.equal(lightweightRoute(payload(["qinglan-campus-runway"], invalid)), null);
  }
  assert.equal(lightweightRoute(payload(["qinglan-campus-runway"], { intent_source: "rules" })).source, "rules");
});

test("replay moves the existing city MR-01; other aircraft and the rover stay on the same poses", () => {
  const previous = new DemoVehicleFeed().snapshotAt(4);
  const pose = lightweightPose(lightweightRoute(payload(["qinglan-campus-control-tower"])), 1050);
  const next = applyLightweightPose(previous, pose, 1234);
  assert.equal(next.source.kind, "demo");
  assert.equal(next.timestamp_ms, 1234);
  assert.deepEqual(next.vehicles.map(v => v.id), previous.vehicles.map(v => v.id));
  assert.equal(next.vehicles[0].id, "MR-01");
  assert.equal(next.vehicles[0].model, previous.vehicles[0].model);
  assert.notDeepEqual(next.vehicles[0].pose, previous.vehicles[0].pose);
  assert.deepEqual(next.vehicles.slice(1).map(v => v.pose), previous.vehicles.slice(1).map(v => v.pose));
  assert.ok(next.vehicles.some(v => v.vehicle_type === "ugv"));
});

test("automatic handover requires fresh aligned recon data, not reachability alone", () => {
  const now = Date.now();
  const ready = publicSnapshot({ time: now });
  assert.equal(hasUsableLiveSnapshot(ready, RECON_SCENE, now), true);
  for (const invalid of [
    { ...ready, vehicles: [] }, { ...ready, full_state: false },
    { ...ready, source: { kind: "demo" } }, { ...ready, scene_id: "wrong" },
    publicSnapshot({ time: now - 4500 }),
    { ...ready, vehicles: ready.vehicles.map(v => ({ ...v, connected: false })) },
    { ...ready, vehicles: ready.vehicles.map(v => ({ ...v, spatial: { ...v.spatial, public_position_usable: false } })) },
  ]) assert.equal(hasUsableLiveSnapshot(invalid, RECON_SCENE, now), false);
});

test("dedicated bridge accepts only its authorized parent and rejects LIVE, demo and SITL messages", () => {
  const source = {}, origin = "http://127.0.0.1:5178", accepted = [];
  const post = createParentMessageHandler({
    parentWindow: source, selfWindow: {}, expectedOrigin: origin, allowedOrigins: new Set([origin]),
    onLightweightSimulation: value => (accepted.push(value), true), onError: assert.fail,
  });
  const message = { type: "uav-swarm/lightweight-simulation", payload: payload(["qinglan-campus-control-tower"]) };
  assert.equal(post({ origin, source: {}, data: message }), false);
  assert.equal(post({ origin: "http://localhost:5178", source, data: message }), false);
  for (const type of ["vehicle-snapshot", "use-demo", "use-live", "plan-preview", "select-vehicle"]) {
    assert.equal(post({ origin, source, data: { type: "uav-swarm/" + type } }), false);
  }
  assert.equal(post({ origin, source, data: message }), true);
  assert.equal(post({ origin, source, data: { ...message, payload: null } }), true);
  assert.deepEqual(accepted, [message.payload, null]);
});
