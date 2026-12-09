// Flous de l'aperçu pas encore connus : tant que le moteur n'a pas répondu, le lecteur ne laisse
// pas croire qu'il n'y a aucun flou. Réponse de /api/zones retenue (« Flous en cours de
// chargement… »), puis en échec (« Aperçu des flous indisponible »), puis rétablie (plus rien).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

async function session(mode) {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode });
    const { page } = ui;
    let phase = "hold"; // "hold" : réponses retenues ; "fail" : échec ; "pass" : réponses normales
    const held = [];
    await page.route("**/api/zones?**", async (route) => {
      if (phase === "pass") return route.continue();
      if (phase === "fail") return route.fulfill({ status: 500, json: { error: "essai : moteur injoignable" } });
      held.push(route);
    });
    await page.reload();
    // mode simple : le lecteur apparaît avec la relecture
    if (mode === "simple") await page.locator("[data-primary]", { hasText: "Regarder la vidéo" }).click();
    await page.locator(".frame canvas").first().waitFor();
    const note = page.locator("[data-zones-note]");
    await until(async () => (await note.count()) && (await note.getAttribute("data-zones-note")) === "loading", "« Flous en cours de chargement… » sur l'image");
    assert.match(await note.innerText(), /Flous en cours de chargement/);
    // pas avant une demi-seconde (pas de clignotement pendant une lecture normale) : vérifié par
    // le code (NOTE_AFTER_MS) ; ici, la mention est bien là tant que rien n'est arrivé
    phase = "fail";
    for (const r of held.splice(0)) await r.fulfill({ status: 500, json: { error: "essai : moteur injoignable" } });
    await until(async () => (await note.count()) && (await note.getAttribute("data-zones-note")) === "unavailable", "« Aperçu des flous indisponible » sur l'image");
    assert.match(await note.innerText(), /Aperçu des flous indisponible/);
    await page.locator("[data-zones-unavailable]").waitFor(); // le bandeau général reste en place
    phase = "pass";
    await until(async () => (await note.count()) === 0, "la mention disparaît quand les flous arrivent", 20000);
    assert.equal(await page.locator("[data-zones-unavailable]").count(), 0);
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

test("flous inconnus (simple) : mention sur l'image pendant le chargement puis l'échec, rien ensuite", () => session("simple"));
test("flous inconnus (avancé) : mention sur l'image pendant le chargement puis l'échec, rien ensuite", () => session("advanced"));
