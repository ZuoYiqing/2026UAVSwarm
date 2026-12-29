import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { basename, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Set UAVSWARM_LAB_SAMPLE to the producer's partition-handoff.json. Keep
// blackout-continue.json and all-blackout.json in the same directory.
// Open the real static page directly. No server, network, or Runtime process.
const root = fileURLToPath(new URL("../", import.meta.url));
const dependencies = process.env.UAVSWARM_PLAYWRIGHT_ROOT ?? resolve(root, "simulation-3d");
const { chromium } = createRequire(resolve(dependencies, "package.json"))("playwright");
const url = new URL("../distributed-lab.html", import.meta.url).href;
const evidence = process.env.UAVSWARM_LAB_EVIDENCE_DIR;
assert.ok(process.env.UAVSWARM_LAB_SAMPLE, "Set UAVSWARM_LAB_SAMPLE to partition-handoff.json");
const path = resolve(process.env.UAVSWARM_LAB_SAMPLE);
async function readSample(path) {
  const buffer = await readFile(path);
  const report = JSON.parse(buffer.toString("utf8"));
  assert.equal(report.execution_authorized, false);
  assert.equal(report.live, false);
  assert.equal(report.mode, "isolated_fake");
  assert.deepEqual(report.frames.map(row => row.at_ms), Array.from({ length: 121 }, (_, index) => 100 * index));
  console.log(basename(path), report.manifest.run_id, createHash("sha256").update(buffer).digest("hex"));
  return { report, file: { name: basename(path), mimeType: "application/json", buffer } };
}
const partition = await readSample(path);
const blackout = await readSample(resolve(dirname(path), "blackout-continue.json"));
const all = await readSample(resolve(dirname(path), "all-blackout.json"));
const sample = partition.report;
assert.equal(sample.manifest.profile, "partition");
assert.equal(sample.manifest.case_id, "handoff");
assert.equal(blackout.report.manifest.profile, "blackout");
assert.equal(blackout.report.manifest.case_id, "continue");
assert.equal(all.report.manifest.profile, "blackout");
assert.equal(all.report.manifest.cut, "all");

// Compare the DOM directly against every producer frame; never use the
// page's parser or its summary as the oracle for the earlier replay cuts.
const blue = frame => frame.units.find(unit => unit.unit_id === "blue");
const cut = sample.frames.find(frame => {
  const { local, ground } = blue(frame);
  return frame.at_ms >= 1000 && frame.at_ms < 4000 && local.node === "A" && !local.connected &&
    ground.status === "unknown" && local.completed !== ground.completed && local.decision === "release";
});
assert.ok(cut, "The sample needs an A partition with different local and ground progress");
const granting = sample.frames.find(frame => blue(frame).local.node === "A" && blue(frame).ground.node === "B");
assert.ok(granting, "The sample needs a grant visible at ground before B accepts it");
const restored = sample.frames.find(frame => {
  const { local, ground } = blue(frame);
  return frame.at_ms >= 4000 && local.node === "B" && ground.node === "B" && ground.status !== "unknown";
});
assert.ok(restored, "The sample needs a post-recovery handoff to B");
assert.ok(sample.frames.some(frame => frame.at_ms > restored.at_ms && blue(frame).verified));
for (const lost of [blue(blackout.report.frames.at(-1)), ...all.report.frames.at(-1).units]) {
  assert.equal(lost.local.decision, "done");
  assert.equal(lost.local.completed, lost.total);
  assert.equal(lost.ground.status, "unknown");
  assert.ok(lost.ground.completed < lost.total);
  assert.equal(lost.verified, false);
}
assert.equal(all.report.summary.verified, 0);

async function checkFrames(page, slider, capture, report) {
  async function check(frame) {
    const ms = frame.at_ms;
    await slider.fill(String(ms));
    const { stamp, cards, count, summary, totals } = await page.evaluate(() => ({
      stamp: document.querySelector("#lab-time").textContent,
      count: document.querySelector("#lab-count").innerText,
      summary: !!document.querySelector("#lab-summary")?.getClientRects().length,
      totals: Object.fromEntries(Array.from(document.querySelectorAll("#lab-totals dt"), item =>
        [item.innerText, item.nextElementSibling.innerText])),
      cards: Array.from(document.querySelectorAll("[data-unit]"), card => ({
        id: card.dataset.unit,
        local: card.querySelector("[data-local]").innerText,
        ground: card.querySelector("[data-ground]").innerText,
        verified: card.querySelector("[data-verified]").innerText,
        bars: Array.from(card.querySelectorAll("progress"), bar => [bar.value, bar.max]),
      })),
    }));
    assert.match(stamp.replaceAll(",", ""), new RegExp(`\\b${ms}\\s*ms`));
    const score = frame.units.filter(unit => unit.verified).length;
    assert.match(count, new RegExp(`本帧已核验\\s*${score}\\s*/\\s*3\\b`), `${ms} ms ${count}`);
    assert.equal(summary, ms === report.manifest.end_ms, `Unexpected summary visibility at ${ms} ms`);
    if (summary) {
      const end = report.summary;
      assert.equal(totals["本地完成"], `${end.local_finished} / 3`);
      assert.equal(totals["最终核验"], `${score} / 3`);
      assert.equal(totals["按期完成"], `${end.by_deadline} / 3`);
      assert.equal(totals["归属变更"], String(end.owner_changes));
      assert.equal(totals["重复消息"], String(end.duplicates));
      assert.equal(totals["冲突"], String(end.conflicts));
    } else assert.deepEqual(totals, {});
    assert.deepEqual(cards.map(card => card.id).sort(), ["blue", "green", "red"]);
    for (const unit of frame.units) {
      const shown = cards.find(card => card.id === unit.unit_id);
      const at = `${ms} ms ${unit.unit_id}`;
      assert.deepEqual(shown.bars, [[unit.local.completed, unit.total], [unit.ground.completed, unit.total]], at);
      for (const key of ["local", "ground"]) {
        const { node, completed } = unit[key];
        const label = `${at} ${key}: ${shown[key]}`;
        assert.match(shown[key], new RegExp(`\\b${node}\\b`), label);
        assert.ok(shown[key].includes(`归属第 ${unit[key].owner_epoch} 代`), label);
        assert.match(shown[key], new RegExp(`\\b${completed}\\s*/\\s*${unit.total}\\b`), label);
      }
      assert.match(shown.local, new RegExp(`\\b${unit.local.decision}\\b`), at);
      assert.match(shown.local, unit.local.connected ? /已连接/ : /断联/, at);
      assert.match(shown.ground, new RegExp(`\\b${unit.ground.status}\\b`), at);
      assert.match(shown.ground, new RegExp(`连续序号 ${unit.ground.watermark}\\b`), at);
      if (unit.ground.status === "unknown") assert.doesNotMatch(shown.ground, /任务失败|\bfailed\b/i, at);
      assert.match(shown.verified, unit.verified ? /已核验/ : /未核验/, at);
    }
    return cards;
  }
  let historical;
  for (const frame of report.frames) {
    const cards = await check(frame);
    if (frame === cut) historical = cards;
    if (frame === granting) await capture("handoff");
  }
  if (report === sample) {
    assert.deepEqual(await check(cut), historical, "Rewinding must hide later ownership and final scores");
    await capture("partition-rewind");
  } else {
    await capture(report === all.report ? "all-blackout-final" : "blackout-final");
  }
}

async function checkPage(browser, width, height) {
  const context = await browser.newContext({ viewport: { width, height }, offline: true, serviceWorkers: "block" });
  const network = [];
  const errors = [];
  await context.route(/^https?:/i, route => {
    network.push(route.request().url());
    return route.abort();
  });
  await context.routeWebSocket(/^wss?:/i, socket => {
    network.push(socket.url());
    return socket.close();
  });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") errors.push(message.text());
  });
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
  const file = page.locator("#lab-file");
  const error = page.locator("#lab-error");
  const slider = page.locator("#lab-timeline");
  const play = page.locator("#lab-play");
  const card = page.locator('[data-unit="blue"]');
  async function loadSample(input = partition) {
    await file.setInputFiles(input.file);
    await card.waitFor();
    assert.equal((await error.innerText()).trim(), "");
    assert.equal(await page.locator("#lab-run").innerText(), input.report.manifest.run_id);
    assert.equal(await slider.isEnabled(), true);
    assert.deepEqual(await slider.evaluate(el => [el.type, el.min, el.max, el.step]), ["range", "0", "12000", "100"]);
  }
  async function checkCleared() {
    assert.equal(await page.locator("[data-unit]").count(), 0);
    assert.equal(await page.locator("#lab-summary").isVisible(), false);
    assert.equal(await play.isEnabled(), false);
    assert.equal(await slider.isEnabled(), false);
  }
  async function reject(name, content) {
    await file.setInputFiles({ name, mimeType: "application/json", buffer: Buffer.from(content) });
    await error.filter({ hasText: /\S/ }).waitFor();
    await checkCleared();
  }
  async function capture(name) {
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    assert.ok(overflow <= 1, `Horizontal overflow at ${width}px: ${overflow}px`);
    if (!evidence) return;
    await mkdir(evidence, { recursive: true });
    await page.screenshot({ path: resolve(evidence, `${width}-${name}.png`), fullPage: true });
  }

  await loadSample();
  await checkFrames(page, slider, capture, sample);
  await page.locator("#lab-end").click();
  assert.equal(await slider.inputValue(), "12000");
  assert.equal(await page.locator("#lab-summary").isVisible(), true);
  assert.ok(await page.locator("#lab-totals").evaluate(el => el.getBoundingClientRect().bottom <= innerHeight + 1));
  await capture("handoff-final");
  await page.locator("#lab-return").click();
  assert.equal(await slider.evaluate(el => document.activeElement === el), true);
  await page.locator("#lab-deadline").click();
  assert.equal(await slider.inputValue(), "6000");
  assert.equal(await page.locator("#lab-summary").isVisible(), false);
  // A ground grant and its later receipt by B must be independently reachable.
  const reconciling = sample.frames.find(frame => blue(frame).ground.status === "reconciling" && frame.at_ms >= 4000);
  const accepted = sample.frames.find(frame => blue(frame).local.node === "B");
  await slider.fill(String(reconciling.at_ms));
  await page.locator("#lab-change").click();
  assert.equal(await slider.inputValue(), String(granting.at_ms));
  await page.locator("#lab-change").click();
  assert.equal(await slider.inputValue(), String(accepted.at_ms));
  await slider.fill("2000");
  await page.locator("#lab-prev").click();
  assert.equal(await slider.inputValue(), "1900");
  await page.locator("#lab-next").click();
  assert.equal(await slider.inputValue(), "2000");
  await play.click();
  await page.waitForFunction(() => document.querySelector("#lab-timeline").valueAsNumber > 2000);
  await play.click();
  const paused = Number(await slider.inputValue());
  assert.ok(paused > 2000 && paused < 12000);
  await page.waitForTimeout(350);
  assert.equal(Number(await slider.inputValue()), paused);

  // Each rejection replaces an active replay, so stale state cannot mask a failure.
  await reject("unauthorized.json", JSON.stringify({ ...sample, execution_authorized: true }));
  await loadSample();
  const changed = structuredClone(sample);
  changed.units.blue.key = "f".repeat(64);
  await reject("wrong-key.json", JSON.stringify(changed));
  await loadSample();
  await reject("missing-frame.json", JSON.stringify({ ...sample, frames: sample.frames.filter(row => row !== cut) }));
  await loadSample();
  await reject("truncated.json", partition.file.buffer.toString("utf8").trimEnd().slice(0, -1));
  for (const input of [blackout, all]) {
    await loadSample(input);
    await checkFrames(page, slider, capture, input.report);
    await page.locator("#lab-clear").click();
    await checkCleared();
  }
  assert.equal(page.url(), url);
  await context.close();
  assert.deepEqual(network, []);
  assert.deepEqual(errors, []);
}

const browser = await chromium.launch({ headless: true, channel: process.env.UAVSWARM_BROWSER_CHANNEL || "chrome" });
try {
  await checkPage(browser, 1440, 900);
  await checkPage(browser, 390, 844);
  console.log("Offline lab replay passed: 3 reports × 121 frames × 3 units × 2 viewports, 0 network requests.");
} finally {
  await browser.close();
}
