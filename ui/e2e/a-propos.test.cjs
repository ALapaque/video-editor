// « À propos », dans l'aide des deux modes : version du moteur, licence AGPL-3.0, adresse du code
// source (copiée, jamais ouverte : dans l'application de bureau, un lien remplacerait Flouto) et
// mentions des tiers, lues dans le fichier embarqué que sert le moteur (GET /api/about).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi } = require("./outils.cjs");

for (const mode of ["simple", "advanced"]) {
  test(`S2 (${mode}) : à propos : version, licence, code source, mentions des tiers`, { timeout: 60000 }, async () => {
    const engine = await startEngine();
    let ui;
    try {
      ui = await openUi(engine, { mode });
      const { page } = ui;
      await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
      const about = (await engine.api("GET", "/api/about")).body;
      assert.equal(about.license, "AGPL-3.0-or-later");
      assert.match(about.mentions, /FFmpeg/);

      await page.locator("[data-help]").click({ timeout: 30000 });
      const dialog = page.locator("[data-help-dialog]");
      await dialog.waitFor();
      const part = dialog.locator("[data-about]");
      await part.locator("[data-about-version]").waitFor();
      const version = (await part.locator("[data-about-version]").innerText()).replace(/ /g, " ");
      assert.ok(version.includes(about.version), `version affichée : ${version}`);
      assert.match(await part.locator("[data-about-license]").innerText(), /AGPL-3\.0-or-later/);
      assert.equal(await part.locator("[data-about-source]").inputValue(), about.source);

      // l'adresse se copie, la page reste celle de Flouto
      const before = page.url();
      await part.locator("[data-about-copy]").click();
      await part.locator("[data-about-copied]").waitFor();
      assert.equal(await page.evaluate(() => navigator.clipboard.readText()), about.source);
      assert.equal(page.url(), before);

      // mentions repliées, puis lues en entier
      const text = part.locator("[data-about-text]");
      assert.equal(await text.isVisible(), false);
      await part.locator("[data-about-mentions] summary").click();
      await text.waitFor();
      assert.equal(await text.textContent(), about.mentions);

      await dialog.getByRole("button", { name: "Fermer" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
    } finally {
      await ui?.close();
      await engine.stop();
    }
  });
}
