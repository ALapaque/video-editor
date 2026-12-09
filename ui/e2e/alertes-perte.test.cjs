// Libellés simples des alertes « le flou s'arrête (ou commence) en pleine image », reconnues par
// le code que donne le moteur (`project.reason_codes`), jamais par leur texte. Le projet d'essai a
// cinq visages du groupe dont le flou s'arrête à 8 s en pleine image.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

// espaces ordinaires ou insécables (le mode simple lie les mots courts et la ponctuation)
const PLAIN = new RegExp("Le flou s'arrête alors que l'objet est peut-être encore visible : regardez la suite\\.".replace(/ /g, "\\s*"));

async function session(mode, work, codes) {
  const engine = await startEngine();
  let ui;
  try {
    const st = await engine.state();
    assert.ok(Object.values(st.project.reason_codes).includes("lost_end"), "le moteur donne le code de l'alerte");
    assert.ok(st.project.review.some((r) => r.risk && r.reasons.some((x) => st.project.reason_codes[x] === "lost_end")));
    ui = await openUi(engine, { mode });
    if (codes) {
      // le texte de la raison change, son code reste : le libellé simple suit le code
      const page = ui.page;
      await page.route("**/api/state*", async (route) => {
        let response;
        try {
          response = await route.fetch();
        } catch (e) {
          if (page.isClosed() || /disposed|closed/i.test(String(e))) return; // fin du test
          throw e;
        }
        const body = await response.json();
        const map = body.project?.reason_codes;
        if (map) {
          const swap = (x) => (map[x] ? `${x} (texte modifié)` : x);
          for (const r of body.project.review) {
            r.reasons = r.reasons.map(swap);
            for (const k of Object.keys(r.reasons_by_track ?? {})) r.reasons_by_track[k] = r.reasons_by_track[k].map(swap);
          }
          body.project.reason_codes = Object.fromEntries(Object.entries(map).map(([k, v]) => [swap(k), v]));
        }
        await route.fulfill({ response, json: body }).catch((e) => {
          if (!page.isClosed() && !/disposed|closed/i.test(String(e))) throw e;
        });
      });
      await ui.page.reload();
    }
    await work(ui.page);
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

test("alerte de perte (simple) : phrase simple, pas la phrase générale", () =>
  session("simple", async (page) => {
    await page.locator("[data-primary]", { hasText: "Regarder la vidéo" }).click();
    await page.locator("[data-next]").click(); // « Passer à la suite » : les alertes
    const lead = page.locator(".wiz-panel .wiz-lead", { hasText: PLAIN });
    await until(async () => (await lead.count()) > 0, "la phrase simple de l'alerte est affichée");
    assert.equal(await page.getByText("Quelque chose peut rester visible ici.").count(), 0);
  }));

test("alerte de perte (avancé) : phrase simple, reconnue au code même si le texte change", () =>
  session("advanced", async (page) => {
    await page.locator('[data-entry="alerts"]').click();
    const why = page.locator(".why li", { hasText: PLAIN });
    await until(async () => (await why.count()) > 0, "la phrase simple de l'alerte est affichée");
    assert.match(await why.first().getAttribute("title"), /texte modifié/, "la raison brute reste en infobulle");
  }, true));
