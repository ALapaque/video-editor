// Vérification : plus rien à valider. Tout ce qui est détecté est flouté ; un flou douteux qui
// reste en place ne fait courir aucun risque. Il reste :
//  - la relecture (seule étape qui montre ce qui n'a jamais été détecté), en accéléré : un clic
//    retire un flou en trop sans arrêter la lecture, la touche S pose un signalement ;
//  - les alertes (`risk`) et les signalements, peu nombreux, passés un par un, en boucle, avec une
//    seule question (« Tout ce qui doit être flouté l'est-il ? ») ;
//  - la planche : flous gênants à retirer par lot, objets non floutés à flouter quand même.
// Les réponses et les signalements sont enregistrés dans le fichier projet par le moteur ; ce
// module ne garde que l'état de la séance en cours.

import { computed, reactive, watch } from "vue";
import type { Mark, ReviewItem, Track, UnblurredItem } from "./api";
import { almostBlurs, annoyingBlurs, appliedBlurs, beforeExport, blurSpan, certainty, confidence, plausibilityOf, unsureBlurs } from "./extras";
import { displayName } from "./blurs";
import { reasonCode, reasonObject } from "./reasons";
import {
  current, duration, formatTime, mapRange, patchTrack, player, project, seekTime, send,
  state, time, trackById,
} from "./store";
import { begun, firstGap, reading, sweepOld, unwatchedLeft, unwatchedText } from "./watched";

/** Un élément de la file : alerte ou signalement de relecture, placé dans le montage. */
export interface Entry {
  id: string;
  type: "doubt" | "mark";
  clip: string;
  at: number; // début dans le montage, en secondes
  end: number;
  done: boolean;
  item?: ReviewItem;
  mark?: Mark;
}

export const review = reactive({
  mode: "home" as "home" | "queue" | "sweep" | "end",
  scope: "doubt" as "doubt" | "marks", // file parcourue : alertes ou signalements
  current: "", // identifiant de l'élément affiché
  sub: "ask" as "ask" | "missing" | "extra" | "object",
  speed: 1, // vitesse de l'aperçu pendant la vérification (sans effet sur l'export)
  removed: [] as { clip: string; id: number; label: string }[], // flous retirés sur l'élément affiché
  flash: "", // confirmation brève du dernier signalement
  savedPreview: "" as "" | "boxes" | "blur" | "off",
  last: null as { clip: string; at: number; end: number } | null, // dernière position connue de l'élément affiché
  sheet: false, // planche des flous ouverte (mode avancé)
  sheetFilter: null as { clip: string; ids: number[] } | null, // planche limitée aux flous d'un passage
  // ce que montre la planche : les flous peu sûrs, les flous gênants, tous les flous, ou les
  // objets vus mais non floutés
  sheetMode: "annoying" as SheetMode,
  sweepSpeed: 2, // vitesse de la relecture (2× par défaut), gardée d'une relecture à l'autre
  savedSpeed: 0, // vitesse d'avant la relecture, à remettre en la quittant (0 : rien à remettre)
});

export type SheetMode = "unsure" | "annoying" | "all" | "almost";

/** Vitesses de l'aperçu proposées, en vérification comme en lecture normale. */
export const speeds = [0.25, 0.5, 1, 1.5, 2].map((value) => ({ value, label: `${String(value).replace(".", ",")}×` }));

// Alertes : les passages où quelque chose peut rester visible (`risk`). Les autres passages
// « douteux » sont floutés de toute façon : ils ne sont plus proposés ni comptés nulle part.
// Seules les alertes encore présentes dans le montage sortent (un passage coupé ne sort pas).
export const doubtEntries = computed<Entry[]>(() => {
  const out: Entry[] = [];
  for (const item of project.value?.review ?? []) {
    if (!item.risk) continue;
    const parts = mapRange(item);
    if (!parts.length) continue;
    out.push({
      id: item.key, type: "doubt", clip: item.clip, done: item.done, item,
      at: Math.min(...parts.map((p) => p.start)), end: Math.max(...parts.map((p) => p.end)),
    });
  }
  return out.sort((a, b) => a.at - b.at);
});

