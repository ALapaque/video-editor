// Règles « zéro fuite » de la relecture, vérifiées dans les deux modes (simple et avancé) sur un
// vrai moteur et un projet fabriqué (voir serveur_essai.py).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, disabledIds, until, clickSource } = require("./outils.cjs");
const fs = require("node:fs");
const path = require("node:path");

const MODES = ["simple", "advanced"];
// Le groupe de 7 visages qui se touchent (une seule tache à l'écran), en pixels de l'image source.
const GROUP_BOX = [120, 120, 282, 160];

/** Un moteur neuf et l'interface ouverte dans le mode voulu ; tout est fermé à la fin.
 *  `prepare(engine)` : préparation du dossier du projet avant l'ouverture de l'interface. */
async function session(mode, work, prepare) {
  const engine = await startEngine();
  let ui;
  try {
    if (prepare) await prepare(engine);
    ui = await openUi(engine, { mode });
    await work({ engine, page: ui.page, mode });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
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

/** Masque les flous dans l'aperçu (affichage « Rien »). */
async function hideBlurs(page, mode) {
  if (mode === "simple") {
    await page.locator("[data-play-settings]").click();
    await page.locator('[data-view="off"]').click();
    await page.locator("[data-play-close]").click();
  } else {
    await page.locator("[data-hide-blurs]").click();
  }
}

/** Bandeau affiché après un retrait d'un clic. */
function removedBanner(page, mode) {
  return mode === "simple" ? page.locator("[data-removed]") : page.locator(".removed-bar");
}

for (const mode of MODES) {
  test(`I3 (${mode}) : flous masqués, un clic sur la vidéo ne retire rien, et c'est rappelé`, () =>
    session(mode, async ({ engine, page }) => {
      await startSweep(page, mode);
      await hideBlurs(page, mode);
      const reminder = mode === "simple" ? page.locator("[data-hidden-chip]") : page.locator(".legend-item.none");
      assert.match(await reminder.innerText(), /Flous masqués/);
      await clickSource(page, engine, GROUP_BOX);
      await page.locator(".toast", { hasText: "Les flous sont masqués : un clic ne retire rien" }).waitFor();
      assert.equal(await page.locator("[data-remove-ask]").count(), 0);
      assert.deepEqual(await disabledIds(engine), [], "aucun flou retiré");
    }));

  test(`I3 (${mode}) : un groupe de 7 flous demande confirmation, puis le bandeau dit le vrai nombre et la durée`, () =>
    session(mode, async ({ engine, page }) => {
      await startSweep(page, mode);
      await clickSource(page, engine, GROUP_BOX);
      const ask = page.locator("[data-remove-ask]");
      await ask.waitFor();
      const question = await ask.innerText();
      assert.match(question, /Retirer 7 flous d'un coup \?/);
      assert.match(question, /L'un d'eux est présent sur toute la vidéo\./);
      assert.equal(await page.evaluate(() => document.querySelector(".frame video").paused), true, "la lecture attend la réponse");
      // « Les garder » : rien n'est retiré, la relecture reprend
      await page.locator("[data-remove-keep]").click();
      await ask.waitFor({ state: "detached" });
      assert.deepEqual(await disabledIds(engine), []);
      await until(() => page.evaluate(() => !document.querySelector(".frame video").paused), "la lecture reprend");
      // nouveau clic, confirmé : le groupe entier part, le bandeau dit combien et combien de temps
      await clickSource(page, engine, GROUP_BOX);
      await page.locator("[data-remove-confirm]").click();
      await until(async () => (await disabledIds(engine)).length === 7, "le groupe est retiré");
      const banner = removedBanner(page, mode);
      await banner.waitFor();
      assert.match((await banner.innerText()).replace(/\s+/g, " "), /7 flous retirés,?\s*dont un présent sur toute la vidéo/);
    }));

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
        // la liste commence par la relecture ; les alertes restantes du projet s'y ajoutent
        assert.match(await page.locator("[data-unchecked-done]").innerText(), /sans vérification complète \(relecture non faite[,)]/);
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

  test(`I8 (${mode}) : le nom proposé est libre ; un fichier existant n'est remplacé qu'après l'avoir demandé`, () => {
    let existing;
    return session(mode, async ({ engine, page }) => {
      // Le cas est reconnu par son code (« exists ») : le texte du moteur est remplacé ici par un autre.
      await page.route("**/api/render", async (route) => {
        const response = await route.fetch();
        if (response.status() !== 409) return route.fulfill({ response });
        const body = await response.json();
        return route.fulfill({ response, json: { ...body, error: "texte quelconque" } });
      });
      const renders = [];
      page.on("request", (r) => r.url().endsWith("/api/render") && renders.push(r.postDataJSON()));
      const { create, confirm } = await openExportUnchecked(page, mode);
      const name = mode === "simple" ? page.locator(".wiz-field input[type=text]") : page.locator(".export-dialog input[type=text]");
      assert.equal(await name.inputValue(), "trajet_floute_2.mp4", "nom libre proposé d'emblée");
      await confirm.check();
      // nom d'un fichier existant : le moteur refuse, l'interface demande
      await name.fill("trajet_floute.mp4");
      await create.click();
      const ask = page.locator("[data-exists]");
      await ask.waitFor();
      assert.match(await ask.innerText(), /Ce fichier existe déjà : le remplacer \?/);
      assert.equal(fs.readFileSync(existing, "utf8"), "souvenir", "le fichier existant n'est pas touché");
      // autre issue : le nom libre
      await page.locator("[data-exists-free]").click();
      await until(async () => (await engine.state()).job?.kind === "render" && (await engine.state()).job.state === "done", "la vidéo est créée", 60000);
      assert.equal(fs.readFileSync(existing, "utf8"), "souvenir");
      assert.ok(fs.statSync(path.join(engine.info.dir, "trajet_floute_2.mp4")).size > 1000);
      assert.deepEqual(renders.map((r) => [r.output, r.overwrite]), [["trajet_floute.mp4", undefined], ["trajet_floute_2.mp4", undefined]]);
    }, (engine) => {
      existing = path.join(engine.info.dir, "trajet_floute.mp4");
      fs.writeFileSync(existing, "souvenir");
    });
  });

  test(`I8 (${mode}) : « Le remplacer » renvoie la même demande avec overwrite`, () => {
    let existing;
    return session(mode, async ({ engine, page }) => {
      const renders = [];
      page.on("request", (r) => r.url().endsWith("/api/render") && renders.push(r.postDataJSON()));
      const { create, confirm } = await openExportUnchecked(page, mode);
      const name = mode === "simple" ? page.locator(".wiz-field input[type=text]") : page.locator(".export-dialog input[type=text]");
      await confirm.check();
      await name.fill("trajet_floute.mp4");
      await create.click();
      await page.locator("[data-exists-replace]").click();
      await until(async () => (await engine.state()).job?.kind === "render" && (await engine.state()).job.state === "done", "la vidéo est créée", 60000);
      assert.ok(fs.statSync(existing).size > 1000, "le fichier a été remplacé après confirmation");
      assert.deepEqual(renders.map((r) => [r.output, r.overwrite]), [["trajet_floute.mp4", undefined], ["trajet_floute.mp4", true]]);
    }, (engine) => {
      existing = path.join(engine.info.dir, "trajet_floute.mp4");
      fs.writeFileSync(existing, "souvenir");
    });
  });

  test(`I4 (${mode}) : un clic sur un groupe de flous puis « Annuler la dernière action » rend l'état de départ`, () =>
    session(mode, async ({ engine, page }) => {
      const patches = [];
      page.on("request", (r) => r.method() === "PATCH" && r.url().endsWith("/api/tracks") && patches.push(r.postDataJSON()));
      await startSweep(page, mode);
      await clickSource(page, engine, GROUP_BOX);
      await page.locator("[data-remove-confirm]").click(); // 7 flous d'un coup : confirmation (I3)
      await until(async () => (await disabledIds(engine)).length === 7, "le groupe entier est retiré");
      assert.deepEqual(await disabledIds(engine), engine.info.group);
      // une seule demande : une seule entrée dans l'historique
      assert.equal(patches.length, 1, `une seule demande au moteur, reçu : ${JSON.stringify(patches)}`);
      await undoButton(page, mode).click();
      await until(async () => (await disabledIds(engine)).length === 0, "l'annulation remet tous les flous");
      assert.deepEqual(await disabledIds(engine), []);
    }));
}
