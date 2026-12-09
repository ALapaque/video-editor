// Relecture complète : ce qui a vraiment été regardé (fiche I1). Une seule règle pour les deux modes.
//
// Le lecteur signale chaque image qu'il affiche en LECTURE (`notePlayed`) ; ne comptent ni un saut
// (clic dans la bande, touche Fin, glissement de la tête de lecture), ni une lecture au-delà de 2×,
// ni une lecture « flous masqués » ou sans flous affichés, ni une lecture hors relecture. Les
// passages lus sont rangés par clip, en secondes du clip, et envoyés au moteur (`/api/sweep`), qui
// les garde dans le projet et décide seul si la relecture est faite : tous les passages gardés au
// montage couverts, à `SWEEP_TOLERANCE` près. Ce module calcule la même couverture pour l'affichage
// (« il reste 3 min 20 non regardées », premier passage non regardé), avec ce qui n'est pas encore
// parti au moteur.

import { computed, reactive, watch } from "vue";
import { call, type State } from "./api";
import { apply, duration, project, segments, state, time } from "./store";

/** Vitesse au-delà de laquelle une lecture ne compte plus : on n'y voit plus rien. */
export const SWEEP_MAX_RATE = 2;
/** Trou non regardé toléré (raccords, première et dernière image), en secondes : même valeur que le moteur. */
export const SWEEP_TOLERANCE = 0.25;
/** Pas de lecture au-delà duquel on ne compte pas (image en retard après un saut), en secondes du clip. */
const MAX_STEP = 1;

type Span = [number, number];

/** Lectures qui comptent : la relecture complète (review.ts), « Posez vos flous » (assistant). */
export const reading = reactive({ sweep: false, hand: false });
const listening = () => reading.sweep || reading.hand;

// Passages lus pendant cette séance, rattachés à la relecture du moteur (`run`) sur laquelle ils
// s'appuient. Le moteur les ajoute aux siens ; si sa relecture est remise à zéro (nouvelle analyse,
// relecture « à refaire »), ils sont oubliés ici aussi.
const local = { path: "", run: null as string | null, seen: {} as Record<string, Span[]> };
const tick = reactive({ n: 0 }); // fait recalculer la couverture (au plus 5 fois par seconde en lecture)
let lastTick = 0;
let dirty = false; // passages lus pas encore envoyés
let inFlight = 0;

/** Ajoute [a, b] à des intervalles triés et disjoints. */
function add(spans: Span[], a: number, b: number): void {
  const last = spans[spans.length - 1];
  if (last && a >= last[0] - 1e-6 && a <= last[1] + 1e-3) { // cas courant : la lecture continue
    last[1] = Math.max(last[1], b);
    return;
  }
  const all = [...spans, [a, b] as Span].sort((x, y) => x[0] - y[0]);
  spans.length = 0;
  for (const [x, y] of all) {
    const end = spans[spans.length - 1];
    if (end && x <= end[1] + 1e-3) end[1] = Math.max(end[1], y);
    else spans.push([x, y]);
  }
}

function reset(path: string, run: string | null): void {
  local.path = path;
  local.run = run;
  local.seen = {};
  dirty = false;
  tick.n++;
}

/** Le lecteur a affiché, en lecture, les images `from` à `to` (exclue) du clip `clip`. `shown` :
 *  image affichée avec ses flous (ni masqués, ni indisponibles). */
export function notePlayed(clip: string, fps: number, from: number, to: number, rate: number, shown: boolean): void {
  const p = project.value;
  if (!p || !listening() || !state.playing || !shown || rate > SWEEP_MAX_RATE) return;
  if (to <= from || (to - from) / fps > MAX_STEP) return;
  if (local.path !== p.path) reset(p.path, p.sweep.run ?? null);
  add((local.seen[clip] ??= []), from / fps, to / fps);
  dirty = true;
  const now = performance.now();
  if (now - lastTick > 200) {
    lastTick = now;
    tick.n++;
  }
}

// --- Couverture du montage ---------------------------------------------------------------------

/** Passages du montage jamais regardés (secondes du montage), d'après le moteur et cette séance. */
export const gaps = computed<{ from: number; to: number }[]>(() => {
  void tick.n;
  const p = project.value;
  if (!p) return [];
  const engine = p.sweep.seen ?? {};
  const mine = local.path === p.path ? local.seen : {};
  const out: { from: number; to: number }[] = [];
  for (const s of segments.value) {
    const lo = s.inFrame / s.fps;
    const hi = s.outFrame / s.fps;
    const spans: Span[] = [];
    for (const [a, b] of [...(engine[s.clip.id] ?? []), ...(mine[s.clip.id] ?? [])]) add(spans, a, b);
    let cursor = lo;
    const holes: Span[] = [];
    for (const [a, b] of spans) {
      if (b <= cursor) continue;
      if (a >= hi) break;
      if (a > cursor) holes.push([cursor, a]);
      cursor = b;
      if (cursor >= hi) break;
    }
    if (cursor < hi) holes.push([cursor, hi]);
    for (const [a, b] of holes) if (b - a > SWEEP_TOLERANCE) out.push({ from: s.offset + a - lo, to: s.offset + b - lo });
  }
  return out;
});
/** Secondes du montage pas encore regardées. */
export const unwatched = computed(() => gaps.value.reduce((n, g) => n + g.to - g.from, 0));
/** Tout le montage a été regardé (le moteur le confirmera à l'envoi suivant). */
export const watchedAll = computed(() => segments.value.length > 0 && gaps.value.length === 0);
/** Début du premier passage non regardé (secondes du montage), null s'il n'y en a pas. */
export const firstGap = computed<number | null>(() => gaps.value[0]?.from ?? null);
/** Quelque chose a déjà été regardé (une relecture est commencée). */
export const begun = computed(() => {
  void tick.n;
  const p = project.value;
  const has = (seen?: Record<string, Span[]>) => Object.values(seen ?? {}).some((l) => l.length > 0);
  return !!p && (has(p.sweep.seen) || (local.path === p.path && has(local.seen)));
});

