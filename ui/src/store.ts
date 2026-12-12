// État de l'interface et calculs de montage. Le fichier projet, côté moteur, reste la seule
// source de vérité : chaque modification est envoyée au moteur, qui renvoie l'état complet.

import { computed, reactive } from "vue";
import { getPref, setPref } from "./prefs";
import { ApiError, call, link, type Clip, type DroppedTuple, type Progress, type Range, type ReviewItem, type State, type Track, type ZoneTuple } from "./api";

export interface Resolved {
  index: number;
  clip: Clip;
  fps: number;
  inFrame: number; // première image gardée
  outFrame: number; // première image non gardée
  offset: number; // début dans le montage, en secondes
  duration: number;
}

export const state = reactive({
  data: { project: null, job: null, version: 0 } as State,
  loaded: false,
  // Tête de lecture : passage du montage et image SOURCE affichée (exact, sans arrondi de temps).
  seg: 0,
  frame: 0,
  playing: false,
  selected: -1, // passage sélectionné dans la timeline
  selectedTrack: null as { clip: string; id: number } | null,
  tool: "none" as "none" | "manual" | "dash" | "redraw",
  toolHint: "", // consigne affichée sur l'image pendant le tracé, à la place de la consigne habituelle (mode simple)
  preview: "boxes" as "boxes" | "blur" | "off",
  muteIn: null as number | null, // début d'un passage muet en cours de pose (temps du montage)
  toast: "",
  toastKind: "info" as "info" | "error",
  toastCode: "", // nature du message affiché, pour qui doit le reconnaître (jamais d'après son texte)
  zoom: 0, // pixels par seconde ; 0 = ajusté à la largeur
  pendingDash: null as { clip: string; time: number; box: number[] } | null,
  jobOpen: false, // dialogue de progression ouvert (sinon réduit à l'indicateur de la ligne de guide)
  jobFinished: false, // traitement terminé pendant que le dialogue était réduit : résultat pas encore lu
  jobConfirm: false, // ouvrir le dialogue directement sur la confirmation d'annulation
  showDropped: false, // détections écartées par le score minimal : liste ouverte et contours gris sur la vidéo
  tab: "review" as "review" | "zones" | "settings", // onglet du panneau latéral
  step: 0, // étape du guide choisie à la main (1 à 4) ; 0 = étape déduite de l'état du projet
  mode: "" as Mode, // interface choisie ; "" = pas encore choisie (l'écran de choix s'affiche)
  loopRange: null as { from: number; to: number } | null, // extrait lu en boucle hors vérification (mode simple)
  // mode avancé : rectangle de flou tracé, en attente du choix « suivre » ou « zone fixe »
  pendingBlur: null as PendingBlur | null,
  // Flou mis en évidence sur la vidéo (vérification objet par objet, survol d'une vignette…) :
  // le lecteur le fait ressortir et assombrit le reste de l'image. null : rien de mis en évidence.
  focus: null as { clip: string; ids: number[] } | null,
  // Pendant la relecture : un clic sur un flou le retire aussitôt, sans arrêter la lecture.
  clickRemoves: false,
  // Dernier retrait fait d'un clic : de quoi proposer « Annuler », « Retirer aussi les N flous au
  // même endroit » et « Ne plus jamais flouter cet endroit ». null : rien à proposer.
  lastRemoved: null as { clip: string; ids: number[]; name: string; similar: number[] } | null,
  // Une partie des flous de l'aperçu n'a pas pu être chargée (nouvel essai en cours) : l'aperçu
  // ne doit pas laisser croire qu'il n'y a aucun flou. La vidéo enregistrée n'est pas concernée.
  zonesUnavailable: false,
});

// --- Mode simple ou avancé ----------------------------------------------------
// Le choix est gardé d'un lancement à l'autre (prefs.ts). Il ne concerne que la présentation : le
// projet ouvert, côté moteur, est le même dans les deux modes.
export type Mode = "" | "simple" | "advanced";
const MODE_KEY = "moto-blur:mode";

export function loadMode(): void {
  const saved = getPref(MODE_KEY);
  state.mode = saved === "simple" || saved === "advanced" ? saved : ""; // sinon : le choix sera demandé
}

export function setMode(mode: Mode): void {
  state.mode = mode;
  if (mode === "simple") state.jobOpen = false; // l'assistant montre la progression dans sa page
  setPref(MODE_KEY, mode);
}

/** Commandes du lecteur, renseignées par le composant Player à son montage. */
export const player = {
  play: async (): Promise<void> => {},
  pause: (): void => {},
};

