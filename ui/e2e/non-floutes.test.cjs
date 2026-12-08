// I5 + Z4 : l'interface ne dit plus « tout est flouté » quand des objets vus ne le sont pas ; en
// mode simple, les plus plausibles sont proposés avec « Flouter » et « Ce n'est rien ».
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Score minimal des visages relevé à 0,75 : deux visages du groupe (0,72 et 0,735, présents 8 s,
 *  assez grands) ne sont plus floutés mais restent plausibles ; les trois petits (0,25) restent
 *  écartés, peu plausibles. */
async function session(mode, work) {
  const engine = await startEngine();
  let ui;
  try {
    const r = await engine.api("PUT", "/api/settings", { blur: { face_min_score: 0.75 } });
    assert.equal(r.status, 200);
    const u = r.body.project.unblurred[engine.info.clip];
    assert.deepEqual([...u.dropped].sort(), [1, 2], "le moteur compte les deux visages plausibles");
    assert.deepEqual(u.plausible.map((p) => p.track), [2, 1], "le plus plausible d'abord");
    ui = await openUi(engine, { mode });
    await work({ engine, page: ui.page });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

async function trackOf(engine, id) {
  return (await engine.state()).project.tracks[engine.info.clip].find((t) => t.id === id);
}

test("I5 (simple) : la phrase dit ce qui n'est pas flouté ; « Flouter » et « Ce n'est rien » sur les objets plausibles", () =>
  session("simple", async ({ engine, page }) => {
    await page.locator(".wiz-panel h1", { hasText: "Tout ce dont le logiciel est sûr est flouté" }).waitFor();
    assert.match(await page.locator("[data-unsure]").innerText(), /5 détections moins sûres ne le sont pas/);
    assert.equal(await page.getByText("Tout ce que le logiciel a trouvé est flouté").count(), 0);
    await page.locator("[data-doubts]", { hasText: "Voir les 2 objets vus mais non floutés" }).click();
    const items = page.locator("[data-doubt]");
    await until(async () => (await items.count()) === 2, "les deux objets plausibles sont proposés");
    assert.deepEqual(await items.evaluateAll((l) => l.map((e) => e.dataset.doubt)), ["2", "1"], "le plus plausible d'abord");
    assert.match(await items.first().innerText(), /Visage possible[\s\S]*non flouté/);
    await items.first().locator("[data-doubt-blur]").click();
    await until(async () => (await trackOf(engine, 2)).forced, "« Flouter » force la piste");
    await until(async () => (await items.count()) === 1, "l'objet flouté quitte la liste");
    await items.first().locator("[data-doubt-nothing]").click();
    await until(async () => (await trackOf(engine, 1)).disabled, "« Ce n'est rien » écarte la piste");
    await page.locator("[data-doubts-none]").waitFor();
    assert.equal((await engine.state()).project.unblurred[engine.info.clip].count, 0);
    await page.locator("[data-doubts-done]").click();
    await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor();
  }));

test("I5 (simple) : après la relecture, les objets plausibles sont proposés avant l'enregistrement", () =>
  session("simple", async ({ page }) => {
    await page.locator("[data-primary]", { hasText: "Regarder la vidéo" }).click();
    await page.locator("[data-next]").click(); // « Passer à la suite »
    // les alertes éventuelles d'abord (« Oui, c'est bon »), puis la liste
    await until(async () => {
      const ok = page.locator("[data-count=risks] ~ .wiz-actions [data-primary], .wiz-panel [data-primary]", { hasText: "Oui, c'est bon" });
      if (await ok.count()) await ok.first().click().catch(() => undefined);
      return (await page.locator("[data-doubt]").count()) === 2;
    }, "la liste est proposée sur le chemin principal");
    assert.match(await page.locator("[data-doubts-done]").innerText(), /Continuer sans les flouter/);
  }));

test("I5 (avancé) : la phrase dit ce qui n'est pas flouté, la planche des non floutés met les plausibles d'abord", () =>
  session("advanced", async ({ page }) => {
    const note = page.locator("[data-sure-note]");
    await note.waitFor();
    assert.match(await note.innerText(), /Tout ce dont le logiciel est sûr est flouté ; 5 détections moins sûres ne le sont pas/);
    const card = page.locator('[data-entry="almost"]');
    assert.match((await card.innerText()).replace(/\s+/g, " "), /Non floutés à regarder 5 .*2 ressemblent à un vrai visage/);
    await card.click();
    const tiles = page.locator(".sheet .tile-pick");
    await until(async () => (await tiles.count()) === 5, "la planche montre les 5 objets");
  }));
