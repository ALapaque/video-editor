// Réglages de l'interface gardés d'un lancement à l'autre (fiche B2) : mode simple ou avancé,
// qualité de lecture, volume, file d'attente, avertissements déjà vus…
//
// Le navigateur range ce qu'on lui confie par adresse ET port, et le port du moteur change à
// chaque lancement : rangés dans le navigateur, ces réglages étaient perdus. Ils sont donc
// confiés au moteur (`GET` et `PUT /api/prefs`, fichier `preferences.json` du dossier de
// Flouto), lus une fois avant le premier affichage (`loadPrefs`, voir main.ts). Le navigateur
// reste un secours, pour la séance en cours seulement : si le moteur n'a pas répondu, ou n'a
// pas encore la valeur.

const known: Record<string, unknown> = {}; // valeurs du moteur, puis celles écrites depuis
let loaded = false;
const waiting: (() => void)[] = [];

function local(key: string): unknown {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return undefined;
    try {
      return JSON.parse(raw);
    } catch {
      return raw; // ancienne valeur rangée en texte brut (le mode : « simple »)
    }
  } catch {
    return undefined; // stockage indisponible
  }
}

/** Valeur d'un réglage : celle du moteur, sinon celle du navigateur (séance en cours), sinon rien. */
export function getPref(key: string): unknown {
  return key in known ? known[key] : local(key);
}

let pending: Record<string, unknown> = {};
let timer = 0;
let sending: Promise<void> = Promise.resolve();

/** Enregistre un réglage (null : l'oublie). Envoyé au moteur un instant plus tard, avec ceux qui
 *  changent en même temps ; gardé aussi dans le navigateur, en secours. */
export function setPref(key: string, value: unknown): void {
  known[key] = value;
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* stockage indisponible : le moteur suffit */
  }
  pending[key] = value;
  window.clearTimeout(timer);
  timer = window.setTimeout(() => void flushPrefs(), 200);
}

/** Envoie tout de suite au moteur les réglages en attente (un envoi à la fois, dans l'ordre). */
export function flushPrefs(): Promise<void> {
  window.clearTimeout(timer);
  const changes = pending;
  pending = {};
  if (!Object.keys(changes).length) return sending;
  sending = sending.then(async () => {
    try {
      await fetch("/api/prefs", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes), keepalive: true });
    } catch {
      /* moteur injoignable : la valeur reste dans le navigateur pour cette séance */
    }
  });
  return sending;
}

/** Lit les réglages du moteur (une fois, avant le premier affichage). Ne bloque jamais plus de
 *  quelques secondes et ne lève jamais d'erreur : sans réponse, on garde le navigateur. */
export async function loadPrefs(timeoutMs = 4000): Promise<void> {
  const abort = new AbortController();
  const stop = window.setTimeout(() => abort.abort(), timeoutMs);
  try {
    const response = await fetch("/api/prefs", { signal: abort.signal });
    if (response.ok) {
      const data = (await response.json()) as { prefs?: Record<string, unknown> };
      for (const [key, value] of Object.entries(data.prefs ?? {})) if (!(key in known)) known[key] = value;
    }
  } catch {
    /* moteur injoignable ou trop lent : le navigateur sert de secours */
  } finally {
    window.clearTimeout(stop);
  }
  loaded = true;
  for (const fn of waiting.splice(0)) fn();
}

/** Appelle `fn` quand les réglages du moteur sont lus (tout de suite s'ils le sont déjà) : les
 *  modules qui préparent leur valeur au chargement la relisent ainsi avant le premier affichage. */
export function whenPrefsLoaded(fn: () => void): void {
  if (loaded) fn();
  else waiting.push(fn);
}

window.addEventListener("pagehide", () => void flushPrefs());
