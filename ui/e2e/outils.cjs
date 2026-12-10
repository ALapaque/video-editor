// Outils des tests d'interface : un vrai moteur sur un projet fabriqué, et Chromium.
// Chaque test démarre son propre moteur (projet neuf dans un dossier temporaire), qui est arrêté
// et effacé à la fin. Aucun délai fixe : on attend des états (texte affiché, réponse du moteur).
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

let playwright;
try {
  playwright = require("playwright");
} catch {
  throw new Error("Playwright introuvable : installez-le (npm install -g playwright@1.63.0) et définissez NODE_PATH=$(npm root -g).");
}

const UI = path.resolve(__dirname, "..");
const ROOT = path.resolve(UI, "..");
const DIST = path.join(__dirname, ".dist");

/** Démarre le moteur d'essai. Renvoie { url, info, api(method, path, body), stop() }.
 *  `env` : variables d'environnement en plus pour le moteur (FLOUTO_E2E_CHECK : voir
 *  serveur_essai.py). */
async function startEngine({ env = {} } = {}) {
  const [cmd, ...args] = (process.env.FLOUTO_E2E_PYTHON || "uv run --no-sync python").split(" ");
  const child = spawn(cmd, [...args, path.join(__dirname, "serveur_essai.py"), "--ui", DIST], {
    cwd: ROOT, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", ...env },
  });
  let out = "";
  let err = "";
  child.stderr.on("data", (d) => (err += d));
  const ready = new Promise((resolve, reject) => {
    child.stdout.on("data", (d) => {
      out += d;
      const url = out.match(/^FLOUTO_UI (\S+)/m)?.[1];
      const info = out.match(/^FLOUTO_ESSAI (.+)$/m)?.[1];
      if (url && info) resolve({ url, info: JSON.parse(info) });
    });
    child.on("exit", (code) => reject(new Error(`le moteur d'essai s'est arrêté (code ${code}) :\n${err}`)));
  });
  const { url, info } = await ready;
  const api = async (method, route, body) => {
    const response = await fetch(url + route.replace(/^\//, ""), {
      method, headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  };
  const stop = async () => {
    if (child.exitCode === null) {
      const gone = new Promise((r) => child.once("exit", r));
      child.kill("SIGTERM");
      await gone;
    }
    fs.rmSync(info.dir, { recursive: true, force: true });
  };
  return { url, info, api, stop, state: async () => (await api("GET", "/api/state")).body };
}

/** Ouvre l'interface dans Chromium, dans le mode demandé ("simple" ou "advanced"). `init` :
 *  fonction exécutée dans la page avant le chargement de l'interface (sonde, navigateur simulé). */
async function openUi(engine, { mode = "simple", width = 1280, height = 800, init = null } = {}) {
  const browser = await playwright.chromium.launch();
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addInitScript((m) => {
    try { localStorage.setItem("moto-blur:mode", m); } catch { /* sans stockage : mode par défaut */ }
  }, mode);
  if (init) await context.addInitScript(init);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(engine.url);
  return { browser, page, errors, close: () => browser.close() };
}

/** Flous retirés (désactivés) dans le projet, lus auprès du moteur. */
async function disabledIds(engine) {
  const st = await engine.state();
  return st.project.tracks[engine.info.clip].filter((t) => t.disabled).map((t) => t.id).sort((a, b) => a - b);
}

/** Attend qu'une condition (fonction asynchrone) devienne vraie, sans délai fixe à deviner. */
async function until(check, what, timeout = 15000) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    last = await check();
    if (last) return last;
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error(`délai dépassé : ${typeof what === "function" ? what(last) : what}`);
}

/** Clique au centre d'une boîte de l'image source (x1, y1, x2, y2), sur le calque du lecteur. */
async function clickSource(page, engine, box, selector = ".frame canvas") {
  const canvas = page.locator(selector).first();
  const b = await canvas.boundingBox();
  const { width, height } = engine.info;
  await page.mouse.click(b.x + (b.width * (box[0] + box[2])) / 2 / width, b.y + (b.height * (box[1] + box[3])) / 2 / height);
}

/** Relecture complète notée par le moteur comme l'interface l'envoie (fiche I1) : toute la vidéo
 *  lue, sur la relecture en cours. Renvoie la réponse du moteur. */
async function sweepWatched(engine) {
  const sweep = (await engine.state()).project.sweep;
  return engine.api("PUT", "/api/sweep", {
    position: engine.info.duration, run: sweep.run ?? null, seen: { [engine.info.clip]: [[0, engine.info.duration]] },
  });
}

module.exports = { startEngine, openUi, disabledIds, until, clickSource, sweepWatched };
