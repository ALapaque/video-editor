// Outils des parcours de bout en bout, en plus de ceux d'outils.cjs : un moteur d'essai au choix
// (projet déjà analysé, ou vidéo neuve), arrêté puis relancé sur le même port, et l'attente
// d'un écran de l'assistant. Aucun délai fixe.
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { until } = require("./outils.cjs");

const DIST = path.join(__dirname, ".dist");
const ROOT = path.resolve(__dirname, "..", "..");

/** Lance `script` (dans ui/e2e) et attend ses lignes FLOUTO_UI et FLOUTO_ESSAI. */
function launch(script, extra = []) {
  const [cmd, ...args] = (process.env.FLOUTO_E2E_PYTHON || "uv run --no-sync python").split(" ");
  const child = spawn(cmd, [...args, path.join(__dirname, script), "--ui", DIST, ...extra], {
    cwd: ROOT, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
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
  return { child, ready };
}

async function kill(child) {
  if (child.exitCode === null && child.signalCode === null) {
    const gone = new Promise((r) => child.once("exit", r));
    child.kill("SIGTERM"); // relayé par uv au moteur (SIGKILL laisserait le moteur orphelin)
    await gone;
  }
}

/** Démarre un moteur d'essai. Même forme que `startEngine` d'outils.cjs, avec en plus
 *  `halt()` (moteur arrêté, sans prévenir l'interface) et `restart()` (même projet, même port). */
async function startEngineFrom(script) {
  let { child, ready } = launch(script);
  const { url, info } = await ready;
  const api = async (method, route, body) => {
    const response = await fetch(url + route.replace(/^\//, ""), {
      method, headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  };
  const halt = () => kill(child);
  const restart = async () => {
    await kill(child);
    const port = new URL(url).port;
    ({ child, ready } = launch("serveur_reprise.py", ["--project", info.project, "--port", port]));
    await ready;
  };
  const stop = async () => {
    await kill(child);
    fs.rmSync(info.dir, { recursive: true, force: true });
  };
  return { url, info, api, stop, halt, restart, state: async () => (await api("GET", "/api/state")).body };
}

/** Titre de l'écran de l'assistant (mode simple). */
async function title(page) {
  return ((await page.locator(".wiz-panel h1").first().textContent().catch(() => "")) || "").replace(/\s+/g, " ").trim();
}

/** Attend l'écran de l'assistant dont le titre correspond à `pattern`. */
function screen(page, pattern, timeout = 30000) {
  return until(async () => pattern.test(await title(page)), `écran « ${pattern.source} »`, timeout);
}

/** Attend la fin d'un traitement du moteur (`kind` : render, analyze…) ; renvoie son état. */
function jobDone(engine, kind, timeout = 60000) {
  return until(async () => {
    const job = (await engine.state())?.job;
    return job?.kind === kind && job.state !== "running" ? job : null;
  }, `fin du traitement « ${kind} »`, timeout);
}

/** Attend que l'aperçu de chaque clip soit prêt (préparé à l'ouverture, fenêtre de progression
 *  comprise) : avant, un clic peut tomber sur cette fenêtre au lieu du montage. */
async function previewsReady(page, engine, timeout = 30000) {
  await until(async () => {
    const st = await engine.state();
    return st.project.clips.every((c) => c.proxy) && (!st.job || st.job.state !== "running");
  }, "aperçus prêts", timeout);
  await until(async () => (await page.locator(".modal").count()) === 0, "fenêtre de progression fermée", timeout);
}

module.exports = { startEngineFrom, title, screen, jobDone, previewsReady };
