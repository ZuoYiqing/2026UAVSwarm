import catalog from "../../../../scenarios/simple_recon_v0_1/entity_catalog.json" with { type: "json" };

const sources = new Set(["local_model", "rules", "explicit"]);
const records = new Map(catalog.catalog.map(row => [row.entity_id, row]));
const speedMps = 8;
const cruiseHeightM = 12;

function pointFor(id) {
  const row = Object.hasOwn(catalog.geometry_by_entity_id, id) ? catalog.geometry_by_entity_id[id] : null;
  const point = row?.geometry.center ?? row?.geometry.base_center ?? row?.geometry.position;
  if (!point || ![point.north_m, point.east_m, point.down_m].every(Number.isFinite)) return null;
  return { eastM: point.east_m, northM: point.north_m, upM: -point.down_m };
}

function visualTarget(id) {
  const record = records.get(id);
  if (!record?.label || id === catalog.demo_slot_ids.reference_only_candidate) return null;
  const position = pointFor(id);
  return position && { id, label: record.label, position, exclusiveGroup: record.exclusive_group };
}

// Uses only catalog locations. This route is not checked for clearance or flight feasibility.
export function lightweightRoute(payload) {
  if (payload?.version !== "1.0" || payload.execution_authorized !== false
    || !sources.has(payload.intent_source) || typeof payload.replay_id !== "string"
    || !payload.replay_id.trim() || payload.replay_id.length > 128
    || payload.scene_id !== catalog.scene_id || payload.map_version !== catalog.map_version
    || payload.catalog_id !== catalog.catalog_id
    || !Array.isArray(payload.target_ids) || !payload.target_ids.length
    || payload.target_ids.length > records.size || new Set(payload.target_ids).size !== payload.target_ids.length) return null;

  const targets = payload.target_ids.map(visualTarget);
  if (targets.some(target => !target)) return null;
  const groups = targets.map(target => target.exclusiveGroup).filter(Boolean);
  if (new Set(groups).size !== groups.length) return null;
  const origin = pointFor("landing-pad-UAV-01");
  const altitude = origin.upM + cruiseHeightM;
  const cruiseOrigin = { ...origin, upM: altitude };
  const legs = [];
  let last = origin;
  let durationMs = 0;
  function add(phase, end, waypointId = null, fixedMs = null) {
    const distance = Math.hypot(end.eastM - last.eastM, end.northM - last.northM);
    const endMs = durationMs + (fixedMs ?? Math.max(900, distance * 1000 / speedMps));
    legs.push({ phase, start: last, end, waypointId, startMs: durationMs, endMs });
    last = end;
    durationMs = endMs;
  }
  add("takeoff", cruiseOrigin, null, 2100);
  for (const { id, position } of targets) {
    const waypoint = { ...position, upM: altitude };
    add("approach", waypoint, id);
    add("visit", waypoint, id, 750);
  }
  add("return", cruiseOrigin);
  add("land", origin, null, 2100);
  return { id: payload.replay_id, source: payload.intent_source, targets, legs, durationMs };
}

export function lightweightPose(route, elapsedMs) {
  const timeMs = Math.max(0, Math.min(route.durationMs, elapsedMs));
  const atEnd = timeMs >= route.durationMs;
  const leg = route.legs.find(item => timeMs < item.endMs) ?? route.legs.at(-1);
  const t = (timeMs - leg.startMs) / (leg.endMs - leg.startMs);
  const eased = t * t * (3 - 2 * t);
  const position = Object.fromEntries(["eastM", "northM", "upM"].map(axis => [
    axis, leg.start[axis] + eased * (leg.end[axis] - leg.start[axis]),
  ]));
  return {
    phase: atEnd ? "finished" : leg.phase,
    waypointId: leg.waypointId,
    position,
    progress: timeMs / route.durationMs,
  };
}
