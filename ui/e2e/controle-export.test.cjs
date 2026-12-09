// Contrôle de la vidéo exportée et compte rendu, dans les deux modes (lot L2, étape 1) : pendant
// le contrôle, l'écran dit que la vidéo est écrite et le bouton d'arrêt « Passer le contrôle »
// (sans « la vidéo sera abandonnée ») ; à la fin, le bloc du contrôle, choisi par son code, avec
// la phrase du moteur telle quelle ; les instants restés nets mènent à la vérification, tête de
// lecture à l'instant ; le compte rendu est nommé ; rien de tout cela pour un extrait d'essai ni
// pour la vidéo de contrôle. Le résultat du contrôle est choisi par FLOUTO_E2E_CHECK (voir
// serveur_essai.py) : sans modèle, le vrai contrôle rend toujours `check_failed`.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Texte affiché, espaces insécables lus comme des espaces, blancs réduits. */
const text = async (locator) => (await locator.innerText()).replace(/[  \s]+/g, " ").trim();

async function session(mode, check, work) {
  const engine = await startEngine({ env: check ? { FLOUTO_E2E_CHECK: check } : {} });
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

/** Ouvre l'écran (simple) ou le dialogue (avancé) d'export, coche « quand même » (la relecture
 *  n'est pas faite) et renvoie le bouton qui lance l'export complet. */
async function openExport(page, mode) {
  if (mode === "simple") {
    await page.locator("[data-skip]", { hasText: "Passer cette étape" }).click({ timeout: 30000 });
    await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor({ timeout: 30000 });
    await page.locator("[data-confirm]").check();
    return page.locator("[data-primary]", { hasText: "Créer la vidéo floutée" });
  }
  await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
  await page.locator('nav.steps button[title$=": Export"]').click();
  await page.getByRole("button", { name: /^Exporter/ }).first().click();
  const dialog = page.locator(".export-dialog");
  await dialog.waitFor();
  await dialog.getByLabel("J'exporte quand même").check();
  return dialog.locator("[data-export]");
}

/** Le moteur en est au contrôle : vidéo écrite, tâche toujours en cours. */
function checkStage(engine) {
  return until(async () => {
    const job = (await engine.state()).job;
    return job?.kind === "render" && job.state === "running" && job.stage === "check" && job.export?.pending ? job : null;
  }, "contrôle de la vidéo exportée en cours", 60000);
}
/** Fin de l'export (contrôle et compte rendu compris). */
function exportDone(engine) {
  return until(async () => {
    const job = (await engine.state()).job;
    return job?.kind === "render" && job.state !== "running" ? job : null;
  }, "fin de l'export", 60000);
}
/** Lâche le faux détecteur qui attend (« attendre ») : le contrôle peut finir. */
const release = (engine) => fs.writeFileSync(path.join(engine.info.dir, "lacher"), "");
/** Instant de la vidéo affichée, et si elle est en pause. */
const video = (page) => page.evaluate(() => {
  const v = document.querySelector(".frame video");
  return v ? { t: v.currentTime, paused: v.paused } : { t: -1, paused: true };
});
/** Où s'affiche le résultat : la page de l'assistant, ou le dialogue de progression. */
const where = (page, mode) => page.locator(mode === "simple" ? ".wiz-panel" : ".job-dialog");

for (const mode of ["simple", "advanced"]) {
  test(`L2 (${mode}) : contrôle en cours, « Passer le contrôle » sans confirmation ; la vidéo reste, la phrase du moteur s'affiche`, { timeout: 120000 }, () =>
    session(mode, "trouve,attendre", async ({ engine, page }) => {
      const create = await openExport(page, mode);
      await create.click();
      const running = await checkStage(engine);
      assert.equal(running.fps, 0);
      const box = where(page, mode);
      // l'écran le dit dans les deux modes : vidéo écrite, contrôle en cours, sans temps restant inventé
      const phase = box.locator(mode === "simple" ? ".wiz-phase" : ".job-phase");
      await until(async () => (await text(phase)) === "Vidéo écrite. Contrôle de la vidéo exportée…", "phrase du contrôle");
      const shown = await text(box);
      assert.doesNotMatch(shown, /Calcul du temps restant|Écriture de la vidéo/);
      if (mode === "simple") {
        assert.equal(await text(page.locator(".wiz-panel h1")), "Contrôle de la vidéo créée…");
        // la page peut avoir encore l'état d'avant la première image (« Préparation du contrôle… ») :
        // le faux détecteur retient le contrôle après la première image, état durable qu'on attend
        await until(async () => /^\d+ images? regardées? sur \d+$/.test(await text(page.locator(".wiz-left"))), "images regardées");
      } else {
        assert.equal(await text(page.locator("[data-job-cancel]")), "Passer le contrôle", "indicateur réduit aussi");
      }
      const stop = box.locator("[data-cancel]");
      assert.equal(await text(stop), "Passer le contrôle");
      await stop.click();
      // aucune confirmation « la vidéo sera abandonnée » : la demande part tout de suite
      assert.equal(await box.locator(".confirm").count(), 0);
      assert.doesNotMatch(await text(box), /abandonnée/);
      release(engine);
      const job = await exportDone(engine);
      assert.equal(job.state, "done", job.message);
      assert.equal(job.result, "video");
      assert.ok(fs.existsSync(job.output), "la vidéo écrite est gardée");
      const { check, report } = job.export;
      assert.equal(check.code, "check_failed");
      // à la fin : note neutre, phrase du moteur telle quelle, compte rendu nommé (le nom, pas le chemin)
      const end = where(page, mode);
      const failed = end.locator('[data-check="check_failed"]');
      await failed.waitFor({ timeout: 30000 });
      assert.equal(await text(failed.locator("[data-check-message]")), check.message);
      assert.equal(await failed.getAttribute("role"), "status");
      assert.equal(await end.locator('[role="alert"]').count(), 0);
      assert.ok(report && fs.existsSync(report), "compte rendu écrit");
      assert.equal(await text(end.locator("[data-report]")), `Compte rendu écrit à côté de la vidéo : ${path.basename(report)}`);
      if (mode === "simple") assert.equal(await text(page.locator(".wiz-panel h1")), "Votre vidéo est prête");
      else assert.equal(await text(page.locator("#job-title")), "Export terminé");
    }));

  test(`L2 (${mode}) : quelque chose reste net : alerte, instants (10 puis « et N autres »), « Voir ces instants » mène à la vérification à l'instant`, { timeout: 120000 }, () =>
    session(mode, mode === "advanced" ? "trouve,attendre" : "trouve", async ({ engine, page }) => {
      const create = await openExport(page, mode);
      await create.click();
      if (mode === "advanced") {
        // dialogue réduit pendant le contrôle : l'alerte de la fin le rouvre (elle ne peut pas passer inaperçue)
        await checkStage(engine);
        await page.locator(".job-dialog [data-main]", { hasText: "Réduire" }).click();
        await page.locator(".job-dialog").waitFor({ state: "detached" });
        release(engine);
      }
      const job = await exportDone(engine);
      assert.equal(job.state, "done", job.message);
      const { check } = job.export;
      assert.equal(check.code, "check_found");
      const box = where(page, mode);
      const alert = box.locator('[data-check="check_found"]');
      await alert.waitFor({ timeout: 30000 });
      assert.equal(await alert.getAttribute("role"), "alert");
      assert.equal(await text(alert.locator("[data-check-message]")), check.message);
      assert.match(await text(alert.locator("[data-check-todo]")), /Ne publiez pas la vidéo déjà écrite sans avoir regardé ces instants\./);
      // instants : un par genre d'objet et par seconde affichée, 10 au plus, puis « et N autres »
      const distinct = new Set(check.found.map((f) => `${f.kind}@${Math.floor(f.time)}`)).size;
      assert.ok(distinct > 10, `assez d'instants pour en cacher (${distinct})`);
      const buttons = alert.locator("[data-found]");
      assert.equal(await buttons.count(), 10);
      assert.equal(await text(alert.locator("[data-found-more]")), `et ${distinct - 10} autres`);
      assert.equal(await text(buttons.nth(0)), "visage à 0:00");
      assert.equal(await text(buttons.nth(1)), "plaque à 0:00");
      // bouton principal : « Voir ces instants » ; « Ouvrir le dossier » passe en second
      const main = mode === "simple" ? page.locator("[data-primary]") : page.locator(".job-dialog [data-main]");
      assert.equal(await text(main), "Voir ces instants");
      if (mode === "simple") {
        assert.equal(await text(page.locator(".wiz-panel h1")), "Votre vidéo est enregistrée, mais quelque chose reste net");
        assert.equal(await page.locator("[data-reveal]").count(), 1);
        assert.equal(await page.locator("[data-reveal][data-primary]").count(), 0);
      } else assert.equal(await text(page.locator("#job-title")), "Export terminé : quelque chose reste net");

      // un instant précis : la fin d'export se ferme, la vérification s'ouvre, en pause à cet instant
      const pick = buttons.nth(5);
      const at = Number(await pick.getAttribute("data-found-time"));
      assert.ok(at > 1, "un instant plus loin que le début");
      await pick.click();
      if (mode === "simple") {
        await until(async () => (await page.locator(".wiz").getAttribute("data-phase")) === "sweep", "relecture ouverte");
      } else {
        await page.locator(".job-dialog").waitFor({ state: "detached" });
        await page.locator(".review-pane").waitFor();
      }
      await until(async () => {
        const v = await video(page);
        return v.paused && Math.abs(v.t - at) < 0.1;
      }, async () => `tête de lecture à ${at} s (vidéo : ${JSON.stringify(await video(page))})`);
      // les instants restent sous la main pendant la correction
      const bar = page.locator("[data-found-bar]");
      await bar.waitFor();
      assert.equal(await bar.locator("[data-found]").count(), 10);
      const other = bar.locator("[data-found]").nth(8);
      const later = Number(await other.getAttribute("data-found-time"));
      await other.click();
      await until(async () => Math.abs((await video(page)).t - later) < 0.1, `tête de lecture à ${later} s`);
      // fermée, la liste ne revient pas
      await bar.locator("[data-found-close]").click();
      await bar.waitFor({ state: "detached" });
    }));
}

// Vidéo écrite, détecteur en cours de chargement (quelques secondes sur une vraie machine) : la
// tâche porte encore les nombres de l'écriture (300 images sur 300). L'écran ne les montre pas : il
// dit que le contrôle se prépare, à 0 %, et l'arrêt ne fait déjà que passer le contrôle.
for (const mode of ["simple", "advanced"]) {
  test(`L2 (${mode}) : avant la première image regardée : « Préparation du contrôle… », 0 %, sans les nombres de l'écriture`, { timeout: 120000 }, () =>
    session(mode, "rien,preparer", async ({ engine, page }) => {
      const create = await openExport(page, mode);
      await create.click();
      const waiting = await until(async () => {
        const job = (await engine.state()).job;
        return job?.kind === "render" && job.state === "running" && job.export?.pending ? job : null;
      }, "vidéo écrite, contrôle en préparation", 60000);
      assert.notEqual(waiting.stage, "check", "le détecteur n'est pas encore chargé");
      assert.ok(waiting.total > 100 && waiting.done > 100, `nombres de l'écriture (${waiting.done} / ${waiting.total})`);
      assert.ok(fs.existsSync(waiting.export.output), "la vidéo est déjà écrite");
      const box = where(page, mode);
      const phase = box.locator(mode === "simple" ? ".wiz-phase" : ".job-phase");
      await until(async () => (await text(phase)) === "Vidéo écrite. Contrôle de la vidéo exportée…", "phrase du contrôle");
      if (mode === "simple") {
        assert.equal(await text(page.locator(".wiz-left")), "Préparation du contrôle…");
        assert.equal(await text(page.locator(".wiz-percent")), "0 %");
      } else {
        assert.equal(await text(box.locator(".job-percent")), "0 %");
        assert.equal(await text(box.locator(".job-facts")), "Images regardées …");
      }
      assert.doesNotMatch(await text(box), /Calcul du temps restant|Temps restant|i\/s|300/);
      assert.equal(await text(box.locator("[data-cancel]")), "Passer le contrôle");
      fs.writeFileSync(path.join(engine.info.dir, "pret"), "");
      const job = await exportDone(engine);
      assert.equal(job.state, "done", job.message);
      assert.equal(job.export.check.code, "check_clean");
      await where(page, mode).locator('[data-check="check_clean"]').waitFor({ timeout: 30000 });
    }));
}

// Les instants relevés se comptent dans le montage qui a donné la vidéo. Le montage change (ici,
// la fin est retirée) : ils ne tombent plus au même endroit, et un instant faux ferait croire qu'il
// n'y a rien à voir. La liste ne les propose donc plus et dit d'exporter de nouveau ; le montage
// remis comme il était, ils reviennent.
for (const mode of ["simple", "advanced"]) {
  test(`L2 (${mode}) : le montage change après l'export : les instants relevés ne sont plus proposés, une phrase dit d'exporter de nouveau`, { timeout: 120000 }, () =>
    session(mode, "trouve", async ({ engine, page }) => {
      const create = await openExport(page, mode);
      await create.click();
      const job = await exportDone(engine);
      assert.equal(job.export.check.code, "check_found");
      await page.locator("[data-see-found]").click({ timeout: 30000 });
      const bar = page.locator("[data-found-bar]");
      await until(async () => (await bar.locator("[data-found]").count()) === 10, "instants gardés pendant la correction");
      assert.equal(await page.locator("[data-found-moved]").count(), 0);

      const before = (await engine.state()).project.timeline;
      const { clip } = engine.info;
      const cut = await engine.api("PUT", "/api/montage", { timeline: [{ clip, start: 0, end: 6 }], mutes: [] });
      assert.equal(cut.status, 200, JSON.stringify(cut.body));
      const moved = page.locator("[data-found-bar][data-found-moved]");
      await moved.waitFor({ timeout: 20000 }); // l'interface relit l'état du moteur toutes les 5 s
      assert.equal(await page.locator("[data-found]").count(), 0, "plus aucun instant proposé");
      assert.equal(await text(moved.locator("strong")), "Quelque chose restait net dans la dernière vidéo exportée.");
      assert.equal(await text(moved.locator("small")), mode === "simple"
        ? "Le montage a changé depuis : les instants relevés ne tombent plus au même endroit. Créez de nouveau la vidéo : elle sera contrôlée."
        : "Le montage a changé depuis : les instants relevés ne tombent plus au même endroit. Exportez de nouveau : la nouvelle vidéo sera contrôlée.");

      // le montage remis comme il était : les mêmes instants, de nouveau
      const back = await engine.api("PUT", "/api/montage", { timeline: before.map((s) => ({ clip: s.clip, start: s.start, end: s.end })), mutes: [] });
      assert.equal(back.status, 200, JSON.stringify(back.body));
      await until(async () => (await bar.locator("[data-found]").count()) === 10, "les instants reviennent", 20000);
      assert.equal(await page.locator("[data-found-moved]").count(), 0);
      // le rappel se ferme comme la liste
      const again = await engine.api("PUT", "/api/montage", { timeline: [{ clip, start: 0, end: 6 }], mutes: [] });
      assert.equal(again.status, 200, JSON.stringify(again.body));
      await moved.waitFor({ timeout: 20000 });
      await moved.locator("[data-found-close]").click();
      await bar.waitFor({ state: "detached" });
    }));
}

test("L2 (simple) : rien de net : ligne rassurante, compte rendu nommé, « Ouvrir le dossier » reste le bouton principal", { timeout: 90000 }, () =>
  session("simple", "rien", async ({ engine, page }) => {
    const create = await openExport(page, "simple");
    await create.click();
    const job = await exportDone(engine);
    assert.equal(job.export.check.code, "check_clean");
    const clean = page.locator('[data-check="check_clean"]');
    await clean.waitFor({ timeout: 30000 });
    assert.equal(await clean.getAttribute("role"), "status");
    assert.equal(await text(clean.locator("[data-check-message]")), job.export.check.message);
    assert.equal(await page.locator('.wiz-panel [role="alert"]').count(), 0);
    assert.equal(await text(page.locator("[data-report]")), `Compte rendu écrit à côté de la vidéo : ${path.basename(job.export.report)}`);
    assert.equal(await text(page.locator("[data-primary]")), "Ouvrir le dossier");
    assert.equal(await page.locator("[data-found-bar]").count(), 0);
  }));

test("L2 (advanced) : ni contrôle ni compte rendu pour un extrait d'essai ni pour la vidéo de contrôle", { timeout: 120000 }, () =>
  session("advanced", "trouve", async ({ engine, page }) => {
    await openExport(page, "advanced");
    const dialog = page.locator(".export-dialog");
    await dialog.getByRole("button", { name: /Essayer sur un extrait/ }).click();
    let job = await exportDone(engine);
    assert.equal(job.result, "extract");
    assert.equal(job.export?.check ?? null, null);
    assert.equal(job.export?.report ?? null, null);
    await page.locator("#job-title", { hasText: "Extrait terminé" }).waitFor({ timeout: 30000 });
    assert.equal(await page.locator(".job-dialog [data-export-check]").count(), 0);
    await page.locator(".job-dialog [data-main]").click();
    await page.locator(".job-dialog").waitFor({ state: "detached" });
    // vidéo de contrôle (contours dessinés à la place du flou)
    await page.getByRole("button", { name: /^Exporter/ }).first().click();
    await dialog.waitFor();
    await dialog.locator(".fold-head").click();
    await dialog.getByLabel(/Vidéo de contrôle/).check();
    await dialog.getByLabel("J'exporte quand même").check();
    await dialog.locator("[data-export]").click();
    job = await until(async () => {
      const j = (await engine.state()).job;
      return j?.kind === "render" && j.state !== "running" && /debug/.test(j.output ?? "") ? j : null;
    }, "fin de la vidéo de contrôle", 60000);
    assert.equal(job.state, "done", job.message);
    assert.equal(job.export?.check ?? null, null);
    assert.equal(job.export?.report ?? null, null);
    await page.locator("#job-title", { hasText: "Export terminé" }).waitFor({ timeout: 30000 });
    assert.equal(await page.locator(".job-dialog [data-export-check]").count(), 0);
    assert.equal(await page.locator("[data-found-bar]").count(), 0);
  }));
