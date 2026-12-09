// Lien entre l'interface et le moteur, sur un vrai moteur (projet fabriqué, voir serveur_essai.py) :
// moteur arrêté puis relancé, réponse arrivée après une plus récente, flous de l'aperçu en échec.
// Rien ne dépend d'un délai fixe : les réponses retenues sont libérées par des événements, et les
// attentes ne bornent que le temps laissé aux nouveaux essais automatiques de l'interface.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { openUi, disabledIds, until, clickSource } = require("./outils.cjs");
const { startEngineFrom, previewsReady } = require("./outils_parcours.cjs");

const GROUP_BOX = [120, 120, 282, 160]; // 7 visages qui se touchent
const PAIR_BOX = [430, 260, 500, 282]; // 2 plaques qui se touchent

async function session(mode, work) {
  const engine = await startEngineFrom("serveur_essai.py");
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

/** Relecture lancée puis mise en pause (mode avancé) : les clics sur un flou le retirent. */
async function pausedSweep(page) {
  const paused = () => page.evaluate(() => document.querySelector(".frame video")?.paused ?? true);
  await page.locator('[data-entry="sweep"]').click();
  await until(async () => !(await paused()), "la relecture démarre");
  await page.locator('button[title="Lecture / pause (Espace)"]').click();
  await until(paused, "la relecture est en pause");
}

test("Moteur arrêté : « Flouto ne répond plus » ; relancé : l'écran disparaît et le travail est là", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, page }) => {
    await previewsReady(page, engine);
    await pausedSweep(page);
    await clickSource(page, engine, PAIR_BOX);
    await until(async () => (await disabledIds(engine)).length === 2, "deux flous retirés");
    const lost = page.locator("[data-link-lost]");
    assert.equal(await lost.count(), 0);

    await engine.halt();
    // le battement de cœur de l'interface (toutes les 5 s) voit l'arrêt sans aucun clic
    await lost.waitFor({ timeout: 20000 });
    assert.match(await lost.innerText(), /Flouto ne répond plus/);
    assert.match(await lost.innerText(), /Vos corrections sont enregistrées/);

    await engine.restart();
    await lost.getByRole("button", { name: "Réessayer maintenant" }).click();
    await lost.waitFor({ state: "detached", timeout: 20000 });
    await page.locator(".toast", { hasText: "Le moteur de Flouto a redémarré" }).waitFor();
    // la correction faite avant l'arrêt est toujours là, côté moteur comme à l'écran
    assert.deepEqual(await disabledIds(engine), engine.info.pair);
    await page.locator('button[aria-label^="Annuler : "], button[aria-label="Annuler (rien à annuler)"]').first().waitFor();
  }));

test("Une réponse arrivée après une plus récente n'écrase pas l'état affiché", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, page }) => {
    await previewsReady(page, engine);
    // Le premier retrait est traité tout de suite par le moteur, mais sa réponse n'est livrée
    // qu'après celle du second ; elle est marquée pour être reconnue si l'interface la prenait.
    let patches = 0;
    let releaseFirst;
    const secondDone = new Promise((r) => (releaseFirst = r));
    let firstDelivered = false;
    await page.route("**/api/tracks", async (route) => {
      if (route.request().method() !== "PATCH") return route.continue();
      patches += 1;
      const response = await route.fetch();
      const body = await response.json();
      if (patches === 1) {
        body.project.history.undo = "PERIME";
        await secondDone;
        await route.fulfill({ response, json: body });
        firstDelivered = true;
      } else {
        await route.fulfill({ response, json: body });
        releaseFirst();
      }
    });
    await pausedSweep(page);
    await clickSource(page, engine, PAIR_BOX); // 1er retrait (réponse retenue)
    await until(async () => (await disabledIds(engine)).length === 2, "le moteur a traité le 1er retrait");
    await clickSource(page, engine, GROUP_BOX); // 2e retrait : 7 flous, avec confirmation
    await page.locator("[data-remove-confirm]").click();
    await until(async () => (await disabledIds(engine)).length === 9, "le moteur a traité le 2e retrait");
    await until(() => firstDelivered, "la réponse retenue est livrée");
    const undo = page.locator('button[aria-label^="Annuler : "]');
    // l'état le plus récent reste affiché : l'annulation proposée est celle du dernier retrait
    await until(async () => (await undo.count()) === 1, "bouton d'annulation");
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    const label = await undo.getAttribute("aria-label");
    assert.doesNotMatch(label, /PERIME/, "la réponse périmée n'est pas affichée");
    assert.equal((await engine.state()).project.history.undo !== "PERIME", true);
    // et l'annulation remet bien les 7 visages, pas les 2 plaques
    await undo.click();
    await until(async () => (await disabledIds(engine)).length === 2, "annulation du dernier retrait");
    assert.deepEqual(await disabledIds(engine), engine.info.pair);
  }));

test("Flous de l'aperçu en échec : signalé, jamais pris pour « aucun flou », puis rattrapé", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, page }) => {
    let failing = true;
    let refused = 0;
    await page.route("**/api/zones?*", (route) => {
      if (/dropped=1/.test(route.request().url()) || !failing) return route.continue();
      refused += 1;
      return route.abort("connectionreset");
    });
    const banner = page.locator("[data-zones-unavailable]");
    await banner.waitFor({ timeout: 20000 });
    assert.match(await banner.innerText(), /Aperçu des flous indisponible/);
    assert.match(await banner.innerText(), /La vidéo enregistrée sera floutée normalement/);
    assert.equal(await page.locator("[data-link-lost]").count(), 0, "le moteur répond : pas d'écran de liaison perdue");
    assert.ok(refused >= 1);
    // la panne cesse : l'interface réessaie d'elle-même (au plus 10 s entre deux essais)
    failing = false;
    await banner.waitFor({ state: "detached", timeout: 30000 });
    assert.equal(await page.locator("[data-link-lost]").count(), 0);
  }));