export const project = computed(() => state.data.project);
export const job = computed(() => state.data.job);
export const busy = computed(() => state.data.job?.state === "running");
export const needsAnalysis = computed(() => project.value?.clips.some((c) => c.needs_analysis) ?? false);

export function fpsOf(clip: Clip): number {
  return clip.fps_num / clip.fps_den;
}

export function clipById(id: string): Clip | undefined {
  return project.value?.clips.find((c) => c.id === id);
}

export function resolve(timeline: Range[]): Resolved[] {
  const out: Resolved[] = [];
  let offset = 0;
  timeline.forEach((seg, index) => {
    const clip = clipById(seg.clip);
    if (!clip) return;
    const fps = fpsOf(clip);
    const inFrame = Math.max(0, Math.round(seg.start * fps));
    const outFrame = Math.min(clip.frames, Math.round(seg.end * fps));
    if (outFrame <= inFrame) return;
    const duration = (outFrame - inFrame) / fps;
    out.push({ index, clip, fps, inFrame, outFrame, offset, duration });
    offset += duration;
  });
  return out;
}

export const segments = computed(() => resolve(project.value?.timeline ?? []));
export const duration = computed(() => {
  const last = segments.value[segments.value.length - 1];
  return last ? last.offset + last.duration : 0;
});
export const current = computed<Resolved | undefined>(
  () => segments.value.find((s) => s.index === state.seg) ?? segments.value[0],
);
/** Position de la tête de lecture dans le montage, en secondes. */
export const time = computed(() => {
  const s = current.value;
  return s ? s.offset + (clampFrame(s, state.frame) - s.inFrame) / s.fps : 0;
});

function clampFrame(s: Resolved, frame: number): number {
  return Math.min(Math.max(frame, s.inFrame), s.outFrame - 1);
}

export function locate(t: number): { seg: Resolved; frame: number } | undefined {
  const list = segments.value;
  if (!list.length) return undefined;
  const clamped = Math.min(Math.max(t, 0), duration.value - 1e-6);
  const seg = list.find((s) => clamped < s.offset + s.duration) ?? list[list.length - 1];
  const frame = clampFrame(seg, seg.inFrame + Math.floor((clamped - seg.offset) * seg.fps + 1e-6));
  return { seg, frame };
}

export function seekTime(t: number): void {
  const where = locate(t);
  if (!where) return;
  state.seg = where.seg.index;
  state.frame = where.frame;
}

/** Positions dans le montage d'un intervalle de temps source (peut être coupé en morceaux). */
export function mapRange(range: Range): { start: number; end: number }[] {
  const out = [];
  for (const s of segments.value) {
    if (s.clip.id !== range.clip) continue;
    const a = Math.max(range.start, s.inFrame / s.fps);
    const b = Math.min(range.end, s.outFrame / s.fps);
    if (b >= a) out.push({ start: s.offset + a - s.inFrame / s.fps, end: s.offset + b - s.inFrame / s.fps });
  }
  return out;
}

export const visibleReview = computed(() => {
  const items: { item: ReviewItem; at: number; end: number; key: string }[] = [];
  for (const item of project.value?.review ?? []) {
    for (const part of mapRange(item)) {
      items.push({ item, at: part.start, end: part.end, key: item.key });
    }
  }
  return items.sort((a, b) => a.at - b.at);
});

export function formatTime(t: number, decimals = 2): string {
  const sign = t < 0 ? "-" : "";
  t = Math.abs(t);
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  const h = Math.floor(m / 60);
  const body = `${String(m % 60).padStart(2, "0")}:${s.toFixed(decimals).padStart(decimals ? decimals + 3 : 2, "0")}`;
  return sign + (h ? `${h}:${body}` : body);
}

export const kindLabel: Record<string, string> = {
  face: "visage",
  plate: "plaque",
  dash: "compteur",
  manual: "flou ajouté",
};

// --- Appels au moteur -------------------------------------------------------

/** Affiche un message. `code` : sa nature, pour qu'un autre écran le reconnaisse sans lire le texte. */
export function notify(message: string, kind: "info" | "error" = "info", sticky = false, code = ""): void {
  state.toastCode = code;
  state.toast = message;
  state.toastKind = kind;
  if (kind === "info" && !sticky) window.setTimeout(() => state.toast === message && (state.toast = ""), 5000);
}

