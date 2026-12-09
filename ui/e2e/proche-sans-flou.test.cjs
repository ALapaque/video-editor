// Passages « personne ou véhicule proche sans flou » (lot L2, étape 3), dans les deux modes : ils
// n'ont aucun flou (comme les passages illisibles) ; ils montrent la raison du moteur, un libellé
// court (« Personne proche sans flou », « Véhicule proche sans flou ») et deux réponses, « J'ai
// regardé, rien à flouter » et « Ajouter un flou ici », sans bouton pour retirer un flou. Ils sont
// reconnus au champ `near` (ou au code de leur raison), jamais à la phrase. Le moteur d'essai les
// fabrique avec FLOUTO_E2E_NEAR=person (une personne à 5 s) ou vehicle (un véhicule à 8 s) : voir
// serveur_essai.py.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

const text = async (locator) => (await locator.innerText()).replace(/[  \s]+/g, " ").trim();

async function session(mode, near, work, { init = null, route = null } = {}) {
  const engine = await startEngine({ env: { FLOUTO_E2E_NEAR: near } });
  let ui;
  try {
    ui = await openUi(engine, { mode, init });
    if (route) {
      await route(ui.page);
      await ui.page.reload(); // l'état est redemandé à travers la réponse modifiée
    }
    await work({ engine, page: ui.page });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

/** Passages « proche » du projet, lus auprès du moteur. */
async function nearItems(engine) {
  const st = await engine.state();
  return st.project.review.filter((r) => r.near).map((r) => ({ ...r, code: st.project.reason_codes[r.reasons[0]] }));
}

/** Ouvre la file des alertes et avance (« Plus tard ») jusqu'au passage `near` voulu. */
async function reach(page, mode, near) {
  if (mode === "simple") {
    await page.locator("[data-skip]", { hasText: "Passer cette étape" }).click({ timeout: 30000 });
    await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor({ timeout: 30000 });
    await page.locator("[data-see-left]").click();
  } else {
    await page.locator('[data-entry="alerts"]').click({ timeout: 30000 });
  }
  const shown = page.locator(mode === "simple" ? `.wiz-panel h1[data-near="${near}"]` : `.review-pane [data-near="${near}"]`);
  const later = page.locator(mode === "simple" ? ".wiz-panel [data-later]" : ".review-pane .nav button", { hasText: "Plus tard" });
  for (let i = 0; i < 12 && !(await shown.count()); i++) {
    const before = await text(page.locator(mode === "simple" ? "[data-count=risks]" : ".card-pos"));
    await later.click();
    await until(async () => (await shown.count()) || (await text(page.locator(mode === "simple" ? "[data-count=risks]" : ".card-pos"))) !== before, "passage suivant");
  }
  await shown.waitFor({ timeout: 5000 });
  return page.locator(mode === "simple" ? ".wiz-panel" : ".review-pane .card");
}

for (const near of ["person", "vehicle"]) {
  test(`L2 : le moteur d'essai fabrique un passage « proche sans flou » (${near}), sans flou, avec son code`, { timeout: 60000 }, async () => {
    const engine = await startEngine({ env: { FLOUTO_E2E_NEAR: near } });
    try {
      const items = await nearItems(engine);
      assert.deepEqual(items.map((r) => [r.near, r.code, r.tracks.length, r.risk]), [[near, `near_${near}`, 0, true]]);
    } finally {
      await engine.stop();
    }
  });
}

for (const mode of ["simple", "advanced"]) {
  test(`L2 (${mode}) : personne proche sans flou : libellé, raison du moteur, « J'ai regardé, rien à flouter », aucun retrait de flou`, { timeout: 90000 }, () =>
    session(mode, "person", async ({ engine, page }) => {
      const [person] = (await nearItems(engine)).filter((r) => r.near === "person");
      const card = await reach(page, mode, "person");
      assert.equal(await text(card.locator('[data-near="person"]')), "Personne proche sans flou");
      assert.ok((await text(card)).includes(person.reasons[0]), "la raison du moteur est affichée telle quelle");
      assert.equal(await text(card.locator("[data-near-ok]")), mode === "simple" ? "J'ai regardé, rien à flouter" : "J'ai regardé, rien à flouter Entrée");
      assert.equal(await text(card.locator("[data-near-add]")), "Ajouter un flou ici");
      // aucun flou dans ce passage : rien à retirer
      assert.doesNotMatch(await text(card), /Un flou est en trop|Ce n'est pas à flouter|Il manque un flou/);
      await card.locator("[data-near-ok]").click();
      await until(async () => (await engine.state()).project.review.find((r) => r.key === person.key)?.done === true, "passage noté regardé par le moteur");
    }));

  test(`L2 (${mode}) : véhicule proche sans flou : « Ajouter un flou ici » ouvre l'outil d'ajout, à cet instant`, { timeout: 90000 }, () =>
    session(mode, "vehicle", async ({ engine, page }) => {
      const card = await reach(page, mode, "vehicle");
      assert.equal(await text(card.locator('[data-near="vehicle"]')), "Véhicule proche sans flou");
      await card.locator("[data-near-add]").click();
      if (mode === "simple") await page.locator(".wiz-panel h1", { hasText: "Entourez ce qui doit être flouté" }).waitFor();
      else await page.locator(".review-pane .substate", { hasText: "Il manque un flou" }).waitFor();
      // la vidéo est arrêtée dans le passage du véhicule (vers 8 s), le temps de tracer
      const video = () => page.evaluate(() => {
        const el = document.querySelector(".frame video");
        return { t: el.currentTime, paused: el.paused };
      });
      await until(async () => (await video()).paused, "lecture arrêtée pour tracer");
      const v = await video();
      assert.ok(v.t > 7 && v.t < 10, `instant du passage (${v.t})`);
      if (mode === "advanced") {
        // le rectangle tracé devient un flou qui couvre le passage
        const before = Object.values((await engine.state()).project.tracks).flat().length;
        const canvas = await page.locator(".frame canvas").first().boundingBox();
        const at = (fx, fy) => [canvas.x + canvas.width * fx, canvas.y + canvas.height * fy];
        await page.mouse.move(...at(0.05, 0.62));
        await page.mouse.down();
        await page.mouse.move(...at(0.3, 0.95), { steps: 6 });
        await page.mouse.up();
        // l'outil habituel demande : flou fixe ou qui suit
        await page.locator(".modal button", { hasText: "Flou fixe" }).click();
        await until(async () => {
          const tracks = Object.values((await engine.state()).project.tracks).flat();
          return tracks.length > before && tracks.some((t) => t.kind === "manual" && !t.disabled);
        }, "flou ajouté par le moteur");
      }
    }));
}

test("L2 (advanced) : reconnu au champ `near`, même si la phrase du moteur change", { timeout: 90000 }, () =>
  session("advanced", "person", async ({ page }) => {
    await page.locator('[data-entry="alerts"]').waitFor({ timeout: 30000 });
    const card = await reach(page, "advanced", "person");
    assert.match(await text(card), /texte quelconque/);
    assert.equal(await text(card.locator('[data-near="person"]')), "Personne proche sans flou");
  }, {
    route: async (page) => page.route(/\/api\/state(\?|$)/, async (route) => {
      const response = await route.fetch();
      const body = await response.json().catch(() => null);
      if (!body?.project?.review?.length) return route.fulfill({ response });
      // phrase quelconque, sans code connu : seul le champ `near` reste pour le reconnaître
      const review = body.project.review.map((r) => (r.near === "person" ? { ...r, reasons: ["texte quelconque"] } : r));
      return route.fulfill({ response, json: { ...body, project: { ...body.project, review } } });
    }),
  }));
