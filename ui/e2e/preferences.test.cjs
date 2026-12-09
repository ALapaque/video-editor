// B2 : les réglages de l'interface (mode simple ou avancé, volume de l'aperçu…) sont gardés d'un
// lancement à l'autre. Le port du moteur change à chaque lancement, et le navigateur range ce
// qu'on lui confie par port : ils sont donc rangés par le moteur (`preferences.json`).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const playwright = require("playwright");
const { startEngine, until } = require("./outils.cjs");

const DIST = path.join(__dirname, ".dist");
const ROOT = path.resolve(__dirname, "..", "..");

/** Second moteur sur le même projet et le même dossier de Flouto, sur un autre port (au hasard). */
async function secondEngine(info) {
  const [cmd, ...args] = (process.env.FLOUTO_E2E_PYTHON || "uv run --no-sync python").split(" ");
  const child = spawn(cmd, [...args, path.join(__dirname, "serveur_reprise.py"), "--ui", DIST, "--project", info.project, "--port", "0"], {
    cwd: ROOT, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  let out = "";
  let err = "";
  child.stderr.on("data", (d) => (err += d));
  const url = await new Promise((resolve, reject) => {
    child.stdout.on("data", (d) => {
      out += d;
      const found = out.match(/^FLOUTO_UI (\S+)/m)?.[1];
      if (found) resolve(found);
    });
    child.on("exit", (code) => reject(new Error(`le second moteur s'est arrêté (code ${code}) :\n${err}`)));
  });
  const stop = async () => {
    if (child.exitCode === null && child.signalCode === null) {
      const gone = new Promise((r) => child.once("exit", r));
      child.kill("SIGTERM");
      await gone;
    }
  };
  return { url, stop };
}

/** Une page dans un navigateur neuf : rien de gardé dans le navigateur lui-même. */
async function freshPage(url) {
  const browser = await playwright.chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(url);
  return { browser, page, errors };
}

const VOLUME = 'input[type="range"][aria-label="Volume de l\'aperçu"]';

test("B2 : mode et volume choisis avec un moteur, retrouvés avec un autre moteur sur un autre port", async () => {
  const first = await startEngine();
  let second;
  const opened = [];
  try {
    const one = await freshPage(first.url);
    opened.push(one);
    // premier lancement : rien n'est gardé, l'interface demande le mode
    await one.page.locator(".mode-card").nth(1).click(); // « mode avancé »
    await one.page.locator(VOLUME).waitFor();
    await one.page.locator(VOLUME).fill("23");
    const file = path.join(first.info.dir, "home", "preferences.json");
    await until(() => {
      try {
        const prefs = JSON.parse(fs.readFileSync(file, "utf8"));
        return prefs["moto-blur:mode"] === "advanced" && prefs["moto-blur:volume-apercu"]?.level === 23;
      } catch {
        return false;
      }
    }, () => `réglages enregistrés par le moteur (${fs.existsSync(file) ? fs.readFileSync(file, "utf8") : "aucun fichier"})`);

    // second lancement : autre moteur, autre port, navigateur neuf
    second = await secondEngine(first.info);
    assert.notEqual(new URL(second.url).port, new URL(first.url).port);
    const two = await freshPage(second.url);
    opened.push(two);
    await two.page.locator(VOLUME).waitFor();
    assert.equal(await two.page.locator(".mode-card").count(), 0, "le mode n'est pas redemandé");
    assert.equal(await two.page.locator(VOLUME).inputValue(), "23", "le volume est celui choisi au lancement précédent");
    for (const o of opened) assert.deepEqual(o.errors, [], "aucune erreur de script dans la page");
  } finally {
    for (const o of opened) await o.browser.close();
    await second?.stop();
    await first.stop();
  }
});

test("B2 : sans réponse du moteur pour ses réglages, l'interface s'affiche quand même (secours du navigateur)", async () => {
  const engine = await startEngine();
  const browser = await playwright.chromium.launch();
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await context.addInitScript(() => localStorage.setItem("moto-blur:mode", "advanced"));
    await context.route("**/api/prefs", (route) => route.abort()); // moteur injoignable pour cette route
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto(engine.url);
    await page.locator(VOLUME).waitFor(); // mode avancé, lu dans le navigateur
    assert.equal(await page.locator(".mode-card").count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
    await engine.stop();
  }
});