export function apply(next: State): void {
  if (isStale(next)) return; // état plus ancien que celui affiché : ignoré (voir `link.filter`)
  const t = time.value;
  const was = state.data.job?.state === "running";
  const now = next.job?.state === "running";
  if (now && !was) {
    // nouveau traitement : le dialogue de progression s'ouvre, même s'il avait été réduit avant
    // (en mode simple, la progression s'affiche dans la page de l'assistant, sans dialogue)
    // (la file d'attente a son propre dialogue, dans les deux modes : voir batch.ts)
    // (un traitement discret, comme l'aperçu net, ne l'ouvre pas : la lecture continue)
    state.jobOpen = state.mode !== "simple" && next.job?.kind !== "batch" && !quiet;
    state.jobFinished = false;
  } else if (was && !now && next.job) {
    // un aperçu prêt n'a rien à dire : son dialogue se ferme seul ; sinon le résultat reste affiché,
    // ou attend dans l'indicateur si le dialogue était réduit
    if (quiet) state.jobOpen = false; // celui qui l'a lancé dit lui-même comment il a fini
    else if (next.job.kind === "proxy" && next.job.state === "done") state.jobOpen = false;
    else if (next.job.kind === "batch") state.jobOpen = false; // son dialogue montre le résultat
    // la vidéo exportée garde quelque chose de net : le résultat s'ouvre, même réduit (zéro fuite)
    else if (next.job.export?.check?.code === "check_found" && state.mode !== "simple") state.jobOpen = true;
    else if (!state.jobOpen) state.jobFinished = true;
  } else if (!next.job) {
    state.jobOpen = false;
    state.jobFinished = false;
  }
  state.data = next;
  if (next.project) seekTime(t); // la tête reste au même instant du montage
}

/** Liaison perdue : rien n'est affiché ici, l'écran « liaison perdue » s'en charge. */
function unreachable(error: unknown): boolean {
  return error instanceof ApiError && error.code === "unreachable";
}

export async function send(method: string, url: string, body?: unknown): Promise<State | undefined> {
  try {
    const next = await call<State>(method, url, body);
    apply(next);
    return next;
  } catch (error) {
    if (!unreachable(error)) notify((error as Error).message, "error");
    return undefined;
  }
}

// --- États périmés ------------------------------------------------------------
// Le moteur numérote ses états : `revision` monte à chaque changement de ce que l'état contient
// (flous, relecture, signalements, passages validés, traitements…), `version` seulement quand les
// flous changent. Une réponse partie avant une autre peut arriver après elle (moteur occupé, gros
// projet) : son état, plus ancien, ne doit pas remplacer celui qui est affiché. On compare donc
// `revision`. À révision égale (même contenu, seul l'avancement d'un traitement peut différer), la
// demande envoyée la dernière l'emporte et l'état complet est relu pour lever le doute. Un moteur
// plus ancien, sans `revision` : on compare `version` de la même façon.

const STALE = Symbol("état périmé");
let shownVersion = -1; // numéro du dernier état accepté
let shownRevision = -1; // sa révision (-1 : moteur sans révision, ou rien d'affiché)
let shownSeq = 0; // numéro d'ordre de la demande qui l'a apporté
let reconcileTimer = 0;

function isStale(data: unknown): boolean {
  return !!data && typeof data === "object" && STALE in data;
}

function looksLikeState(data: unknown): data is State {
  return !!data && typeof data === "object" && "version" in data && "project" in data && "job" in data;
}

link.filter = (data: unknown, seq: number): unknown => {
  if (!looksLikeState(data)) return data;
  const numbered = typeof data.revision === "number";
  const older = numbered
    ? data.revision! < shownRevision || (data.revision === shownRevision && seq < shownSeq)
    : data.version < shownVersion || (data.version === shownVersion && seq < shownSeq);
  if (!older) {
    shownVersion = data.version;
    shownRevision = numbered ? data.revision! : -1;
    shownSeq = seq;
    return data;
  }
  if (numbered ? data.revision === shownRevision : data.version === shownVersion) {
    // peut-être plus récent malgré tout (demandes traitées dans le désordre) : on relit l'état
    window.clearTimeout(reconcileTimer);
    reconcileTimer = window.setTimeout(() => void refresh(), 250);
  }
  // l'état affiché reste ; ce que la réponse apporte en plus (identifiant créé…) est gardé
  const kept: Record<string, unknown> = { ...state.data };
  for (const [key, value] of Object.entries(data)) {
    if (!["project", "job", "version", "revision", "profile", "features", "models"].includes(key)) kept[key] = value;
  }
  Object.defineProperty(kept, STALE, { value: true });
  return kept;
};

