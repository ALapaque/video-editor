// Fiche I1 : la relecture n'est « faite » que si la vidéo a vraiment été regardée, dans les deux
// modes. Reprend les scripts de l'analyse t1-relecture-fin.js (mode simple, touche Fin),
// t3b-saut-timeline.js (mode avancé, clic plus loin dans la bande de montage) et t3-avance.js
// (pause, touche Fin, « Terminer »), plus la relecture en deux séances, les flous masqués, l'ancien
// projet « relecture faite » et le départ en fin de montage suivi d'une pause immédiate. En fin de
// fichier : l'image affichée avant un saut, que le navigateur signale encore en plein saut.
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { startEngine, openUi, until } = require("./outils.cjs");
const { startEngineFrom, screen, previewsReady } = require("./outils_parcours.cjs");

/** Moteur neuf (ou `start`), interface ouverte dans le mode voulu ; tout est fermé à la fin. */
async function session(mode, work, start = startEngine) {
  const engine = await start();
  const opened = [];
  const open = async (init = null) => {
    const ui = await openUi(engine, { mode, init });
    opened.push(ui);
    const sweeps = [];
    ui.page.on("request", (r) => r.method() === "PUT" && r.url().endsWith("/api/sweep") && sweeps.push(r.postDataJSON()));
    return { page: ui.page, sweeps, close: () => ui.close() };
  };
  try {
    await work({ engine, open });
    for (const ui of opened) assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    for (const ui of opened) await ui.close().catch(() => undefined);
    await engine.stop();
  }
}

const video = (page) => page.evaluate(() => {
  const v = document.querySelector(".frame video");
  return v ? { t: v.currentTime, paused: v.paused } : { t: 0, paused: true };
});
const sweepOf = async (engine) => (await engine.state()).project.sweep;
/** Secondes lues retenues par le moteur pour le clip d'essai. */
const seenBy = (sweep, clip) => (sweep.seen?.[clip] ?? []).reduce((n, [a, b]) => n + b - a, 0);

/** Lance la relecture complète et attend que la vidéo défile. */
async function startSweep(page, mode) {
  if (mode === "simple") await page.locator("[data-primary]", { hasText: /Regarder la vidéo|Reprendre/ }).click();
  else await page.locator('[data-entry="sweep"]').click();
  await until(async () => {
    const v = await video(page);
    return !v.paused && v.t > 0.3;
  }, "la relecture démarre");
}

/** Attend la fin de la lecture (vidéo arrêtée sur la dernière image). */
async function ended(page, engine) {
  await until(async () => {
    const v = await video(page);
    return v.paused && v.t > engine.info.duration - 0.5;
  }, "la lecture arrive au bout", 20000);
}

/** Écran « pas finie » : la fin est atteinte, mais des passages n'ont pas été regardés. */
function gapsNote(page, mode) {
  return mode === "simple" ? page.locator(".wiz-panel [data-gaps]") : page.locator(".review-pane [data-gaps]");
}

/** Relecture vraiment finie : l'écran le dit et le moteur l'a notée. */
async function finished(page, mode, engine) {
  if (mode === "simple") await screen(page, /Vous avez tout regardé/);
  else await page.locator(".review-pane .why-text", { hasText: "Relecture faite." }).waitFor({ timeout: 20000 });
  await until(async () => (await sweepOf(engine)).done, "la relecture est notée faite par le moteur");
  assert.equal((await sweepOf(engine)).left, 0);
}

