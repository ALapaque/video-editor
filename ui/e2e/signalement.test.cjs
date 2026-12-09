// I6 : pendant la relecture, « il manque un flou ici » (bouton et touche S) reste possible pendant
// un traitement (préparation de l'aperçu net…), dans les deux modes ; le signalement est retrouvé.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Pendant `on.value`, le moteur semble occupé : un traitement tourne dans toutes ses réponses.
 *  (Le moteur accepte vraiment les signalements pendant un traitement ; c'est l'interface qu'on vérifie.) */
async function fakeJob(page, on) {
  const job = { kind: "proxy", label: "Préparation de l'aperçu net", done: 10, total: 300, fps: 30, state: "running", message: "", created: null, finished: null };
  await page.route(/\/api\/(state|progress|marks|sweep)(\?|$)/, async (route) => {
    try {
      const response = await route.fetch();
      if (!on.value) return await route.fulfill({ response });
      const body = await response.json().catch(() => null);
      if (!body || !("job" in body)) return await route.fulfill({ response });
      return await route.fulfill({ response, json: { ...body, job } });
    } catch (e) {
      // page fermée en fin de test pendant une requête (enregistrement de la position) : sans objet
      if (!page.isClosed() && !/disposed|closed/i.test(String(e))) throw e;
    }
  });
}

for (const mode of ["simple", "advanced"]) {
  test(`I6 (${mode}) : un signalement posé pendant un traitement est enregistré et retrouvé`, async () => {
    const engine = await startEngine();
    let ui;
    try {
      ui = await openUi(engine, { mode });
      const { page } = ui;
      await until(async () => {
        const st = await engine.state();
        return st.job?.state !== "running" && st.project.clips.every((c) => c.proxy);
      }, "l'aperçu est prêt", 60000);
      const on = { value: false };
      await fakeJob(page, on);
      if (mode === "simple") await page.locator("[data-primary]", { hasText: "Regarder la vidéo" }).click();
      else await page.locator('[data-entry="sweep"]').click();
      await until(() => page.evaluate(() => {
        const v = document.querySelector(".frame video");
        return !!v && !v.paused && v.currentTime > 0.2;
      }), "la relecture démarre");
      on.value = true;
      // premier signalement (touche S) : sa réponse apprend à l'interface qu'un traitement tourne
      await page.locator("body").press("s");
      await until(async () => (await engine.state()).project.marks.length === 1, "le signalement de la touche S est enregistré");
      const busyShown = mode === "simple"
        ? async () => (await page.locator("[data-back]").count()) === 0 // « Retour » disparaît pendant un traitement
        : async () => {
          const reduce = page.getByRole("button", { name: "Réduire" });
          if (await reduce.count()) {
            // dialogue de progression réduit, la relecture continue (il peut se fermer entre-temps :
            // on ne l'attend pas, la boucle regarde de nouveau)
            await reduce.first().dispatchEvent("click", undefined, { timeout: 1000 }).catch(() => undefined);
            return false;
          }
          return (await page.getByRole("button", { name: "Ouvrir…" }).isDisabled()) && (await page.locator(".job-dialog, [role=dialog]").count()) === 0;
        };
      await until(busyShown, "l'interface sait qu'un traitement tourne");
      // pendant le traitement : le bouton reste actif, la touche S aussi
      const button = page.locator("[data-mark]");
      assert.equal(await button.isDisabled(), false, "le bouton n'est pas grisé pendant un traitement");
      await button.click();
      await until(async () => (await engine.state()).project.marks.length === 2, "le signalement du bouton est enregistré");
      await page.locator("body").press("s");
      await until(async () => (await engine.state()).project.marks.length === 3, "le second signalement de la touche S est enregistré");
      assert.ok(await busyShown(), "le traitement tourne toujours");
      on.value = false;
      // retrouvé ensuite, une fois le traitement fini
      if (mode === "simple") {
        await until(async () => /3 endroits signalés/.test(await page.locator(".wiz-marks").innerText()), "les trois signalements sont rappelés");
      } else {
        await page.locator(".review-pane .guided-head button", { hasText: "Quitter" }).click();
        await until(async () => /Signalements à traiter\s*3/.test(await page.locator(".review-pane").innerText()), "les trois signalements sont à traiter");
      }
      assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
    } finally {
      await ui?.close();
      await engine.stop();
    }
  });
}