// --- Liaison avec le moteur ---------------------------------------------------
// Une demande restée sans réponse ne suffit pas à conclure : la route légère `/api/progress` le
// confirme. Liaison perdue : un seul écran, en plein écran (LinkLost.vue), avec de nouveaux essais
// espacés. À la reprise, on dit ce qui a été interrompu et les messages d'erreur périmés s'effacent.

export const connection = reactive({
  lost: false,
  checking: false,
  attempts: 0,
  nextTry: 0, // heure (ms) du prochain essai
  /** Traitement en cours au moment de la perte : nature (`kind`) et intitulé. */
  interrupted: null as { kind: string; label: string } | null,
});
let engineId = ""; // identifiant du démarrage du moteur, pour savoir s'il a été relancé
let retryTimer = 0;
const RETRY_DELAYS = [1000, 2000, 4000, 8000, 15000];

/** Traitement, dit en clair, pour les messages de perte et de reprise. */
const JOB_PHRASE: Record<string, string> = {
  analyze: "l'analyse de la vidéo",
  render: "la création de la vidéo floutée",
  proxy: "la préparation de l'aperçu",
  dash: "le suivi d'un objet",
  follow: "le suivi d'un flou ajouté",
  contour: "le calcul du contour précis",
  batch: "la file d'attente",
  estimate: "la mesure de la vitesse d'analyse",
  profile: "l'application de vos réglages habituels",
  dataset: "la préparation des images d'entraînement",
  offline: "la préparation de l'utilisation hors ligne",
};

export function jobPhrase(job: { kind: string; label: string }): string {
  return JOB_PHRASE[job.kind] ?? `le traitement « ${job.label} »`;
}

function health(): Promise<Progress> {
  return call<Progress>("GET", "/api/progress", undefined, 6000);
}

/** Vérifie la liaison ; si le moteur répond, reprend (et dit ce qui a été interrompu). */
export async function checkLink(): Promise<void> {
  if (connection.checking) return;
  connection.checking = true;
  window.clearTimeout(retryTimer);
  let h: Progress;
  try {
    h = await health();
  } catch {
    connection.checking = false;
    lose();
    return;
  }
  connection.checking = false;
  await resume(h);
}

function lose(): void {
  if (!connection.lost) {
    connection.lost = true;
    connection.attempts = 0;
    const j = state.data.job;
    connection.interrupted = j?.state === "running" ? { kind: j.kind, label: j.label } : null;
  } else {
    connection.attempts++;
  }
  const delay = RETRY_DELAYS[Math.min(connection.attempts, RETRY_DELAYS.length - 1)];
  connection.nextTry = Date.now() + delay;
  window.clearTimeout(retryTimer);
  retryTimer = window.setTimeout(() => void checkLink(), delay);
}

/** Le moteur répond : on note son identifiant ; après une perte ou une relance, on le dit. */
async function resume(h: Progress): Promise<void> {
  const restarted = !!engineId && !!h.engine && h.engine !== engineId;
  if (h.engine) engineId = h.engine;
  const shown = state.data.job;
  const interrupted =
    connection.interrupted ?? (restarted && shown?.state === "running" ? { kind: shown.kind, label: shown.label } : null);
  if (restarted) {
    // le moteur relancé recompte ses états depuis zéro, et n'a plus le traitement d'avant
    shownVersion = -1;
    shownRevision = -1;
    shownSeq = 0;
    state.data = { ...state.data, job: h.job };
    state.jobOpen = false;
    state.jobFinished = false;
  }
  const wasLost = connection.lost;
  if (!wasLost && !restarted) {
    // au repos : l'état a changé sans nous (rare) ? on le relit
    const behind = h.state_version !== state.data.version
      || (h.state_revision !== undefined && state.data.revision !== undefined && h.state_revision !== state.data.revision);
    if (state.loaded && !polling && behind) await refresh();
    return;
  }
  connection.lost = false;
  connection.interrupted = null;
  if (state.toastKind === "error") state.toast = ""; // messages d'avant la coupure : périmés
  let message: string;
  if (restarted && interrupted) {
    message = `Le moteur de Flouto a redémarré pendant ${jobPhrase(interrupted)} : ce traitement est interrompu. Vous pouvez le relancer.`;
    if (interrupted.kind === "render") message += " La vidéo floutée n'a pas été terminée.";
  } else if (restarted) {
    message = "Le moteur de Flouto a redémarré. Vos corrections sont enregistrées au fur et à mesure : elles sont conservées.";
  } else if (interrupted && h.job?.state === "running") {
    message = `La liaison avec le moteur est rétablie : ${jobPhrase(interrupted)} continue.`;
  } else {
    message = "La liaison avec le moteur est rétablie.";
  }
  await refresh();
  // le résultat d'un traitement fini pendant la coupure, s'il vient d'être affiché, passe avant
  if (!restarted && state.toast) return;
  // un traitement interrompu : le message reste affiché jusqu'au clic
  notify(message, restarted && interrupted ? "error" : "info", !!(restarted && interrupted));
}