for (const mode of ["simple", "advanced"]) {
  test(`I1 (${mode}) : un saut vers la fin ne vaut pas relecture ; « Regarder ce qui manque » la termine`, { timeout: 60000 }, () =>
    session(mode, async ({ engine, open }) => {
      const { page, sweeps } = await open();
      await startSweep(page, mode);
      if (mode === "simple") {
        await page.keyboard.press("End"); // t1-relecture-fin.js
      } else {
        // t3b-saut-timeline.js : un clic plus loin dans la bande de montage, la lecture continue
        const track = await page.locator(".timeline .track").boundingBox();
        const ruler = await page.locator(".timeline .ruler").boundingBox();
        await page.mouse.click(track.x + track.width * 0.82, ruler.y + ruler.height / 2);
        if ((await video(page)).paused) await page.keyboard.press("Space");
      }
      await ended(page, engine);
      const note = gapsNote(page, mode);
      await note.waitFor();
      assert.match(await note.innerText(), /Il reste|il reste/);
      if (mode === "simple") assert.doesNotMatch(await page.locator(".wiz-panel h1").innerText(), /tout regardé/);
      else assert.equal(await page.locator(".review-pane .why-text", { hasText: "Relecture faite." }).count(), 0);
      await until(async () => (await sweepOf(engine)).position > engine.info.duration - 0.5, "la position de fin est envoyée");
      const sweep = await sweepOf(engine);
      assert.equal(sweep.done, false, "relecture non faite pour le moteur");
      assert.ok(sweep.left > 1, `il reste des passages : ${JSON.stringify(sweep)}`);
      assert.ok(sweeps.every((b) => !("done" in b)), "l'interface ne décide plus « faite »");
      // le bouton ramène au premier passage non regardé ; regardé jusqu'au bout, la relecture est faite
      await page.locator("[data-watch-missing]").click();
      await until(async () => !(await video(page)).paused, "la lecture reprend au passage manquant");
      await finished(page, mode, engine);
    }));

  test(`I1 (${mode}) : relecture en deux séances, projet fermé puis rouvert`, { timeout: 60000 }, () =>
    session(mode, async ({ engine, open }) => {
      let ui = await open();
      await startSweep(ui.page, mode);
      await until(async () => (await video(ui.page)).t > 3, "trois secondes regardées");
      await ui.page.keyboard.press("Space"); // pause : ce qui a été regardé part au moteur
      await until(async () => seenBy(await sweepOf(engine), engine.info.clip) > 2.5, "les passages lus sont notés");
      assert.equal((await sweepOf(engine)).done, false);
      await ui.close();
      // le moteur est relancé : il relit le projet enregistré
      await engine.restart();
      const sweep = await sweepOf(engine);
      assert.ok(seenBy(sweep, engine.info.clip) > 2.5 && !sweep.done, JSON.stringify(sweep));
      ui = await open();
      if (mode === "simple") {
        await ui.page.locator(".wiz-panel [data-gaps]").waitFor({ timeout: 30000 });
        await ui.page.locator("[data-primary]", { hasText: "Reprendre à" }).waitFor();
      } else {
        await ui.page.locator(".review-pane [data-gaps]").waitFor({ timeout: 30000 });
        assert.match(await ui.page.locator('[data-entry="sweep"]').innerText(), /Reprendre à 0?0:0[2-9]/);
      }
      await startSweep(ui.page, mode);
      assert.ok((await video(ui.page)).t > 1.5, "la lecture reprend où elle s'était arrêtée");
      await finished(ui.page, mode, engine);
    }, () => startEngineFrom("serveur_essai.py")));

  test(`I1 (${mode}) : un ancien projet « relecture faite » est à refaire, et l'écran dit pourquoi`, { timeout: 60000 }, () =>
    session(mode, async ({ engine, open }) => {
      await engine.halt();
      const doc = JSON.parse(fs.readFileSync(engine.info.project, "utf8"));
      doc.sweep = { position: engine.info.duration, done: true }; // écrit par une version d'avant
      fs.writeFileSync(engine.info.project, JSON.stringify(doc));
      await engine.restart();
      const sweep = await sweepOf(engine);
      assert.equal(sweep.done, false);
      assert.equal(sweep.old, true);
      const { page } = await open();
      const note = mode === "simple" ? page.locator(".wiz-panel [data-old]") : page.locator(".review-pane [data-old]");
      await note.waitFor({ timeout: 30000 });
      assert.match(await note.innerText(), /version précédente de Flouto/);
      if (mode === "advanced") assert.match(await page.locator(".review-pane [data-redo]").innerText(), /à refaire/);
    }, () => startEngineFrom("serveur_essai.py")));
}

test("I1 (advanced) : flous masqués pendant la lecture, rien n'est compté", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, open }) => {
    const { page } = await open();
    await startSweep(page, "advanced");
    await page.locator("[data-hide-blurs]").click();
    await ended(page, engine);
    await page.locator(".review-pane [data-gaps]").waitFor();
    await until(async () => (await sweepOf(engine)).position > engine.info.duration - 0.5, "la position de fin est envoyée");
    const sweep = await sweepOf(engine);
    assert.equal(sweep.done, false);
    assert.ok(sweep.left > engine.info.duration - 2, `presque tout reste à voir : ${JSON.stringify(sweep)}`);
  }));

