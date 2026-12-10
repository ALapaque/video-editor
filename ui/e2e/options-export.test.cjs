// Options de l'export (lot L2, étape 2) : en mode avancé, deux cases cochées par défaut,
// « Contrôler la vidéo exportée (recommandé) » (recochée à chaque ouverture : c'est un filet) et
// « Écrire un compte rendu à côté de la vidéo » (choix gardé d'un lancement à l'autre), envoyées
// dans le corps de POST /api/render ; en mode simple, aucune case : les deux sont toujours faits.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Corps des demandes d'export envoyées par la page. */
function renders(page) {
  const sent = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && new URL(r.url()).pathname === "/api/render") sent.push(JSON.parse(r.postData() || "{}"));
  });
  return sent;
}
function exportDone(engine, count, name = "") {
  return until(async () => {
    const st = await engine.state();
    const job = st.job;
    return job?.kind === "render" && job.state !== "running" && count() && (job.output ?? "").endsWith(name) ? job : null;
  }, "fin de l'export", 60000);
}
async function openDialog(page) {
  await page.locator('nav.steps button[title$=": Export"]').click();
  await page.getByRole("button", { name: /^Exporter/ }).first().click();
  const dialog = page.locator(".export-dialog");
  await dialog.waitFor();
  return dialog;
}
const box = (dialog, name) => dialog.locator(`[data-option="${name}"] input`);

test("L2 (advanced) : cases du contrôle et du compte rendu ; le contrôle est recoché à chaque ouverture, le compte rendu est retenu", { timeout: 150000 }, async () => {
  const engine = await startEngine();
  const opened = [];
  try {
    let ui = await openUi(engine, { mode: "advanced" });
    opened.push(ui);
    let sent = renders(ui.page);
    await ui.page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    let dialog = await openDialog(ui.page);
    assert.equal((await dialog.locator('[data-option="check"]').innerText()).trim(), "Contrôler la vidéo exportée (recommandé)");
    assert.equal((await dialog.locator('[data-option="report"]').innerText()).trim(), "Écrire un compte rendu à côté de la vidéo");
    assert.equal(await box(dialog, "check").isChecked(), true, "contrôle coché par défaut");
    assert.equal(await box(dialog, "report").isChecked(), true, "compte rendu coché par défaut");
    // les deux décochés : ni contrôle ni compte rendu
    await box(dialog, "check").uncheck();
    await box(dialog, "report").uncheck();
    await dialog.getByLabel("J'exporte quand même").check();
    await dialog.locator("[data-export]").click();
    let job = await exportDone(engine, () => sent.length === 1);
    assert.equal(job.state, "done", job.message);
    assert.equal(sent[0].check, false);
    assert.equal(sent[0].report, false);
    assert.equal(job.export?.check ?? null, null);
    assert.equal(job.export?.report ?? null, null);
    assert.equal(fs.existsSync(job.output.replace(/\.\w+$/, "_flouto.txt")), false);
    await ui.page.locator("#job-title", { hasText: "Export terminé" }).waitFor({ timeout: 30000 });
    assert.equal(await ui.page.locator(".job-dialog [data-export-check]").count(), 0);
    await ui.page.locator(".job-dialog [data-main]").click();
    await ui.page.locator(".job-dialog").waitFor({ state: "detached" });

    // le choix du compte rendu est rangé par le moteur, celui du contrôle ne l'est pas
    const file = path.join(engine.info.dir, "home", "preferences.json");
    await until(() => {
      try {
        return JSON.parse(fs.readFileSync(file, "utf8"))["moto-blur:compte-rendu"] === false;
      } catch {
        return false;
      }
    }, "choix du compte rendu enregistré");
    assert.equal(Object.keys(JSON.parse(fs.readFileSync(file, "utf8"))).some((k) => /contr/i.test(k)), false);

    // nouvelle ouverture, puis nouveau lancement de l'interface : contrôle recoché, compte rendu toujours décoché
    dialog = await openDialog(ui.page);
    assert.equal(await box(dialog, "check").isChecked(), true);
    assert.equal(await box(dialog, "report").isChecked(), false);
    await dialog.getByRole("button", { name: "Annuler" }).click();
    await ui.close();
    opened.pop();
    ui = await openUi(engine, { mode: "advanced" });
    opened.push(ui);
    sent = renders(ui.page);
    await ui.page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    dialog = await openDialog(ui.page);
    assert.equal(await box(dialog, "check").isChecked(), true);
    assert.equal(await box(dialog, "report").isChecked(), false, "retenu d'un lancement à l'autre");
    await dialog.locator("input[type=text]").first().fill("deuxieme.mp4");
    await dialog.getByLabel("J'exporte quand même").check();
    await dialog.locator("[data-export]").click();
    job = await exportDone(engine, () => sent.length === 1, "deuxieme.mp4");
    assert.equal(job.state, "done", job.message);
    assert.equal(sent[0].check, true);
    assert.equal(sent[0].report, false);
    assert.equal(job.export.check.code, "check_failed", "contrôle fait (sans modèle : il n'a pas pu se faire)");
    assert.equal(job.export.report, null);
    const failed = ui.page.locator('.job-dialog [data-check="check_failed"]');
    await failed.waitFor({ timeout: 30000 });
    assert.equal((await failed.locator("[data-check-message]").innerText()).trim(), job.export.check.message);
    assert.equal(await ui.page.locator(".job-dialog [data-report]").count(), 0);
    for (const o of opened) assert.deepEqual(o.errors, [], "aucune erreur de script dans la page");
  } finally {
    for (const o of opened) await o.close();
    await engine.stop();
  }
});

test("L2 (simple) : aucune case, contrôle et compte rendu toujours demandés", { timeout: 90000 }, async () => {
  const engine = await startEngine();
  const ui = await openUi(engine, { mode: "simple" });
  try {
    const sent = renders(ui.page);
    await ui.page.locator("[data-skip]", { hasText: "Passer cette étape" }).click({ timeout: 30000 });
    await ui.page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor({ timeout: 30000 });
    await ui.page.locator(".fold-head", { hasText: "Options" }).click();
    assert.equal(await ui.page.locator("[data-option]").count(), 0);
    assert.doesNotMatch(await ui.page.locator(".wiz-panel").innerText(), /Contrôler la vidéo|compte rendu/);
    await ui.page.locator("[data-confirm]").check();
    await ui.page.locator("[data-primary]", { hasText: "Créer la vidéo floutée" }).click();
    const job = await exportDone(engine, () => sent.length === 1);
    assert.equal(job.state, "done", job.message);
    assert.equal(sent[0].check, true);
    assert.equal(sent[0].report, true);
    assert.ok(job.export.report && fs.existsSync(job.export.report));
    await ui.page.locator("[data-report]").waitFor({ timeout: 30000 });
    assert.deepEqual(ui.errors, []);
  } finally {
    await ui.close();
    await engine.stop();
  }
});
