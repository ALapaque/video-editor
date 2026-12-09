// Formats et échecs dits à l'écran, dans les deux modes : avis du projet (à lire une fois, à
// fermer), vidéo introuvable (la retrouver, recréer le projet), plan de l'export (ce que la vidéo
// ne contiendra plus, taille « environ », place libre, date de tournage), nom trop long près du
// champ, disque plein à l'export et à l'enregistrement du projet, passage illisible reconnu à son
// champ `unreadable`.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Texte affiché, espaces insécables (typographie française) lus comme des espaces. */
const text = async (locator) => (await locator.innerText()).replace(/ | /g, " ");

/** Moteur neuf, interface ouverte dans le mode voulu ; tout est fermé à la fin. */
async function session(mode, work, { before = null } = {}) {
  const engine = await startEngine();
  let ui;
  try {
    if (before) await before(engine);
    ui = await openUi(engine, { mode });
    await work({ engine, page: ui.page, ui });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

/** Ouvre l'écran (simple) ou le dialogue (avancé) d'export ; renvoie l'endroit où tout s'affiche. */
async function openExport(page, mode) {
  if (mode === "simple") {
    await page.locator("[data-skip]", { hasText: "Passer cette étape" }).click();
    await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor({ timeout: 30000 });
    return { where: page.locator(".wiz-panel"), name: page.locator(".wiz-panel .wiz-field input[type=text]"), create: page.locator("[data-primary]", { hasText: "Créer la vidéo" }), confirm: page.locator("[data-confirm]") };
  }
  await page.locator('nav.steps button[title$=": Export"]').click();
  await page.getByRole("button", { name: /^Exporter/ }).first().click();
  const dialog = page.locator(".export-dialog");
  await dialog.waitFor();
  return { where: dialog, name: dialog.locator("input[type=text]").first(), create: dialog.locator("[data-export]"), confirm: dialog.getByLabel("J'exporte quand même") };
}

/** Écran d'accueil prêt : l'aperçu est fait, l'interface a chargé le projet. */
async function ready(page, mode) {
  if (mode === "simple") await page.locator("[data-skip]", { hasText: "Passer cette étape" }).waitFor({ timeout: 30000 });
  else await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
}

for (const mode of ["simple", "advanced"]) {
  test(`K1 (${mode}) : projet retrouvé après un renommage : l'avis s'affiche une fois et se ferme`, { timeout: 60000 }, () =>
    session(mode, async ({ engine, page }) => {
      const notice = page.locator('[data-notice="project_relinked"]');
      await notice.waitFor({ timeout: 30000 });
      assert.match(await notice.innerText(), /Projet retrouvé : « trajet-renomme\.mp4 » est la vidéo « trajet\.mp4 »/);
      await notice.locator("[data-notice-close]").click();
      await notice.waitFor({ state: "detached" });
      // fermé pour de bon : le moteur garde ce choix, la page rechargée ne le remontre pas
      await until(async () => JSON.stringify((await engine.api("GET", "/api/prefs")).body.prefs).includes("project_relinked"), "l'avis fermé est retenu par le moteur");
      await page.reload();
      await ready(page, mode);
      assert.equal(await notice.count(), 0, "l'avis fermé ne revient pas");
    }, {
      before: async (engine) => {
        await until(async () => (await engine.state()).job?.state !== "running", "le moteur est libre", 60000);
        const renamed = path.join(engine.info.dir, "trajet-renomme.mp4");
        fs.renameSync(path.join(engine.info.dir, "trajet.mp4"), renamed);
        const opened = await engine.api("POST", "/api/open", { path: renamed });
        assert.equal(opened.status, 200, JSON.stringify(opened.body));
      },
    }));

  test(`K1 (${mode}) : vidéo introuvable : « Retrouver la vidéo… » la rattache`, { timeout: 60000 }, () =>
    session(mode, async ({ engine, page }) => {
      const missing = page.locator("[data-missing]");
      await missing.waitFor({ timeout: 30000 });
      assert.match(await missing.innerText(), /trajet\.mp4/);
      await missing.locator("[data-relink]").click();
      await page.locator(".picker .file", { hasText: "ailleurs.mp4" }).click();
      await until(async () => !(await engine.state()).project.clips[0].missing, "le moteur a rattaché la vidéo");
      await missing.waitFor({ state: "detached" });
      assert.match((await engine.state()).project.clips[0].path, /ailleurs\.mp4$/);
    }, {
      before: async (engine) => fs.renameSync(path.join(engine.info.dir, "trajet.mp4"), path.join(engine.info.dir, "ailleurs.mp4")),
    }));

  test(`K1 (${mode}) : plan de l'export : ce qui est retiré, taille « environ », place, date de tournage, demandé sans boucle`, { timeout: 60000 }, () =>
    session(mode, async ({ page }) => {
      const asked = [];
      await page.route(/\/api\/export\/plan$/, async (route) => {
        asked.push(route.request().postDataJSON());
        const response = await route.fetch();
        const plan = await response.json();
        const removed = [{ code: "gps", message: "la position GPS" }, ...(asked.at(-1).keep_date ? [] : [{ code: "date", message: "la date de tournage" }])];
        await route.fulfill({ response, json: { ...plan, removed, notes: [{ code: "odd_size", message: "La largeur passe de 641 à 640 pixels." }], free_bytes: 1000, needed_bytes: 5e9 } });
      });
      await ready(page, mode);
      const { where } = await openExport(page, mode);
      const removed = where.locator("[data-export-removed]");
      await removed.waitFor();
      assert.equal(await text(removed), "La vidéo floutée ne contiendra plus : la position GPS et la date de tournage.");
      assert.match(await text(where.locator("[data-export-size]")), /Taille : environ \d/);
      assert.match(await where.locator('[data-note="odd_size"]').innerText(), /641 à 640/);
      assert.match(await text(where.locator("[data-space-short]")), /Pas assez de place.*Il faut 5,0 Go, il reste 1 Mo/s);
      assert.match(await text(where.locator("[data-export-folder]")), /Elle sera enregistrée dans .*flouto-e2e-/);
      const keep = where.locator("[data-keep-date] input");
      assert.equal(await keep.isChecked(), false, "date de tournage retirée par défaut");
      assert.equal(asked.length, 1, "un seul plan demandé à l'ouverture");
      assert.equal(asked[0].keep_date, false);
      await keep.check();
      await until(async () => (await text(removed)) === "La vidéo floutée ne contiendra plus : la position GPS.", "la date n'est plus retirée");
      assert.equal(asked.length, 2, "un plan de plus pour un réglage changé, pas davantage");
      assert.equal(asked[1].keep_date, true);
    }));

  test(`K1 (${mode}) : nom trop long dit près du champ ; disque plein dit dans l'export`, { timeout: 60000 }, () =>
    session(mode, async ({ page }) => {
      await ready(page, mode);
      const { where, name, create, confirm } = await openExport(page, mode);
      await where.locator("[data-export-size]").waitFor();
      await name.fill(`${"n".repeat(300)}.mp4`);
      const nameError = where.locator("[data-name-error]");
      await nameError.waitFor();
      assert.match(await text(nameError), /trop long/);
      await name.fill("court.mp4");
      await nameError.waitFor({ state: "detached" });
      // disque plein au lancement : 507 `disk_full`, avec la place nécessaire et la place libre
      await page.route(/\/api\/render$/, (route) => route.fulfill({
        status: 507, json: { error: "Pas assez de place sur le disque pour cette vidéo.", code: "disk_full", needed_bytes: 3e9, free_bytes: 2e8 },
      }));
      await confirm.check();
      await create.click();
      const full = where.locator("[data-disk-full]");
      await full.waitFor();
      assert.match(await text(full), /Pas assez de place sur le disque pour cette vidéo\. Il faut 3,0 Go, il reste 200 Mo\./);
      assert.ok(await where.isVisible(), "l'export reste ouvert");
    }));

  test(`K1 (${mode}) : projet non enregistré (disque plein après l'analyse) : réessayer, puis enregistrer ailleurs`, { timeout: 60000 }, () =>
    session(mode, async ({ engine, page }) => {
      await ready(page, mode);
      // l'aperçu fini : le moteur est libre (un traitement en cours refuserait l'enregistrement)
      await until(async () => (await engine.state()).job?.state !== "running", "le moteur est libre", 60000);
      const failed = { kind: "analyze", label: "Analyse", done: 300, total: 300, fps: 0, state: "error", message: "Le disque est plein : libérez de la place, puis recommencez.", code: "disk_full", created: 1, finished: 2 };
      let inject = true;
      await page.route(/\/api\/(state|progress)(\?|$)/, async (route) => {
        const response = await route.fetch();
        const body = await response.json().catch(() => null);
        if (!inject || !body || !("job" in body)) return route.fulfill({ response });
        return route.fulfill({ response, json: { ...body, job: failed } });
      });
      await page.reload();
      const banner = page.locator("[data-unsaved]");
      await banner.waitFor({ timeout: 30000 });
      inject = false;
      assert.match(await text(banner), /Le projet n'a pas pu être enregistré\. Le disque est plein/);
      fs.rmSync(engine.info.project); // l'enregistrement raté : plus de fichier projet à jour
      await banner.locator("[data-save-again]").click();
      await banner.waitFor({ state: "detached" });
      assert.ok(fs.existsSync(engine.info.project), "le projet est enregistré de nouveau");
      // « Enregistrer ailleurs… » : un autre dossier
      inject = true;
      failed.created = 3;
      await page.reload();
      await banner.waitFor({ timeout: 30000 });
      inject = false;
      const other = path.join(engine.info.dir, "autre-disque");
      fs.mkdirSync(other);
      await banner.locator("[data-save-elsewhere]").click();
      const picker = page.locator(".picker");
      await picker.locator(".folder", { hasText: "autre-disque" }).click();
      await until(async () => /autre-disque$/.test(await picker.locator(mode === "simple" ? ".picker-where" : "form input").first().evaluate((e) => e.value ?? e.textContent)), "le dossier est ouvert");
      await picker.locator("[data-pick-folder]").click();
      await banner.waitFor({ state: "detached" });
      assert.ok(fs.existsSync(path.join(other, "trajet.flouto.json")), "le projet est enregistré dans l'autre dossier");
      assert.equal((await engine.state()).project.path, path.join(other, "trajet.flouto.json"));
    }));
}

test("K1 (advanced) : vidéo introuvable : « Recréer le projet » demande confirmation, l'ancien est mis de côté", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, page }) => {
    const missing = page.locator("[data-missing]");
    await missing.waitFor({ timeout: 30000 });
    await missing.locator("[data-recreate]").click();
    const ask = page.locator("[data-recreate-ask]");
    await ask.waitFor();
    await ask.getByRole("button", { name: "Annuler" }).click();
    await ask.waitFor({ state: "detached" });
    assert.ok(fs.existsSync(engine.info.project), "rien n'est fait sans confirmation");
    assert.equal((await engine.state()).project.clips.length, 1);
    await missing.locator("[data-recreate]").click();
    await ask.locator("[data-recreate-confirm]").click();
    await until(async () => (await engine.state()).project.clips.length === 0, "projet recréé à partir des vidéos présentes (aucune)");
    const aside = fs.readdirSync(engine.info.dir).filter((n) => n.startsWith("trajet") && n.includes("ancien"));
    assert.equal(aside.length, 1, `l'ancien projet est mis de côté : ${fs.readdirSync(engine.info.dir).join(", ")}`);
    await missing.waitFor({ state: "detached" });
  }, {
    before: async (engine) => fs.renameSync(path.join(engine.info.dir, "trajet.mp4"), path.join(engine.info.dir, "perdue.mp4")),
  }));

test("K1 (advanced) : passage illisible reconnu à son champ `unreadable`, pas à son texte", { timeout: 60000 }, () =>
  session("advanced", async ({ page }) => {
    await page.route(/\/api\/state(\?|$)/, async (route) => {
      const response = await route.fetch();
      const body = await response.json().catch(() => null);
      if (!body?.project?.review?.length) return route.fulfill({ response });
      const review = body.project.review.map((r, i) => (i === 0 ? { ...r, risk: true, unreadable: true, reasons: ["texte quelconque"] } : r));
      return route.fulfill({ response, json: { ...body, project: { ...body.project, review } } });
    });
    await ready(page, "advanced");
    await page.locator('[title*="Images illisibles dans la vidéo : regardez autour de ce passage."]').first().waitFor({ state: "attached", timeout: 30000 });
  }));
