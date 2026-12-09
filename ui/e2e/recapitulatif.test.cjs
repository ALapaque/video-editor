// I2 : la relecture repasse « à refaire » quand des flous sont retirés en nombre après elle, et
// l'export rappelle, dans les deux modes, ce qui ne sera pas flouté (lignes cliquables).
// Reprend les scripts de l'analyse t13-apres-relecture.js et t13b-planche.js.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, disabledIds, until, sweepWatched } = require("./outils.cjs");

async function session(mode, work, before) {
  const engine = await startEngine();
  let ui;
  try {
    // relecture déjà notée faite : toute la vidéo lue (un simple « faite » ne suffit plus, fiche I1)
    const r = await sweepWatched(engine);
    assert.equal(r.body.project.sweep.done, true);
    if (before) await before(engine);
    ui = await openUi(engine, { mode });
    await work({ engine, page: ui.page });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

async function openAdvancedExport(page) {
  await page.locator('nav.steps button[title$=": Export"]').click();
  await page.getByRole("button", { name: /^Exporter/ }).first().click();
  const dialog = page.locator(".export-dialog");
  await dialog.waitFor();
  return dialog;
}

test("I2 (avancé) : planche, tout cocher et retirer après la relecture : « à refaire », l'export montre les retraits", () =>
  session("advanced", async ({ engine, page }) => {
    await page.locator('[data-entry="annoying"]').click();
    await page.locator(".sheet").waitFor();
    await page.locator(".sheet .sheet-all input").check();
    const tiles = page.locator(".sheet .tile-pick");
    await until(async () => (await tiles.count()) === 9, "les 9 flous du logiciel sont sur la planche");
    await tiles.first().click();
    await tiles.last().click({ modifiers: ["Shift"] });
    await page.locator(".sheet [data-apply]").click();
    await until(async () => (await disabledIds(engine)).length === 9, "les 9 flous sont retirés");
    const sweep = (await engine.state()).project.sweep;
    assert.equal(sweep.done, false, "la relecture n'est plus « faite »");
    assert.equal(sweep.redo, 9);
    await page.keyboard.press("Escape");
    if (await page.locator(".sheet").count()) await page.keyboard.press("Escape");
    await page.locator(".sheet").waitFor({ state: "detached" });
    assert.match(await page.locator(".review-pane [data-redo]").innerText(), /à refaire/);
    assert.match(await page.locator(".review-pane [data-redo-text]").innerText(), /9 flous ont été retirés après votre relecture/);
    const dialog = await openAdvancedExport(page);
    assert.match(await dialog.locator("[data-redo]").innerText(), /La relecture est à refaire/);
    const line = dialog.locator('[data-recap-line="removed"]');
    assert.match(await line.innerText(), /9 flous retirés à la main/);
    assert.match(await dialog.locator('[data-recap-line="unblurred"]').innerText(), /3 détections non floutées/);
    // la ligne mène à l'endroit où l'on peut revenir dessus
    await line.click();
    const detail = page.locator('[data-recap-detail="removed"]');
    await detail.waitFor();
    assert.equal(await detail.locator("[data-put-back]").count(), 9);
    await detail.locator("[data-put-back-all]").click();
    await until(async () => (await disabledIds(engine)).length === 0, "les flous sont remis");
    await detail.locator("[data-recap-empty]").waitFor();
  }));

test("I2 (simple) : planche, retrait groupé après la relecture : « à refaire », l'export montre les retraits", () =>
  session("simple", async ({ engine, page }) => {
    await page.locator(".wiz-panel h1", { hasText: "Vous avez déjà regardé toute la vidéo" }).waitFor();
    await page.locator("[data-sheet]").click();
    if (await page.locator("[data-all]", { hasText: "Voir tous les flous" }).count()) await page.locator("[data-all]").click();
    const items = page.locator(".sheet-item");
    await until(async () => (await items.count()) === 9, "les 9 flous du logiciel sont proposés");
    for (let i = 0; i < 9; i++) await items.nth(i).click();
    await page.locator("[data-primary]", { hasText: "Retirer les 9 flous choisis" }).click();
    await until(async () => (await disabledIds(engine)).length === 9, "les 9 flous sont retirés");
    await page.locator("[data-primary]", { hasText: "J'ai terminé" }).click();
    assert.match(await page.locator("[data-redo]").innerText(), /9 flous ont été retirés depuis que vous avez regardé la vidéo/);
    await page.locator("[data-skip]").click();
    await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor();
    assert.match(await page.locator(".wiz-panel [data-redo]").innerText(), /Des flous ont été retirés depuis que vous avez regardé la vidéo/);
    const line = page.locator('[data-recap-line="removed"]');
    assert.match(await line.innerText(), /9 flous retirés à la main/);
    await line.click();
    await page.locator('[data-recap-detail="removed"] [data-put-back]').first().click();
    await until(async () => (await disabledIds(engine)).length === 8, "un flou est remis");
  }));

for (const mode of ["simple", "advanced"]) {
  test(`I2 (${mode}) : réglage plus strict après la relecture (puis rechargement) : « à refaire » et non floutés comptés`, () =>
    session(mode, async ({ page }) => {
      if (mode === "simple") {
        await page.locator(".wiz-panel [data-redo]").waitFor();
        await page.locator("[data-skip]").click();
        await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor();
        assert.match(await page.locator('[data-recap-line="unblurred"]').innerText(), /11 détections non floutées \(dont \d+ plausibles?\)/);
        await page.locator("[data-blur-all]").waitFor();
      } else {
        const dialog = await openAdvancedExport(page);
        assert.match(await dialog.locator("[data-redo]").innerText(), /La relecture est à refaire/);
        assert.match(await dialog.locator('[data-recap-line="unblurred"]').innerText(), /11 détections non floutées/);
      }
    }, async (engine) => {
      // scores minimaux montés à 0,90 (comme t13) : 7 visages et une plaque ne sont plus floutés
      const r = await engine.api("PUT", "/api/settings", { blur: { face_min_score: 0.9, plate_min_score: 0.9 } });
      assert.equal(r.body.project.sweep.done, false);
      assert.ok(r.body.project.sweep.redo >= 3);
    }));
}
