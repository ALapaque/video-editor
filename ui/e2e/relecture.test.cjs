// Règles « zéro fuite » de la relecture, vérifiées dans les deux modes (simple et avancé) sur un
// vrai moteur et un projet fabriqué (voir serveur_essai.py).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, disabledIds, until, clickSource } = require("./outils.cjs");

const MODES = ["simple", "advanced"];
// Le groupe de 7 visages qui se touchent (une seule tache à l'écran), en pixels de l'image source.
const GROUP_BOX = [120, 120, 282, 160];

/** Un moteur neuf et l'interface ouverte dans le mode voulu ; tout est fermé à la fin. */
async function session(mode, work) {
  const engine = await startEngine();
  const ui = await openUi(engine, { mode });
  try {
    await work({ engine, page: ui.page, mode });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui.close();
    await engine.stop();
  }
}

/** Lance la relecture complète et attend que la vidéo défile. */
async function startSweep(page, mode) {
  if (mode === "simple") await page.locator("[data-primary]", { hasText: "Regarder la vidéo" }).click();
  else await page.locator('[data-entry="sweep"]').click();
  await until(() => page.evaluate(() => {
    const v = document.querySelector(".frame video");
    return !!v && !v.paused && v.currentTime > 0.2;
  }), "la relecture démarre");
}

/** Bouton « Annuler la dernière action » du haut de l'écran. */
function undoButton(page, mode) {
  return mode === "simple" ? page.locator("[data-undo]") : page.locator('button[aria-label^="Annuler : "]');
}

/** Ouvre l'écran (simple) ou le dialogue (avancé) d'export sans avoir regardé la vidéo. */
async function openExportUnchecked(page, mode) {
  if (mode === "simple") {
    await page.locator("[data-skip]", { hasText: "Passer cette étape" }).click();
    await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor();
    return { create: page.locator("[data-primary]", { hasText: "Créer la vidéo" }), confirm: page.locator("[data-confirm]") };
  }
  await page.locator('nav.steps button[title$=": Export"]').click();
  assert.equal(await page.locator("nav.steps button.done", { hasText: "Vérification" }).count(), 0, "pas de ✓ sur la vérification");
  await page.getByRole("button", { name: /^Exporter/ }).first().click();
  const dialog = page.locator(".export-dialog");
  await dialog.waitFor();
  return { create: dialog.locator("button.primary"), confirm: dialog.getByLabel("J'exporte quand même") };
}

for (const mode of MODES) {
  test(`I7 (${mode}) : sans relecture, créer la vidéo demande « quand même » ; l'étape est « passée » et c'est rappelé à la fin`, () =>
    session(mode, async ({ engine, page }) => {
      const { create, confirm } = await openExportUnchecked(page, mode);
      assert.equal(await create.isDisabled(), true, "le bouton de création est inactif tant que rien n'est coché");
      if (mode === "simple") {
        const skipped = page.locator("[data-step-skipped]");
        assert.match(await skipped.innerText(), /Vérification\s*·\s*passée/);
        assert.equal(await skipped.locator(".icon").count(), 1);
        assert.equal(await page.locator(".wstep.done", { hasText: "Vérification" }).count(), 0, "pas de ✓ sur une étape passée");
      }
      await confirm.check();
      assert.equal(await create.isEnabled(), true);
      await create.click();
      await until(async () => (await engine.state()).job?.kind === "render" && (await engine.state()).job.state === "done", "la vidéo est créée", 60000);
      if (mode === "simple") {
        await page.locator(".wiz-panel h1", { hasText: "Votre vidéo est prête" }).waitFor();
        assert.match(await page.locator("[data-unchecked-done]").innerText(), /sans vérification complète \(relecture non faite\)/);
      }
    }));

  test(`I12 (${mode}) : la vidéo de contrôle (non floutée) n'est jamais gardée cochée et le bouton le dit`, () =>
    session(mode, async ({ page }) => {
      if (mode === "simple") {
        // l'assistant n'offre pas la vidéo de contrôle : la demande envoyée ne la réclame jamais
        const { create, confirm } = await openExportUnchecked(page, mode);
        await confirm.check();
        const [request] = await Promise.all([page.waitForRequest((r) => r.url().endsWith("/api/render")), create.click()]);
        assert.equal(request.postDataJSON().debug, false);
        return;
      }
      let { create } = await openExportUnchecked(page, mode);
      const dialog = page.locator(".export-dialog");
      const debugBox = () => dialog.getByLabel(/Vidéo de contrôle/);
      const details = async () => {
        if (!(await debugBox().count())) await dialog.getByRole("button", { name: "Réglages détaillés" }).click();
      };
      await details();
      assert.equal(await create.innerText(), "Exporter");
      await debugBox().check();
      assert.equal((await create.innerText()).trim(), "Créer la vidéo de contrôle (non floutée)");
      await dialog.getByRole("button", { name: "Annuler", exact: true }).click();
      await dialog.waitFor({ state: "detached" });
      ({ create } = await openExportUnchecked(page, mode));
      await details();
      assert.equal(await debugBox().isChecked(), false, "la case est décochée à la réouverture");
      assert.equal((await create.innerText()).trim(), "Exporter");
    }));

  test(`I4 (${mode}) : un clic sur un groupe de flous puis « Annuler la dernière action » rend l'état de départ`, () =>
    session(mode, async ({ engine, page }) => {
      const patches = [];
      page.on("request", (r) => r.method() === "PATCH" && r.url().endsWith("/api/tracks") && patches.push(r.postDataJSON()));
      await startSweep(page, mode);
      await clickSource(page, engine, GROUP_BOX);
      await until(async () => (await disabledIds(engine)).length === 7, "le groupe entier est retiré");
      assert.deepEqual(await disabledIds(engine), engine.info.group);
      // une seule demande : une seule entrée dans l'historique
      assert.equal(patches.length, 1, `une seule demande au moteur, reçu : ${JSON.stringify(patches)}`);
      await undoButton(page, mode).click();
      await until(async () => (await disabledIds(engine)).length === 0, "l'annulation remet tous les flous");
      assert.deepEqual(await disabledIds(engine), []);
    }));
}
