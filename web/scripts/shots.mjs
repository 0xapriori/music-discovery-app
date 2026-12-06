// Screenshot every screen and state of the built app against a running API.
// Dev tool only. Usage (from web/, with the API serving web/dist):
//   WAX_URL=http://127.0.0.1:8766 WAX_SHOTS=/path/to/dir node scripts/shots.mjs
import puppeteer from "puppeteer-core";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const URL = process.env.WAX_URL ?? "http://127.0.0.1:8766";
const OUT = process.env.WAX_SHOTS ?? "shots";
const CHROME = process.env.CHROME ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const ARTISTS = (process.env.WAX_ARTISTS ?? "Duster, Slowdive, Low, Grouper").split(",").map((s) => s.trim());
mkdirSync(OUT, { recursive: true });

const browser = await puppeteer.launch({ executablePath: CHROME, headless: true, args: ["--no-first-run", "--no-default-browser-check"] });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a);

async function newPage({ width = 390, height = 844, dark = false } = {}) {
  const ctx = await browser.createBrowserContext();
  const page = await ctx.newPage();
  await page.setViewport({ width, height, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: dark ? "dark" : "light" }]);
  page.on("console", (m) => (m.type() === "error" || m.type() === "warn") && log("console", m.type(), m.text()));
  page.on("pageerror", (e) => log("pageerror", e.message));
  return { ctx, page };
}

async function shot(page, name, opts = {}) {
  const path = join(OUT, `${name}.png`);
  await page.screenshot({ path, ...opts });
  log("shot", path);
}

async function overflowCheck(page, label) {
  const o = await page.evaluate(() => {
    const w = document.documentElement.clientWidth;
    const bad = [...document.querySelectorAll("body *")]
      .filter((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && (r.right > w + 1 || r.left < -1) && getComputedStyle(el).position !== "fixed";
      })
      .slice(0, 5)
      .map((el) => `${el.tagName}.${String(el.className).slice(0, 40)} right=${Math.round(el.getBoundingClientRect().right)}`);
    const small = [...document.querySelectorAll("button, a, input, [role=radio], label")]
      .filter((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && (r.height < 44 || r.width < 44) && !el.closest("[hidden]");
      })
      .slice(0, 8)
      .map((el) => `${el.tagName} "${(el.textContent || el.getAttribute("aria-label") || "").trim().slice(0, 24)}" ${Math.round(el.getBoundingClientRect().width)}x${Math.round(el.getBoundingClientRect().height)}`);
    return { scrollW: document.documentElement.scrollWidth, w, bad, small };
  });
  log("check", label, JSON.stringify(o));
}

async function tap(page, handle) {
  await handle.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await sleep(150);
  await handle.click();
}

async function addArtists(page, names) {
  const input = await page.waitForSelector("input[type=text]");
  for (const n of names) {
    await input.type(n);
    await page.keyboard.press("Enter");
  }
}

