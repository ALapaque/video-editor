// Aide, dans les deux modes : « Copier le diagnostic » met dans le presse-papiers le texte du
// moteur (versions, modèles, fin du journal, rien de la vidéo, dossier personnel abrégé),
// « Ouvrir le dossier du journal » dit où il est, et « Préparer l'utilisation hors ligne »
// annonce la place nécessaire avant de télécharger.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const os = require("node:os");
const { startEngine, openUi } = require("./outils.cjs");

for (const mode of ["simple", "advanced"]) {
  test(`K1 (${mode}) : aide : diagnostic copié, dossier du journal, place annoncée pour le hors ligne`, { timeout: 60000 }, async () => {
    const engine = await startEngine();
    let ui;
    try {
      ui = await openUi(engine, { mode });
      const { page } = ui;
      await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
      await page.locator("[data-help]").click({ timeout: 30000 });
      const dialog = page.locator("[data-help-dialog]");
      await dialog.waitFor();
      const copy = dialog.locator("[data-copy-diagnostic]");
      await page.waitForFunction(() => !document.querySelector("[data-copy-diagnostic]")?.disabled);
      await copy.click();
      await dialog.locator("[data-copied]").waitFor();
      const copied = await page.evaluate(() => navigator.clipboard.readText());
      const expected = (await engine.api("GET", "/api/diagnostic")).body.text;
      assert.equal(copied.split("\n").slice(0, 3).join("\n"), expected.split("\n").slice(0, 3).join("\n"));
      assert.match(copied, /^Flouto \S+ — Python /);
      assert.match(copied, /dernières lignes du journal/);
      if (os.homedir() !== "/") assert.ok(!copied.includes(`${os.homedir()}/`), "dossier personnel abrégé");
      await dialog.locator("[data-open-log]").click();
      assert.match(await dialog.locator("[data-log-folder]").innerText(), /journal/);
      // les modèles manquent dans ce moteur d'essai : la place est annoncée avant tout téléchargement
      const needs = dialog.locator("[data-offline-needs]");
      assert.match((await needs.innerText()).replace(/ /g, " "), /Pour travailler sans Internet, Flouto doit télécharger \d+ modèles? : environ \d/);
      assert.equal(await dialog.locator("[data-offline-start]").isVisible(), true);
      await dialog.getByRole("button", { name: "Fermer" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
    } finally {
      await ui?.close();
      await engine.stop();
    }
  });
}
