// Parcours complets de bout en bout, sur un vrai moteur (projet fabriqué, aucun modèle) :
// mode simple (relecture puis export), mode avancé (coupe, retrait d'un flou, annulation, export)
// et mode « Je choisis moi-même » (zone tracée à la main, export). Chacun s'arrête sur un fichier
// produit et vérifie ce que le moteur a réellement enregistré. Aucun délai fixe.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { startEngine, openUi, disabledIds, until, clickSource } = require("./outils.cjs");
const { startEngineFrom, screen, jobDone, previewsReady } = require("./outils_parcours.cjs");

// Deux plaques qui se touchent (voir serveur_essai.py), en pixels de l'image source.
const PAIR_BOX = [430, 260, 500, 282];

/** Moteur neuf, interface ouverte ; tout est fermé à la fin, même en cas d'échec. */
async function session(start, mode, work) {
  const engine = await start();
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

/** Fichier vidéo produit : présent, non vide, commence comme un MP4. */
function assertVideo(file) {
  assert.ok(fs.existsSync(file), `fichier produit : ${file}`);
  const head = fs.readFileSync(file).subarray(4, 8).toString("latin1");
  assert.equal(head, "ftyp", "un vrai fichier MP4");
  assert.ok(fs.statSync(file).size > 5000);
}

test("Mode simple : relecture complète, alertes vues, vidéo floutée créée", { timeout: 60000 }, () =>
  session(startEngine, "simple", async ({ engine, page }) => {
    // projet déjà analysé : l'assistant propose de regarder la vidéo
    const watch = page.locator("[data-primary]", { hasText: "Regarder la vidéo" });
    await watch.waitFor({ timeout: 30000 });
    await watch.click();
    await page.getByRole("button", { name: "2×" }).click(); // relecture accélérée
    await screen(page, /Vous avez tout regardé/);
    await until(async () => (await engine.state()).project.sweep.done, "la relecture complète est notée par le moteur");
    await page.locator("[data-primary]", { hasText: "Continuer" }).click();
    // chaque alerte est montrée (« Alerte 1 sur 5 »…), puis validée
    const counter = () => page.locator("[data-count=risks]").evaluateAll((els) => els.map((e) => e.innerText).join(""));
    const first = await until(counter, "première alerte");
    const total = Number(first.match(/sur (\d+)/)?.[1]);
    assert.ok(total >= 1, first);
    for (let seen = 1; seen <= total; seen += 1) {
      const before = await counter();
      assert.match(before, new RegExp(`Alerte ${seen} sur ${total}`));
      await page.locator("[data-primary]:not(:disabled)").first().click();
      await until(async () => (await counter()) !== before, "alerte suivante");
    }
    assert.equal(await counter(), "", "toutes les alertes ont été vues");
    await screen(page, /Enregistrer la vidéo/);
    const create = page.locator("[data-primary]", { hasText: "Créer la vidéo floutée" });
    assert.equal(await create.isEnabled(), true, "relecture faite : rien à confirmer en plus");
    const name = await page.locator(".wiz-field input[type=text]").inputValue();
    await create.click();
    const job = await jobDone(engine, "render");
    assert.equal(job.state, "done", job.message);
    await screen(page, /Votre vidéo est prête/);
    assertVideo(path.join(engine.info.dir, name));
    assert.deepEqual(await disabledIds(engine), [], "aucun flou retiré en chemin");
  }));

test("Mode avancé : couper, retirer un flou puis l'annuler, exporter", { timeout: 60000 }, () =>
  session(startEngine, "advanced", async ({ engine, page }) => {
    const timeline = async () => (await engine.state()).project.timeline.map((s) => [s.start, s.end]);
    // tête de lecture vers 6 s, « Couper ici », puis suppression de la fin
    await previewsReady(page, engine);
    const cut = page.getByRole("button", { name: "Couper ici", exact: true });
    await until(() => cut.isEnabled(), "le montage est modifiable");
    const segment = page.locator(".timeline .segment").first();
    const box = await segment.boundingBox();
    await page.mouse.click(box.x + box.width * 0.6, box.y + box.height / 2);
    await cut.click();
    await until(async () => (await timeline()).length === 2, "le passage est coupé en deux");
    const [first, second] = await timeline();
    assert.ok(Math.abs(first[1] - 6) < 0.5 && second[0] === first[1] && second[1] === 10, JSON.stringify([first, second]));
    const last = await page.locator(".timeline .segment").nth(1).boundingBox();
    await page.mouse.click(last.x + last.width / 2, last.y + last.height / 2);
    await page.getByRole("button", { name: "Supprimer le passage", exact: true }).click();
    await until(async () => (await timeline()).length === 1, "la fin est retirée du montage");
    assert.deepEqual(await timeline(), [first]);
    // L'écran doit avoir suivi avant le clic suivant. Le moteur a la coupe avant l'interface : à la
    // réponse, celle-ci replace la tête de lecture au raccord (ici la fin du montage). Sans cette
    // attente, la relecture partait parfois avant la réponse, puis était envoyée à la fin du
    // montage, où elle s'arrêtait (relevé : clic 55 ms après la suppression, une fois sur trois
    // sur une machine chargée).
    await until(async () => (await page.locator(".timeline .segment").count()) === 1, "la bande de montage montre un seul passage");

    // relecture mise en pause (elle ne peut donc pas finir pendant le test), clic sur les deux
    // plaques : retirées d'un coup (deux flous : pas de confirmation), puis remises par
    // l'annulation
    // (la tête de lecture est laissée en fin de montage : n'est « faite » que ce qui a été
    // réellement lu, une pause avant que l'écran ait suivi le retour à 0 ne compte plus, fiche I1)
    const paused = () => page.evaluate(() => document.querySelector(".frame video")?.paused ?? true);
    await page.locator('[data-entry="sweep"]').click();
    // en cas de délai dépassé, le message dit ce que faisait la vidéo (en pause ? à quel instant ?)
    let seen = null;
    await until(async () => {
      seen = await page.evaluate(() => {
        const v = document.querySelector(".frame video");
        return v ? { paused: v.paused, at: v.currentTime, ended: v.ended, ready: v.readyState } : null;
      });
      return !!seen && !seen.paused && seen.at > 0.1 && seen.at < 4;
    }, () => `la relecture démarre au début (vidéo : ${JSON.stringify(seen)})`);
    await page.locator('button[title="Lecture / pause (Espace)"]').click();
    await until(paused, "la relecture est en pause");
    await clickSource(page, engine, PAIR_BOX);
    await until(async () => (await disabledIds(engine)).length === 2, "les deux plaques sont retirées");
    assert.deepEqual(await disabledIds(engine), engine.info.pair);
    assert.equal(await page.locator("[data-remove-ask]").count(), 0);
    await page.locator('button[aria-label^="Annuler : "]').click();
    await until(async () => (await disabledIds(engine)).length === 0, "l'annulation remet les flous");
    assert.deepEqual(await timeline(), [first], "l'annulation ne défait pas la coupe");

    // la relecture n'a pas été regardée : ni l'écran ni le moteur ne doivent la tenir pour faite
    assert.equal(await paused(), true, "la relecture est restée en pause");
    assert.equal((await engine.state()).project.sweep.done, false, "relecture non faite pour le moteur");
    // export : la relecture n'est pas finie, il faut l'assumer
    await page.locator('nav.steps button[title$=": Export"]').click();
    await page.getByRole("button", { name: /^Exporter/ }).first().click();
    const dialog = page.locator(".export-dialog");
    await dialog.waitFor();
    const create = dialog.locator("button.primary");
    await dialog.locator('[data-left="sweep"]').waitFor({ timeout: 5000 }).catch(async () => {
      assert.fail(`le dialogue d'export ne rappelle pas la relecture non faite :\n${await dialog.innerText()}`);
    });
    await dialog.getByLabel("J'exporte quand même").check();
    const name = await dialog.locator("input[type=text]").inputValue();
    await create.click();
    const job = await jobDone(engine, "render");
    assert.equal(job.state, "done", job.message);
    assertVideo(path.join(engine.info.dir, name));
    assert.deepEqual(await disabledIds(engine), [], "les flous remis sont dans l'export");
  }));

test("Mode « Je choisis moi-même » : une zone tracée à la main, puis la vidéo créée", { timeout: 60000 }, () =>
  session(() => startEngineFrom("serveur_neuf.py"), "simple", async ({ engine, page }) => {
    await screen(page, /Que faut-il flouter/);
    await page.locator("[data-hand-choice]").click();
    await page.locator(".wiz-panel", { hasText: "ce que vous n'entourez pas reste visible" }).waitFor();
    await page.locator("[data-primary]:not(:disabled)", { hasText: "Continuer" }).click();
    await screen(page, /couper le début ou la fin/);
    let st = await engine.state();
    assert.deepEqual(st.project.settings.analysis.kinds, [], "rien n'est cherché automatiquement");
    await page.locator("[data-primary]:not(:disabled)", { hasText: "Ne rien couper" }).click();
    await screen(page, /Posez vos flous/);

    // un flou fixe, tracé à la souris sur le quart haut gauche de l'image
    await page.locator("[data-hand-add]").click();
    await screen(page, /Entourez ce qu'il faut cacher/);
    const canvas = await page.locator(".wiz-stage canvas").first().boundingBox();
    const at = (fx, fy) => [canvas.x + canvas.width * fx, canvas.y + canvas.height * fy];
    await page.mouse.move(...at(0.1, 0.15));
    await page.mouse.down();
    await page.mouse.move(...at(0.3, 0.4), { steps: 6 });
    await page.mouse.up();
    await page.locator("[data-hand-kind=fixed]").click();
    await screen(page, /Le flou est posé/);
    st = await engine.state();
    const tracks = Object.values(st.project.tracks).flat();
    assert.equal(tracks.length, 1);
    const [zone] = tracks;
    assert.equal(zone.source, "manual");
    assert.equal(zone.disabled, false);
    await page.locator("[data-hand-ok]").click();
    await screen(page, /Posez vos flous/);
    await page.locator("[data-hand-done]").click();

    // export : la vidéo n'a pas été regardée en entier, il faut l'assumer
    await screen(page, /Enregistrer la vidéo/);
    assert.match(await page.locator(".wiz-panel").innerText(), /1 flou ajouté à la main/);
    const create = page.locator("[data-primary]", { hasText: "Créer la vidéo floutée" });
    assert.equal(await create.isDisabled(), true);
    await page.locator("[data-confirm]").check();
    const name = await page.locator(".wiz-field input[type=text]").inputValue();
    await create.click();
    const job = await jobDone(engine, "render");
    assert.equal(job.state, "done", job.message);
    await screen(page, /Votre vidéo est prête/);
    assertVideo(path.join(engine.info.dir, name));
    // aucune analyse n'est partie, la zone tracée est la seule
    st = await engine.state();
    assert.equal(st.job.kind, "render");
    assert.deepEqual(Object.values(st.project.tracks).flat().map((t) => [t.id, t.source, t.disabled]), [[zone.id, "manual", false]]);
  }));

test("Mode simple : export refusé sur une vidéo abîmée que l'analyse n'avait pas vue, l'analyse est proposée", { timeout: 90000 }, () =>
  session(() => startEngineFrom("serveur_abime.py"), "simple", async ({ engine, page }) => {
    assert.ok(engine.info.noted >= 1, "la vidéo d'essai est bien abîmée : sa vraie analyse note un passage illisible");
    await screen(page, /Enregistrer la vidéo/);
    let st = await engine.state();
    assert.equal(st.project.clips[0].needs_analysis, false, "avant l'export, l'analyse passe pour faite");
    const name = await page.locator(".wiz-field input[type=text]").inputValue();
    await page.locator("[data-primary]", { hasText: "Créer la vidéo floutée" }).click();
    const job = await jobDone(engine, "render");
    assert.equal(job.state, "error", job.message);
    assert.equal(job.code, "video_unreadable");
    // l'écran dit pourquoi, et son bouton mène à ce que le message demande
    await screen(page, /La vidéo n'a pas pu être créée/);
    assert.match(await page.locator(".wiz-error").innerText(), /relancez l'analyse/);
    st = await engine.state();
    assert.equal(st.project.clips[0].needs_analysis, true, "le moteur donne l'analyse à refaire");
    assert.equal(fs.existsSync(path.join(engine.info.dir, name)), false, "aucune vidéo à moitié écrite");
    assert.equal(await page.locator("[data-primary]", { hasText: "Réessayer" }).count(), 0, "réessayer ne mènerait à rien");
    await page.locator("[data-redo-analysis]").click();
    await screen(page, /Lançons l'analyse/);
    assert.equal(await page.locator("[data-primary]", { hasText: "Lancer l'analyse" }).isEnabled(), true);
  }));
