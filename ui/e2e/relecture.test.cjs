// Règles « zéro fuite » de la relecture, vérifiées dans les deux modes (simple et avancé) sur un
// vrai moteur et un projet fabriqué (voir serveur_essai.py).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, disabledIds, until, clickSource } = require("./outils.cjs");

const MODES = ["simple", "advanced"];
// Le groupe de 7 visages qui se touchent (une seule tache à l'écran), en pixels de l'image source.
const GROUP_BOX = [120, 120, 282, 160];

/** Un moteur neuf et l'interface ouverte dans le mode voulu ; tout est fermé à la fin. */
async function session(mode, work) {
  const engine = await startEngine();
  const ui = await openUi(engine, { mode });
  try {
    await work({ engine, page: ui.page, mode });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui.close();
    await engine.stop();
  }
}

/** Lance la relecture complète et attend que la vidéo défile. */
async function startSweep(page, mode) {
  if (mode === "simple") await page.locator("[data-primary]", { hasText: "Regarder la vidéo" }).click();
  else await page.locator('[data-entry="sweep"]').click();
  await until(() => page.evaluate(() => {
    const v = document.querySelector(".frame video");
    return !!v && !v.paused && v.currentTime > 0.2;
  }), "la relecture démarre");
}

/** Bouton « Annuler la dernière action » du haut de l'écran. */
function undoButton(page, mode) {
  return mode === "simple" ? page.locator("[data-undo]") : page.locator('button[aria-label^="Annuler : "]');
}

for (const mode of MODES) {
  test(`I4 (${mode}) : un clic sur un groupe de flous puis « Annuler la dernière action » rend l'état de départ`, () =>
    session(mode, async ({ engine, page }) => {
      const patches = [];
      page.on("request", (r) => r.method() === "PATCH" && r.url().endsWith("/api/tracks") && patches.push(r.postDataJSON()));
      await startSweep(page, mode);
      await clickSource(page, engine, GROUP_BOX);
      await until(async () => (await disabledIds(engine)).length === 7, "le groupe entier est retiré");
      assert.deepEqual(await disabledIds(engine), engine.info.group);
      // une seule demande : une seule entrée dans l'historique
      assert.equal(patches.length, 1, `une seule demande au moteur, reçu : ${JSON.stringify(patches)}`);
      await undoButton(page, mode).click();
      await until(async () => (await disabledIds(engine)).length === 0, "l'annulation remet tous les flous");
      assert.deepEqual(await disabledIds(engine), []);
    }));
}
