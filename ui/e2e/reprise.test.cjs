// R8 : à l'ouverture d'un projet abîmé ou venu d'une version plus récente, un écran clair et des
// issues en un clic, dans les deux modes ; après la reprise, on dit où l'ancien fichier est rangé.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Ouvre la vidéo du projet d'essai comme si elle était déposée sur la fenêtre. Un dépôt pendant un
 *  traitement est refusé (l'interface peut ne pas encore savoir que l'aperçu est prêt) : on redépose. */
async function openVideo(page, mode, video) {
  await page.waitForFunction(() => typeof window.motoBlurDrop === "function");
  await until(async () => {
    if (await page.locator("[data-recovery]").count()) return true;
    if (mode === "simple" && (await page.locator("[data-drop-open]").count())) {
      // l'assistant demande avant de quitter la vidéo en cours ; la question peut disparaître
      // entre-temps : on ne l'attend pas, la boucle regarde de nouveau
      await page.locator("[data-drop-open]").first().click({ timeout: 1000 }).catch(() => undefined);
      return false;
    }
    await page.evaluate((p) => window.motoBlurDrop([p]), video);
    await page.waitForTimeout(300);
    return false;
  }, "le dialogue de reprise s'affiche", 20000);
}

async function session(mode, prepare, work) {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode });
    await ui.page.waitForFunction(() => document.body.innerText.length > 50);
    // l'aperçu se prépare à l'ouverture : on attend qu'il soit prêt (ouvrir est refusé pendant un traitement)
    await until(async () => {
      const st = await engine.state();
      return st.job?.state !== "running" && st.project.clips.every((c) => c.proxy);
    }, "l'aperçu est prêt", 60000);
    await prepare(engine);
    await work({ engine, page: ui.page });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

for (const mode of ["simple", "advanced"]) {
  test(`R8 (${mode}) : projet abîmé, reprise de la copie de secours en un clic, l'ancien fichier est rangé`, () =>
    session(mode, async (engine) => {
      const raw = fs.readFileSync(engine.info.project, "utf8");
      fs.writeFileSync(engine.info.project, raw.slice(0, Math.floor(raw.length / 2))); // tronqué
    }, async ({ engine, page }) => {
      await openVideo(page, mode, path.join(engine.info.dir, "trajet.mp4"));
      const dialog = page.locator("[data-recovery]");
      await dialog.waitFor();
      assert.match(await dialog.locator("[data-recovery-what]").innerText(), /est abîmé : il ne peut pas être relu/);
      const backup = dialog.locator('[data-recover="backup"]');
      assert.match(await backup.innerText(), /Reprendre la copie de secours du \d\d\/\d\d\/\d{4} à \d\d:\d\d/);
      assert.match(await dialog.locator('[data-recover="fresh"]').innerText(), /Repartir de zéro\s*:\s*l'ancien fichier est mis de côté/);
      await backup.click();
      const aside = dialog.locator("[data-set-aside]");
      await aside.waitFor();
      const where = (await aside.innerText()).match(/(\S+\.illisible-\S+)/)[1];
      assert.ok(fs.existsSync(path.join(engine.info.dir, path.basename(where))), "l'ancien fichier est bien rangé à cet endroit");
      await dialog.locator("[data-recovery-close]").click();
      await dialog.waitFor({ state: "detached" });
      // la copie saine est reprise : les flous de départ sont là
      const st = await engine.state();
      assert.equal(st.project.tracks[engine.info.clip].length, 13);
    }));

  test(`R8 (${mode}) : projet d'une version plus récente, sans copie : conseil de mise à jour et « repartir de zéro »`, () =>
    session(mode, async (engine) => {
      const doc = JSON.parse(fs.readFileSync(engine.info.project, "utf8"));
      fs.writeFileSync(engine.info.project, JSON.stringify({ ...doc, version: 999 }));
      fs.rmSync(engine.info.project + ".bak", { force: true });
    }, async ({ engine, page }) => {
      await openVideo(page, mode, path.join(engine.info.dir, "trajet.mp4"));
      const dialog = page.locator("[data-recovery]");
      await dialog.waitFor();
      const text = await dialog.innerText();
      assert.match(text, /version plus récente de Flouto/);
      assert.match(text, /mettez Flouto à jour/);
      assert.equal(await dialog.locator('[data-recover="backup"]').count(), 0, "pas de copie : pas d'issue « copie de secours »");
      // « Ne pas ouvrir » : rien n'est touché
      await dialog.locator("[data-recovery-cancel]").click();
      await dialog.waitFor({ state: "detached" });
      assert.equal(JSON.parse(fs.readFileSync(engine.info.project, "utf8")).version, 999);
      await openVideo(page, mode, path.join(engine.info.dir, "trajet.mp4"));
      await dialog.locator('[data-recover="fresh"]').click();
      await dialog.locator("[data-set-aside]").waitFor();
      await dialog.locator("[data-recovery-close]").click();
      await until(async () => (await engine.state()).project?.clips.length === 1, "la vidéo est ouverte");
      const aside = fs.readdirSync(engine.info.dir).filter((n) => n.includes(".illisible-"));
      assert.equal(aside.length, 1, "l'ancien fichier est mis de côté, jamais effacé");
      assert.equal(JSON.parse(fs.readFileSync(path.join(engine.info.dir, aside[0]), "utf8")).version, 999);
    }));
}
