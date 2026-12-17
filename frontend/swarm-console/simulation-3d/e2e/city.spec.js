import { test, expect } from "@playwright/test";
import { PNG } from "pngjs";
import { publicSnapshot } from "../tests/fixtures/public-snapshot.js";

function snapshot(vehicles = []) {
  return {
    version: "1.0",
    timestamp_ms: Date.now(),
    full_state: true,
    frame: { type: "ENU" },
    source: { id: "browser-test", kind: "simulation", label: "TEST FEED" },
    vehicles,
  };
}

async function verifyCanvas(page, testInfo, name) {
  await expect(page.locator(".cesium-widget canvas")).toBeVisible();
  await page.evaluate(
    () =>
      new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      ),
  );
  const shot = await page.screenshot({
    path: testInfo.outputPath(`${name}.png`),
  });
  const png = PNG.sync.read(shot);
  const colors = new Set();
  // Sample actual rendered pixels away from panels and toolbars.
  for (let y = Math.floor(png.height * 0.33); y < png.height * 0.78; y += 5) {
    for (let x = Math.floor(png.width * 0.34); x < png.width * 0.75; x += 5) {
      const k = (y * png.width + x) * 4;
      colors.add(
        `${png.data[k] >> 3},${png.data[k + 1] >> 3},${png.data[k + 2] >> 3}`,
      );
    }
  }
  expect(colors.size).toBeGreaterThan(30);
  await testInfo.attach(name, { body: shot, contentType: "image/png" });
}

test.beforeEach(async ({ page }) => {
  await page.route("**/api/vehicle-snapshot", (route) =>
    route.fulfill({ json: snapshot() }),
  );
});

test("city views, layers and explicit demo rendering", async ({
  page,
}, testInfo) => {
  const errors = [];
  const externalRequests = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (
      /^https?:/.test(request.url()) &&
      new URL(request.url()).hostname !== "127.0.0.1"
    )
      externalRequests.push(request.url());
  });
  await page.goto("/");
  await expect(page.locator("#scene-status")).toContainText("READY");
  await expect(page.locator("#vehicle-summary")).toContainText("5 个节点");
  await expect(page.locator("#city-statistics")).toContainText("栋建筑");
  await page.waitForFunction(() => performance.now() > 5000);
  await verifyCanvas(page, testInfo, "city-desktop");
  for (const id of ["downtown", "river", "hills", "campus"]) {
    await page.locator(`[data-view="${id}"]`).click();
    await expect(page.locator(`[data-view="${id}"]`)).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await verifyCanvas(page, testInfo, id);
  }
  await page.locator(".map-layers summary").click();
  await page.locator('[data-city-layer="buildings"]').uncheck();
  await expect(page.locator('[data-city-layer="buildings"]')).not.toBeChecked();
  await page.locator('[data-city-layer="buildings"]').check();
  await page.locator("#shadows-toggle").check();
  await verifyCanvas(page, testInfo, "campus-shadows");
  await page.locator("#shadows-toggle").uncheck();
  await page.getByRole("button", { name: "DEMO", exact: true }).click();
  await expect(page.locator("#vehicle-summary")).toContainText("5 个节点");
  await page.locator("#vehicle-select").selectOption("FW-01");
  await expect(page.locator("#selected-vehicle-type")).toHaveText("固定翼");
  const altitude = await page.locator("#telemetry-alt").textContent();
  await expect
    .poll(() => page.locator("#telemetry-alt").textContent())
    .not.toBe(altitude);
  await page.getByRole("button", { name: "LIVE", exact: true }).click();
  await expect(page.locator("#vehicle-summary")).toContainText("0 个节点");
  await expect(page.locator("#scene-select")).toHaveValue("recon");
  await page.locator("#scene-select").selectOption("campus");
  await expect(page.locator("#scene-status")).toContainText("任务园区");
  await page.locator("#scene-select").selectOption("city");
  await expect(page.locator("#map-location")).toContainText("城市总览");
  expect(errors).toEqual([]);
  expect(externalRequests).toEqual([]);
});

