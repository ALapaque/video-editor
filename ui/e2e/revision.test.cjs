// Révision de l'état : deux réponses arrivées dans le désordre, l'état le plus récent reste affiché.
// Un signalement part le premier mais le moteur le traite le second (réponse retenue en route) ;
// la pause, partie après lui, répond avant. La réponse du signalement, plus récente pour le moteur
// (révision plus haute) mais venue d'une demande plus ancienne, doit être affichée — sans compter
// sur une relecture complète de l'état, ici bloquée.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

test("révision : la réponse la plus récente pour le moteur l'emporte, même arrivée en dernier", async () => {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode: "advanced" });
    const { page } = ui;
    await until(async () => {
      const st = await engine.state();
      return st.job?.state !== "running" && st.project.clips.every((c) => c.proxy);
    }, "l'aperçu est prêt", 60000);
    // le signalement est retenu avant d'atteindre le moteur
    let held = null;
    await page.route(/\/api\/marks(\?|$)/, async (route) => {
      if (route.request().method() === "POST" && !held) held = route;
      else await route.continue();
    });
    await page.locator('[data-entry="sweep"]').click();
    await until(() => page.evaluate(() => {
      const v = document.querySelector(".frame video");
      return !!v && !v.paused && v.currentTime > 0.2;
    }), "la relecture démarre");
    await page.locator("[data-mark]").click();
    await until(() => held, "le signalement est parti");
    // la pause part après lui et répond avant
    const paused = page.waitForResponse((r) => r.url().includes("/api/sweep") && r.request().method() === "PUT");
    await page.getByRole("button", { name: "Mettre en pause" }).click();
    await paused;
    await until(async () => /Relecture en pause/.test(await page.locator(".review-pane").innerText()), "la pause est affichée");
    assert.equal((await engine.state()).project.marks.length, 0, "le moteur n'a pas encore le signalement");
    // plus aucune relecture complète de l'état : seule la réponse du signalement peut l'apporter
    let blocked = 0;
    await page.route(/\/api\/state(\?|$)/, () => { blocked++; });
    await held.continue();
    await until(async () => (await engine.state()).project.marks.length === 1, "le moteur a le signalement");
    await until(
      async () => (await page.getByRole("button", { name: "Traiter le signalement" }).count()) === 1,
      () => `le signalement est affiché (relectures de l'état bloquées : ${blocked})`,
    );
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
});