link.lost = () => {
  // une demande sans réponse : on vérifie aussitôt (une coupure brève n'affiche rien)
  if (!connection.lost) void checkLink();
};
link.reached = () => {
  // une réponse arrive alors que la liaison était perdue : on reprend sans attendre l'essai prévu
  if (connection.lost) void checkLink();
};

// Battement de cœur au repos : un moteur arrêté se voit sans attendre le premier clic, et un
// moteur relancé est reconnu. Route légère, quelques octets toutes les 5 s, onglet visible seulement.
let heartbeat = 0;
export function watchLink(): void {
  if (heartbeat) return;
  const beat = (): void => {
    if (connection.lost || polling || connection.checking) return;
    if (document.visibilityState === "hidden") return;
    void checkLink();
  };
  heartbeat = window.setInterval(beat, 5000);
  beat();
}

// --- État complet et avancement d'un traitement ---------------------------------
// Pendant un traitement, l'interface n'interroge que la route légère (`/api/progress`) toutes les
// 600 ms ; l'état complet (lourd sur un long projet) n'est relu que si son numéro change ou quand
// le traitement se termine.

let polling = false;
export async function refresh(): Promise<void> {
  const before = state.data.job?.state;
  try {
    const next = await call<State>("GET", "/api/state");
    apply(next);
    state.loaded = true;
    const job = state.data.job;
    // dialogue de progression ouvert : il affiche lui-même le résultat ; réduit : message habituel
    if (!isStale(next) && before === "running" && job && job.state !== "running" && job.message && !state.jobOpen && state.mode !== "simple" && job.kind !== "batch" && !quiet) {
      notify(job.message, job.state === "error" ? "error" : "info", true); // reste affiché jusqu'au clic
    }
    if (job?.state !== "running") quiet = false;
    const p = state.data.project;
    if (p && job?.state !== "running" && p.clips.some((c) => !c.proxy && !c.missing)) {
      if (job?.state !== "error" && job?.state !== "cancelled") await send("POST", "/api/proxies");
    }
  } catch (error) {
    if (!unreachable(error)) notify((error as Error).message, "error");
  }
  if (state.data.job?.state === "running") schedulePoll();
}

function schedulePoll(): void {
  if (polling || connection.lost) return;
  polling = true;
  window.setTimeout(() => void poll(), 600);
}

async function poll(): Promise<void> {
  let h: Progress;
  try {
    h = await health();
  } catch {
    polling = false; // liaison perdue : l'écran dédié prend le relais, la reprise relira l'état
    return;
  }
  polling = false;
  if (connection.lost) return;
  if (h.engine && engineId && h.engine !== engineId) return void resume(h);
  if (h.engine) engineId = h.engine;
  const same = h.state_version === state.data.version
    && (h.state_revision === undefined || state.data.revision === undefined || h.state_revision === state.data.revision);
  if (h.job?.state === "running" && state.data.job?.state === "running" && same) {
    // seul l'avancement a changé : l'état complet n'est pas redemandé
    state.data = { ...state.data, job: h.job };
    schedulePoll();
    return;
  }
  await refresh(); // numéro changé, ou traitement terminé : état complet
}

export async function start(url: string, body?: unknown): Promise<void> {
  if (await send("POST", url, body ?? {})) void refresh();
}

/** Traitement discret en cours : lancé sans dialogue de progression, sans message de fin. */
let quiet = false;
/** Lance un traitement discret (aperçu net) : aucun dialogue ne s'ouvre et la lecture continue ;
 *  celui qui le lance suit lui-même son avancement et sa fin. Vrai s'il a démarré. */
export async function startQuiet(url: string, body?: unknown): Promise<boolean> {
  quiet = true;
  const started = !!(await send("POST", url, body ?? {}));
  if (started) void refresh();
  else quiet = false;
  return started;
}

// --- Montage ----------------------------------------------------------------

function round6(x: number): number {
  return Math.round(x * 1e6) / 1e6;
}

export async function saveMontage(timeline: Range[], mutes?: Range[]): Promise<void> {
  await send("PUT", "/api/montage", { timeline, mutes: mutes ?? project.value?.mutes ?? [] });
}

