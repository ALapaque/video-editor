// I13 : l'aperçu du flou suit les réglages de la vidéo enregistrée (style, nombre de cases).
// Le fond de la vidéo d'essai est un bruit aléatoire : une mosaïque de 5 cases garde des écarts de
// teinte d'une case à l'autre ; un aplat, ou une mosaïque d'une seule case, est d'une seule couleur.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Écart type de la luminosité dans la zone suivie (520, 20, 620, 80), loin de ses coins arrondis. */
async function spread(page, engine) {
  const { width, height } = engine.info;
  return page.locator(".frame canvas").first().evaluate((cv, size) => {
    const ctx = cv.getContext("2d");
    const sx = cv.width / size.width;
    const sy = cv.height / size.height;
    const x = Math.round(528 * sx), y = Math.round(28 * sy);
    const w = Math.round(84 * sx), h = Math.round(44 * sy);
    const d = ctx.getImageData(x, y, w, h).data;
    const values = [];
    for (let i = 0; i < d.length; i += 4) {
      if (d[i + 3] < 250) return null; // flou pas encore dessiné
      values.push(0.3 * d[i] + 0.59 * d[i + 1] + 0.11 * d[i + 2]);
    }
    const mean = values.reduce((a, b) => a + b, 0) / values.length;
    return Math.sqrt(values.reduce((a, b) => a + (b - mean) ** 2, 0) / values.length);
  }, { width, height });
}

/** Écart type mesuré sur l'aperçu, avec ces réglages du flou (mode avancé, aperçu « Flou »). */
async function look(blur) {
  const engine = await startEngine();
  let ui;
  try {
    const r = await engine.api("PUT", "/api/settings", { blur });
    assert.equal(r.status, 200);
    ui = await openUi(engine, { mode: "advanced" });
    await ui.page.locator("[data-sure-note]").waitFor();
    const value = await until(async () => {
      const s = await spread(ui.page, engine);
      return s === null ? null : { s };
    }, "le flou est dessiné sur l'aperçu");
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
    return value.s;
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

test("I13 : l'aperçu dessine un aplat d'une seule couleur quand le style choisi est l'aplat", async () => {
  const mosaic = await look({ style: "pixelate", cells: 5 });
  assert.ok(mosaic > 0.4, `la mosaïque de 5 cases n'est pas unie (écart type ${mosaic.toFixed(2)})`);
  const solid = await look({ style: "solid", cells: 5 });
  assert.ok(solid < 0.05, `aplat uniforme (écart type ${solid.toFixed(2)})`);
});

test("I13 : l'aperçu suit le nombre de cases de la mosaïque", async () => {
  const one = await look({ style: "pixelate", cells: 1 });
  assert.ok(one < 0.05, `une seule case : zone unie (écart type ${one.toFixed(2)})`);
});