export const markEntries = computed<Entry[]>(() => {
  const out: Entry[] = [];
  for (const mark of project.value?.marks ?? []) {
    const part = mapRange({ clip: mark.clip, start: mark.time, end: mark.time })[0];
    if (part) out.push({ id: `m${mark.id}`, type: "mark", clip: mark.clip, done: false, mark, at: part.start, end: part.start });
  }
  return out.sort((a, b) => a.at - b.at);
});

export const entries = computed(() => (review.scope === "doubt" ? doubtEntries.value : markEntries.value));
export const currentEntry = computed(() => entries.value.find((e) => e.id === review.current));
export const currentIndex = computed(() => entries.value.findIndex((e) => e.id === review.current));
export const doubtDone = computed(() => doubtEntries.value.filter((e) => e.done).length);
export const doubtLeft = computed(() => doubtEntries.value.length - doubtDone.value);
export const pending = computed(() => doubtLeft.value + markEntries.value.length);
export const guided = computed(() => review.mode === "queue" || review.mode === "sweep");
/** Ce qui reste avant d'exporter l'esprit tranquille : comme `beforeExport`, mais limité à ce qui
 *  est encore dans le montage (une alerte ou un signalement d'un passage coupé ne compte pas). */
export const remaining = computed(() => ({
  swept: beforeExport.value.swept,
  risks: doubtLeft.value,
  marks: markEntries.value.length,
}));
export const allClear = computed(() => remaining.value.swept && !remaining.value.risks && !remaining.value.marks);

// --- Relecture à refaire (fiche I2) -------------------------------------------------------------
// Une relecture faite ne vaut que pour les flous qu'elle a vus. Si des flous sont retirés en nombre
// APRÈS elle (retrait groupé, réglage plus strict, catégorie décochée…), le moteur la remet « à
// refaire » : `sweep` devient {position: 0, done: false, redo: N} (voir `sweep_watch`, server.py).

/** La relecture est à refaire : des flous ont été retirés en nombre après elle. */
export const sweepRedo = computed(() => {
  const s = project.value?.sweep;
  return !!s && !s.done && (s.redo ?? 0) > 0;
});
/** Combien de flous ont été retirés après la relecture (0 si elle n'est pas à refaire). */
export const redoCount = computed(() => (sweepRedo.value ? (project.value?.sweep.redo ?? 0) : 0));

function count(n: number, one: string, many: string): string {
  return `${n} ${n > 1 ? many : one}`;
}
/** Ce qui reste à faire, en clair, une chose par élément (vide : tout est fait). */
export function remainingList(): string[] {
  const r = remaining.value;
  const out: string[] = [];
  if (!r.swept) out.push(sweepRedo.value || sweepOld.value ? "relecture à refaire" : begun.value && unwatchedText.value ? `relecture non finie (${unwatchedLeft.value})` : "relecture non faite");
  if (r.risks) out.push(count(r.risks, "alerte à regarder", "alertes à regarder"));
  if (r.marks) out.push(count(r.marks, "signalement à traiter", "signalements à traiter"));
  return out;
}
export const rate = computed(() => review.speed);

/** Passage lu en boucle autour de l'élément affiché, en secondes du montage. */
export const loop = computed(() => {
  const e = currentEntry.value;
  if (review.mode !== "queue" || !e) return state.loopRange; // hors vérification : extrait du mode simple, s'il y en a un
  const pad = e.type === "mark" ? 1.5 : 0.5;
  return { from: Math.max(0, e.at - pad), to: Math.min(duration.value, e.end + pad) };
});

/** Flous à entourer dans l'aperçu : ceux du passage affiché. */
export const outline = computed(() => {
  const e = currentEntry.value;
  if (review.mode !== "queue" || !e?.item) return null;
  return { clip: e.clip, ids: new Set(e.item.tracks) };
});