export async function splitAtPlayhead(): Promise<void> {
  const s = current.value;
  const p = project.value;
  if (!s || !p) return;
  if (state.frame <= s.inFrame || state.frame >= s.outFrame) {
    notify("Placez la tête de lecture à l'intérieur d'un passage pour le couper.");
    return;
  }
  const cut = round6(state.frame / s.fps);
  const timeline = p.timeline.flatMap((seg, i) =>
    i === s.index ? [{ ...seg, end: cut }, { ...seg, start: cut }] : [seg],
  );
  const t = time.value;
  await saveMontage(timeline);
  seekTime(t);
  state.selected = state.seg;
}

export async function deleteSegment(index: number): Promise<void> {
  const p = project.value;
  if (!p || index < 0) return;
  const t = segments.value.find((s) => s.index === index)?.offset ?? 0;
  await saveMontage(p.timeline.filter((_, i) => i !== index));
  state.selected = -1;
  seekTime(t);
}

export async function moveSegment(index: number, delta: number): Promise<void> {
  const p = project.value;
  const target = index + delta;
  if (!p || index < 0 || target < 0 || target >= p.timeline.length) return;
  const timeline = [...p.timeline];
  [timeline[index], timeline[target]] = [timeline[target], timeline[index]];
  await saveMontage(timeline);
  state.selected = target;
  const moved = segments.value.find((s) => s.index === target);
  if (moved) seekTime(moved.offset);
}

export async function trimSegment(index: number, edge: "start" | "end", frame: number): Promise<void> {
  const p = project.value;
  const s = segments.value.find((x) => x.index === index);
  if (!p || !s) return;
  const value = round6(frame / s.fps);
  await saveMontage(p.timeline.map((seg, i) => (i === index ? { ...seg, [edge]: value } : seg)));
}

/** Pose un passage muet entre deux instants du montage (réparti sur les passages concernés). */
export async function addMute(from: number, to: number): Promise<void> {
  const p = project.value;
  if (!p) return;
  const [a, b] = from <= to ? [from, to] : [to, from];
  const added: Range[] = [];
  for (const s of segments.value) {
    const lo = Math.max(a, s.offset);
    const hi = Math.min(b, s.offset + s.duration);
    if (hi - lo < 0.5 / s.fps) continue;
    const base = s.inFrame / s.fps - s.offset;
    added.push({ clip: s.clip.id, start: round6(lo + base), end: round6(hi + base) });
  }
  if (!added.length) {
    notify("Passage muet trop court.");
    return;
  }
  await saveMontage(p.timeline, [...p.mutes, ...added]);
}

export async function removeMute(index: number): Promise<void> {
  const p = project.value;
  if (p) await saveMontage(p.timeline, p.mutes.filter((_, i) => i !== index));
}

// --- Zones ------------------------------------------------------------------

const CHUNK = 240;
const zoneCache = new Map<string, Promise<Record<string, ZoneTuple[]>>>();
let cacheVersion = -1;

// Morceaux dont le chargement a échoué et qui sont en train d'être redemandés. Un échec n'est
// jamais gardé comme « aucun flou » : tant que l'information manque, l'aperçu le dit.
const zonesFailing = new Set<string>();
function setFailing(key: string, failing: boolean): void {
  if (failing) zonesFailing.add(key);
  else zonesFailing.delete(key);
  state.zonesUnavailable = zonesFailing.size > 0;
}

/** Flous d'un morceau de 240 images. La promesse ne se résout qu'avec la vraie réponse du moteur :
 *  en cas d'échec, la demande est refaite (après 0,5 s, puis 1 s, 2 s… jusqu'à 10 s). Elle est
 *  rejetée seulement si les flous ont changé entre-temps (la demande ne sert plus à rien). */
function chunkOf(clip: string, index: number): Promise<Record<string, ZoneTuple[]>> {
  if (cacheVersion !== state.data.version) {
    zoneCache.clear();
    cacheVersion = state.data.version;
  }
  const key = `${clip}:${index}`;
  let chunk = zoneCache.get(key);
  if (!chunk) {
    const from = index * CHUNK;
    const version = cacheVersion;
    const current = (): boolean => cacheVersion === version && zoneCache.get(key) === chunk;
    const load = async (): Promise<Record<string, ZoneTuple[]>> => {
      for (let delay = 500; ; delay = Math.min(delay * 2, 10000)) {
        try {
          const r = await call<{ frames: Record<string, ZoneTuple[]> }>("GET", `/api/zones?clip=${clip}&from=${from}&to=${from + CHUNK - 1}`);
          setFailing(key, false);
          return r.frames;
        } catch {
          if (!current()) break;
          setFailing(key, true);
          await new Promise((done) => window.setTimeout(done, delay));
          if (!current()) break;
        }
      }
      setFailing(key, false); // abandonnée : une nouvelle demande dira si le problème demeure
      throw new Error("flous changés entre-temps");
    };
    chunk = load();
    zoneCache.set(key, chunk);
  }
  return chunk;
}

