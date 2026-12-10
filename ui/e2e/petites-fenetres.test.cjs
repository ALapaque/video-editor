// Petites fenêtres (lot K2, fiche I14) : en mode avancé, l'en-tête se replie sous 1 100 px de
// large ; à 1 024 × 640, 800 × 600 et 750 × 450 (zoom à 200 %), tous ses boutons restent dans la
// fenêtre, « Passer en mode simple » reste atteignable et marche, et la vidéo garde une taille
// utile (jamais 0 × 0). Le mode simple reste correct à 800 × 600.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Boutons de l'en-tête : nom accessible, boîte, et s'ils sont entièrement dans la fenêtre. */
const headerButtons = (page) => page.evaluate(() => [...document.querySelectorAll("header.top button")].filter((b) => b.getClientRects().length).map((b) => {
  const r = b.getBoundingClientRect();
  return {
    name: (b.getAttribute("aria-label") || b.innerText || "").replace(/\s+/g, " ").trim(),
    inside: r.left >= 0 && r.top >= 0 && r.right <= innerWidth + 0.5 && r.bottom <= innerHeight + 0.5,
    cut: b.scrollWidth > b.clientWidth + 1, // texte coupé dans le bouton
    box: [Math.round(r.left), Math.round(r.right)],
  };
}));

for (const [width, height] of [[1024, 640], [800, 600], [750, 450]]) {
  test(`K2 (advanced, ${width} × ${height}) : en-tête entier dans la fenêtre, mode simple atteignable, vidéo de taille utile`, { timeout: 60000 }, async () => {
    const engine = await startEngine();
    let ui;
    try {
      ui = await openUi(engine, { mode: "advanced", width, height });
      const { page } = ui;
      await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
      await until(async () => (await page.locator("[role=dialog]").count()) === 0, "la fenêtre de progression de l'aperçu est fermée", 30000);
      const buttons = await headerButtons(page);
      assert.ok(buttons.length >= 10, `boutons de l'en-tête : ${buttons.length}`);
      const out = buttons.filter((b) => !b.inside);
      assert.deepEqual(out, [], "tous les boutons de l'en-tête sont dans la fenêtre");
      assert.deepEqual(buttons.filter((b) => b.cut), [], "aucun libellé coupé dans l'en-tête");
      for (const name of ["Passer en mode simple", "Ouvrir…", "Ajouter un clip…", "Raccourcis clavier"]) {
        assert.ok(buttons.some((b) => b.name.startsWith(name)), `« ${name} » est dans l'en-tête`);
      }
      // la vidéo garde une taille utile
      const frame = await page.locator(".frame canvas").first().boundingBox();
      assert.ok(frame && frame.width >= 160 && frame.height >= 90, `vidéo de ${frame?.width} × ${frame?.height}`);
      // la barre « Montage » et la timeline restent atteignables (en faisant défiler la colonne)
      const cut = page.getByRole("button", { name: /^Couper ici/ });
      await cut.scrollIntoViewIfNeeded();
      assert.ok(await cut.isVisible(), "« Couper ici » s'atteint");
      await page.getByRole("button", { name: "Passer en mode simple" }).click();
      await page.locator(".wiz-panel h1").waitFor({ timeout: 30000 });
      assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
    } finally {
      await ui?.close();
      await engine.stop();
    }
  });
}

test("K2 (simple, 800 × 600) : l'assistant reste entier : bouton principal et changement de mode dans la fenêtre", { timeout: 60000 }, async () => {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode: "simple", width: 800, height: 600 });
    const { page } = ui;
    const skip = page.locator("[data-skip]", { hasText: "Passer cette étape" });
    await skip.waitFor({ timeout: 30000 });
    const inWindow = async (locator) => {
      const b = await locator.boundingBox();
      return !!b && b.x >= 0 && b.y >= 0 && b.x + b.width <= 800.5 && b.y + b.height <= 600.5;
    };
    assert.ok(await inWindow(page.locator("[data-primary]:not(:disabled)").first()), "le bouton principal est dans la fenêtre");
    assert.ok(await inWindow(page.getByRole("button", { name: /Passer en mode avancé/ })), "« Passer en mode avancé » est dans la fenêtre");
    assert.ok(await inWindow(page.locator("[data-help]")), "le bouton d'aide est dans la fenêtre");
    assert.equal(await page.locator("[data-help]").getAttribute("aria-label"), "Aide : diagnostic, utilisation hors ligne, à propos");
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
});

test("K2 (advanced, 750 × 450) : « Flous en cours de chargement… » et la consigne de l'outil ne se recouvrent pas et restent dans l'image", { timeout: 60000 }, async () => {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode: "advanced", width: 750, height: 450 });
    const { page } = ui;
    await page.route("**/api/zones?**", () => {}); // réponses retenues : les flous restent inconnus
    await page.reload();
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await until(async () => (await page.locator("[role=dialog]").count()) === 0, "la fenêtre de progression de l'aperçu est fermée", 30000);
    await page.locator(".tabs button", { hasText: "Flous" }).click();
    await page.getByRole("button", { name: "Ajouter un flou" }).click();
    const note = page.locator("[data-zones-note]");
    const hint = page.locator(".frame .hint");
    await until(async () => (await note.count()) && (await hint.count()), "la mention et la consigne sont affichées");
    const [a, b, frame] = [await note.boundingBox(), await hint.boundingBox(), await page.locator(".frame").first().boundingBox()];
    const apart = a.y + a.height <= b.y + 0.5 || b.y + b.height <= a.y + 0.5 || a.x + a.width <= b.x + 0.5 || b.x + b.width <= a.x + 0.5;
    assert.ok(apart, `la mention ${JSON.stringify(a)} et la consigne ${JSON.stringify(b)} se recouvrent`);
    for (const [name, box] of [["mention", a], ["consigne", b]]) {
      assert.ok(box.x >= frame.x - 0.5 && box.x + box.width <= frame.x + frame.width + 0.5, `${name} dans la largeur de l'image`);
    }
    await page.keyboard.press("Escape");
  } finally {
    await ui?.close();
    await engine.stop();
  }
});
