// Bilan de certitude : après l'analyse, l'interface dit combien de flous sont sûrs et combien sont
// peu sûrs (note de certitude donnée par le moteur), et les planches montrent les flous peu sûrs,
// le moins sûr d'abord, dans les deux modes. Un projet pas encore noté retombe sur le score de
// l'analyse, sans dire que les flous ont été revus.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, disabledIds, until } = require("./outils.cjs");

/** Les neuf flous du logiciel, du moins sûr au plus sûr (voir NOTES dans serveur_essai.py). */
const ORDER = [2, 5, 3, 7, 9, 6, 4, 1, 8];

async function session(mode, noted, work) {
  const engine = await startEngine({ env: noted ? { FLOUTO_E2E_NOTES: "1" } : {} });
  let ui;
  try {
    ui = await openUi(engine, { mode });
    await work({ engine, page: ui.page });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

/** Texte d'un élément, espaces insécables remplacés par des espaces. */
async function text(locator) {
  return (await locator.innerText()).replace(/[  ]/g, " ").replace(/\s+/g, " ").trim();
}

test("bilan (moteur) : chaque flou noté porte sa note, les autres n'en ont pas", () =>
  session("simple", true, async ({ engine }) => {
    const tracks = (await engine.state()).project.tracks[engine.info.clip];
    const notes = Object.fromEntries(tracks.map((t) => [t.id, t.trust]));
    assert.equal(notes[2], 0.12);
    assert.equal(notes[8], 0.91);
    assert.equal(notes[engine.info.weak[0]], null, "un objet non flouté n'est pas noté");
    assert.equal(notes[engine.info.dash], null, "une zone désignée à la main n'est pas notée");
  }));

test("bilan (simple) : l'étape de vérification mène aux flous peu sûrs, le moins sûr d'abord ; le bilan suit les retraits", () =>
  session("simple", true, async ({ engine, page }) => {
    await page.locator(".wiz-panel h1", { hasText: "Tout ce dont le logiciel est sûr est flouté" }).waitFor({ timeout: 30000 });
    assert.match(await text(page.locator("[data-tally]")), /^Le logiciel a revu ses 9 flous de près : 4 sont sûrs \(44 %\), 5 sont peu sûrs\.$/);
    assert.match(await text(page.locator("[data-sheet]")), /Voir les 5 flous peu sûrs/);
    await page.locator("[data-sheet]").click();
    await page.locator(".wiz-panel h1", { hasText: "Les flous dont le logiciel est le moins sûr" }).waitFor();
    assert.match(
      await text(page.locator("[data-tally]")),
      /Le logiciel a revu ses 9 flous de près : 4 sont sûrs \(44 %\), 5 sont peu sûrs\. Voici les flous peu sûrs, le moins sûr d'abord\./,
    );
    const items = page.locator(".sheet-item");
    const order = () => items.evaluateAll((list) => list.map((e) => Number(e.dataset.blur)));
    await until(async () => (await items.count()) === 5, "les 5 flous peu sûrs sont proposés");
    assert.deepEqual(await order(), ORDER.slice(0, 5), "le moins sûr d'abord");
    assert.match(await text(items.nth(0)), /douteux/);
    assert.match(await text(items.nth(2)), /à vérifier/);
    // « Tous » : du moins sûr au plus sûr
    await page.locator('[data-view="all"]').click();
    await page.locator(".wiz-panel h1", { hasText: "Tous les flous" }).waitFor();
    await until(async () => (await items.count()) === 9, "les 9 flous du logiciel sont proposés");
    assert.deepEqual(await order(), ORDER);
    assert.match(await text(items.nth(8)), /^Plaque [\d:]+ sûr · 10 s$/);
    // retirer les deux flous douteux : le bilan ne compte plus qu'eux en moins
    await page.locator('[data-view="unsure"]').click();
    await until(async () => (await items.count()) === 5, "retour aux flous peu sûrs");
    await items.nth(0).click();
    await items.nth(1).click();
    await page.locator("[data-primary]", { hasText: "Retirer les 2 flous choisis" }).click();
    await until(async () => (await disabledIds(engine)).length === 2, "les 2 flous sont retirés");
    assert.deepEqual((await disabledIds(engine)).sort(), [2, 5]);
    await until(
      async () => /ses 7 flous de près : 4 sont sûrs \(57 %\), 3 sont peu sûrs/.test(await text(page.locator("[data-tally]"))),
      "le bilan suit le retrait",
    );
    assert.deepEqual(await order(), [3, 7, 9]);
    await page.locator("[data-primary]", { hasText: "J'ai terminé" }).click();
    assert.match(await text(page.locator("[data-tally]")), /^Le logiciel a revu ses 7 flous de près : 4 sont sûrs \(57 %\), 3 sont peu sûrs\.$/);
    assert.match(await text(page.locator("[data-sheet]")), /Voir les 3 flous peu sûrs/);
  }));

test("bilan (simple) : projet pas encore noté : le score de l'analyse classe les flous, rien ne dit qu'ils ont été revus", () =>
  session("simple", false, async ({ page }) => {
    await page.locator(".wiz-panel h1", { hasText: "Tout ce dont le logiciel est sûr est flouté" }).waitFor({ timeout: 30000 });
    assert.match(await text(page.locator("[data-tally]")), /^Sur les 9 flous du logiciel, tous sont sûrs\.$/);
    assert.match(await text(page.locator("[data-sheet]")), /Retirer des flous en trop d'un coup/);
    await page.locator("[data-sheet]").click();
    await page.locator(".wiz-panel h1", { hasText: "Les flous qui se voient le plus" }).waitFor();
    await page.locator('[data-view="unsure"]').click();
    assert.match(await text(page.locator("[data-none]")), /^Sur les 9 flous du logiciel, tous sont sûrs\. Il n'y a aucun flou peu sûr à regarder\.$/);
    assert.equal(await page.locator(".sheet-item").count(), 0);
  }));

test("bilan (avancé) : « Flous peu sûrs » donne le bilan et ouvre la planche, le moins sûr d'abord", () =>
  session("advanced", true, async ({ page }) => {
    const entry = page.locator('[data-entry="unsure"]');
    await entry.waitFor({ timeout: 30000 });
    assert.match(await text(entry), /Flous peu sûrs 5 Le logiciel a revu ses 9 flous de près : 4 sont sûrs \(44 %\), 5 sont peu sûrs\./);
    await entry.click();
    const sheet = page.locator(".dialog.sheet");
    await sheet.waitFor();
    assert.match(await text(sheet.locator("#sheet-title")), /Flous peu sûrs/);
    const tiles = sheet.locator(".tile");
    const order = () => tiles.evaluateAll((list) => list.map((e) => Number(e.dataset.key.split(":")[1])));
    await until(async () => (await tiles.count()) === 5, "les 5 flous peu sûrs sont sur la planche");
    assert.deepEqual(await order(), ORDER.slice(0, 5), "le moins sûr d'abord");
    const level = tiles.first().locator(".level");
    assert.match(await text(level), /douteux/);
    assert.match(await level.getAttribute("title"), /note de certitude 0,12/);
    await sheet.locator('[data-mode="all"]').click();
    await until(async () => (await tiles.count()) === 9, "les 9 flous du logiciel sont sur la planche");
    assert.deepEqual(await order(), ORDER, "du moins sûr au plus sûr");
    await sheet.locator('[data-mode="annoying"]').click();
    assert.match(await text(sheet.locator("#sheet-title")), /Flous gênants/);
  }));

test("bilan (avancé) : projet pas encore noté : aucun flou peu sûr, l'entrée le dit sans s'ouvrir", () =>
  session("advanced", false, async ({ page }) => {
    const entry = page.locator('[data-entry="unsure"]');
    await entry.waitFor({ timeout: 30000 });
    assert.match(await text(entry), /Flous peu sûrs 0 Sur les 9 flous du logiciel, tous sont sûrs\./);
    assert.equal(await entry.isDisabled(), true);
  }));
