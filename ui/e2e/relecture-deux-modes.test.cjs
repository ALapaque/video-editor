// Les deux modes disent la même chose de la relecture : une relecture commencée mais pas finie
// annonce partout la même durée restante (« Il reste … »), dans l'assistant, dans le panneau de
// vérification, dans la ligne d'aide du mode avancé et dans le dialogue d'export.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

/** La durée restante dite par un texte (« il reste 7 s », « relecture non finie (7 s) »), ou null. */
const left = (text) => (text.match(/[Ii]l reste ([^.:(),]+?)(?=\s*(?:[.:(),]|à regarder|$))/) ?? text.match(/relecture non finie \(([^)]+)\)/))?.[1]?.trim() ?? null;

test("relecture non finie : les deux modes annoncent la même durée restante", { timeout: 90000 }, async () => {
  const engine = await startEngine();
  const opened = [];
  try {
    const { clip, duration } = engine.info;
    const sweep = (await engine.state()).project.sweep;
    const put = await engine.api("PUT", "/api/sweep", { position: 3, run: sweep.run ?? null, seen: { [clip]: [[0, 3]] } });
    assert.equal(put.status, 200);
    const expected = (await engine.state()).project.sweep;
    assert.equal(expected.done, false);
    assert.ok(expected.left > duration - 4, JSON.stringify(expected));

    const said = {};
    // mode simple : l'écran d'accueil de la vérification
    const simple = await openUi(engine, { mode: "simple" });
    opened.push(simple);
    const note = simple.page.locator(".wiz-panel [data-gaps]");
    await note.waitFor({ timeout: 30000 });
    said.assistant = left(await note.innerText());

    // mode avancé : panneau de vérification, ligne d'aide, dialogue d'export
    const advanced = await openUi(engine, { mode: "advanced" });
    opened.push(advanced);
    const { page } = advanced;
    const pane = page.locator(".review-pane [data-gaps]");
    await pane.waitFor({ timeout: 30000 });
    said.panneau = left(await pane.innerText());
    await page.locator('nav.steps button[title$=": Export"]').click();
    const exportButton = page.getByRole("button", { name: /^Exporter/ }).first();
    await exportButton.waitFor();
    said.aide = left(await page.locator(".guide-text").innerText());
    await exportButton.click();
    const dialog = page.locator(".export-dialog");
    await dialog.waitFor();
    const item = dialog.locator('[data-left="sweep"]');
    await item.waitFor({ timeout: 5000 });
    said.export = left(await item.innerText());

    await until(() => Object.values(said).every((v) => v !== null), () => `chaque écran dit ce qui reste : ${JSON.stringify(said)}`, 1000);
    assert.equal(new Set(Object.values(said)).size, 1, `même durée partout : ${JSON.stringify(said)}`);
    assert.equal(await dialog.locator("[data-old]").count(), 0);
    for (const ui of opened) assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    for (const ui of opened) await ui.close().catch(() => undefined);
    await engine.stop();
  }
});