test("Taipei-inspired scenery stays local, changes lighting and stops orbit on exit", async ({ page }, testInfo) => {
  const requests = [];
  page.on("request", request => {
    if (request.url().includes("/api/")) requests.push(request.url());
  });
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.goto("/?mode=demo&focus=1&view=downtown&sky=dusk&orbit=1");
  const orbit = page.locator("#city-orbit");
  await expect(orbit).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".layer-panel")).toBeHidden();
  await expect(page.locator("#scenic-view")).toHaveValue("downtown");
  await verifyCanvas(page, testInfo, "tower-sunset");
  const sky = async () => {
    const pixels = PNG.sync.read(await page.screenshot({clip:{ x:450,y:50,width:400,height:60 }}));
    let light = 0;
    for (let i=0;i<pixels.data.length;i+=4) light += pixels.data[i];
    return light / (pixels.width * pixels.height);
  };
  await page.mouse.click(700, 410);
  await expect(orbit).toHaveAttribute("aria-pressed","false");
  const dusk = await sky();
  await page.locator('[data-sky="night"]').click();
  await expect.poll(sky).toBeLessThan(dusk - 25);
  for (const id of ["market", "skyline", "harbor", "atlas"]) {
    await page.selectOption("#scenic-view", id);
    await verifyCanvas(page, testInfo, id);
  }
  await page.setViewportSize({width:390,height:844});
  await page.selectOption("#scenic-view", "downtown");
  await verifyCanvas(page, testInfo, "mobile-night");
  const toolbar = await page.locator(".scenic-tools").boundingBox();
  expect(toolbar.x).toBeGreaterThanOrEqual(0);
  expect(toolbar.x+toolbar.width).toBeLessThanOrEqual(390);
  await orbit.click();
  expect(requests).toEqual([]);
  await page.evaluate(() => window.SwarmSimulationBridge.useLive());
  await expect(page.locator("#scene-select")).toHaveValue("recon");
  await expect(orbit).toHaveAttribute("aria-pressed", "false");
  await expect(page.locator("#focus-map")).toBeHidden();
  await expect(page.locator(".scenic-tools")).toBeHidden();
  expect(errors).toEqual([]);
});

test("LIVE bridge preserves frozen telemetry and resumes fresh positions only in recon", async ({
  page,
}, testInfo) => {
  await page.goto("/?mode=live");
  await expect(page.locator("#vehicle-summary")).toContainText("0 个节点");
  let last = Date.now();
  async function send(altitude, stale = false) {
    const payload = publicSnapshot({ time: last = Math.max(last + 1, Date.now()), positions: [[20, 40, -altitude]] });
    payload.vehicles[0].telemetry.stale = stale;
    return page.evaluate(
      (data) => window.SwarmSimulationBridge.applyVehicleSnapshot(data),
      payload,
    );
  }
  expect((await send(50)).accepted).toBe(true);
  await expect(page.locator("#telemetry-alt")).toHaveText("50.0 m");
  expect((await send(200, true)).accepted).toBe(true);
  await expect(page.locator("#telemetry-alt")).toHaveText("50.0 m");
  expect((await send(100)).accepted).toBe(true);
  await expect(page.locator("#telemetry-alt")).toHaveText("100.0 m");
  const state = await page.evaluate(() =>
    window.SwarmSimulationBridge.getState(),
  );
  expect(state).toMatchObject({
    sceneId: "recon",
    dataMode: "live",
    transport: "bridge",
    vehicleCount: 1,
  });
  const pair = publicSnapshot({ time: Math.max(last + 1, Date.now()), positions: [[20, 40, -100], [40, -30, -70]] });
  pair.vehicles[1].vehicle_type = "fixed_wing";
  pair.vehicles[1].color = "#ff00ff";
  await page.evaluate(
    (data) => window.SwarmSimulationBridge.applyVehicleSnapshot(data),
    pair,
  );
  await expect(page.locator("#vehicle-select option")).toHaveCount(2);
  const png = PNG.sync.read(
    await page.locator(".cesium-widget canvas").screenshot(),
  );
  const pixels = [];
  for (let y = 0; y < png.height; y++)
    for (let x = 0; x < png.width; x++) {
      const k = (y * png.width + x) * 4;
      if (png.data[k] > 200 && png.data[k + 1] < 70 && png.data[k + 2] > 200)
        pixels.push([x, y]);
    }
  expect(pixels.length).toBeGreaterThan(5);
  const bounds = await page.locator(".cesium-widget canvas").boundingBox();
  const center = pixels.reduce(
    (sum, p) => [sum[0] + p[0], sum[1] + p[1]],
    [0, 0],
  );
  await page.mouse.click(
    bounds.x + center[0] / pixels.length,
    bounds.y + center[1] / pixels.length,
  );
  await expect(page.locator("#selected-vehicle-id")).toHaveText("UAV-02");
  await expect(page.locator("#selected-vehicle-type")).toHaveText("固定翼");
  await expect(page.locator("#telemetry-alt")).toHaveText("70.0 m");
  await page.screenshot({ path: testInfo.outputPath("live-vehicles.png") });
});

test("mobile map stays usable with separate scene and telemetry panels", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/?mode=demo");
  await expect(page.locator("#scene-status")).toContainText("READY");
  await page.waitForFunction(() => performance.now() > 5000);
  await verifyCanvas(page, testInfo, "city-mobile");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.locator('button[data-panel="scene"]').click();
  await page.locator('[data-view="river"]').click();
  await page.locator("#vehicle-select").selectOption("UGV-01");
  await page.locator('button[data-panel="telemetry"]').click();
  await expect(page.locator(".layer-panel")).not.toBeVisible();
  await expect(page.locator("#selected-vehicle-id")).toHaveText("UGV-01");
  await expect(page.locator("#selected-vehicle-type")).toHaveText("无人车");
  await page.screenshot({ path: testInfo.outputPath("mobile-telemetry.png") });
  await page.locator('button[data-panel="telemetry"]').click();
  await page.getByRole("button", { name: "放大地图", exact: true }).click();
  await verifyCanvas(page, testInfo, "mobile-river");
});