const ready = new Map<string, Record<string, ZoneTuple[]>>();

/** Zones de l'image `frame`, si elles sont déjà chargées ; sinon lance le chargement. */
export function zonesNow(clip: string, frame: number, onLoad?: () => void): ZoneTuple[] | undefined {
  const index = Math.floor(frame / CHUNK);
  const key = `${state.data.version}:${clip}:${index}`;
  const loaded = ready.get(key);
  if (loaded) {
    if (frame % CHUNK > CHUNK - 60) chunkOf(clip, index + 1).catch(() => {}); // préchargement de la suite
    return loaded[String(frame)] ?? [];
  }
  chunkOf(clip, index).then(
    (frames) => {
      if (ready.size > 40) ready.clear();
      ready.set(key, frames);
      onLoad?.();
    },
    () => {}, // flous changés entre-temps : le prochain affichage redemande la bonne version
  );
  return undefined;
}

// Détections écartées par le score minimal : absentes des zones de flou, demandées à part et
// seulement quand l'utilisateur veut les voir.
const droppedCache = new Map<string, Record<string, DroppedTuple[]> | Promise<void>>();

/** Détections écartées sur l'image `frame`, si elles sont déjà chargées ; sinon lance le chargement. */
export function droppedNow(clip: string, frame: number, onLoad?: () => void): DroppedTuple[] | undefined {
  const index = Math.floor(frame / CHUNK);
  const key = `${state.data.version}:${clip}:${index}`;
  const loaded = droppedCache.get(key);
  if (loaded && !(loaded instanceof Promise)) return loaded[String(frame)] ?? [];
  if (!loaded) {
    if (droppedCache.size > 40) droppedCache.clear();
    const from = index * CHUNK;
    droppedCache.set(
      key,
      call<{ dropped?: Record<string, DroppedTuple[]> }>("GET", `/api/zones?clip=${clip}&from=${from}&to=${from + CHUNK - 1}&dropped=1`)
        .then((r) => {
          droppedCache.set(key, r.dropped ?? {});
          onLoad?.();
        })
        .catch(() => void droppedCache.delete(key)),
    );
  }
  return undefined;
}

/** Nom de chaque objet désigné à la main (catégorie « dash »), par clip et numéro de piste. */
export const objectNames = computed(() => {
  const names = new Map<string, string>();
  for (const [clip, tracks] of Object.entries(project.value?.tracks ?? {})) {
    for (const t of tracks) if (t.kind === "dash") names.set(`${clip}:${t.id}`, t.name);
  }
  return names;
});

/** Pistes du clip affiché présentes à l'image courante (prolongations comprises). */
export const tracksNow = computed<Track[]>(() => {
  const s = current.value;
  if (!s || !project.value) return [];
  const t = state.frame / s.fps;
  const general = Number(project.value.settings.blur.extend_s ?? 0.3);
  return (project.value.tracks[s.clip.id] ?? []).filter((tr) => {
    const before = tr.source === "manual" ? 0 : (tr.blur_before_s ?? tr.extend_before_s ?? general);
    const after = tr.source === "manual" ? 0 : (tr.blur_after_s ?? tr.extend_after_s ?? general);
    return t >= tr.start - before - 0.05 && t <= tr.end + after + 0.05;
  });
});
/** Parmi elles, les détections écartées par le score minimal. */
export const droppedHere = computed(() => tracksNow.value.filter((tr) => tr.below_min_score && !tr.disabled).sort((a, b) => b.best_score - a.best_score));

export function trackById(clip: string, id: number): Track | undefined {
  return project.value?.tracks[clip]?.find((t) => t.id === id);
}

export async function patchTrack(clip: string, id: number, changes: Partial<Track>): Promise<void> {
  await send("PATCH", "/api/tracks", { clip, id, ...changes });
}

export async function deleteTrack(clip: string, id: number): Promise<void> {
  await send("DELETE", `/api/tracks?clip=${clip}&id=${id}`);
  if (state.selectedTrack?.id === id) state.selectedTrack = null;
}