test("I1 (advanced) : pause, touche Fin, « Terminer » (t3-avance.js) : pas faite", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, open }) => {
    const { page, sweeps } = await open();
    await startSweep(page, "advanced");
    await page.keyboard.press("Space");
    await until(async () => (await video(page)).paused, "pause");
    await page.keyboard.press("End");
    await page.locator(".review-pane [data-gaps]").waitFor();
    await page.locator(".review-pane .card button.wide", { hasText: "Terminer" }).click();
    const result = page.locator(".review-pane .card.result");
    await result.waitFor();
    assert.match(await result.innerText(), /la relecture : regardez la vidéo une fois/);
    await until(async () => (await sweepOf(engine)).position > engine.info.duration - 0.5, "la position de fin est envoyée");
    assert.equal((await sweepOf(engine)).done, false);
    assert.ok(sweeps.every((b) => !("done" in b)), "l'interface ne décide plus « faite »");
  }));

// Cas relevé par les parcours (lot de tests) : relecture lancée la tête de lecture en fin de
// montage, puis pause avant que l'écran ait suivi le retour au début. L'ancienne règle comptait
// alors la relecture comme finie (une fois sur dix). Rendu déterministe : les deux clics dans la
// même tâche du navigateur. Rien n'a été lu : la relecture ne peut pas être faite.
test("I1 (advanced) : relecture lancée en fin de montage puis mise en pause aussitôt : jamais « faite »", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, open }) => {
    const { page, sweeps } = await open();
    await previewsReady(page, engine);
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    // tête de lecture au bout de la bande de montage
    const track = await page.locator(".timeline .track").boundingBox();
    const ruler = await page.locator(".timeline .ruler").boundingBox();
    await page.mouse.click(track.x + track.width - 1, ruler.y + ruler.height / 2);
    await until(() => page.evaluate(() => {
      const v = document.querySelector(".frame video");
      return !!v && v.currentTime > 9.5;
    }), "tête de lecture en fin de montage");
    await page.evaluate(() => {
      document.querySelector('[data-entry="sweep"]').click();
      document.querySelector('button[title="Lecture / pause (Espace)"]').click();
    });
    await until(async () => (await video(page)).paused, "pause immédiate");
    // l'écran a suivi : relecture en pause au début (ou fin sans lecture), jamais « faite »
    await page.locator(".review-pane .why-text", { hasText: /Relecture en pause|pas finie/ }).waitFor();
    // ce que voyait l'ancienne règle quand l'écran n'avait pas suivi : tête en fin de montage, en
    // pause, sans rien avoir lu ; en quittant, elle envoyait « faite »
    await page.keyboard.press("End");
    await page.locator(".review-pane [data-gaps]").waitFor();
    await page.locator(".review-pane button", { hasText: "Quitter" }).click();
    await page.locator('[data-entry="sweep"]').waitFor();
    await until(() => sweeps.some((b) => b.position > engine.info.duration - 0.5), "la position atteinte est envoyée en quittant");
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    const sweep = await sweepOf(engine);
    assert.equal(sweep.done, false, JSON.stringify(sweep));
    assert.equal(await page.locator(".review-pane .why-text", { hasText: "Relecture faite." }).count(), 0);
    assert.ok(sweeps.every((b) => !("done" in b)), "l'interface ne décide plus « faite »");
  }));

// --- Image d'avant un saut, signalée en plein saut ------------------------------------------------
// Relevé sur Chromium, machine chargée, pendant ces parcours (une fois sur trois à une fois sur
// huit) : touche Fin en pleine lecture, saut de 0,40 s à 9,98 s ; 4 ms plus tard la vidéo signale
// encore l'image 0,43 s (`seeking` vrai) ; la vidéo finit 10 ms après, avant que la dernière image
// soit signalée. Le lecteur prenait l'image 0,43 s pour l'avancée de la lecture : la tête de
// lecture revenait d'où elle venait et l'écran restait sur « Regardez la vidéo », vidéo arrêtée.
// Les deux parcours qui suivent rejouent cet ordre à coup sûr, sans dépendre de la charge.

/** À poser avant le chargement de l'interface (`open(staleFrames)`). Fait signaler une fois, juste
 *  après le prochain saut demandé à la vidéo (donc en plein saut), la dernière image déjà
 *  signalée. Armé par `window.__stale.armed = true`. Avec `hold`, les images suivantes n'arrivent
 *  qu'une fois la vidéo finie, comme dans le relevé. `last` : instant de la dernière image signalée. */
