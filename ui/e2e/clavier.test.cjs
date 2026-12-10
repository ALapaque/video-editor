// Clavier seul (lot K2, fiche I14) : choisir une vidéo dans le sélecteur de fichiers du mode
// simple (flèches, Entrée), comportement commun des dialogues (focus placé à l'ouverture, Tab
// qui reste dedans, Échap qui ferme quand c'est sans danger, focus rendu à l'élément d'origine),
// image du lecteur atteignable par Tab, raccourcis du lecteur inchangés. Aucun clic de souris
// dans les gestes vérifiés : seulement des touches.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { startEngine, openUi, until } = require("./outils.cjs");
const { startEngineFrom } = require("./outils_parcours.cjs");

async function session(mode, work, { before = null, env = {} } = {}) {
  const engine = await startEngine({ env });
  let ui;
  try {
    if (before) await before(engine);
    ui = await openUi(engine, { mode });
    await work({ engine, page: ui.page });
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
}

/** Description de l'élément qui a le focus : dans quel dialogue, et lequel. */
const focused = (page) => page.evaluate(() => {
  const e = document.activeElement;
  if (!e || e === document.body) return { tag: "BODY", dialog: null, text: "" };
  const d = e.closest("[role=dialog], [role=alertdialog]");
  return {
    tag: e.tagName, dialog: d ? d.className : null, text: (e.getAttribute("aria-label") || e.textContent || "").trim().slice(0, 60),
    frame: e.hasAttribute("data-frame"), row: e.hasAttribute("data-row"),
  };
});

/** Tab (puis Maj+Tab) `n` fois : le focus ne sort jamais du dialogue `cls`. */
async function trapped(page, cls, n = 25) {
  for (const key of ["Tab", "Shift+Tab"]) {
    for (let i = 0; i < n; i++) {
      await page.keyboard.press(key);
      const f = await focused(page);
      assert.ok(f.dialog && f.dialog.includes(cls), `${key} n° ${i + 1} : le focus est sorti du dialogue (${JSON.stringify(f)})`);
    }
  }
}

/** Attend que l'élément qui a le focus vérifie `ok` ; en cas d'échec, dit où est le focus. */
async function focusOn(page, ok, what) {
  let last;
  try {
    await until(async () => ok((last = await focused(page))), what);
  } catch (e) {
    throw new Error(`${e.message} (focus : ${JSON.stringify(last)})`);
  }
}
/** Plus aucun dialogue à l'écran (la fenêtre de progression de l'aperçu, par exemple). */
const noDialog = (page) => until(async () => (await page.locator("[role=dialog], [role=alertdialog]").count()) === 0, "plus aucun dialogue ouvert", 30000);

/** Appuie sur Tab jusqu'à ce que `ok(focus)` soit vrai (au plus `max` fois). */
async function tabTo(page, ok, what, max = 60) {
  for (let i = 0; i < max; i++) {
    await page.keyboard.press("Tab");
    const f = await focused(page);
    if (ok(f)) return f;
  }
  throw new Error(`${what} : jamais atteint en ${max} tabulations`);
}

test("K2 (simple) : la vidéo se retrouve au clavier seul, dans un sous-dossier du sélecteur", { timeout: 90000 }, () =>
  session("simple", async ({ engine, page }) => {
    const missing = page.locator("[data-missing]");
    await missing.waitFor({ timeout: 30000 });
    await tabTo(page, (f) => /Retrouver la vidéo/.test(f.text), "« Retrouver la vidéo… »");
    await page.keyboard.press("Enter");
    const picker = page.locator(".picker");
    await picker.waitFor();
    // focus placé dans la liste à l'ouverture : la première ligne
    await until(async () => (await focused(page)).row, "le focus est sur une ligne de la liste");
    await trapped(page, "picker", 12);
    // retour dans la liste, puis flèches jusqu'au dossier, Entrée l'ouvre
    await tabTo(page, (f) => f.row, "une ligne de la liste");
    await page.keyboard.press("Home");
    for (let i = 0; i < 10 && !/rangement/.test((await focused(page)).text); i++) await page.keyboard.press("ArrowDown");
    assert.match((await focused(page)).text, /rangement/);
    await page.keyboard.press("Enter");
    await picker.locator(".picker-where", { hasText: /rangement$/ }).waitFor();
    // le focus est passé à la première ligne du dossier ouvert ; la flèche descend jusqu'à la vidéo
    await until(async () => /ailleurs\.mp4/.test((await focused(page)).text), "le focus est sur la vidéo du dossier");
    await page.keyboard.press("ArrowDown"); // dernière ligne : il reste dessus
    assert.match((await focused(page)).text, /ailleurs\.mp4/);
    await page.keyboard.press("Enter");
    await until(async () => !(await engine.state()).project.clips[0].missing, "le moteur a rattaché la vidéo");
    assert.match((await engine.state()).project.clips[0].path, /rangement[\\/]ailleurs\.mp4$/);
    await picker.waitFor({ state: "detached" });
  }, {
    before: async (engine) => {
      const dir = path.join(engine.info.dir, "rangement");
      fs.mkdirSync(dir);
      fs.renameSync(path.join(engine.info.dir, "trajet.mp4"), path.join(dir, "ailleurs.mp4"));
    },
  }));

test("K2 (simple) : sélecteur : Échap ferme sans rien choisir et rend le focus au bouton", { timeout: 60000 }, () =>
  session("simple", async ({ engine, page }) => {
    const missing = page.locator("[data-missing]");
    await missing.waitFor({ timeout: 30000 });
    await tabTo(page, (f) => /Retrouver la vidéo/.test(f.text), "« Retrouver la vidéo… »");
    await page.keyboard.press("Enter");
    await page.locator(".picker").waitFor();
    await until(async () => (await focused(page)).row, "le focus est dans la liste");
    await page.keyboard.press("Escape");
    await page.locator(".picker").waitFor({ state: "detached" });
    assert.match((await focused(page)).text, /Retrouver la vidéo/, "le focus revient au bouton d'origine");
    assert.ok((await engine.state()).project.clips[0].missing, "rien n'a été choisi");
    // « Recréer le projet ? » : le focus sur « Annuler », Tab reste dedans, Échap annule sans rien recréer
    await tabTo(page, (f) => /Recréer le projet/.test(f.text), "« Recréer le projet »");
    await page.keyboard.press("Enter");
    const ask = page.locator("[data-recreate-ask]");
    await ask.waitFor();
    await focusOn(page, (f) => f.text === "Annuler", "le focus est sur « Annuler »");
    await trapped(page, "dialog", 6);
    await page.keyboard.press("Escape");
    await ask.waitFor({ state: "detached" });
    assert.match((await focused(page)).text, /Recréer le projet/);
    assert.ok((await engine.state()).project.clips[0].missing, "le projet n'a pas été recréé");
  }, { before: async (engine) => fs.renameSync(path.join(engine.info.dir, "trajet.mp4"), path.join(engine.info.dir, "ailleurs.mp4")) }));

test("K2 (advanced) : dialogue d'export : focus à l'ouverture, Tab retenu, la page derrière ne répond pas, Échap ferme et rend le focus", { timeout: 60000 }, () =>
  session("advanced", async ({ page }) => {
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await page.locator('nav.steps button[title$=": Export"]').click();
    const opener = page.getByRole("button", { name: /^Exporter/ }).first();
    await opener.focus();
    await page.keyboard.press("Enter");
    const dialog = page.locator(".export-dialog");
    await dialog.waitFor();
    await until(async () => ((await focused(page)).dialog ?? "").includes("export-dialog"), "le focus est dans le dialogue");
    await trapped(page, "export-dialog");
    // derrière le dialogue, Espace ne lance pas la lecture
    await page.locator(".export-dialog h2").click(); // focus sur rien de particulier dans le dialogue
    await page.keyboard.press("Space");
    assert.equal(await page.evaluate(() => document.querySelector(".frame video").paused), true, "la vidéo reste en pause derrière le dialogue");
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert.match((await focused(page)).text, /^Exporter/, "le focus revient au bouton « Exporter… »");
  }));

test("K2 (advanced) : dialogue de progression : focus sur « Réduire », Tab retenu, Échap réduit sans arrêter", { timeout: 120000 }, () =>
  session("advanced", async ({ engine, page }) => {
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await page.locator('nav.steps button[title$=": Export"]').click();
    await page.getByRole("button", { name: /^Exporter/ }).first().click();
    const dialog = page.locator(".export-dialog");
    await dialog.waitFor();
    await dialog.getByLabel("J'exporte quand même").check();
    await dialog.locator("[data-export]").click();
    const job = page.locator(".job-dialog");
    await job.waitFor({ timeout: 30000 });
    await until(async () => (await engine.state()).job?.stage === "check", "le moteur en est au contrôle", 60000);
    await focusOn(page, (f) => f.text === "Réduire", "le focus est sur « Réduire »");
    await trapped(page, "job-dialog", 6);
    await page.keyboard.press("Escape");
    await job.waitFor({ state: "detached" });
    assert.equal((await engine.state()).job.state, "running", "le traitement continue");
    fs.writeFileSync(path.join(engine.info.dir, "lacher"), "");
    await until(async () => (await engine.state()).job?.state === "done", "fin de l'export", 60000);
  }, { env: { FLOUTO_E2E_CHECK: "rien,attendre" } }));

for (const mode of ["simple", "advanced"]) {
  test(`K2 (${mode}) : l'image du lecteur est atteignable par Tab, nommée, et ses raccourcis restent ceux d'avant`, { timeout: 60000 }, () =>
    session(mode, async ({ page }) => {
      const paused = () => page.evaluate(() => document.querySelector(".frame video").paused);
      const time = () => page.evaluate(() => document.querySelector(".frame video").currentTime);
      if (mode === "simple") {
        await page.locator("[data-skip]", { hasText: "Passer cette étape" }).waitFor({ timeout: 30000 });
        await page.keyboard.press("Enter"); // « Regarder la vidéo » : la relecture commence
      } else await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
      const canvas = page.locator("canvas[data-frame]").first();
      await canvas.waitFor({ timeout: 30000 });
      await noDialog(page);
      assert.match(await canvas.getAttribute("aria-label"), /Image de la vidéo/);
      const f = await tabTo(page, (x) => x.frame, "l'image du lecteur", 80);
      assert.equal(f.tag, "CANVAS");
      if (mode === "advanced") {
        // à l'arrêt : flèche droite = une image plus loin
        const before = await time();
        await page.keyboard.press("ArrowRight");
        await until(async () => (await time()) > before, "la tête de lecture a avancé d'une image");
      }
      // Espace : lecture ou pause, comme avant
      const was = await paused();
      await page.keyboard.press("Space");
      await until(async () => (await paused()) !== was, "Espace a lancé ou arrêté la lecture");
      assert.ok((await focused(page)).frame, "le focus reste sur l'image");
    }));
}

test("K2 : « Flouto ne répond plus » : le focus va sur « Réessayer maintenant », Tab reste dans l'écran, Échap ne le ferme pas", { timeout: 90000 }, async () => {
  const engine = await startEngineFrom("serveur_essai.py");
  let ui;
  try {
    ui = await openUi(engine, { mode: "advanced" });
    const page = ui.page;
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await engine.halt();
    const lost = page.locator("[data-link-lost]");
    await lost.waitFor({ timeout: 30000 });
    await focusOn(page, (f) => /Réessayer/.test(f.text), "le focus est sur « Réessayer maintenant »");
    await trapped(page, "link-dialog", 4);
    await page.keyboard.press("Escape");
    assert.equal(await lost.count(), 1, "Échap ne ferme pas l'écran tant que le moteur ne répond pas");
  } finally {
    await ui?.close();
    await engine.stop();
  }
});

/** L'élément `locator` a le focus. */
const hasFocus = (locator) => locator.evaluate((e) => e === document.activeElement);

test("K2 (simple) : aide : Tab atteint « Voir le diagnostic » et les licences, Entrée les déplie", { timeout: 60000 }, () =>
  session("simple", async ({ page }) => {
    const opener = page.locator("[data-help]");
    await opener.waitFor({ timeout: 30000 });
    await opener.focus();
    await page.keyboard.press("Enter");
    const dialog = page.locator("[data-help-dialog]");
    await dialog.waitFor();
    // les en-têtes repliables (<summary>) restent atteignables par Tab, comme hors d'un dialogue
    for (const [name, details] of [["Voir le diagnostic", ".help-part details"], ["Licences des logiciels inclus dans Flouto", "[data-about-mentions]"]]) {
      await tabTo(page, (f) => f.tag === "SUMMARY" && f.text === name, `« ${name} »`, 30);
      await page.keyboard.press("Enter");
      await until(() => dialog.locator(details).first().evaluate((d) => d.open), `« ${name} » se déplie`);
    }
    await trapped(page, "help-dialog", 12);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert.ok(await hasFocus(opener), "le focus revient au bouton d'aide");
  }));

test("K2 (advanced) : raccourcis : Tab retenu, Échap et ? ferment, le focus revient au bouton « ? »", { timeout: 60000 }, () =>
  session("advanced", async ({ page }) => {
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await noDialog(page); // la fenêtre de progression de l'aperçu s'est fermée : la page répond
    const opener = page.locator(".keys-btn");
    const dialog = page.locator(".shortcuts-dialog");
    for (const key of ["Escape", "?"]) {
      await opener.focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor();
      await until(async () => ((await focused(page)).dialog ?? "").includes("shortcuts-dialog"), "le focus est dans la fenêtre des raccourcis");
      await trapped(page, "shortcuts-dialog", 6);
      await page.keyboard.press(key);
      await dialog.waitFor({ state: "detached" });
      assert.ok(await hasFocus(opener), `${key} : le focus revient au bouton « ? »`);
    }
  }));

test("K2 (simple) : « Libérer de la place » : Tab retenu, Échap ferme et rend le focus au bouton", { timeout: 60000 }, () =>
  session("simple", async ({ page }) => {
    const opener = page.locator("[data-storage]");
    await opener.waitFor({ timeout: 30000 });
    await opener.focus();
    await page.keyboard.press("Enter");
    const dialog = page.locator(".dialog.storage");
    await dialog.waitFor();
    await until(async () => ((await focused(page)).dialog ?? "").includes("storage"), "le focus est dans le dialogue");
    await trapped(page, "storage", 10);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert.ok(await hasFocus(opener), "le focus revient au bouton « Libérer de la place »");
  }, { env: { FLOUTO_E2E_SANS_PROJET: "1" } }));

test("K2 (advanced) : planche des flous : Tab retenu dans les deux sens, Échap ferme et rend le focus", { timeout: 90000 }, () =>
  session("advanced", async ({ page }) => {
    const opener = page.locator('[data-entry="annoying"]');
    await opener.waitFor({ timeout: 30000 });
    await noDialog(page); // la fenêtre de progression de l'aperçu s'est fermée : la page répond
    await opener.focus();
    await page.keyboard.press("Enter");
    const sheet = page.locator(".dialog.sheet");
    await sheet.waitFor();
    await until(async () => ((await focused(page)).dialog ?? "").includes("sheet"), "le focus est dans la planche");
    // Maj+Tab dès l'ouverture : on reste dans la planche (on ne revient pas à la page derrière)
    await page.keyboard.press("Shift+Tab");
    const back = await focused(page);
    assert.ok((back.dialog ?? "").includes("sheet"), `Maj+Tab à l'ouverture : le focus est sorti de la planche (${JSON.stringify(back)})`);
    await trapped(page, "sheet", 40);
    await page.keyboard.press("Escape");
    await sheet.waitFor({ state: "detached" });
    assert.ok(await hasFocus(opener), "le focus revient à « Flous gênants »");
  }));