export async function saveManual(clip: string, keyframes: number[][], id?: number, kind = "manual"): Promise<void> {
  const next = await send("POST", "/api/manual", { clip, keyframes, id, kind });
  if (next?.created !== undefined) state.selectedTrack = { clip, id: next.created };
}

/* === mode avancé : ajouts === */

/** Rectangle de flou tracé à la main, avant le choix entre « suivre » et « zone fixe ». */
export interface PendingBlur {
  clip: string;
  time: number; // instant du tracé, en secondes de temps source
  box: number[]; // x1, y1, x2, y2 en pixels de l'image source
  start: number; // portion où suivre : le passage du montage affiché (secondes de temps source)
  end: number;
  fixed: number[][]; // images clés de la zone fixe, si ce choix est retenu
  guided: boolean; // tracé depuis « Il manque un flou », pendant la vérification
}

/* === fin des ajouts du mode avancé === */

/* === nouveau flux, mode avancé === */

// Flous d'une image, sans à-coup. Chaque correction change la version du projet et oblige à
// redemander les flous au moteur : `zonesNow` ne renvoie alors plus rien le temps de la réponse, et
// tous les flous disparaissaient un instant de l'image. Ici, tant que la réponse n'est pas arrivée,
// on garde les flous de la version précédente (sans ceux qui viennent d'être retirés) ; la suite
// est demandée dès la moitié du morceau en cours, et chaque morceau n'est demandé qu'une fois.
const steady = new Map<string, { version: number; frames: Record<string, ZoneTuple[]> }>();
const steadyAsked = new Map<string, "pending" | "done">();
function steadyKey(clip: string, index: number): string {
  return `${project.value?.path}|${clip}:${index}`; // « c1 » désigne un autre fichier dans un autre projet
}
let steadyOff = { version: -1, clip: "", ids: new Set<number>() };

function askSteady(clip: string, index: number, onLoad?: () => void): void {
  if (index < 0) return;
  const version = state.data.version;
  const key = `${version}:${clip}:${index}`;
  const asked = steadyAsked.get(key);
  if (asked === "pending" || (asked === "done" && ready.has(key))) return;
  if (steadyAsked.size > 300) steadyAsked.clear();
  steadyAsked.set(key, "pending");
  const slot = steadyKey(clip, index);
  chunkOf(clip, index).then(
    (frames) => {
      steadyAsked.set(key, "done");
      if (version === state.data.version) {
        if (ready.size > 40) ready.clear();
        ready.set(key, frames);
      }
      const kept = steady.get(slot);
      if (!kept || kept.version <= version) {
        if (steady.size > 60) steady.clear();
        steady.set(slot, { version, frames });
      }
      onLoad?.();
    },
    () => {
      // demande abandonnée (flous changés) : rien n'est retenu, une nouvelle demande partira
      steadyAsked.delete(key);
      onLoad?.();
    },
  );
}

/** Comme `zonesNow`, mais pendant un rechargement on garde les flous connus au lieu de ne rien
 *  montrer. `undefined` seulement si l'on ne sait encore rien de cette partie du clip. */
export function zonesSteady(clip: string, frame: number, onLoad?: () => void): ZoneTuple[] | undefined {
  const index = Math.floor(frame / CHUNK);
  if (frame % CHUNK > CHUNK / 2) askSteady(clip, index + 1); // la suite, bien avant d'y arriver
  const loaded = ready.get(`${state.data.version}:${clip}:${index}`);
  if (loaded) {
    const kept = steady.get(steadyKey(clip, index));
    if (!kept || kept.version < state.data.version) steady.set(steadyKey(clip, index), { version: state.data.version, frames: loaded });
    return loaded[String(frame)] ?? [];
  }
  askSteady(clip, index, onLoad);
  const old = steady.get(steadyKey(clip, index));
  if (!old) return undefined;
  if (steadyOff.version !== state.data.version || steadyOff.clip !== clip) {
    const ids = new Set<number>();
    for (const t of project.value?.tracks[clip] ?? []) if (t.disabled) ids.add(t.id);
    steadyOff = { version: state.data.version, clip, ids };
  }
  const off = steadyOff.ids;
  const zones = old.frames[String(frame)] ?? [];
  if (!off.size) return zones;
  // un flou retiré ne reste pas affiché ; des flous réunis en une zone la gardent tant qu'il en reste un
  return zones.filter((z) => !(off.has(z[7]) && (z[9] ?? []).every((id) => off.has(id))));
}

/* === fin : nouveau flux, mode avancé === */