function lasting(s: number): string {
  if (s < 1) return "moins d'une seconde";
  if (s < 59.5) return `${Math.round(s)} s`;
  const r = Math.round(s);
  return `${Math.floor(r / 60)} min ${String(r % 60).padStart(2, "0")}`;
}
/** « 3 min 20 non regardées » ; vide si tout a été regardé. */
export const unwatchedLeft = computed(() => {
  const s = unwatched.value;
  if (!gaps.value.length) return "";
  return `${lasting(s)} non regardée${s >= 1.5 ? "s" : ""}`;
});
/** « Il reste 3 min 20 non regardées » ; vide si tout a été regardé. */
export const unwatchedText = computed(() => (unwatchedLeft.value ? `Il reste ${unwatchedLeft.value}` : ""));
/** La relecture avait été notée faite par une ancienne version de Flouto, qui ne retenait pas ce
 *  qui avait été regardé : elle est à refaire, on dit pourquoi. */
export const sweepOld = computed(() => !!project.value?.sweep.old && !begun.value);
export const OLD_TEXT = "La relecture avait été faite avec une version précédente de Flouto, qui ne retenait pas ce que vous aviez regardé : regardez la vidéo à nouveau.";

// --- Envoi au moteur ----------------------------------------------------------------------------
// Comme avant : à la pause, en quittant la relecture et toutes les 5 s de lecture, l'un après
// l'autre. Chaque envoi dit sur quelle relecture il s'appuie (`run`) : le moteur refuse celui qui
// arrive après une remise à zéro (course « relecture faite envoyée juste avant la remise à refaire »).

let queue: Promise<unknown> = Promise.resolve();
let sentPosition = -1;

function position(): number {
  return Math.round((time.value >= duration.value - SWEEP_TOLERANCE ? duration.value : time.value) * 100) / 100;
}
function body(at: number): { position: number; run: string | null; seen: Record<string, Span[]> } {
  return { position: at, run: local.run, seen: Object.fromEntries(Object.entries(local.seen).map(([k, v]) => [k, v.map(([a, b]) => [Math.round(a * 1000) / 1000, Math.round(b * 1000) / 1000] as Span)])) };
}

/** Envoie au moteur la position et les passages lus de la séance (rien s'il n'y a rien de neuf). */
export function saveSweep(): Promise<unknown> {
  const p = project.value;
  if (!p || !duration.value) return queue;
  if (local.path !== p.path) reset(p.path, p.sweep.run ?? null);
  const at = position();
  if (!dirty && Math.abs(at - sentPosition) < 0.01) return queue;
  sentPosition = at;
  dirty = false; // ce qui sera lu d'ici l'envoi part avec lui (voir `body`)
  const path = p.path;
  inFlight++;
  const run = queue.then(async () => {
    try {
      if (local.path !== path) return;
      const sent = body(at); // lu au moment de l'envoi : la relecture du moteur a pu changer entre-temps
      const next = await call<State>("PUT", "/api/sweep", sent);
      apply(next); // un état plus ancien que celui affiché est ignoré
      const now = next.project?.sweep.run ?? null;
      if (local.path !== path) return;
      if (now !== null && (sent.run === null || now === sent.run)) local.run = now; // retenu
      else reset(path, now); // refusé : la relecture a été remise à zéro, ce qui précède ne compte plus
    } catch {
      dirty = true; // sans gravité : renvoyé au prochain arrêt
      sentPosition = -1;
    } finally {
      inFlight--;
      tick.n++;
      if (!inFlight) followRun(project.value?.path ?? "", project.value?.sweep.run ?? null); // état arrivé pendant l'envoi
    }
  });
  queue = run.catch(() => undefined);
  return run;
}

// la relecture du moteur a été remise à zéro (nouvelle analyse, « à refaire ») : la séance repart
function followRun(path: string, run: string | null): void {
  if (path !== local.path) return reset(path, run);
  if (run === local.run || inFlight) return; // un envoi en cours dira lui-même s'il a été retenu
  if (local.run === null) local.run = run; // relecture commencée ailleurs : on s'y joint
  else reset(path, run);
}
watch(() => [project.value?.path ?? "", project.value?.sweep.run ?? null] as const, ([path, run]) => followRun(path, run));

let timer = 0;
watch(() => listening() && state.playing, (on, was) => {
  window.clearInterval(timer);
  if (on) timer = window.setInterval(() => void saveSweep(), 5000);
  else if (was) void saveSweep(); // pause, fin du montage, ou relecture quittée
});
// relecture quittée à l'arrêt : la position atteinte est retenue
watch(listening, (on) => !on && void saveSweep());

// fenêtre fermée ou page rechargée en pleine relecture : dernier envoi, sans attendre la réponse
window.addEventListener("pagehide", () => {
  const p = project.value;
  if (!p || local.path !== p.path || (!dirty && !listening())) return;
  void fetch("/api/sweep", { method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body(position())) }).catch(() => undefined);
});