try {
  // 1. Welcome, fresh visitor
  const { page } = await newPage();
  await page.goto(URL, { waitUntil: "networkidle0" });
  await shot(page, "01-welcome");
  await overflowCheck(page, "welcome");

  // 2. Onboarding with chips (one name added by pasting a comma list)
  await addArtists(page, ARTISTS.slice(0, 1));
  const input = await page.$("input[type=text]");
  await input.type(ARTISTS.slice(1).join(", ") + ",");
  await page.click("::-p-text(Deep cuts)");
  await sleep(300);
  await shot(page, "02-onboarding-chips", { fullPage: true });
  await overflowCheck(page, "onboarding");

  // 3. Submit: register, onboard, wait for the first slate
  await page.click("button[type=submit]");
  await page.waitForSelector("::-p-text(Digging through the crates)", { timeout: 15000 });
  await sleep(2500);
  await shot(page, "03-waiting");
  log("token", await page.evaluate(() => (localStorage.getItem("wax.token") || "").slice(0, 6) + "…"));

  await page.waitForSelector("article", { timeout: 180000 });
  await sleep(2500); // covers
  await shot(page, "04-today");
  await overflowCheck(page, "today");
  await shot(page, "04b-today-full", { fullPage: true });
  const coverReport = await page.evaluate(() =>
    [...document.querySelectorAll("article")].map((a) => {
      const img = a.querySelector("img");
      return `${a.querySelector("h2")?.textContent} img=${img ? (img.complete && img.naturalWidth > 0 ? "ok" : "loading/failed") : "fallback"}`;
    }),
  );
  log("covers", JSON.stringify(coverReport));

  // 4. A card after feedback and save
  const first = await page.$("article");
  await tap(page, await first.$("button::-p-text(Love it)"));
  await tap(page, await first.$("button[aria-label^=Save]"));
  await sleep(1200);
  await first.evaluate((el) => el.scrollIntoView({ block: "end" }));
  await page.evaluate(() => window.scrollBy(0, 130));
  await sleep(300);
  await shot(page, "05-card-after-feedback");
  // change the verdict on the second card to check switching
  const second = (await page.$$("article"))[1];
  if (second) {
    await tap(page, await second.$("button::-p-text(Know it)"));
    await sleep(500);
    await tap(page, await second.$("button::-p-text(Not for me)"));
    await sleep(1000);
  }

  // 5. Saved
  await page.click("nav button::-p-text(Saved)");
  await sleep(1200);
  await shot(page, "06-saved");
  await overflowCheck(page, "saved");

  // 6. You
  await page.click("nav button::-p-text(You)");
  await sleep(800);
  await shot(page, "07-you");
  await shot(page, "07b-you-full", { fullPage: true });
  await overflowCheck(page, "you");
  // add an artist and change mix (real API)
  const youInput = (await page.$$("main:not([hidden]) input[type=text]"))[0];
  await youInput.type("Codeine");
  await page.keyboard.press("Enter");
  await page.click("::-p-text(Add artist)");
  await sleep(1200);
  await page.click("main:not([hidden]) ::-p-text(Safer picks)");
  await sleep(1200);
  await page.click("::-p-text(Delete my account and data)");
  await sleep(300);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await sleep(300);
  await shot(page, "08-you-after-edits-delete-confirm");

  const token = await page.evaluate(() => localStorage.getItem("wax.token"));

  // 7. Error states (same account, intercepted responses)
  async function withToken(opts = {}) {
    const p = await newPage(opts);
    await p.page.goto(URL + "/favicon.svg");
    await p.page.evaluate((t) => localStorage.setItem("wax.token", t), token);
    return p;
  }

  {
    const { page: p } = await withToken();
    await p.setRequestInterception(true);
    p.on("request", (r) => {
      if (r.url().endsWith("/v1/picks") && r.method() === "POST")
        return r.respond({ status: 504, contentType: "application/json", body: JSON.stringify({ detail: "Discovery timed out" }) });
      r.continue();
    });
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("[role=alert]");
    await shot(p, "09-error-504");
  }
  {
    const { page: p } = await withToken();
    await p.setRequestInterception(true);
    p.on("request", (r) => (r.url().includes("/v1/picks") ? r.abort("internetdisconnected") : r.continue()));
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("[role=alert]");
    await shot(p, "10-error-offline");
  }
  {
    const { page: p } = await withToken();
    await p.setRequestInterception(true);
    p.on("request", (r) => {
      if (r.url().endsWith("/v1/picks") && r.method() === "POST" && (r.postData() || "").includes('"refresh":true'))
        return r.respond({ status: 429, headers: { "Retry-After": "1500" }, contentType: "application/json", body: JSON.stringify({ detail: "Too many refreshes" }) });
      r.continue();
    });
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("article", { timeout: 60000 });
    await p.click("::-p-text(New picks)");
    await p.waitForSelector("::-p-text(most new picks)", { timeout: 10000 });
    await sleep(500);
    await shot(p, "11-refresh-429");
  }
  {
    // all cover images fail: designed fallback
    const { page: p } = await withToken();
    await p.setRequestInterception(true);
    p.on("request", (r) => (r.resourceType() === "image" && !r.url().startsWith(URL) ? r.respond({ status: 404, body: "" }) : r.continue()));
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("article", { timeout: 60000 });
    await sleep(800);
    await shot(p, "12-cover-fallback");
  }
  {
    const { page: p } = await withToken({ dark: true });
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("article", { timeout: 60000 });
    await sleep(2000);
    await shot(p, "13-today-dark");
    await p.click("nav button::-p-text(You)");
    await sleep(600);
    await shot(p, "14-you-dark");
  }
  {
    const { page: p } = await withToken({ width: 375, height: 667 });
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("article", { timeout: 60000 });
    await sleep(1500);
    await shot(p, "15-today-375x667");
    await overflowCheck(p, "today-375");
  }
  {
    const { page: p } = await newPage({ width: 375, height: 667, dark: true });
    await p.goto(URL, { waitUntil: "networkidle0" });
    await shot(p, "16-welcome-375-dark");
  }
  {
    const { page: p } = await withToken({ width: 1280, height: 900 });
    await p.goto(URL, { waitUntil: "networkidle0" });
    await p.waitForSelector("article", { timeout: 60000 });
    await sleep(1500);
    await shot(p, "17-desktop");
  }

  // 8. Delete the account for real, from the confirm step
  await page.click("button::-p-text(Delete everything)");
  await page.waitForSelector("::-p-text(Name a few artists you love)", { timeout: 10000 });
  await shot(page, "18-after-delete-welcome");
  log("token after delete", await page.evaluate(() => localStorage.getItem("wax.token")));
} finally {
  await browser.close();
}
