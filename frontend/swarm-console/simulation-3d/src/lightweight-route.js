import catalog from "./catalogs/qinglan-city-entities-v1.json" with { type: "json" };

const sources = new Set(["local_model", "rules", "explicit"]);
const records = new Map(catalog.catalog.map(row => [row.entity_id, row]));
const targetsInCity = new Set(catalog.preview_only_entity_ids);
const cruiseHeightM = 65;
export const LIGHTWEIGHT_VEHICLE_ID = "MR-01";
export const LIGHTWEIGHT_CATALOG = Object.freeze({
  scene_id: catalog.scene_id, map_version: catalog.map_version, catalog_id: catalog.catalog_id,
});

function pointFor(id) {
  const row = Object.hasOwn(catalog.geometry_by_entity_id, id) ? catalog.geometry_by_entity_id[id] : null;
  const geometry = row?.geometry;
  const point = geometry?.center ?? geometry?.base_center ?? geometry?.position;
  if (!point || ![point.north_m, point.east_m, point.down_m].every(Number.isFinite)) return null;
  return { eastM: point.east_m, northM: point.north_m, upM: -point.down_m };
}

function visualTarget(id) {
  const record = records.get(id);
  if (!record?.label || !targetsInCity.has(id)) return null;
  const position = pointFor(id);
  return position && { id, label: record.label, position, exclusiveGroup: record.exclusive_group };
}

// Uses only catalog locations. This route is not checked for clearance or flight feasibility.
export function lightweightRoute(payload) {
  if (payload?.version !== "1.0" || payload.execution_authorized !== false
    || !sources.has(payload.intent_source) || typeof payload.replay_id !== "string"
    || !payload.replay_id.trim() || payload.replay_id.length > 128
    || payload.scene_id !== LIGHTWEIGHT_CATALOG.scene_id || payload.map_version !== LIGHTWEIGHT_CATALOG.map_version
    || payload.catalog_id !== LIGHTWEIGHT_CATALOG.catalog_id
    || !Array.isArray(payload.target_ids) || !payload.target_ids.length
    || payload.target_ids.length > records.size || new Set(payload.target_ids).size !== payload.target_ids.length) return null;

  const targets = payload.target_ids.map(visualTarget);
  if (targets.some(target => !target)) return null;
  const groups = targets.map(target => target.exclusiveGroup).filter(Boolean);
  if (new Set(groups).size !== groups.length) return null;
  const origin = pointFor("qinglan-campus-runway");
  const altitude = origin.upM + cruiseHeightM;
  const cruiseOrigin = { ...origin, upM: altitude };
  const legs = [];
  let last = origin;
  let durationMs = 0;
  function add(phase, end, waypointId = null, fixedMs = null) {
    const distance = Math.hypot(end.eastM - last.eastM, end.northM - last.northM);
    // Bound the presentation time across scales; this is not a flight speed constraint.
    const endMs = durationMs + (fixedMs ?? Math.max(1500, Math.min(8500, distance * 36)));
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
    groundSpeedMps: 6000 * t * (1 - t) * Math.hypot(leg.end.eastM - leg.start.eastM, leg.end.northM - leg.start.northM) / (leg.endMs - leg.startMs),
    yawDeg: Math.atan2(leg.end.eastM - leg.start.eastM, leg.end.northM - leg.start.northM) * 180 / Math.PI,
  };
}

export function applyLightweightPose(background, pose, timestampMs) {
  const { eastM, northM, upM } = pose.position;
  return {
    ...background,
    timestamp_ms: timestampMs,
    source: { id: "city-lightweight", kind: "demo", label: "轻量仿真 · 示意回放" },
    vehicles: background.vehicles.map(vehicle => ({
      ...vehicle,
      agent: undefined,
      telemetry: { ...vehicle.telemetry, mode: "示意待命", armed: false, ground_speed_mps: 0 },
      ...(vehicle.id === LIGHTWEIGHT_VEHICLE_ID ? {
        pose: { frame: "ENU", position_m: { x: eastM, y: northM, z: upM },
          attitude_deg: { roll: 0, pitch: 0, yaw: pose.yawDeg } },
        telemetry: { ...vehicle.telemetry, mode: "示意回放", armed: false, ground_speed_mps: pose.groundSpeedMps },
      } : {}),
    })),
  };
}
