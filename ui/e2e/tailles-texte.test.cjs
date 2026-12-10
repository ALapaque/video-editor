// Tailles de texte (lot K2, fiche I14) : tailles relatives (rem), base de 14 px quand le système
// garde sa taille par défaut (16 px), qui suit la taille du texte choisie dans le système ; en
// mode avancé, moins de 20 % du texte visible est sous 13 px (67 à 72 % avant).
"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { startEngine, openUi, until } = require("./outils.cjs");

/** Part (en %) du texte visible écrit sous 13 px, comptée en caractères. */
const smallShare = (page) => page.evaluate(() => {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  let all = 0;
  let small = 0;
  while ((n = walker.nextNode())) {
    const t = n.textContent.trim();
    const p = n.parentElement;
    if (!t || !p || p.offsetParent === null) continue;
    const size = Math.round(parseFloat(getComputedStyle(p).fontSize) * 2) / 2;
    all += t.length;
    if (size < 13) small += t.length;
  }
  return (100 * small) / Math.max(1, all);
});

test("K2 (advanced) : moins de 20 % du texte sous 13 px, dans les trois onglets", { timeout: 60000 }, async () => {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode: "advanced", width: 1500, height: 900 });
    const { page } = ui;
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    await until(async () => (await page.locator("[role=dialog]").count()) === 0, "la fenêtre de progression de l'aperçu est fermée", 30000);
    for (const tab of ["Vérification", "Flous", "Réglages"]) {
      await page.locator(".tabs button", { hasText: tab }).click();
      const share = await smallShare(page);
      assert.ok(share < 20, `onglet ${tab} : ${share.toFixed(0)} % du texte sous 13 px`);
    }
    assert.deepEqual(ui.errors, [], "aucune erreur de script dans la page");
  } finally {
    await ui?.close();
    await engine.stop();
  }
});

test("K2 : les tailles suivent la taille de texte du système (base relative, 14 px par défaut)", { timeout: 60000 }, async () => {
  const engine = await startEngine();
  let ui;
  try {
    ui = await openUi(engine, { mode: "advanced" });
    const { page } = ui;
    await page.locator('[data-entry="sweep"]').waitFor({ timeout: 30000 });
    const sizes = () => page.evaluate(() => ({
      root: parseFloat(getComputedStyle(document.documentElement).fontSize),
      body: parseFloat(getComputedStyle(document.body).fontSize),
      tab: parseFloat(getComputedStyle(document.querySelector(".tabs button")).fontSize),
    }));
    const base = await sizes();
    assert.equal(base.root, 14, "base de 14 px quand le système garde 16 px");
    assert.equal(base.body, 14);
    // taille de texte du système agrandie de 25 % (20 px au lieu de 16) : tout suit dans la même proportion
    await page.evaluate(() => document.documentElement.style.setProperty("font-size", `${0.875 * 20}px`));
    const big = await sizes();
    assert.equal(big.body, 17.5);
    assert.ok(Math.abs(big.tab / base.tab - 1.25) < 0.02, `les onglets suivent : ${base.tab} → ${big.tab} px`);
  } finally {
    await ui?.close();
    await engine.stop();
  }
});