function staleFrames() {
  const shim = (window.__stale = { armed: false, hold: false, sent: 0, last: -1 });
  let pending = null; // demande d'image du lecteur, pas encore servie
  let shown = null; // dernière image signalée par la vidéo
  let holding = false;
  const held = [];
  const request = HTMLVideoElement.prototype.requestVideoFrameCallback;
  HTMLVideoElement.prototype.requestVideoFrameCallback = function (cb) {
    const entry = { done: false, run: null };
    entry.run = (now, meta) => {
      if (entry.done) return;
      entry.done = true;
      cb(now, meta);
    };
    pending = entry;
    return request.call(this, (now, meta) => {
      if (entry.done) return; // déjà servie par l'image d'avant le saut
      shown = meta;
      shim.last = meta.mediaTime;
      if (holding) held.push(() => entry.run(now, meta));
      else entry.run(now, meta);
    });
  };
  const time = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "currentTime");
  Object.defineProperty(HTMLMediaElement.prototype, "currentTime", {
    configurable: true, enumerable: time.enumerable, get: time.get,
    set(value) {
      time.set.call(this, value);
      if (!shim.armed || !pending || pending.done || !shown) return;
      shim.armed = false; // une seule fois
      const entry = pending;
      const meta = shown;
      // après le code qui a demandé le saut, avant que la vidéo ait pu le faire
      queueMicrotask(() => {
        if (entry.done) return;
        shim.sent++;
        holding = shim.hold;
        entry.run(performance.now(), meta);
      });
    },
  });
  document.addEventListener("ended", () => setTimeout(() => {
    holding = false;
    for (const run of held.splice(0)) run();
  }, 0), true);
}
const stale = (page) => page.evaluate(() => window.__stale);

test("I1 (simple) : touche Fin en pleine lecture, image d'avant le saut encore signalée : la fin est atteinte", { timeout: 60000 }, () =>
  session("simple", async ({ engine, open }) => {
    const { page } = await open(staleFrames);
    await startSweep(page, "simple");
    await until(async () => (await stale(page)).last > 0.2, "la vidéo signale ses images");
    await page.evaluate(() => Object.assign(window.__stale, { armed: true, hold: true }));
    await page.keyboard.press("End");
    await ended(page, engine);
    assert.equal((await stale(page)).sent, 1, "l'image d'avant le saut a été signalée en plein saut");
    // la tête de lecture est restée à la fin : l'écran dit que la vidéo est finie, pas regardée
    await gapsNote(page, "simple").waitFor({ timeout: 10000 });
    await until(async () => (await sweepOf(engine)).position > engine.info.duration - 0.5, "la position de fin est envoyée");
    assert.equal((await sweepOf(engine)).done, false, "relecture non faite pour le moteur");
  }));

// Même image trompeuse, cette fois plus loin que la fin du passage où la lecture démarre : le
// lecteur croyait ce passage fini et lançait le suivant sans l'avoir montré (et le comptait comme
// regardé s'il durait moins d'une seconde). Ici le premier passage dure 3 s : sauté, il manquerait.
test("I1 (advanced) : relecture lancée, image d'un passage plus loin encore signalée : le premier passage est montré", { timeout: 60000 }, () =>
  session("advanced", async ({ engine, open }) => {
    const clip = engine.info.clip;
    const cut = await engine.api("PUT", "/api/montage", { timeline: [{ clip, start: 0, end: 3 }, { clip, start: 6, end: 10 }], mutes: [] });
    assert.equal(cut.status, 200, JSON.stringify(cut.body));
    const { page } = await open(staleFrames);
    await previewsReady(page, engine);
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    // tête de lecture dans le second passage, à l'arrêt : la vidéo y affiche (et signale) une image
    const track = await page.locator(".timeline .track").boundingBox();
    const ruler = await page.locator(".timeline .ruler").boundingBox();
    await page.mouse.click(track.x + track.width * 0.75, ruler.y + ruler.height / 2);
    await until(async () => (await stale(page)).last > 7, "la vidéo signale une image du second passage");
    await page.evaluate(() => (window.__stale.armed = true));
    await page.locator('[data-entry="sweep"]').click();
    await ended(page, engine);
    assert.equal((await stale(page)).sent, 1, "l'image du second passage a été signalée en plein saut");
    // les deux passages ont été lus d'un bout à l'autre : relecture faite, rien ne manque
    await until(async () => (await sweepOf(engine)).position > 6.5, "la position de fin est envoyée");
    const sweep = await sweepOf(engine);
    assert.equal(sweep.done, true, `le premier passage n'a pas été montré : ${JSON.stringify(sweep)}`);
    await finished(page, "advanced", engine);
  }));