// Raisons des passages à vérifier, reconnues à leur code (voir reasons.ts), en phrases simples.
const byCode: Record<string, (name: string) => string> = {
  low_confidence: () => "Le logiciel n'est pas sûr de ce qu'il a vu ici.",
  gap_filled: () => "L'objet a disparu un instant puis est revenu : vérifiez qu'il reste flouté entre-temps.",
  tiny: () => "Objet très petit, sans doute déjà illisible.",
  short: () => "Objet vu très brièvement : regardez juste avant et juste après.",
  edge: () => "Objet coupé par le bord de l'image.",
  lost_end: () => "Le flou s'arrête alors que l'objet est peut-être encore visible : regardez la suite.",
  lost_start: () => "Le flou commence alors que l'objet était peut-être déjà visible : regardez juste avant.",
  unreadable: () => UNREADABLE_TEXT,
  object_uncertain: (name) => `Le suivi de « ${name} » a hésité : vérifiez qu'il reste couvert.`,
  object_lost: (name) => `« ${name} » n'est plus suivi ici (changement de plan, objet caché ou sorti de l'image). S'il est visible, montrez-le.`,
  object_found: (name) => `« ${name} » a été retrouvé automatiquement après un changement de plan : vérifiez que le flou est bien sur lui.`,
};
/** Passage « personne ou véhicule proche sans flou » (fiche Z5) : reconnu au champ `near` du
 *  moteur, sinon au code de sa raison (`near_person`, `near_vehicle`), jamais à la phrase. */
export function nearOf(item: ReviewItem | null | undefined): "person" | "vehicle" | "" {
  if (!item) return "";
  if (item.near === "person" || item.near === "vehicle") return item.near;
  for (const raw of item.reasons) {
    const code = reasonCode(raw);
    if (code === "near_person") return "person";
    if (code === "near_vehicle") return "vehicle";
  }
  return "";
}
/** Libellé court d'un passage « proche sans flou », dans les deux modes. */
export const NEAR_LABEL = { person: "Personne proche sans flou", vehicle: "Véhicule proche sans flou" } as const;
/** Passage sans aucun flou (images illisibles, personne ou véhicule proche) : il n'y a rien à y
 *  retirer, seulement à regarder ou à flouter. */
export function blurless(item: ReviewItem | null | undefined): boolean {
  return !!item && !item.tracks.length && (!!item.unreadable || nearOf(item) !== "");
}
/** Passage illisible (vidéo abîmée : images sautées par l'analyse), dans les deux modes. */
export const UNREADABLE_TEXT = "Images illisibles dans la vidéo : regardez autour de ce passage.";

/** Raisons techniques du moteur traduites en phrases simples ; la raison brute reste en infobulle.
 *  `unreadable` : le passage porte le champ `unreadable` du moteur (images illisibles), reconnu
 *  par ce champ et non par le texte de sa raison. */
export function explain(reasons: string[], unreadable = false): { text: string; raw: string }[] {
  const out: { text: string; raw: string }[] = [];
  if (unreadable) out.push({ text: UNREADABLE_TEXT, raw: reasons.find((r) => reasonCode(r) === "unreadable") ?? UNREADABLE_TEXT });
  for (const raw of reasons) {
    const say = byCode[reasonCode(raw)];
    const text = say ? say(reasonObject(raw) || "l'objet") : raw;
    if (!out.some((x) => x.text === text)) out.push({ text, raw });
  }
  return out;
}

