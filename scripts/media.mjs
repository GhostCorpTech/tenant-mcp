// Screenshots and the GIF for the documents, taken from a running demo with a real model.
//   DEMO_URL='http://127.0.0.1:5088/#/?key=...' node scripts/media.mjs
// Needs playwright, and ffmpeg for the GIF. Uses about eight runs of the key.
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const { chromium, devices } = createRequire(import.meta.url)("playwright");
const url = process.env.DEMO_URL;
if (!url) throw new Error("set DEMO_URL to a demo link with a key");
const out = new URL("../docs/media/", import.meta.url).pathname;
mkdirSync(out, { recursive: true });
const only = process.argv[2];

const browser = await chromium.launch();

async function open(options = {}, locale = "en") {
  const context = await browser.newContext({
    viewport: { width: 1360, height: 850 },
    deviceScaleFactor: 2,
    ...options,
  });
  await context.addInitScript((l) => localStorage.setItem("locale", l), locale);
  const page = await context.newPage();
  await page.goto(url);
  await page.waitForSelector(".desk");
  page.on("dialog", (d) => d.accept());
  await page.click(".tools button >> nth=0"); // start over
  await page.waitForTimeout(1200);
  return page;
}
const ask = async (page, text) => {
  await page.fill("textarea", text);
  await page.click(".composer .primary");
};
const done = (page, n = 1) =>
  page.waitForFunction(
    (count) => document.querySelectorAll(".result").length >= count,
    n,
    { timeout: 170_000 },
  );

const shots = {
  async agent() {
    const page = await open();
    await ask(page, "Find deals without an open task and create a reminder “Follow up” on each, due in three days");
    await done(page);
    await page.waitForTimeout(700);
    await page.screenshot({ path: `${out}agent-light.png` });
  },
  async confirm() {
    const page = await open({ colorScheme: "dark" });
    await ask(page, "Delete Dunmore Textiles and everything that belongs to it");
    await page.waitForSelector(".question .primary", { timeout: 120_000 });
    await page.screenshot({ path: `${out}confirm-dark.png` });
    await page.click(".question button >> nth=1");
    await done(page);
  },
  async compare() {
    const page = await open();
    await page.click("nav >> text=Compare tools");
    await ask(page, "Find open deals that have no open task and create a task “Follow up” on each for tomorrow");
    await done(page, 2);
    await page.screenshot({ path: `${out}compare-light.png`, fullPage: true });
  },
  async foreign() {
    const page = await open({ colorScheme: "dark" });
    await page.click("nav >> text=Foreign data");
    await page.click("text=Read the deal");
    await page.waitForSelector(".answers");
    await page.screenshot({ path: `${out}foreign-dark.png` });
  },
  async phone() {
    const { deviceScaleFactor, ...phone } = devices["iPhone 13"];
    const page = await open({ ...phone, deviceScaleFactor: 2 });
    await ask(page, "Move all overdue tasks to tomorrow");
    await page.waitForSelector(".question .primary, .result", { timeout: 120_000 });
    await page.screenshot({ path: `${out}phone.png` });
    if (await page.$(".question .primary")) await page.click(".question .primary");
    await done(page);
  },
  async gif() {
    const page = await open({
      viewport: { width: 1200, height: 720 },
      deviceScaleFactor: 1,
      reducedMotion: "reduce",
    });
    const frames = mkdtempSync(join(tmpdir(), "frames-"));
    const list = [];
    let recording = true;
    const recorder = (async () => {
      let last;
      let same = 0;
      while (recording) {
        const image = await page.screenshot();
        same = last?.equals(image) ? same + 1 : 0;
        last = image;
        // A still picture is shown for two seconds at most, so waiting for the model is shortened.
        // The seconds written on the screen are the real ones.
        if (same < 10) {
          const file = join(frames, `${String(list.length).padStart(4, "0")}.png`);
          writeFileSync(file, image);
          list.push(file);
        }
        await page.waitForTimeout(120);
      }
    })();
    await page.waitForTimeout(600);
    await page.locator("textarea").pressSequentially("Fennel Kitchens cancelled. Delete their smallest deal", { delay: 22 });
    await page.waitForTimeout(400);
    await page.click(".composer .primary");
    await page.waitForSelector(".question .primary", { timeout: 120_000 });
    await page.waitForTimeout(2200);
    await page.click(".question .primary");
    await done(page);
    await page.waitForTimeout(2600);
    recording = false;
    await recorder;
    const filter =
      "scale=1000:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle";
    const input = ["-framerate", "5", "-i", join(frames, "%04d.png")];
    execFileSync("ffmpeg", ["-y", "-loglevel", "error", ...input, "-vf", filter, `${out}demo.gif`]);
    rmSync(frames, { recursive: true });
  },
};

for (const [name, take] of Object.entries(shots)) {
  if (only && !only.split(",").includes(name)) continue;
  const started = Date.now();
  await take();
  console.log(name, `${((Date.now() - started) / 1000).toFixed(0)} s`);
}
await browser.close();
