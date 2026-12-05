function displayedPosition(record) {
  const p = record.displayedPosition;
  if (!record.entity.show || !record.worldPosition || p?.frame !== "ENU"
    || ![p.eastM, p.northM, p.upM].every(Number.isFinite)) return null;
  return { east_m: p.eastM, north_m: p.northM, up_m: p.upM };
}

// This is evidence of the renderer's current view, not of mission arrival or physical execution.
export function telemetryEvidence(scene, snapshot, connection, vehicleLayer) {
  return {
    mode: connection.mode,
    transport: connection.transport,
    connection: connection.connection,
    rendered_scene: scene?.scene_id ? { scene_id: scene.scene_id, map_version: scene.map_version } : null,
    accepted_snapshot: snapshot ? {
      scene_id: snapshot.sceneId ?? null,
      source: { ...snapshot.source },
      envelope_timestamp_ms: snapshot.timestampMs,
      received_at_ms: connection.lastAcceptedAtMs,
    } : null,
    vehicles: vehicleLayer.getRecords().map(record => {
      const { vehicle } = record;
      const position = displayedPosition(record);
      const fresh = connection.connection === "connected" && !vehicleLayer.isRecordStale(record);
      return {
        node_id: vehicle.id,
        displayed_position_enu_m: position,
        position_status: !position ? "not_displayed" : connection.mode === "demo" ? "demo"
          : fresh ? "displayed_fresh" : "displayed_last_known",
        reported_spatial: vehicle.spatial ? {
          scene_id: vehicle.spatial.scene_id ?? null,
          map_version: vehicle.spatial.map_version ?? null,
          sample_timestamp: vehicle.spatial.sample_timestamp ?? null,
        } : null,
        telemetry_trail_points: connection.mode === "live" ? record.trailPositions.length : 0,
        telemetry_trail_draw_enabled: connection.mode === "live" && record.routeEntity.show && record.trailPositions.length > 1,
      };
    }),
  };
}