/** Bilan en une phrase : « Relecture faite » ou ce qui reste (« relecture non faite, 2 alertes à regarder »). */
export function summary(): string {
  const left = remainingList();
  if (!left.length) return "Relecture faite";
  const text = left.join(", ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// --- Lecture pendant la vérification ----------------------------------------

function blurPreview(): void {
  if (!review.savedPreview) review.savedPreview = state.preview;
  state.preview = "blur";
}

/** Relance la boucle du passage affiché depuis son début. */
export function replay(): void {
  const range = loop.value;
  if (!range) return;
  seekTime(range.from);
  void player.play();
}

function show(id: string): void {
  review.current = id;
  review.sub = "ask";
  review.removed = [];
  state.tool = "none";
  state.selectedTrack = null;
  const e = currentEntry.value;
  review.last = e ? { clip: e.clip, at: e.at, end: e.end } : null;
  blurPreview();
  replay();
}

export function finish(): void {
  endSweep();
  player.pause();
  review.mode = "end";
  review.current = "";
  review.sub = "ask";
  state.tool = "none";
}

/** Ouvre la file des alertes ou des signalements, au premier élément non réglé. */
export function startQueue(scope: "doubt" | "marks"): void {
  endSweep();
  review.scope = scope;
  state.tab = "review";
  const first = entries.value.find((e) => !e.done) ?? entries.value[0];
  if (!first) {
    finish();
    return;
  }
  review.mode = "queue";
  show(first.id);
}

function showAt(index: number): void {
  const target = entries.value[index];
  if (target) show(target.id);
  else finish();
}

export function next(): void {
  showAt(currentIndex.value + 1);
}

export function previous(): void {
  if (currentIndex.value > 0) showAt(currentIndex.value - 1);
}

/** Passages dont la réponse du moteur est attendue : un second clic ne renvoie pas la demande. */
const validating = new Set<string>();

/** « Oui, c'est bon » : l'alerte est regardée, ou le signalement réglé est retiré, puis on passe au suivant. */
export async function validate(): Promise<void> {
  const e = currentEntry.value;
  if (!e || review.sub !== "ask" || validating.has(e.id)) return;
  const index = currentIndex.value;
  let settled = false;
  validating.add(e.id);
  try {
    if (e.type === "doubt") settled = e.done || !!(await send("PUT", "/api/review", { key: e.id, done: true }));
    else if (e.mark) settled = !!(await send("DELETE", `/api/marks?id=${e.mark.id}`));
  } finally {
    validating.delete(e.id);
  }
  // Le moteur a pu tarder à répondre : si l'on est passé à autre chose entre-temps (autre passage,
  // file quittée ou finie), on ne déplace personne. Sans cela, deux clics rapprochés finissaient la
  // file deux fois, et l'assistant sautait l'étape suivante.
  if (!settled || review.mode !== "queue" || review.current !== e.id) return;
  showAt(e.type === "doubt" ? index + 1 : index); // signalement retiré : le suivant a pris sa place
}

export async function unvalidate(): Promise<void> {
  const e = currentEntry.value;
  if (e?.type === "doubt" && e.done) await send("PUT", "/api/review", { key: e.id, done: false });
}

/** Objet suivi concerné par l'élément affiché (perdu, retrouvé ou incertain), s'il y en a un. */
export const objectHere = computed<string | null>(() => {
  const item = currentEntry.value?.item;
  if (!item || !item.kinds.includes("dash")) return null;
  for (const raw of item.reasons) {
    const name = reasonObject(raw);
    if (name && ["object_uncertain", "object_lost", "object_found"].includes(reasonCode(raw))) return name;
  }
  return null;
});

/** « Montrer l'objet ici » : pause et tracé ; le lecteur relance le suivi sur ce plan seulement. */
export function showObject(): void {
  player.pause();
  review.sub = "object";
  state.tool = "dash";
}

/** « Il manque un flou » : pause et outil de tracé ; le lecteur crée la zone puis appelle `resume`. */
export function missing(): void {
  player.pause();
  review.sub = "missing";
  state.tool = "manual";
}

/** « Un flou est en trop » : pause ; le prochain clic sur une zone de l'image la retire. */
export function extra(): void {
  player.pause();
  state.tool = "none";
  review.sub = "extra";
}

/**
 * Après une correction, le passage affiché peut avoir changé de bornes (donc de clé) ou disparu :
 * on reste sur celui qui recouvre le même endroit, sinon sur le plus proche.
 */
export function relocate(): void {
  if (review.mode !== "queue") return;
  const now = currentEntry.value;
  if (now) {
    review.last = { clip: now.clip, at: now.at, end: now.end };
    return;
  }
  const last = review.last;
  const list = entries.value;
  if (!list.length || !last) {
    finish();
    return;
  }
  const overlap = (e: Entry) => Math.min(e.end, last.end) - Math.max(e.at, last.at);
  const best = [...list].sort((a, b) => overlap(b) - overlap(a) || Math.abs(a.at - last.at) - Math.abs(b.at - last.at))[0];
  review.current = best.id;
  review.last = { clip: best.clip, at: best.at, end: best.end };
}

/** Détections écartées par le score minimal dans le passage affiché (elles n'y sont pas floutées). */
export const droppedInPassage = computed(() => {
  const e = currentEntry.value;
  if (review.mode !== "queue" || !e || !project.value) return 0;
  const from = e.item ? e.item.start - 0.5 : (e.mark?.time ?? 0) - 1.5;
  const to = e.item ? e.item.end + 0.5 : (e.mark?.time ?? 0) + 1.5;
  return (project.value.tracks[e.clip] ?? []).filter((t) => t.below_min_score && !t.disabled && t.end >= from && t.start <= to).length;
});

/** « Flouter quand même » depuis la vérification : la détection écartée est floutée, la boucle reprend. */
export async function forceZone(clip: string, id: number): Promise<void> {
  await patchTrack(clip, id, { forced: true });
  resume();
}

/** Retour à la question après une correction (ou son abandon), et reprise de la boucle. */
export function resume(): void {
  if (review.sub === "missing") state.showDropped = false;
  review.sub = "ask";
  state.tool = "none";
  relocate();
  if (review.mode === "queue") replay();
}

export async function removeZone(clip: string, id: number): Promise<void> {
  const track = trackById(clip, id);
  const label = track ? `${displayName(track)}, ${blurSpan(track)}` : "flou";
  await patchTrack(clip, id, { disabled: true });
  review.removed.push({ clip, id, label });
  resume();
}

// --- Ce qu'un retrait d'un clic enlève vraiment ----------------------------------
// Les flous qui se touchent à l'image partent ensemble : on dit le vrai nombre et leur durée, et
// au-delà d'un seuil on demande confirmation (deux modes : le lecteur s'en charge).

/** Nombre de flous retirés d'un seul clic à partir duquel on demande confirmation. */
export const REMOVE_CONFIRM_FROM = 4;

/** Parmi ces flous d'un clip, ceux qui sont (ou étaient) réellement appliqués : le moteur rapproche
 *  aussi des objets vus mais non floutés, qu'on n'annonce pas comme des flous. */
export function appliedIds(clip: string, ids: number[]): number[] {
  return ids.filter((id) => {
    const t = trackById(clip, id);
    return !t || !t.below_min_score || t.forced;
  });
}

function lasting(s: number): string {
  if (s < 9.95) return `${s.toFixed(1).replace(".", ",")} s`;
  if (s < 60) return `${Math.round(s)} s`;
  return `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")}`;
}

/** Le retrait de ces flous en clair : le vrai nombre, et combien de temps ils couvraient dans le
 *  montage. `text` : « 7 flous retirés, dont un présent sur toute la vidéo » ;
 *  `note` : la même durée, en phrase (« L'un d'eux est présent sur toute la vidéo. »). */
export function removalText(clip: string, ids: number[], name: string): { count: number; title: string; detail: string; text: string; note: string } {
  const shown = appliedIds(clip, ids);
  const count = Math.max(1, shown.length);
  const spans = shown.map((id) => {
    const t = trackById(clip, id);
    return t ? mapRange({ clip, start: t.start, end: t.end }).reduce((sum, part) => sum + part.end - part.start, 0) : 0;
  });
  const total = duration.value;
  const whole = total > 0 ? spans.filter((s) => s >= 0.95 * total).length : 0;
  const longest = Math.max(0, ...spans);
  if (count === 1) {
    const detail = `${name}, ${whole ? "présent sur toute la vidéo" : `présent ${lasting(longest)}`}`;
    return { count, title: "Flou retiré", detail, text: `Flou retiré · ${detail}`, note: whole ? "Il est présent sur toute la vidéo." : `Il est présent ${lasting(longest)}.` };
  }
  const detail = whole === 1 ? "dont un présent sur toute la vidéo" : whole ? `dont ${whole} présents sur toute la vidéo` : `le plus long présent ${lasting(longest)}`;
  const note = whole === 1 ? "L'un d'eux est présent sur toute la vidéo." : whole ? `${whole} d'entre eux sont présents sur toute la vidéo.` : `Le plus long est présent ${lasting(longest)}.`;
  const title = `${count} flous retirés`;
  return { count, title, detail, text: `${title}, ${detail}`, note };
}

export async function restoreZone(zone: { clip: string; id: number }): Promise<void> {
  await patchTrack(zone.clip, zone.id, { disabled: false });
  review.removed = review.removed.filter((r) => r.id !== zone.id || r.clip !== zone.clip);
  resume();
}

// --- Planche des flous ----------------------------------------------------------

/** Un flou automatique du montage, et l'instant du montage où aller le voir. */
export interface SheetItem {
  key: string;
  clip: string;
  track: Track;
  at: number;
}

/** Flous choisis par `pick` dans chaque clip, pour ceux qui sont encore présents dans le montage. */
function inMontage(pick: (tracks: Track[]) => Track[]): SheetItem[] {
  const out: SheetItem[] = [];
  for (const [clip, tracks] of Object.entries(project.value?.tracks ?? {})) {
    for (const track of pick(tracks)) {
      const part = mapRange({ clip, start: track.start, end: track.end })[0];
      if (part) out.push({ key: `${clip}:${track.id}`, clip, track, at: (part.start + part.end) / 2 });
    }
  }
  return out;
}
const byNuisance = (a: SheetItem, b: SheetItem) => (b.track.nuisance ?? 0) - (a.track.nuisance ?? 0) || a.at - b.at;

/** Tous les flous posés par le logiciel (ni retirés, ni écartés), les plus gênants d'abord. */
export const sheetItems = computed<SheetItem[]>(() => inMontage(appliedBlurs).sort(byNuisance));
/** Les flous qui se voient (gros ou longs), les plus gênants d'abord. */
export const annoyingItems = computed<SheetItem[]>(() => inMontage(annoyingBlurs).sort(byNuisance));
const byCertainty = (a: SheetItem, b: SheetItem) => certainty(a.track) - certainty(b.track) || byNuisance(a, b);
/** Les flous dont le logiciel n'est pas sûr (« douteux », « à vérifier »), le moins sûr d'abord. */
export const unsureItems = computed<SheetItem[]>(() => inMontage(unsureBlurs).sort(byCertainty));
/** Tous les flous posés par le logiciel, du moins sûr au plus sûr (ce que montrent les planches). */
export const allItems = computed<SheetItem[]>(() => [...sheetItems.value].sort(byCertainty));

/** Bilan des flous posés par le logiciel dans le montage : combien, dont combien de sûrs, et la
 *  part des sûrs en pour cent. `graded` : le moteur a noté tous ces flous (sinon le niveau de
 *  certains vient encore de leur score pendant l'analyse). */
export const tally = computed(() => {
  const all = sheetItems.value;
  const sure = all.filter((i) => confidence(i.track) === "sur").length;
  const doubtful = all.filter((i) => confidence(i.track) === "douteux").length;
  return {
    total: all.length, sure, check: all.length - sure - doubtful, doubtful, unsure: all.length - sure,
    percent: all.length ? Math.round((100 * sure) / all.length) : 0,
    graded: all.length > 0 && all.every((i) => i.track.trust != null),
  };
});
/** « Le logiciel a revu ses 69 flous de près : 36 sont sûrs (52 %), 33 sont peu sûrs. » ; "" s'il
 *  n'a posé aucun flou. Tant que le moteur n'a pas noté tous les flous, la phrase ne dit pas qu'il
 *  les a revus. */
export function tallyText(): string {
  const t = tally.value;
  if (!t.total) return "";
  if (t.total === 1) {
    const one = t.sure ? "sûr" : "peu sûr";
    return t.graded ? `Le logiciel a revu son flou de près\u00a0: il est ${one}.` : `Le flou du logiciel est ${one}.`;
  }
  const start = t.graded ? `Le logiciel a revu ses ${t.total} flous de près\u00a0: ` : `Sur les ${t.total} flous du logiciel, `;
  if (t.sure === t.total) return `${start}tous sont sûrs.`;
  if (!t.sure) return `${start}aucun n'est sûr.`;
  return `${start}${t.sure} ${t.sure > 1 ? "sont sûrs" : "est sûr"} (${t.percent}\u00a0%), ${t.unsure} ${t.unsure > 1 ? "sont peu sûrs" : "est peu sûr"}.`;
}
/** Suite du bilan, devant la liste des flous peu sûrs : « Voici les flous peu sûrs, le moins sûr d'abord. » */
export function unsureLead(): string {
  const n = tally.value.unsure;
  return !n ? "" : n > 1 ? "Voici les flous peu sûrs, le moins sûr d'abord." : "Voici le flou peu sûr.";
}
/** Objets vus mais non floutés car trop peu sûrs, les plus plausibles d'abord (vraisemblance donnée
 *  par le moteur, puis meilleur score). */
export const almostItems = computed<SheetItem[]>(() =>
  inMontage(almostBlurs).sort((a, b) =>
    plausibilityOf(b.clip, b.track.id) - plausibilityOf(a.clip, a.track.id) || b.track.best_score - a.track.best_score || a.at - b.at),
);

/** Objet vu mais non flouté jugé plausible par le moteur (un vrai visage ou une vraie plaque
 *  possible), encore présent dans le montage. Ce n'est jamais « le flou d'un passage » : il n'est
 *  pas flouté ; les deux réponses sont « Flouter » et « Ce n'est rien ». */
export interface PlausibleItem extends SheetItem {
  info: UnblurredItem;
}

/** Les objets vus mais non floutés les plus plausibles, le plus plausible d'abord. */
export const plausibleItems = computed<PlausibleItem[]>(() => {
  const out: PlausibleItem[] = [];
  for (const [clip, summary] of Object.entries(project.value?.unblurred ?? {})) {
    for (const info of summary.plausible) {
      const track = trackById(clip, info.track);
      // encore écarté (pas déjà flouté ni écarté à la main), et dans ce qui est gardé au montage
      if (!track || track.disabled || track.forced || !track.below_min_score) continue;
      const part = mapRange({ clip, start: track.start, end: track.end })[0];
      if (part) out.push({ key: `${clip}:${track.id}`, clip, track, at: part.start, info });
    }
  }
  return out.sort((a, b) => b.info.plausibility - a.info.plausibility || a.at - b.at);
});

// --- Avant l'export : ce qui ne sera pas flouté (fiche I2) ----------------------------------------

/** Récapitulatif chiffré, limité à ce qui est gardé au montage :
 *  - `removed` : flous du logiciel retirés à la main (ils auraient été floutés) ;
 *  - `unblurred` : détections vues mais non floutées (trop peu sûres), dont `plausible` plausibles ;
 *  - `zones` : zones « à ne jamais flouter », qui écartent `hidden` objets vraisemblables. */
export const exportRecap = computed(() => {
  let removed = 0;
  for (const [clip, tracks] of Object.entries(project.value?.tracks ?? {})) {
    for (const t of tracks) {
      if (t.disabled && (t.source === "auto" || t.reacquired) && !t.below_min_score && mapRange({ clip, start: t.start, end: t.end }).length) removed++;
    }
  }
  let zones = 0;
  let hidden = 0;
  for (const clip of new Set((project.value?.timeline ?? []).map((s) => s.clip))) {
    zones += project.value?.ignore?.[clip]?.length ?? 0;
    hidden += project.value?.unblurred?.[clip]?.ignored.length ?? 0;
  }
  const doubtful = Object.values(project.value?.unblurred ?? {}).reduce((n, u) => n + u.count, 0);
  return { removed, unblurred: almostItems.value.length, plausible: plausibleItems.value.length, zones, hidden, doubtful };
});

/** Ouvre la planche : les flous gênants (par défaut), les flous peu sûrs, tous les flous, les
 *  objets non floutés, ou seulement les flous d'un passage chargé. */
export function openSheet(filter?: { clip: string; ids: number[] }, mode: SheetMode = filter ? "all" : "annoying"): void {
  player.pause();
  review.sheetFilter = filter ?? null;
  review.sheetMode = mode;
  review.sheet = true;
}

/** Ferme la planche. Pendant la vérification d'un passage, la boucle reprend (le passage a pu changer). */
export function closeSheet(): void {
  review.sheet = false;
  review.sheetFilter = null;
  if (review.mode === "queue" && review.sub === "ask") {
    relocate();
    if (review.mode === "queue") replay();
  }
}

// --- Un seul objet dans l'élément affiché -------------------------------------

/** Objet de l'élément affiché, quand il ne porte que sur un seul (passage chargé découpé objet par objet). */
export const soloTrack = computed<Track | undefined>(() => {
  const item = currentEntry.value?.item;
  return item && item.tracks.length === 1 ? trackById(item.clip, item.tracks[0]) : undefined;
});

/** « Ce n'est pas à flouter » : retire le seul flou de l'élément affiché, puis passe à l'élément suivant. */
export async function dismiss(): Promise<void> {
  const e = currentEntry.value;
  const track = soloTrack.value;
  if (!e || !track || review.sub !== "ask") return;
  const index = currentIndex.value;
  if (!(await send("PATCH", "/api/tracks", { clip: e.clip, id: track.id, disabled: true }))) return;
  // l'élément a quitté la file (son seul flou est retiré) : le suivant a pris sa place
  showAt(entries.value[index]?.id === e.id ? index + 1 : index);
  if (review.mode === "queue") review.removed = [{ clip: e.clip, id: track.id, label: `${displayName(track)}, ${blurSpan(track)}` }];
}

// --- Relecture complète -----------------------------------------------------
// Ce qui a été réellement regardé, l'envoi au moteur (à la pause, en quittant et toutes les 5 s de
// lecture) et la règle « faite » sont dans `watched.ts`, communs aux deux modes : ici, on dit
// seulement quand la relecture écoute.

/** Demandes envoyées l'une après l'autre : une réponse ancienne n'écrase jamais un état plus récent. */
let queue: Promise<unknown> = Promise.resolve();
function inOrder<T>(work: () => Promise<T>): Promise<T> {
  const run = queue.then(work, work);
  queue = run.catch(() => undefined);
  return run;
}

/** À appeler avant de quitter la relecture : la position atteinte est mémorisée, le clic ne retire
 *  plus de flou et la vitesse d'avant est remise. */
function endSweep(): void {
  if (review.mode !== "sweep") return;
  reading.sweep = false; // `watched.ts` envoie ce qui a été regardé
  if (state.mode === "simple") return; // l'assistant règle lui-même le clic et la vitesse de sa relecture
  state.clickRemoves = false;
  state.lastRemoved = null;
  if (review.savedSpeed) review.speed = review.savedSpeed;
  review.savedSpeed = 0;
}
// la vitesse choisie pendant la relecture est gardée pour la prochaine
watch(() => review.speed, (value) => {
  if (review.mode === "sweep" && state.mode !== "simple") review.sweepSpeed = value;
});
// la relecture n'écoute que tant qu'elle est affichée
watch(() => review.mode === "sweep", (on) => (reading.sweep = on));

/** Où reprendre la relecture complète : le premier passage non regardé (secondes du montage) ;
 *  null s'il n'y a rien à reprendre (rien de regardé encore, ou tout regardé). */
export const sweepResume = computed<number | null>(() => {
  const at = firstGap.value;
  if (!begun.value || at === null || project.value?.sweep.done) return null;
  return at;
});

/** Reprend la relecture complète là où elle s'était arrêtée (depuis le début s'il n'y a rien à reprendre). */
export function resumeSweep(): void {
  const at = sweepResume.value;
  if (at === null) return startSweep(true);
  seekTime(Math.max(0, at - 0.5)); // un peu avant : on voit d'où l'on vient
  startSweep();
}

/** `play` faux : la relecture est prête, en pause (instant de la vidéo exportée à regarder). */
export function startSweep(fromStart = false, play = true): void {
  if (state.mode !== "simple") {
    // relecture : en accéléré, et un clic sur un flou en trop le retire sans arrêter la lecture
    if (review.mode !== "sweep") review.savedSpeed = review.speed;
    state.clickRemoves = true;
    state.selectedTrack = null;
  }
  review.mode = "sweep";
  reading.sweep = true;
  if (state.mode !== "simple") review.speed = review.sweepSpeed;
  review.current = "";
  review.sub = "ask";
  state.tab = "review";
  state.tool = "none";
  blurPreview();
  if (!play) return void player.pause();
  if (fromStart || time.value >= duration.value - 0.2) seekTime(0);
  void player.play();
}

let flashTimer = 0;
/** « Signaler ici » : pose un signalement à l'image affichée, sans arrêter la lecture. */
export async function addMark(): Promise<void> {
  const s = current.value;
  if (!s || review.mode !== "sweep") return;
  const at = time.value;
  const mark = { clip: s.clip.id, time: state.frame / s.fps };
  if (!(await inOrder(() => send("POST", "/api/marks", mark)))) return;
  review.flash = `Signalé à ${formatTime(at, 1)}`;
  window.clearTimeout(flashTimer);
  flashTimer = window.setTimeout(() => (review.flash = ""), 1600);
}

/** Quitte la relecture ou la file en cours : retour à l'écran de choix, aperçu remis comme avant. */
export function leave(): void {
  endSweep();
  player.pause();
  review.mode = "home";
  review.current = "";
  review.sub = "ask";
  review.removed = [];
  state.tool = "none";
  if (review.savedPreview) state.preview = review.savedPreview;
  review.savedPreview = "";
}

