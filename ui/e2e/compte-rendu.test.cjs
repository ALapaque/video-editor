// Le compte rendu écrit à côté de la vidéo (`<vidéo>_flouto.txt`) dit les mêmes nombres que le
// récapitulatif d'avant l'export (`ExportRecap.vue`), dans les deux modes (lot L2, étape 4).
// Projet préparé : un flou retiré à la main, deux zones jamais floutées (l'une sur un objet vu
// mais non flouté, l'autre sur des visages floutés : flous retirés et objets écartés), d'autres
// objets vus mais non floutés. Les flous retirés par une zone comptent dans « Flous retirés à la
// main », des deux côtés (même règle dans `exportRecap` et `summary.export_counts`).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { startEngine, openUi, until } = require("./outils.cjs");

const text = async (locator) => (await locator.innerText()).replace(/[  \s]+/g, " ").trim();
/** Premier nombre d'un texte (0 s'il n'y en a pas). */
const first = (s) => Number((s.match(/\d+/) ?? ["0"])[0]);
/** Nombre entre parenthèses, « (dont 2 plausibles) », « (1 objet vraisemblable écarté) » (0 sinon). */
const inner = (s) => Number((s.match(/\((?:dont )?(\d+)/) ?? [0, "0"])[1]);

/** Nombres affichés par le récapitulatif d'avant l'export. */
async function recapNumbers(page) {
  const line = async (name) => {
    const el = page.locator(`[data-recap-line="${name}"]`);
    return (await el.count()) ? text(el) : "";
  };
  const removed = await line("removed");
  const unblurred = await line("unblurred");
  const zones = await line("zones");
  const all = page.locator("[data-blur-all]");
  const doubtful = (await all.count()) ? await text(all) : "";
  return {
    removed: first(removed), unblurred: first(unblurred), plausible: inner(unblurred),
    zones: first(zones), hidden: inner(zones), doubtful: /les (\d+) objets/.test(doubtful) ? Number(doubtful.match(/les (\d+) objets/)[1]) : doubtful ? 1 : 0,
  };
}

/** Mêmes nombres, lus dans le compte rendu. */
function reportNumbers(body) {
  const line = (start) => body.split("\n").find((l) => l.startsWith(start)) ?? "";
  const unblurred = line("Objets vus mais non floutés");
  const zones = line("Zones jamais floutées");
  return {
    removed: first(line("Flous retirés à la main :")),
    unblurred: first(unblurred.split(":")[1] ?? ""),
    plausible: /dont (\d+)/.test(unblurred) ? Number(unblurred.match(/dont (\d+)/)[1]) : 0,
    zones: first(zones.split(":")[1] ?? ""),
    hidden: inner(zones),
    doubtful: first(line("Objets douteux qui ne seront pas floutés :").split(":")[1] ?? ""),
  };
}

for (const mode of ["simple", "advanced"]) {
  test(`L2 (${mode}) : le compte rendu dit les mêmes nombres que le récapitulatif d'avant l'export`, { timeout: 120000 }, async () => {
    const engine = await startEngine();
    let ui;
    try {
      const { clip, pair, weak } = engine.info;
      // un flou retiré à la main, une zone jamais floutée posée sur un objet vu mais non flouté
      assert.equal((await engine.api("PATCH", "/api/tracks", { clip, ids: [pair[0]], disabled: true })).status, 200);
      assert.equal((await engine.api("POST", "/api/ignore", { clip, box: [30, 10, 80, 60] })).status, 200);
      // une seconde zone, sur des visages floutés : objets vraisemblables laissés nets
      assert.equal((await engine.api("POST", "/api/ignore", { clip, box: [110, 110, 160, 170] })).status, 200);
      const st = await engine.state();
      assert.ok(st.project.tracks[clip].find((t) => t.id === pair[0]).disabled);
      assert.equal(st.project.ignore[clip].length, 2);
      assert.ok(weak.length >= 2);

      ui = await openUi(engine, { mode });
      const { page } = ui;
      let create;
      if (mode === "simple") {
        await page.locator("[data-skip]", { hasText: "Passer cette étape" }).click({ timeout: 30000 });
        await page.locator(".wiz-panel h1", { hasText: "Enregistrer la vidéo" }).waitFor({ timeout: 30000 });
        await page.locator("[data-confirm]").check();
        create = page.locator("[data-primary]", { hasText: "Créer la vidéo floutée" });
      } else {
        await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
        await page.locator('nav.steps button[title$=": Export"]').click();
        await page.getByRole("button", { name: /^Exporter/ }).first().click();
        await page.locator(".export-dialog").waitFor();
        await page.getByLabel("J'exporte quand même").check();
        create = page.locator("[data-export]");
      }
      await page.locator("[data-recap]").waitFor();
      const shown = await recapNumbers(page);
      // le flou retiré à la main, plus les flous du logiciel que la seconde zone a retirés
      const zoned = (await engine.state()).project.tracks[clip]
        .filter((t) => t.disabled && t.id !== pair[0] && t.source === "auto" && !t.below_min_score).length;
      assert.ok(zoned >= 1, "la seconde zone retire des flous");
      assert.equal(shown.removed, 1 + zoned, "le flou retiré est compté");
      assert.equal(shown.zones, 2, "les zones sont comptées");
      assert.ok(shown.unblurred >= 1, "des objets vus mais non floutés sont comptés");
      assert.ok(shown.hidden >= 1, "des objets vraisemblables écartés par les zones sont comptés");
      assert.ok(shown.doubtful >= 1, "des objets douteux sont comptés");
      await create.click();
      const job = await until(async () => {
        const j = (await engine.state()).job;
        return j?.kind === "render" && j.state !== "running" ? j : null;
      }, "fin de l'export", 60000);
      assert.equal(job.state, "done", job.message);
      const body = fs.readFileSync(job.export.report, "utf8");
      assert.deepEqual(reportNumbers(body), shown, `compte rendu :\n${body}`);
      assert.deepEqual(ui.errors, []);
    } finally {
      await ui?.close();
      await engine.stop();
    }
  });
}

// Dans le projet d'essai tel quel, aucun objet vu mais non flouté n'est jugé plausible : la
// parenthèse « (dont N plausibles) » vaut 0 des deux côtés. Avec un score minimal des visages relevé,
// des visages sûrs deviennent « vus mais non floutés » et le moteur en juge de plausibles : la
// parenthèse est alors comparée elle aussi.
test("L2 (advanced) : mêmes nombres quand des objets vus mais non floutés sont plausibles", { timeout: 120000 }, async () => {
  const engine = await startEngine();
  let ui;
  try {
    const raised = await engine.api("PUT", "/api/settings", { blur: { face_min_score: 0.9 } });
    assert.equal(raised.status, 200, JSON.stringify(raised.body));
    ui = await openUi(engine, { mode: "advanced" });
    const { page } = ui;
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await page.locator('nav.steps button[title$=": Export"]').click();
    await page.getByRole("button", { name: /^Exporter/ }).first().click();
    await page.locator(".export-dialog").waitFor();
    await page.getByLabel("J'exporte quand même").check();
    await page.locator("[data-recap]").waitFor();
    const shown = await recapNumbers(page);
    assert.ok(shown.plausible >= 1, `des objets plausibles sont comptés (${JSON.stringify(shown)})`);
    assert.ok(shown.unblurred >= shown.plausible);
    await page.locator("[data-export]").click();
    const job = await until(async () => {
      const j = (await engine.state()).job;
      return j?.kind === "render" && j.state !== "running" ? j : null;
    }, "fin de l'export", 60000);
    assert.equal(job.state, "done", job.message);
    const body = fs.readFileSync(job.export.report, "utf8");
    assert.deepEqual(reportNumbers(body), shown, `compte rendu :\n${body}`);
    assert.deepEqual(ui.errors, []);
  } finally {
    await ui?.close();
    await engine.stop();
  }
});
