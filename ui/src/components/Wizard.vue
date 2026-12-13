<script setup lang="ts">
// Mode simple : un assistant plein écran, une question par écran, un seul bouton principal.
// Six étapes : vidéo, quoi flouter (et désignation d'un objet), couper, analyse, vérification,
// enregistrement. L'assistant ne garde presque rien : l'écran affiché à l'ouverture d'un projet
// est déduit de l'état du projet, et tout ce qu'il fait passe par les mêmes appels au moteur
// que le mode avancé. Passer d'un mode à l'autre ne perd donc rien.
// Rien n'est à valider : tout ce que le logiciel trouve est flouté. La vérification tient en une
// relecture (un clic retire un flou en trop, un bouton signale ce qui reste lisible).
// Tout ce qui est facultatif (réglages habituels, type de vidéo, planche des flous, extrait
// d'essai…) se passe d'un clic sur le bouton principal : le chemin court mène toujours à la vidéo.
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { call, type ExportPreset, type Job, type JobNote, type Preset, type RenderOptions, type Tune } from "../api";
import { batch, batchItemText, batchPercent, batchRunning, openBatch } from "../batch";
import {
  appliedBlurs, applyTune, exportPresets, followBlur, formatDuration, measureEstimate, neverBlurHere, presetInfo,
  removeSimilar, render, renderExtract, restoreRemoved, type OutputExists, saveProfile, setBlurSpan, setPreset, thumbUrl, tuneGain, tuneSuggestion, undo,
} from "../extras";
import { playback } from "../playback";
import {
  addMark, almostItems, currentEntry, currentIndex, droppedInPassage, entries, explain, extra, forceZone, leave, loop, markEntries, next, objectHere,
  plausibleItems, previous, redoCount, relocate, sweepRedo, remaining, remainingList, removalText, replay, restoreZone, resume, review, showObject, startQueue, startSweep, sweepResume, validate,
  blurless, NEAR_LABEL, nearOf, tally, tallyText,
} from "../review";
import {
  busy, current, deleteTrack, droppedHere, duration, fpsOf, job, mapRange, needsAnalysis, notify, player, project, refresh, saveMontage, seekTime, send,
  setMode, start, state, time, trackById,
} from "../store";
import { openProject } from "../recovery";
import { dialogOpen, useDialog } from "../dialog";
import { clock, dayText, drop, droppedFile, hands, rememberHand, wiz, type Screen } from "../wizard";
import BatchDialog from "./BatchDialog.vue";
import FilePicker from "./FilePicker.vue";
import Icon, { type IconName } from "./Icon.vue";
import Logo from "./Logo.vue";
import Player from "./Player.vue";
import RecentList from "./RecentList.vue";
import StorageDialog from "./StorageDialog.vue";
import HelpDialog from "./HelpDialog.vue";
import TrimBar from "./TrimBar.vue";
import WizProgress from "./WizProgress.vue";
import ExportPlan from "./ExportPlan.vue";
import MissingVideo from "./MissingVideo.vue";
import NoticeList from "./NoticeList.vue";
import ExportRecap from "./ExportRecap.vue";
import ExportCheck from "./ExportCheck.vue";
import FoundBar from "./FoundBar.vue";
import { checking, checkPercent, checkText, CHECKING_TEXT } from "../exported";
import WizDoubts from "./WizDoubts.vue";
import WizSheet from "./WizSheet.vue";
import WizSpan from "./WizSpan.vue";
import WizThumb from "./WizThumb.vue";
import { OLD_TEXT, reading, sweepOld, unwatchedLeft, unwatchedText, watchedAll } from "../watched";
import { clearRefusal, exportRefusal } from "../notices";
import WizTime from "./WizTime.vue";

const stepOf: Record<Screen, number> = { video: 1, profile: 2, what: 2, object: 2, trim: 3, type: 4, analyse: 4, verify: 5, export: 6, done: 7 };
// « Je choisis moi-même », seul : aucune analyse, l'étape disparaît de la liste ; l'étape de
// vérification s'appelle « Vos flous » dès que l'utilisateur pose lui-même des flous.
const steps = computed(() => {
  if (noAnalysis.value) return ["Vidéo", "Quoi flouter", "Couper", "Vos flous", "Enregistrer"];
  return ["Vidéo", "Quoi flouter", "Couper", "Analyse", hand.value ? "Vos flous" : "Vérification", "Enregistrer"];
});
const step = computed(() => {
  const n = stepOf[wiz.screen];
  return noAnalysis.value && n >= 5 ? n - 1 : n;
});
/** L'étape de vérification est derrière nous sans être complète (« Passer cette étape ») : elle est
 *  marquée « passée », jamais ✓. */
function skipped(n: number): boolean {
  const verify = noAnalysis.value ? 4 : 5;
  return n === verify && step.value > verify && !!p.value && (!remaining.value.swept || remaining.value.marks + remaining.value.risks > 0);
}

const picker = ref(false);
const storageOpen = ref(false);
const helpOpen = ref(false);
const p = computed(() => project.value);
const running = computed(() => (busy.value ? (job.value?.kind ?? "") : ""));
let alive = true; // l'assistant est à l'écran (faux après un passage en mode avancé)

// --- Mots simples -------------------------------------------------------------
function human(t: number): string {
  // espaces insécables : « 1,5 s » ne se coupe jamais en fin de ligne
  if (t < 9.95) return `${t.toFixed(1).replace(".", ",")}\u00a0s`;
  if (t < 60) return `${Math.round(t)}\u00a0s`;
  const total = Math.round(t);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h ? `${h}\u00a0h\u00a0${String(m).padStart(2, "0")}\u00a0min` : `${m}\u00a0min\u00a0${s}\u00a0s`;
}
function plural(n: number, one: string, many: string): string {
  return `${n} ${n > 1 ? many : one}`;
}
function capital(name: string): string {
  return name.charAt(0).toUpperCase() + name.slice(1);
}
function list(words: string[]): string {
  return words.length > 1 ? `${words.slice(0, -1).join(", ")} et ${words[words.length - 1]}` : (words[0] ?? "");
}
/** Ponctuation française d'un texte venu d'ailleurs (couche commune, moteur) : espaces insécables. */
function nb(text: string): string {
  return text.replace(/ ([:;?!»])/g, "\u00a0$1").replace(/« /g, "«\u00a0");
}
function sleep(ms: number): Promise<void> {
  return new Promise((done) => window.setTimeout(done, ms));
}

// --- Traitements lancés par l'assistant --------------------------------------------
/** Attend la fin du traitement `kind` en cours ; renvoie son état final (null si l'assistant a été quitté). */
async function waitJob(kind: string): Promise<Job | null> {
  while (alive && busy.value && job.value?.kind === kind) await sleep(120);
  return alive && job.value?.kind === kind ? job.value : null;
}
/** Lance un traitement et attend sa fin. Renvoie null s'il n'a pas démarré (le message est déjà affiché). */
async function runJob(kind: string, launch: () => Promise<void>): Promise<Job | null> {
  const before = state.data;
  await launch();
  if (state.data === before || job.value?.kind !== kind) return null;
  return waitJob(kind);
}

// --- Position de l'assistant ----------------------------------------------------
const clips = computed(() => p.value?.clips ?? []);
const lost = computed(() => clips.value.filter((c) => c.missing));
/** La copie légère qui sert à l'aperçu est prête pour toutes les vidéos du projet. */
const previewReady = computed(() => clips.value.every((c) => c.proxy || c.missing));
const previewFailed = computed(() => !previewReady.value && job.value?.kind === "proxy" && (job.value.state === "error" || job.value.state === "cancelled"));
const kinds = computed(() => (p.value?.settings.analysis.kinds as string[] | undefined) ?? []);
/** Objets désignés à la main (compteur, téléphone…), par vidéo. */
const objects = computed(() => {
  const out: { clip: string; name: string }[] = [];
  for (const [clip, tracks] of Object.entries(p.value?.tracks ?? {})) {
    for (const name of new Set(tracks.filter((t) => t.kind === "dash").map((t) => t.name))) out.push({ clip, name });
  }
  return out;
});
const hasTracks = computed(() => Object.values(p.value?.tracks ?? {}).some((l) => l.length > 0));
/** « Je choisis moi-même » : l'utilisateur pose lui-même des flous. Choix retenu pour ce projet ;
 *  et de toute façon vrai quand rien n'est automatique et qu'aucun objet n'est désigné. */
const hand = computed(() => !!p.value && (hands.paths.includes(p.value.path) || (!kinds.value.length && !objects.value.length && !wiz.objectWanted)));
/** Rien à analyser du tout : ni visages, ni plaques, ni objet à suivre. L'étape « Analyse » n'existe pas.
 *  À l'écran « Que faut-il flouter ? », c'est ce qui est coché qui compte, avant même d'être enregistré. */
const noAnalysis = computed(() => {
  if (wiz.screen === "what") return choice.hand && !choice.face && !choice.plate && !choice.object;
  return hand.value && !kinds.value.length && !objects.value.length && !needsAnalysis.value;
});
/** Réglages habituels enregistrés sur cet ordinateur (profil « ma moto »), s'il y en a. */
const profile = computed(() => state.data.profile ?? null);
/** Vidéo toute neuve (rien d'analysé, aucun objet désigné) et réglages habituels enregistrés : on propose de les reprendre. */
const profileOffered = computed(() => !!profile.value && !!p.value && !hasTracks.value && needsAnalysis.value && wiz.profileAsked !== p.value.path);
function firstQuestion(): Screen {
  return profileOffered.value ? "profile" : "what";
}

/** Écran où reprendre, déduit de l'état du projet. */
function derive(): Screen {
  if (!p.value) return "video";
  if (running.value === "analyze") return "analyse";
  if (running.value === "render") return "export";
  if (running.value === "profile") return "profile";
  if (needsAnalysis.value) return hasTracks.value ? "analyse" : firstQuestion();
  if (!kinds.value.length && !hasTracks.value) return firstQuestion(); // rien de choisi encore
  // vidéo pas encore regardée, endroits signalés ou alertes en attente : la vérification
  return !remaining.value.swept || remaining.value.marks || remaining.value.risks ? "verify" : "export";
}

/** Cale l'assistant sur le projet ouvert : nouveau projet, ou état devenu incompatible avec l'écran. */
function sync(): void {
  if (!p.value) {
    wiz.path = "";
    if (wiz.screen !== "video") show("video");
    return;
  }
  if (!previewReady.value) return; // l'écran d'attente s'affiche ; on se cale quand l'aperçu est prêt
  if (wiz.path !== p.value.path) {
    wiz.path = p.value.path;
    wiz.objectWanted = false; // un souhait exprimé pour une autre vidéo ne vaut pas pour celle-ci
    wiz.launched = false;
    wiz.output = "";
    wiz.exported = null;
    wiz.extract = "";
    wiz.format = "source";
    const target = derive();
    show(target);
    if (target !== "what" && target !== "profile") notify("Ce projet existait déjà : vous reprenez là où vous en étiez.");
  } else if ((wiz.screen === "verify" || wiz.screen === "export") && needsAnalysis.value && !busy.value) {
    show("analyse"); // le montage a changé (en mode avancé) : il faut analyser avant de vérifier
  } else enter();
}

function show(screen: Screen): void {
  quit();
  if (state.toastKind === "info") state.toast = ""; // un message d'information ne suit pas d'un écran à l'autre
  wiz.screen = screen;
  enter();
}

/** Quitte l'écran affiché : lecture arrêtée, outils rangés, vérification guidée fermée. */
function quit(): void {
  stopSweep(); // la relecture en cours retient où elle s'arrête ; un clic sur la vidéo ne retire plus rien
  player.pause();
  state.tool = "none";
  state.pendingDash = null;
  state.loopRange = null;
  state.showDropped = false;
  if (review.mode !== "home") leave();
  if (review.speed !== 1) review.speed = 1; // le 2× ne sert qu'à la relecture, le ralenti qu'aux passages
  window.clearTimeout(advanceTimer);
  finished.value = false;
  revealError.value = "";
  queued.value = false;
  added.value = null;
  state.focus = null;
  state.toolHint = "";
  hstep.value = "watch";
  editing.value = null;
  playback.open = false;
}

function enter(): void {
  state.preview = "blur";
  switch (wiz.screen) {
    case "profile": return initProfile();
    case "what": return initWhat();
    case "object": return objects.value.length ? showObjects() : startDraw();
    case "trim": return initTrim();
    case "type": return initType();
    case "analyse": return void (measureFailed.value = false);
    case "verify": return initVerify();
    case "export": return initExport();
    case "done": return void offerTune();
  }
}

// pas de retour pendant un traitement (ni pendant l'instant où le suivi démarre)
const canBack = computed(() => wiz.screen !== "video" && !busy.value && !(wiz.screen === "object" && osub.value === "tracking") && !following.value);
function afterTrim(): Screen {
  if (kinds.value.length) return "type"; // visages ou plaques à chercher : quel type de vidéo ?
  return needsAnalysis.value ? "analyse" : "verify";
}
function back(): void {
  if (!canBack.value) return;
  switch (wiz.screen) {
    case "profile": return show("video");
    case "what": return show("video");
    case "object":
      if (osub.value === "name") return startDraw();
      if (osub.value === "draw" && objects.value.length) return showObjects();
      return show("what");
    case "trim": return show(objects.value.length ? "object" : "what");
    case "type": return show("trim");
    case "analyse": return show(kinds.value.length ? "type" : "trim");
    case "verify":
      if (inQueue.value && review.sub !== "ask") return resume(); // abandon de la correction en cours
      if (inQueue.value && currentIndex.value > 0) return previous();
      if (vphase.value === "hand") { // « Posez vos flous » : on défait un pas (réglage, question, tracé), puis on quitte l'étape
        if (hstep.value === "kind") return startHandDraw();
        if (hstep.value !== "watch") return handDone();
      } else if (vphase.value !== "intro") { // planche, relecture, premier endroit signalé, première alerte : retour à l'entrée de l'étape
        stopSweep();
        if (review.mode !== "home") leave();
        state.loopRange = null;
        if (hand.value) enterHand();
        else vphase.value = "intro";
        return;
      }
      return show(needsAnalysis.value ? "analyse" : "trim");
    case "export": return show("verify");
    case "done": return show("export");
  }
}

function toAdvanced(): void {
  quit();
  state.step = 0;
  setMode("advanced");
}

// --- Annuler la dernière action ---------------------------------------------------------
// Le bouton de l'en-tête et Ctrl+Z (branché dans l'application) passent par le même appel ;
// l'écran affiché se recale ensuite sur ce que l'annulation a remis.
function reconcile(): void {
  if (!p.value || busy.value) return;
  if ((wiz.screen === "verify" || wiz.screen === "export" || wiz.screen === "done") && needsAnalysis.value) return show("analyse");
  if (wiz.screen === "trim") return initTrim();
  if (wiz.screen === "what") return initWhat();
  if (wiz.screen === "object" && osub.value === "result") {
    if (fresh.value && !objects.value.some((o) => o.name === fresh.value?.name && o.clip === fresh.value?.clip)) fresh.value = null;
    if (!objects.value.length) startDraw();
  }
  if (wiz.screen === "verify" && vphase.value === "hand" && editing.value) {
    // réglage d'un flou : l'annulation l'a retiré (retour à la lecture) ou a remis son début et sa fin
    if (!editTrack.value) return handDone();
    frameSpan();
    return loopBlur();
  }
  if (wiz.screen === "verify") {
    // un retrait d'un clic annulé : le bandeau « Flou retiré » n'a plus lieu d'être
    const last = state.lastRemoved;
    if (last && !last.ids.every((id) => trackById(last.clip, id)?.disabled)) state.lastRemoved = null;
    if (inQueue.value) {
      review.removed = review.removed.filter((r) => trackById(r.clip, r.id)?.disabled); // un élément disparu se recale seul
    }
  }
}
watch(() => state.data, (data) => {
  if (data.undone || data.redone) void nextTick(reconcile);
});

// --- 1. Vidéo ---------------------------------------------------------------------
async function picked(path: string): Promise<void> {
  picker.value = false;
  if (!(await openProject(path))) return;
  wiz.path = ""; // même vidéo rechoisie : on reprend aussi à l'écran déduit
  await refresh(); // lance la préparation de l'aperçu si elle manque
  sync();
}
function retryPreview(): void {
  void start("/api/proxies");
}

// Glisser-déposer : l'application installée donne les chemins des fichiers déposés sur la fenêtre.
const dropAsk = ref(""); // fichier déposé alors qu'une vidéo est en cours : on demande avant d'ouvrir
// comportement commun des dialogues ; Échap annule, Entrée ouvre (comme avant, voir onKey)
const dropBox = ref<HTMLDivElement>();
useDialog(dropBox, { open: () => !!dropAsk.value, escape: () => (dropAsk.value = ""), initial: "[data-drop-open]" });
function dropped(paths: string[]): void {
  const file = droppedFile(paths);
  if (!file) return notify("Déposez une vidéo (mp4, mov…) pour l'ouvrir.");
  if (busy.value) return notify("Un traitement est en cours : attendez sa fin pour ouvrir une autre vidéo.");
  picker.value = false;
  storageOpen.value = false;
  helpOpen.value = false;
  if (!p.value || wiz.screen === "video" || wiz.screen === "done") void picked(file);
  else dropAsk.value = file;
}
function confirmDrop(): void {
  const file = dropAsk.value;
  dropAsk.value = "";
  if (file) void picked(file);
}
function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}
// (l'écoute de la fenêtre est posée par l'application ; sans assistant à l'écran, ou quand le
// dialogue de la file d'attente est ouvert, les fichiers déposés ne passent pas par ici)

// --- 1 bis. Reprendre vos réglages habituels ? -------------------------------------------
const psub = ref<"ask" | "running" | "result">("ask");
const profileNotes = ref<{ text: string; ok: boolean }[]>([]);
const profileError = ref("");
const profileText = computed(() => {
  const saved = profile.value;
  if (!saved) return "";
  const words: string[] = saved.kinds.map((k) => (k === "face" ? "les visages" : "les plaques"));
  words.push(...saved.objects.map((o) => `« ${capital(o)} »`));
  return list(words);
});
function initProfile(): void {
  if (running.value === "profile") void followProfile();
  else if (psub.value !== "result" || !profileNotes.value.length) psub.value = "ask";
}
/** Phrases du moteur, une par objet du profil (les réglages repris vont sans dire), reconnues à
 *  leur code : objet non retrouvé ou image de référence introuvable = à désigner à la main. */
function profileSentences(notes: JobNote[]): { text: string; ok: boolean }[] {
  return notes
    .filter((n) => n.code !== "settings")
    .map((n) => ({ text: nb(n.message), ok: n.code !== "not_found" && n.code !== "no_template" }));
}
async function followProfile(launch?: () => Promise<void>): Promise<void> {
  psub.value = "running";
  profileError.value = "";
  const path = p.value?.path ?? "";
  const done = launch ? await runJob("profile", launch) : await waitJob("profile");
  if (!alive || wiz.screen !== "profile" || p.value?.path !== path) return;
  if (!done) {
    psub.value = "ask"; // n'a pas démarré : le message est affiché, on peut réessayer ou passer
    return;
  }
  wiz.profileAsked = path;
  if (done.state === "cancelled") return show("what");
  if (done.state === "error") profileError.value = done.message;
  profileNotes.value = done.state === "done" ? profileSentences(done.notes ?? []) : [];
  psub.value = "result";
}
/** Applique les réglages habituels (traitement « profile »). La demande part sans contenu : le
 *  moteur ne lit pas celui de cette route, et un contenu non lu brouille la requête suivante. */
async function applyProfile(): Promise<void> {
  if (await send("POST", "/api/profile/apply")) void refresh();
}
function skipProfile(): void {
  wiz.profileAsked = p.value?.path ?? "";
  show("what");
}

// --- 2. Que faut-il flouter ? -------------------------------------------------------
const choice = reactive({ face: true, plate: true, object: false, hand: false });
function initWhat(): void {
  choice.face = kinds.value.includes("face");
  choice.plate = kinds.value.includes("plate");
  choice.object = objects.value.length > 0 || wiz.objectWanted;
  // « Je choisis moi-même » : choix retenu pour ce projet, ou projet où rien n'est automatique et sans objet désigné
  choice.hand = !!p.value && (hands.paths.includes(p.value.path) || (!kinds.value.length && !choice.object));
}
/** « Je choisis moi-même » vient d'être coché : plus rien n'est cherché automatiquement. Les
 *  visages ou les plaques peuvent être recochés ensuite, pour mélanger les deux. */
function pickHand(): void {
  if (choice.hand) choice.face = choice.plate = false;
}
const wantedKinds = computed(() => ["face", "plate"].filter((k) => (k === "face" ? choice.face : choice.plate)));
const kindsChanged = computed(() => wantedKinds.value.join() !== kinds.value.join());
/** Le projet a déjà été analysé : changer le choix refait l'analyse. */
const analysedOnce = computed(() => Object.values(p.value?.tracks ?? {}).some((l) => l.some((t) => t.source === "auto")) || (!needsAnalysis.value && kinds.value.length > 0));
const whatNote = computed(() => {
  if (!choice.face && !choice.plate && !choice.object && !choice.hand) return "Cochez au moins une case pour continuer.";
  const notes: string[] = [];
  if (kindsChanged.value && analysedOnce.value) {
    // ce qui disparaît, puis ce que cela coûte : les flous automatiques de la catégorie retirée
    // ne sont plus appliqués, et toute nouvelle recherche refait l'analyse
    const gone = kinds.value.filter((k) => !wantedKinds.value.includes(k));
    if (gone.length === 2) notes.push("Les visages et les plaques déjà trouvés ne seront plus floutés.");
    else if (gone.length) notes.push(gone[0] === "face" ? "Les visages déjà trouvés ne seront plus floutés." : "Les plaques déjà trouvées ne seront plus floutées.");
    if (wantedKinds.value.length) notes.push("Vous avez changé ce choix : l'analyse sera refaite.");
    else notes.push("Si vous recochez une de ces cases plus tard, l'analyse sera à refaire.");
  }
  if (!choice.object && objects.value.length) notes.push(`${objects.value.length > 1 ? "Les objets déjà désignés" : "L'objet déjà désigné"} (${list(objects.value.map((o) => capital(o.name)))}) ne ${objects.value.length > 1 ? "seront" : "sera"} plus flouté${objects.value.length > 1 ? "s" : ""}.`);
  // la contrepartie de « Je choisis moi-même », dite une fois, au moment du choix
  if (choice.hand && !wantedKinds.value.length && !choice.object) notes.push("Dans ce mode, ce que vous n'entourez pas reste visible.");
  return notes.join(" ");
});
const whatValid = computed(() => choice.face || choice.plate || choice.object || choice.hand);
async function saveWhat(): Promise<void> {
  if (!whatValid.value || !p.value) return;
  if (kindsChanged.value && !(await send("PUT", "/api/settings", { analysis: { kinds: wantedKinds.value } }))) return;
  if (!choice.object) {
    for (const o of [...objects.value]) await send("POST", "/api/dash", { clip: o.clip, mode: "clear", label: o.name });
  }
  wiz.objectWanted = choice.object;
  rememberHand(p.value.path, choice.hand);
  show(choice.object ? "object" : "trim");
}

// --- 2 bis. Montrez-moi l'objet -------------------------------------------------------
const quickNames = ["compteur", "téléphone", "GPS"];
const osub = ref<"draw" | "name" | "tracking" | "failed" | "result">("draw");
const objectName = ref(""); // nom choisi par une pastille
const customName = ref(""); // nom saisi à la main : il l'emporte sur la pastille
const fresh = ref<{ clip: string; name: string; at: number } | null>(null); // objet qui vient d'être désigné
const trackError = ref("");
const trackNote = ref(""); // message de fin du suivi, quand l'objet n'a pas pu être suivi partout
const chosenName = computed(() => {
  const typed = customName.value.trim() || objectName.value;
  return objects.value.find((o) => o.name.toLowerCase() === typed.toLowerCase())?.name ?? typed;
});
const replaces = computed(() => !!chosenName.value && objects.value.some((o) => o.name === chosenName.value && o.clip === state.pendingDash?.clip));

function startDraw(): void {
  player.pause();
  state.loopRange = null;
  state.pendingDash = null;
  fresh.value = null;
  trackNote.value = "";
  osub.value = "draw";
  state.tool = "dash";
}
function showObjects(): void {
  state.tool = "none";
  state.pendingDash = null;
  osub.value = "result";
}
// le rectangle est tracé : on demande le nom (désignation d'un objet), ou le flou part suivre ce
// qui est entouré (« Il manque un flou ») ; un tracé trop petit laisse l'outil en main
watch(() => state.pendingDash, (drawn) => {
  if (!drawn) return;
  if (wiz.screen === "verify" && inQueue.value && review.sub === "missing") return void follow(drawn);
  if (wiz.screen === "verify" && vphase.value === "hand" && hstep.value === "draw") return void (hstep.value = "kind"); // « Posez vos flous » : la question
  if (wiz.screen !== "object") return;
  objectName.value = objects.value.length ? "" : "compteur";
  customName.value = "";
  osub.value = "name";
});
watch(() => state.tool, (tool) => {
  if (wiz.screen === "object" && osub.value === "draw" && tool === "none" && !state.pendingDash) state.tool = "dash";
  // « Posez vos flous » : après un tracé trop petit, l'outil reste en main
  if (wiz.screen === "verify" && vphase.value === "hand" && hstep.value === "draw" && tool === "none" && !state.pendingDash) state.tool = "dash";
  // « Il manque un flou » : après un tracé trop petit, le lecteur rend l'outil du flou immobile ; ici le flou suit
  if (wiz.screen === "verify" && review.sub === "missing" && tool === "manual") state.tool = "dash";
});

async function designate(mode: "track" | "fixed"): Promise<void> {
  const drawn = state.pendingDash;
  const name = chosenName.value;
  if (!drawn || !name) return;
  fresh.value = { clip: drawn.clip, name, at: time.value };
  state.pendingDash = null;
  if (mode === "fixed") {
    if (await send("POST", "/api/dash", { ...drawn, mode, label: name })) playResult();
    else startDraw();
    return;
  }
  osub.value = "tracking";
  await start("/api/dash", { ...drawn, mode, label: name, direction: "both" });
  if (!busy.value && job.value?.kind !== "dash") startDraw(); // le suivi n'a pas pu démarrer (message affiché)
}
/** Quelques secondes en boucle, flou affiché, à partir de l'image où l'objet a été entouré. */
function playResult(): void {
  osub.value = "result";
  const at = fresh.value?.at ?? time.value;
  const from = Math.max(0, Math.min(at, duration.value - 4));
  state.loopRange = { from, to: Math.min(duration.value, from + 4) };
  seekTime(from);
  void player.play();
}
/** Déplacement du curseur sous la vidéo : la lecture (et sa boucle) s'arrête sur l'image choisie. */
function scrub(value: number): void {
  player.pause();
  state.loopRange = null;
  seekTime(value);
}
async function removeObject(o: { clip: string; name: string }): Promise<void> {
  await send("POST", "/api/dash", { clip: o.clip, mode: "clear", label: o.name });
}
async function redo(): Promise<void> {
  if (fresh.value) await removeObject(fresh.value);
  startDraw();
}

// --- 3. Couper le début ou la fin -------------------------------------------------------
const trim = reactive({ a: 0, b: 0 });
const trimClip = computed(() => clips.value[0]);
/** Montage fait en mode avancé : plusieurs passages, plusieurs vidéos ou des passages sans son. */
const advancedMontage = computed(() => !!p.value && (p.value.clips.length > 1 || p.value.timeline.length > 1 || p.value.mutes.length > 0));
const montageSummary = computed(() => {
  if (!p.value) return "";
  const parts = [plural(p.value.timeline.length, "passage gardé", "passages gardés")];
  if (p.value.clips.length > 1) parts.push(`${p.value.clips.length} vidéos`);
  if (p.value.mutes.length) parts.push(plural(p.value.mutes.length, "passage sans son", "passages sans son"));
  return `${parts.join(", ")}. Durée totale : ${human(duration.value)}.`;
});
const trimmed = computed(() => !!trimClip.value && (trim.a > 0.001 || trim.b < trimClip.value.duration - 0.001));
function round6(x: number): number {
  return Math.round(x * 1e6) / 1e6;
}
function initTrim(): void {
  const clip = trimClip.value;
  if (!clip || advancedMontage.value) return;
  const seg = p.value?.timeline[0];
  trim.a = seg ? seg.start : 0;
  trim.b = seg ? seg.end : clip.duration;
  if (!seg) void saveTrim(); // montage vide : la vidéo entière, pour que l'aperçu ait quelque chose à montrer
  seekTime(0);
}
/** Pendant qu'une poignée bouge, l'aperçu montre l'image où elle se trouve. */
function previewTrim(edge: "start" | "end"): void {
  const clip = trimClip.value;
  if (!clip) return;
  player.pause();
  const fps = fpsOf(clip);
  state.seg = 0;
  state.frame = Math.min(clip.frames - 1, Math.max(0, edge === "start" ? Math.round(trim.a * fps) : Math.round(trim.b * fps) - 1));
}
async function saveTrim(edge?: "start" | "end"): Promise<boolean> {
  const clip = trimClip.value;
  if (!clip) return false;
  const seg = p.value?.timeline[0];
  const wanted = { clip: clip.id, start: round6(trim.a), end: round6(trim.b) };
  if (!seg || Math.abs(seg.start - wanted.start) > 1e-6 || Math.abs(seg.end - wanted.end) > 1e-6) {
    await saveMontage([wanted], []);
    const saved = p.value?.timeline[0];
    if (!saved || Math.abs(saved.start - wanted.start) > 1e-3 || Math.abs(saved.end - wanted.end) > 1e-3) return false;
  }
  if (edge) seekTime(edge === "start" ? 0 : duration.value);
  return true;
}
function playExtract(): void {
  if (state.playing) return player.pause();
  seekTime(0);
  void player.play();
}
async function keepAll(): Promise<void> {
  const clip = trimClip.value;
  if (!clip) return;
  trim.a = 0;
  trim.b = clip.duration;
  if (await saveTrim()) show(afterTrim());
}
async function keepPart(): Promise<void> {
  if (await saveTrim()) show(afterTrim());
}

// --- 4. Type de vidéo, puis analyse ----------------------------------------------------------
const presetIds: Preset[] = ["normal", "difficile", "rapide"];
const presetIcons: Record<Preset, IconName> = { normal: "film", difficile: "eye", rapide: "gauge", perso: "sliders" };
const typeChoice = ref<Preset>("normal");
function initType(): void {
  typeChoice.value = p.value?.preset ?? "normal";
}
const typeChanged = computed(() => !!p.value && typeChoice.value !== p.value.preset);
const typeNote = computed(() => {
  const notes: string[] = [];
  if (typeChoice.value === "perso") notes.push("Vos réglages ont été modifiés en mode avancé\u00a0: ils sont gardés tant que vous ne choisissez pas un type ici.");
  if (presetInfo[typeChoice.value].warning) notes.push(nb(presetInfo[typeChoice.value].warning));
  if (typeChanged.value && analysedOnce.value) notes.push("Vous avez changé ce choix : l'analyse sera refaite.");
  return notes.join(" ");
});
async function saveType(): Promise<void> {
  if (typeChanged.value) {
    await setPreset(typeChoice.value);
    if (p.value?.preset !== typeChoice.value) return; // refusé : le message est affiché
  }
  show(needsAnalysis.value ? "analyse" : "verify");
}

const finished = ref(false); // l'analyse vient de se terminer : résultat montré un instant
const queued = ref(false); // « Lancer l'analyse » demandé pendant la mesure de durée : elle part dès la mesure finie
let advanceTimer = 0;
const analyseView = computed(() => {
  const j = job.value;
  if (j?.kind === "analyze" && j.state === "running") return "running";
  if (queued.value) return "running"; // la mesure de durée se termine, l'analyse part aussitôt après
  if (!needsAnalysis.value) return "done";
  if (j?.kind === "analyze" && j.state === "error") return "error";
  if (j?.kind === "analyze" && wiz.launched && j.state !== "running") return "stopped";
  return "idle";
});
const looksFor = computed(() => list(kinds.value.map((k) => (k === "face" ? "les visages" : "les plaques"))));
const found = computed(() => {
  const count = { face: 0, plate: 0 };
  for (const tracks of Object.values(p.value?.tracks ?? {})) {
    for (const t of tracks) if (t.source === "auto" && !t.disabled && !t.below_min_score && (t.kind === "face" || t.kind === "plate")) count[t.kind]++;
  }
  const parts = [];
  if (kinds.value.includes("face")) parts.push(plural(count.face, "visage", "visages"));
  if (kinds.value.includes("plate")) parts.push(plural(count.plate, "plaque", "plaques"));
  return parts.length ? `Le logiciel a trouvé ${list(parts)}.` : "";
});
/** Durée annoncée : mesurée sur quelques images de cette vidéo, sur cet ordinateur. */
const measuring = computed(() => running.value === "estimate");
const estimateText = computed(() => {
  const e = p.value?.estimate;
  return e && e.frames > 0 && e.seconds > 0 ? formatDuration(e.seconds) : "";
});
const measuringText = computed(() => (job.value?.stage === "download" ? "Téléchargement des modèles… (une seule fois)" : "Mesure de la durée sur quelques images de votre vidéo…"));
const measureFailed = ref(false);
/** La mesure n'a de sens que s'il reste des visages ou des plaques à chercher, et tant qu'elle n'est pas faite. */
/** Rien à analyser : seulement des flous à revoir avec ce qui les entoure (projet d'avant). */
const recheckOnly = computed(() => !!p.value?.recheck_only);
const canMeasure = computed(() => kinds.value.length > 0 && needsAnalysis.value && !estimateText.value);
/** « Combien de temps ça va prendre ? » : mesure sur quelques images. Rien n'en dépend : si elle
 *  échoue, on le dit et l'analyse se lance comme avant. Rien ne se passe sans ce clic. */
async function measure(): Promise<void> {
  if (busy.value || !canMeasure.value) return;
  measureFailed.value = false;
  const done = await runJob("estimate", measureEstimate);
  if (!alive || wiz.screen !== "analyse") return;
  if (!queued.value) {
    measureFailed.value = !estimateText.value;
    return;
  }
  // la progression reste affichée jusqu'à ce que l'analyse ait pris le relais : pas d'écran intermédiaire
  if (done?.state !== "cancelled" && !busy.value) await start("/api/analyze");
  queued.value = false;
}
function analyse(): void {
  wiz.launched = true;
  if (measuring.value) queued.value = true; // la mesure se termine (quelques secondes), puis l'analyse part
  else void start("/api/analyze");
}

// --- 5. Vérification --------------------------------------------------------------------
// Plus rien à valider : tout ce que le logiciel a trouvé est flouté, sans question. L'étape tient
// en une relecture (un clic sur un flou en trop le retire, un bouton signale ce qui reste
// lisible), puis les endroits signalés un par un, puis les alertes s'il y en a : les passages où
// quelque chose peut rester visible. La planche des flous qui se voient le plus est facultative.
// « hand » : l'utilisateur pose lui-même ses flous (« Je choisis moi-même »), voir plus bas.
type Phase = "intro" | "sheet" | "doubts" | "sweep" | "marks" | "risks" | "hand";
const vphase = ref<Phase>("intro");
const entry = currentEntry;
/** Endroits signalés ou alertes, passés un par un (file commune : `doubtEntries` ne contient que les alertes). */
const inQueue = computed(() => vphase.value === "marks" || vphase.value === "risks");
/** Flous posés par le logiciel : s'il y en a, la planche facultative est proposée. */
const appliedCount = computed(() => Object.values(p.value?.tracks ?? {}).reduce((n, l) => n + appliedBlurs(l).length, 0));
/** Pourquoi le logiciel alerte ici : deux phrases au plus, sans jargon. */
const reasons = computed(() => {
  const item = entry.value?.item;
  if (!item) return [];
  // une raison sans traduction resterait du jargon : phrase générale à la place
  // (sauf la raison d'un passage « proche sans flou » : la phrase du moteur, telle quelle)
  const close = nearOf(item) !== "";
  const texts = explain(item.reasons, item.unreadable).map((r) => (r.text === r.raw && !close ? "Quelque chose peut rester visible ici." : nb(r.text)));
  return [...new Set(texts)].slice(0, 2);
});
/** Personne ou véhicule proche que rien ne floute (passage sans flou) : "" sinon. */
const near = computed(() => nearOf(entry.value?.item));
/** Passage sans aucun flou (images illisibles, proche sans flou) : pas de « flou en trop ». */
const noBlur = computed(() => blurless(entry.value?.item));
function initVerify(): void {
  if (hand.value) return enterHand();
  vphase.value = "intro";
}

// --- 5 bis. « Posez vos flous » : l'utilisateur entoure lui-même ce qu'il faut cacher ---------
// La vidéo, lecture et pause, la barre de position, et un gros bouton : « Flouter quelque chose
// ici ». La lecture s'arrête, on entoure, on répond à une question (le flou suit, ou reste à cet
// endroit), on règle quand il commence et quand il finit (barre à deux poignées, lecture en
// boucle), et « C'est bon » revient à la lecture là où on en était. Les flous posés sont listés :
// on peut y revenir, les régler, les retirer. La relecture mémorisée (`project.sweep`) sert de
// « j'ai tout regardé ». Si des visages ou des plaques sont aussi floutés automatiquement, un clic
// sur un de ces flous le retire, comme pendant la relecture.
type HandStep = "watch" | "draw" | "kind" | "follow" | "adjust";
const FIXED_S = 5; // durée de départ d'un flou qui reste à sa place ; elle se règle juste après
const hstep = ref<HandStep>("watch");
/** Où reprendre après « C'est bon » : l'instant du montage où l'on était, et si la vidéo tournait. */
const handBack = reactive({ at: 0, playing: false, speed: 1 });
/** Flou en cours de réglage. `fresh` : il vient d'être posé. */
const editing = ref<{ clip: string; id: number; fresh: boolean } | null>(null);
const editTrack = computed(() => (editing.value ? trackById(editing.value.clip, editing.value.id) : undefined));
/** Début et fin du flou réglé (secondes de temps source du clip), et partie de la vidéo que montre la barre. */
const span = reactive({ a: 0, b: 0, from: 0, to: 0, min: 0, max: 0 });

/** Un flou posé à la main, tel qu'il se présente dans la vidéo montée. */
interface HandBlur { clip: string; id: number; follows: boolean; from: number; to: number }
/** Flous posés à la main encore présents dans la vidéo, dans l'ordre où ils apparaissent. */
const handBlurs = computed<HandBlur[]>(() => {
  const out: HandBlur[] = [];
  for (const [clip, tracks] of Object.entries(p.value?.tracks ?? {})) {
    for (const t of tracks) {
      if (t.kind !== "manual" || t.source === "auto" || t.disabled) continue;
      const parts = mapRange({ clip, start: t.start, end: t.end });
      if (parts.length) out.push({ clip, id: t.id, follows: t.source === "tracker", from: parts[0].start, to: parts[parts.length - 1].end });
    }
  }
  return out.sort((x, y) => x.from - y.from || x.id - y.id);
});
/** « de 0:12 à 0:17 » : moments de la vidéo montée. */
function spanText(from: number, to: number): string {
  return clock(from) === clock(to) ? `à ${clock(from)}` : `de ${clock(from)} à ${clock(to)}`;
}
/** Instant de la vidéo montée correspondant à un instant du clip (null s'il est coupé). */
function montageTime(clip: string, t: number): number | null {
  return mapRange({ clip, start: t, end: t })[0]?.start ?? null;
}
const handEnded = computed(() => vphase.value === "hand" && hstep.value === "watch" && sweepEnded.value && watchedAll.value);
/** Fin de la vidéo atteinte en « Posez vos flous », mais des passages n'ont pas été regardés. */
const handGaps = computed(() => vphase.value === "hand" && hstep.value === "watch" && sweepEnded.value && !watchedAll.value);
/** « Regarder ce qui manque » (« Posez vos flous ») : lecture depuis le premier passage non regardé. */
function handMissing(): void {
  if (canResume.value) seekTime(Math.max(0, sweepAt.value - 0.5));
  else seekTime(0);
  void nextTick(() => void (alive && watching() && player.play()));
}
/** Ce que le logiciel floute tout seul, quand les deux façons sont mélangées. */
const autoWords = computed(() => list(kinds.value.map((k) => (k === "face" ? "les visages" : "les plaques"))));

function enterHand(): void {
  if (review.mode !== "home") leave();
  vphase.value = "hand";
  hstep.value = "watch";
  editing.value = null;
  state.loopRange = null;
  state.tool = "none";
  state.toolHint = "";
  state.lastRemoved = null;
  state.clickRemoves = kinds.value.length > 0; // mélange : un clic retire un flou automatique en trop
  if (canResume.value) seekTime(sweepAt.value); // on reprend là où on s'était arrêté
}
/** L'écran « Posez vos flous » montre la vidéo en lecture libre (ni tracé ni réglage en cours). */
function watching(): boolean {
  return wiz.screen === "verify" && vphase.value === "hand" && hstep.value === "watch";
}
// ce qui est regardé ici compte pour la relecture (même règle, voir `watched.ts`)
watch(() => alive && watching(), (on) => (reading.hand = on));

/** « Flouter quelque chose ici » : la lecture s'arrête, l'utilisateur entoure. */
function blurHere(): void {
  if (busy.value || !current.value) return;
  rememberPlace();
  startHandDraw();
}
function rememberPlace(): void {
  handBack.at = time.value;
  handBack.playing = state.playing;
  handBack.speed = review.speed;
  player.pause();
  if (review.speed !== 1) review.speed = 1; // tracé et contrôle en boucle : à vitesse normale
}
function startHandDraw(): void {
  player.pause();
  state.loopRange = null;
  state.pendingDash = null;
  state.clickRemoves = false;
  state.lastRemoved = null;
  editing.value = null;
  hstep.value = "draw";
  state.toolHint = "Entourez avec la souris ce qu'il faut cacher";
  state.tool = "dash"; // le tracé revient par `pendingDash`
}
/** « Le flou suit ce que j'ai entouré » : suivi dans les deux sens, dans le passage gardé affiché. */
async function handFollow(): Promise<void> {
  const drawn = state.pendingDash;
  const s = current.value;
  if (!drawn || !s || s.clip.id !== drawn.clip || busy.value) return;
  state.pendingDash = null;
  state.tool = "none";
  hstep.value = "follow";
  following.value = true;
  const done = await runJob("follow", () => followBlur(drawn.clip, drawn.time, drawn.box, s.inFrame / s.fps, s.outFrame / s.fps));
  following.value = false;
  if (!alive || wiz.screen !== "verify" || vphase.value !== "hand") return;
  const made = done?.state === "done" && done.created !== null ? trackById(drawn.clip, done.created) : undefined;
  if (made) return beginAdjust(drawn.clip, made.id, true);
  if (done?.state === "error") notify(`Le flou n'a pas pu être posé : ${done.message}`, "error");
  if (done?.state === "cancelled") return handDone(); // arrêté : rien n'est posé, la lecture reprend
  startHandDraw(); // nouvel essai
}
/** « Le flou reste à cet endroit » : quelques secondes à partir de l'image affichée ; on règle ensuite. */
async function handFixed(): Promise<void> {
  const drawn = state.pendingDash;
  const s = current.value;
  if (!drawn || !s || s.clip.id !== drawn.clip || busy.value) return;
  const last = (s.outFrame - 1) / s.fps;
  const from = Math.min(drawn.time, last - 1 / s.fps);
  const to = Math.max(Math.min(from + FIXED_S, last), from + 1 / s.fps);
  const next = await send("POST", "/api/manual", { clip: drawn.clip, keyframes: [[from, ...drawn.box], [to, ...drawn.box]] });
  if (next?.created === undefined) return; // refusé : le message est affiché, la question reste posée
  state.pendingDash = null;
  beginAdjust(drawn.clip, next.created, true);
}
/** Ouvre le réglage d'un flou : sa barre à deux poignées, et le flou en boucle pour contrôler. */
function beginAdjust(clip: string, id: number, fresh: boolean): void {
  const track = trackById(clip, id);
  if (!track) return handDone();
  state.tool = "none";
  state.toolHint = "";
  state.pendingDash = null;
  state.clickRemoves = false;
  state.lastRemoved = null;
  editing.value = { clip, id, fresh };
  hstep.value = "adjust";
  frameSpan(true);
  loopBlur();
}
/** Cale la barre sur le flou réglé. Un flou qui suit ne peut qu'être raccourci : la barre le
 *  représente en entier. Un flou qui reste à sa place peut aller partout dans la partie gardée :
 *  la barre montre toute la vidéo si elle est courte, sinon un morceau autour du flou. */
function frameSpan(reset = false): void {
  const track = editTrack.value;
  const e = editing.value;
  if (!track || !e) return;
  span.a = track.start;
  span.b = track.end;
  if (track.source === "tracker") {
    Object.assign(span, { from: track.start, to: track.end, min: track.start, max: track.end });
    return;
  }
  const seg = segmentsOf(e.clip).find((s) => track.end >= s.lo && track.start <= s.hi) ?? segmentsOf(e.clip)[0];
  const lo = seg?.lo ?? 0;
  const hi = seg?.hi ?? Math.max(track.end, lo + 1);
  span.min = lo;
  span.max = hi;
  if (hi - lo <= 90) {
    span.from = lo;
    span.to = hi;
    return;
  }
  // longue vidéo : la barre garde son cadrage tant que le flou n'en touche pas un bord
  const room = (span.to - span.from) * 0.04;
  const touches = (track.start - span.from < room && span.from > lo + 1e-3) || (span.to - track.end < room && span.to < hi - 1e-3);
  if (!reset && span.to > span.from && track.start >= span.from && track.end <= span.to && !touches) return;
  const length = Math.min(hi - lo, Math.max(60, 4 * (track.end - track.start)));
  span.from = Math.min(Math.max(lo, (track.start + track.end) / 2 - length / 2), hi - length);
  span.to = span.from + length;
}
/** Parties gardées d'un clip, en secondes de temps source. */
function segmentsOf(clip: string): { lo: number; hi: number }[] {
  const c = clips.value.find((x) => x.id === clip);
  if (!c) return [];
  const fps = fpsOf(c);
  return (p.value?.timeline ?? []).filter((s) => s.clip === clip).map((s) => ({ lo: Math.max(0, s.start), hi: Math.min(s.end, (c.frames - 1) / fps) }));
}
/** La barre ne montre qu'un morceau de la vidéo : on le dit. */
const spanWindow = computed(() => {
  const e = editing.value;
  if (!e || editTrack.value?.source === "tracker" || (span.from <= span.min + 1e-3 && span.to >= span.max - 1e-3)) return "";
  const from = montageTime(e.clip, span.from);
  const to = montageTime(e.clip, span.to);
  return from === null || to === null ? "" : `La barre montre la vidéo de ${clock(from)} à ${clock(to)}. Pour aller plus loin, amenez une poignée au bord et relâchez.`;
});
function spanClock(t: number): string {
  const at = editing.value ? montageTime(editing.value.clip, t) : null;
  if (at === null) return "…";
  const tenths = Math.round(at * 10); // au dixième de seconde : les poignées se règlent finement
  return `${Math.floor(tenths / 600)}:${String(Math.floor((tenths % 600) / 10)).padStart(2, "0")},${tenths % 10}`;
}
/** Lit le flou réglé en boucle, avec un peu de marge avant et après. `end` : depuis peu avant sa fin. */
function loopBlur(end = false): void {
  const e = editing.value;
  const track = editTrack.value;
  if (!e || !track) return;
  const parts = mapRange({ clip: e.clip, start: track.start, end: track.end });
  if (!parts.length) {
    state.loopRange = null; // flou hors de la partie gardée : rien à lire
    return;
  }
  const from = Math.max(0, parts[0].start - 0.8);
  const to = Math.min(duration.value, parts[parts.length - 1].end + 0.8);
  state.loopRange = { from, to };
  seekTime(end ? Math.max(from, to - 3) : from);
  void nextTick(() => void (alive && hstep.value === "adjust" && player.play()));
}
/** Pendant qu'une poignée bouge, la vidéo montre l'image où elle se trouve. */
function previewSpan(edge: "start" | "end"): void {
  const e = editing.value;
  const c = clips.value.find((x) => x.id === e?.clip);
  if (!e || !c) return;
  player.pause();
  state.loopRange = null;
  const at = montageTime(e.clip, edge === "start" ? span.a : Math.max(span.a, span.b - 1 / fpsOf(c)));
  if (at !== null) seekTime(at);
}
async function saveSpan(edge: "start" | "end"): Promise<void> {
  const e = editing.value;
  const track = editTrack.value;
  if (!e || !track) return;
  if (Math.abs(track.start - span.a) > 1e-4 || Math.abs(track.end - span.b) > 1e-4) await setBlurSpan(e.clip, e.id, span.a, span.b);
  if (!alive || hstep.value !== "adjust" || !editTrack.value) return;
  frameSpan(); // les valeurs retenues par le moteur (ou celles d'avant, s'il a refusé)
  loopBlur(edge === "end");
}
function toggleLoop(): void {
  if (state.playing) return player.pause();
  if (!state.loopRange) return loopBlur();
  void player.play();
}
/** « C'est bon » (ou abandon du tracé) : retour à la lecture, là où on en était. */
function handDone(): void {
  player.pause();
  editing.value = null;
  state.loopRange = null;
  state.tool = "none";
  state.toolHint = "";
  state.pendingDash = null;
  hstep.value = "watch";
  state.clickRemoves = kinds.value.length > 0;
  review.speed = handBack.speed;
  seekTime(handBack.at);
  if (handBack.playing) void nextTick(() => void (alive && watching() && player.play()));
  handBack.playing = false;
}
/** « Régler » un flou de la liste. */
function editHand(blur: HandBlur): void {
  if (busy.value) return;
  rememberPlace();
  beginAdjust(blur.clip, blur.id, false);
}
/** Retire un flou posé à la main (liste, ou écran de réglage). */
async function removeHand(clip: string, id: number): Promise<void> {
  if (busy.value) return;
  await deleteTrack(clip, id);
  if (trackById(clip, id)) return; // refusé : le message est affiché
  notify("Flou retiré. Pour le remettre : « Annuler la dernière action », en haut.");
  if (editing.value?.id === id && editing.value.clip === clip) handDone();
}
/** « J'ai terminé » : les endroits signalés et les alertes s'il y en a, puis l'enregistrement. */
function finishHand(): void {
  player.pause();
  afterSweep();
}

// --- Relecture : à 2× par défaut ; un clic retire un flou, un bouton signale ce qui manque ------
// Ce qui a été réellement regardé, son envoi au moteur et la règle « faite » sont communs aux deux
// modes (`watched.ts`) : « faite » seulement si tout le montage a été lu, sans saut. En mode simple,
// la couche commune laisse à l'assistant le réglage du clic-retrait et de la vitesse : il les remet
// en quittant.
/** Où reprendre : le premier passage non regardé (`sweepResume`, commun aux deux modes). */
const sweepAt = computed(() => sweepResume.value ?? 0);
const sweepDone = computed(() => p.value?.sweep.done ?? false);
const canResume = computed(() => sweepResume.value !== null);
const sweepEnded = computed(() => !state.playing && time.value >= duration.value - 0.2);
const fast = ref(true); // lecture à 2× ; le choix vaut pour toute la séance
let removedTimer = 0; // bandeau « Flou retiré »
/** Quitte la relecture : position retenue, vitesse normale, et un clic sur la vidéo ne retire plus rien. */
function stopSweep(): void {
  window.clearTimeout(removedTimer);
  state.clickRemoves = false;
  state.lastRemoved = null;
  if (review.speed !== 1) review.speed = 1;
}
async function beginSweep(from: "start" | "resume"): Promise<void> {
  if (review.mode !== "home") leave();
  vphase.value = "sweep";
  review.speed = fast.value ? 2 : 1;
  state.lastRemoved = null;
  state.clickRemoves = true; // le lecteur retire d'un clic le flou touché, sans arrêter la lecture
  await nextTick(); // le lecteur doit être à l'écran avant de lancer la lecture
  if (!alive || wiz.screen !== "verify" || vphase.value !== "sweep") return;
  if (from === "resume") seekTime(Math.max(0, sweepAt.value - 0.5)); // un peu avant le passage non regardé
  startSweep(from === "start");
}
function setFast(on: boolean): void {
  fast.value = on;
  review.speed = on ? 2 : 1;
}
/** « Revenir de 5 s » : revoir ce qui vient de passer, sans quitter la relecture. */
function rewind(): void {
  const playing = state.playing;
  player.pause();
  seekTime(Math.max(0, time.value - 5));
  if (playing) void player.play();
}

// Bandeau « Flou retiré » (state.lastRemoved, rempli par le lecteur à chaque clic sur un flou) :
// il s'efface seul après quelques secondes, ou au retrait suivant. Même règles que le bandeau du
// mode avancé (RemovedBar), présenté en colonne à côté de la vidéo. Il compte tous les flous
// retirés, y compris ceux d'une tache de plusieurs flous réunis (le vrai nombre).
const REMOVED_MS = 8000;
let removedHeld = false; // pointeur ou clavier sur le bandeau : il reste affiché
const removed = computed(() => (wiz.screen === "verify" && (vphase.value === "sweep" || watching()) ? state.lastRemoved : null));
/** Nombre de flous retirés : toute la tache cliquée, plus ceux retirés « au même endroit ». */
const removedCount = computed(() => (removed.value ? Math.max(1, wereBlurs(removed.value.clip, removed.value.ids)) : 0));
/** Le même retrait en clair : « 7 flous retirés », « dont un présent sur toute la vidéo ». */
const removedInfo = computed(() => (removed.value ? removalText(removed.value.clip, removed.value.ids, removed.value.name) : { title: "", detail: "" }));
/** Flous encore en place au même endroit. */
const similarCount = computed(() => (removed.value ? wereBlurs(removed.value.clip, removed.value.similar) : 0));
/** Parmi ces flous, combien étaient vraiment appliqués : le moteur range aussi « au même endroit »
 *  des objets vus mais non floutés, qu'on n'annonce pas comme des flous. */
function wereBlurs(clip: string, ids: number[]): number {
  return ids.filter((id) => {
    const t = trackById(clip, id);
    return !t || !t.below_min_score || t.forced;
  }).length;
}
/** « Ne plus jamais flouter cet endroit » n'a de sens que si le logiciel s'y trompe plusieurs fois. */
const neverOffered = computed(() => !!removed.value && (removed.value.similar.length > 0 || removedCount.value > 1));
function armRemoved(): void {
  window.clearTimeout(removedTimer);
  if (state.lastRemoved && !removedHeld) removedTimer = window.setTimeout(() => (state.lastRemoved = null), REMOVED_MS);
}
function holdRemoved(on: boolean): void {
  removedHeld = on;
  armRemoved();
}
watch(() => state.lastRemoved, (last) => {
  if (!last) removedHeld = false;
  armRemoved();
});
// Un flou affiché peut réunir plusieurs flous qui se touchent : à l'écran, une seule tache. Le
// lecteur les retire tous d'un clic, en une seule demande (une seule action à annuler).
/** « Ne plus jamais flouter cet endroit » : c'est dit, avec ce que cela implique et comment revenir en arrière. */
async function never(): Promise<void> {
  await neverBlurHere();
  if (state.lastRemoved || state.toastKind !== "info") return; // refusé : le message d'erreur est affiché
  notify("Cet endroit ne sera plus flouté. Attention : un visage ou une plaque qui s'y tiendrait ne serait pas flouté non plus. Pour revenir en arrière : « Annuler la dernière action », en haut.", "info", true);
}
// Le lecteur refuse de retirer d'un clic un flou venu de l'utilisateur, et le dit avec les mots
// du mode avancé (« la liste des flous ») : ici, la même chose avec ceux de l'assistant.
watch(() => state.toast, () => {
  const own = state.toastCode === "own_blur"; // reconnu à sa nature, pas à son texte
  if (alive && vphase.value === "hand" && own) return notify("Ce flou vient de vous : un clic ne le retire pas. Pour le retirer, servez-vous de la liste « Vos flous ».");
  if (alive && own) notify("Ce flou vient de vous : un clic ne le retire pas. Pour le supprimer, passez en mode avancé.");
});

// --- Après la relecture : les endroits signalés, puis les alertes ---------------------------
// Les deux passent par la file commune de la vérification (une question, le passage en boucle).
/** Flou ajouté sur l'endroit signalé affiché : le bouton principal devient « C'est réglé ». */
const added = ref<{ entry: string; clip: string; id: number } | null>(null);
const addedHere = computed(() => !!added.value && added.value.entry === review.current && !!trackById(added.value.clip, added.value.id));
/** Suite de la relecture : les signalements un par un, sinon les alertes, sinon l'enregistrement. */
function afterSweep(): void {
  stopSweep();
  if (review.mode !== "home") leave();
  if (remaining.value.marks) void beginQueue("marks");
  else afterMarks();
}
function afterMarks(): void {
  if (remaining.value.risks) void beginQueue("risks");
  else afterRisks();
}
// Puis, une fois par projet et par séance, les objets vus mais non floutés les plus plausibles
// (fiche I5) : « Flouter » ou « Ce n'est rien ». Ensuite, l'enregistrement.
const doubtsShown = ref(""); // projet dont la liste a déjà été proposée sur le chemin principal
function afterRisks(): void {
  if (plausibleItems.value.length && doubtsShown.value !== p.value?.path) return showDoubts();
  show("export");
}
function showDoubts(): void {
  stopSweep();
  if (review.mode !== "home") leave();
  state.loopRange = null;
  doubtsShown.value = p.value?.path ?? "";
  vphase.value = "doubts";
}
async function beginQueue(scope: "marks" | "risks"): Promise<void> {
  stopSweep();
  if (review.mode !== "home") leave();
  state.loopRange = null;
  vphase.value = scope;
  added.value = null;
  await nextTick(); // le lecteur doit être à l'écran avant de lancer la boucle
  if (!alive || wiz.screen !== "verify" || vphase.value !== scope) return;
  startQueue(scope === "marks" ? "marks" : "doubt");
}
// Après une correction, l'élément affiché peut avoir disparu (une alerte réglée par un nouveau
// suivi, par exemple). L'endroit corrigé tourne alors en boucle, le temps de voir le résultat
// (« Cet endroit a changé »), puis « Continuer » passe à l'élément le plus proche, ou à la suite.
watch(() => [inQueue.value, review.mode, review.current, review.sub, busy.value, !!currentEntry.value], () => {
  if (wiz.screen !== "verify" || !inQueue.value || review.mode !== "queue" || review.sub !== "ask" || busy.value) return;
  if (currentEntry.value || state.loopRange) return;
  const last = review.last;
  if (!last) return settle();
  state.loopRange = { from: Math.max(0, last.at - 0.5), to: Math.min(duration.value, last.end + 0.5) };
  seekTime(state.loopRange.from);
  void player.play();
});
function settle(): void {
  state.loopRange = null;
  relocate(); // s'il ne reste rien, la file est finie
  if (review.mode === "queue" && currentEntry.value) replay();
}
// la file est épuisée : après les signalements, les alertes ; après les alertes, l'enregistrement
watch(() => review.mode, (mode) => {
  if (wiz.screen !== "verify" || mode !== "end") return;
  const phase = vphase.value;
  leave();
  if (phase === "marks") afterMarks();
  else if (phase === "risks") afterRisks(); // hors de la file (réponse tardive du moteur) : aucune étape n'est sautée
});

// --- Se déplacer dans le passage affiché (endroit signalé, alerte) ---------------------------
const navSpan = computed(() => (wiz.screen === "verify" && inQueue.value && review.mode === "queue" ? loop.value : null));
function scrubPassage(value: number): void {
  player.pause();
  seekTime(value);
}
/** Image précédente ou suivante, sans sortir du passage. */
function stepFrame(frames: number): void {
  const span = navSpan.value;
  const s = current.value;
  if (!span || !s) return;
  player.pause();
  seekTime(Math.min(span.to - 0.5 / s.fps, Math.max(span.from, time.value + frames / s.fps)));
}

// « Il manque un flou » : ce qu'on entoure est suivi par le flou, dans le passage du montage affiché.
const following = ref(false);
function missing(): void {
  player.pause();
  review.sub = "missing";
  state.tool = "dash"; // le tracé revient par `pendingDash` : le flou suit, au lieu de rester immobile
}
async function follow(drawn: { clip: string; time: number; box: number[] }): Promise<void> {
  state.pendingDash = null;
  const s = current.value;
  if (!s || s.clip.id !== drawn.clip) return resume();
  const shown = review.current;
  following.value = true;
  const done = await runJob("follow", () => followBlur(drawn.clip, drawn.time, drawn.box, s.inFrame / s.fps, s.outFrame / s.fps));
  following.value = false;
  if (!alive || wiz.screen !== "verify" || !inQueue.value) return;
  if (done?.state === "done") {
    const made = done.created === null ? undefined : trackById(drawn.clip, done.created);
    const during = made ? ` pendant ${human(made.end - made.start + 1 / s.fps)}` : "";
    if (made) added.value = { entry: shown, clip: drawn.clip, id: made.id };
    notify(`Flou ajouté : il suit ce que vous avez entouré${during}. Regardez la vidéo : s'il ne couvre pas tout, ajoutez-en un autre.`);
  } else if (done?.state === "error") notify(`Le flou n'a pas pu être ajouté : ${done.message}`, "error");
  resume();
}
function toggle(): void {
  if (state.playing) player.pause();
  else void player.play();
}

// --- 6. Enregistrer ----------------------------------------------------------------------
const EXTRACT_S = 10; // durée de l'extrait d'essai
const presetQuality: Record<ExportPreset, number> = { source: 80, youtube: 90, social: 75, leger: 60 }; // qualité de chaque format, comme dans le moteur
// `proposed` : nom donné par le moteur ; tant que l'utilisateur ne l'a pas changé, il suit le nom libre
const form = reactive({ output: "", quality: 80, proposed: "", keepDate: false });
/** Le fichier à créer existe déjà : le moteur a refusé de le remplacer sans confirmation. */
const clash = ref<OutputExists | null>(null);
watch(() => form.output, () => (clash.value = null));
const options = ref(false);
const confirmed = ref(false);
const revealError = ref("");
const stopped = ref(false);
const extracting = ref(false); // le traitement en cours (ou le dernier) est l'extrait d'essai
function initExport(): void {
  const base = (p.value?.name ?? "video").replace(/\.(flouto|motoblur)\.json$/, "").replace(/\.json$/, "");
  // nom proposé d'emblée : un nom libre, donné par le moteur (`trajet_floute.mp4`, sinon `trajet_floute_2.mp4`…)
  const free = p.value?.default_output || `${base}_floute.mp4`;
  if (!form.output || wiz.exportFor !== p.value?.path) {
    form.output = free;
    form.quality = presetQuality[wiz.format];
    form.keepDate = false;
  } else if (form.output === form.proposed) form.output = free; // pas changé à la main : il reste libre
  form.proposed = free;
  clash.value = null;
  clearRefusal();
  wiz.exportFor = p.value?.path ?? "";
  confirmed.value = false;
  stopped.value = false;
}
const blurred = computed(() => {
  const words: string[] = kinds.value.map((k) => (k === "face" ? "les visages" : "les plaques"));
  words.push(...new Set(objects.value.map((o) => `« ${capital(o.name)} »`)));
  const manual = Object.values(p.value?.tracks ?? {}).reduce((n, l) => n + l.filter((t) => t.kind === "manual" && !t.disabled).length, 0);
  if (manual) words.push(plural(manual, "flou ajouté à la main", "flous ajoutés à la main"));
  return list(words) || "rien";
});
/** Rien n'est flouté automatiquement : seul ce que l'utilisateur a entouré ou désigné l'est. */
const allByHand = computed(() => hand.value && !kinds.value.length);
const exportView = computed(() => {
  const j = job.value;
  if (j?.kind === "render" && j.state === "running") return "running";
  if (j?.kind === "render" && j.state === "error" && wiz.launchedExport) return "error";
  return "form";
});
const formatText = computed(() => nb(exportPresets.find((f) => f.id === wiz.format)?.text ?? ""));
function pickFormat(id: ExportPreset): void {
  wiz.format = id;
  form.quality = presetQuality[id];
}
function renderOptions(): Partial<RenderOptions> {
  // « Comme l'original » et « YouTube » gardent le format de la vidéo ; les deux autres laissent le moteur choisir
  const sameAsSource = wiz.format === "source" || wiz.format === "youtube";
  return { preset: wiz.format, quality: form.quality, ...(sameAsSource ? { codec: "source" } : {}), encoder: "auto", debug: false, keep_date: form.keepDate, check: true, report: true }; // contrôle et compte rendu : toujours
}
/** Réglages qui changent le plan de l'export (le plan est redemandé quand ils changent). */
const planOptions = computed(() => ({ output: form.output.trim(), preset: wiz.format, quality: form.quality, ...(wiz.format === "source" || wiz.format === "youtube" ? { codec: "source" } : {}) }));
const exportReady = computed(() => !!p.value && !p.value.problem && !needsAnalysis.value && form.output.trim() !== "");
/** Endroits signalés pas encore réglés et alertes pas encore regardées : là, quelque chose peut rester lisible. */
const leftCount = computed(() => remaining.value.marks + remaining.value.risks);
const leftText = computed(() => {
  const { marks, risks } = remaining.value;
  const parts: string[] = [];
  if (marks) parts.push(`Vous avez signalé ${plural(marks, "endroit", "endroits")} sans ${marks > 1 ? "les" : "le"} régler.`);
  if (risks) parts.push(`Le logiciel a peut-être laissé quelque chose visible à ${plural(risks, "endroit", "endroits")}.`);
  return parts.join(" ");
});
/** Vérification incomplète : relecture non faite, endroits signalés ou alertes en attente. Comme
 *  en mode avancé, il faut alors cocher « Je crée la vidéo quand même ». */
const unchecked = computed(() => !remaining.value.swept || leftCount.value > 0);
const canExport = computed(() => exportReady.value && (!unchecked.value || confirmed.value));
/** L'extrait n'a de sens que si la vidéo est nettement plus longue que lui. */
const canExtract = computed(() => exportReady.value && duration.value >= EXTRACT_S * 2);
function exportVideo(overwrite = false): void {
  if (!canExport.value) return;
  wiz.launchedExport = true;
  wiz.unchecked = remainingList(); // rappelé sur l'écran final
  stopped.value = false;
  extracting.value = false;
  void render({ output: form.output.trim(), ...renderOptions(), ...(overwrite ? { overwrite: true } : {}) }).then((exists) => (clash.value = exists));
}
/** Autre issue au fichier qui existe déjà : créer la vidéo sous le nom libre proposé par le moteur. */
function useFree(): void {
  if (!clash.value?.suggested) return;
  form.output = clash.value.suggested;
  exportVideo();
}
/** Dix secondes prises au milieu de la vidéo : le résultat réel, sans attendre toute la création. */
function exportExtract(): void {
  if (!canExtract.value) return;
  wiz.launchedExport = true;
  stopped.value = false;
  extracting.value = true;
  wiz.extract = "";
  void renderExtract(form.output.trim(), duration.value / 2, EXTRACT_S, renderOptions());
}
/** « La regarder » : directement la relecture, là où elle s'était arrêtée. */
function watchAll(): void {
  show("verify");
  if (hand.value) {
    // « Posez vos flous » : la lecture reprend là où elle s'était arrêtée (depuis le début si elle était finie)
    if (!canResume.value) seekTime(0);
    void nextTick(() => void (alive && watching() && player.play()));
    return;
  }
  void beginSweep(canResume.value ? "resume" : "start");
}
/** « Regarder ces endroits » : les endroits signalés, puis les alertes. */
function seeLeft(): void {
  show("verify");
  if (remaining.value.marks) void beginQueue("marks");
  else if (remaining.value.risks) void beginQueue("risks");
}
async function reveal(path: string = wiz.output): Promise<void> {
  revealError.value = "";
  try {
    await call("POST", "/api/reveal", { path });
  } catch (error) {
    revealError.value = (error as Error).message;
  }
}
/** Le contrôle de la vidéo créée y a trouvé un visage ou une plaque nets. */
const foundInExport = computed(() => wiz.exported?.check?.code === "check_found" && wiz.exported.check.found.length > 0);
/** « Voir ces instants » : la relecture, en pause à cet instant de la vidéo (le flou en trop se
 *  retire d'un clic, « Il manque un flou ici » signale ce qui reste lisible) ; en « Posez vos
 *  flous », la vidéo à cet instant. Les instants restent listés à côté (`FoundBar`). */
async function seeFound(at: number): Promise<void> {
  if (wiz.screen !== "verify") show("verify");
  if (vphase.value === "hand") {
    player.pause();
    seekTime(at);
    return;
  }
  if (review.mode !== "home") leave();
  vphase.value = "sweep";
  setFast(false);
  state.lastRemoved = null;
  state.clickRemoves = true;
  await nextTick(); // le lecteur doit être à l'écran
  if (!alive || wiz.screen !== "verify" || vphase.value !== "sweep") return;
  startSweep(false, false);
  seekTime(at);
}
function another(): void {
  show("video");
  picker.value = true;
}

// Fin de l'assistant : retenir ces réglages pour les prochaines vidéos (profil « ma moto »).
const savingProfile = ref(false);
const profileKept = computed(() => !!p.value && wiz.profileSaved === p.value.path);
async function keepProfile(): Promise<void> {
  if (!p.value || savingProfile.value) return;
  savingProfile.value = true;
  const before = profile.value?.saved_at;
  const path = p.value.path;
  await saveProfile(); // affiche lui-même la confirmation, ou l'erreur
  if (profile.value && (profile.value.saved_at !== before || before === undefined)) wiz.profileSaved = path;
  savingProfile.value = false;
}

// Fin de l'assistant : « régler d'après mes corrections ». Les flous retirés pendant la relecture
// sont des erreurs du logiciel ; s'il existe des réglages qui n'en produiraient plus une partie
// sans perdre un seul flou gardé, une phrase le propose. Sinon, rien ne s'affiche.
const tune = ref<Tune | null>(null);
const tuned = ref(""); // projet dont les réglages viennent d'être améliorés
const tuning = ref(false);
async function offerTune(): Promise<void> {
  const path = p.value?.path ?? "";
  tune.value = null;
  if (!path || tuned.value === path) return;
  const found = await tuneSuggestion();
  if (alive && wiz.screen === "done" && p.value?.path === path && found?.usable) tune.value = found;
}
async function improve(): Promise<void> {
  const found = tune.value;
  if (!found || !p.value || busy.value || tuning.value) return;
  tuning.value = true;
  const path = p.value.path;
  const done = await applyTune(found);
  tuning.value = false;
  if (!done) return; // refusé : le message est affiché
  tune.value = null;
  tuned.value = path;
  if (wiz.profileSaved === path) wiz.profileSaved = ""; // les réglages enregistrés avant ne sont plus à jour
}
// « Annuler la dernière action » défait l'amélioration : la proposition revient
watch(() => state.data, (data) => {
  if (data.undone && wiz.screen === "done" && tuned.value) {
    tuned.value = "";
    void offerTune();
  }
});

// --- Fin des traitements ---------------------------------------------------------------
watch(() => job.value?.state, (now, before) => {
  const j = job.value;
  if (!j || before !== "running" || now === "running") return;
  if (j.kind === "analyze" && wiz.screen === "analyse" && now === "done" && !needsAnalysis.value) {
    finished.value = true; // résultat montré un instant, puis la vérification
    window.clearTimeout(advanceTimer);
    // un peu plus longtemps quand il y a un bilan à lire (l'écran suivant le redonne)
    advanceTimer = window.setTimeout(() => wiz.screen === "analyse" && show("verify"), tally.value.total ? 4200 : 2600);
  } else if (j.kind === "render" && wiz.screen === "export") {
    const path = now === "done" && j.result === "video" ? j.output : "";
    const extract = now === "done" && j.result === "extract" ? j.output : "";
    if (path) {
      wiz.output = path;
      wiz.exported = j.export ?? null; // contrôle de la vidéo créée, compte rendu
      show("done");
    } else if (extract) wiz.extract = extract;
    else if (now === "cancelled") stopped.value = true;
  } else if (j.kind === "dash" && wiz.screen === "object" && osub.value === "tracking") {
    if (now === "done") {
      // le suivi s'arrête à la première coupure ou perte : le moteur le dit, on le montre tel quel
      trackNote.value = j.result === "lost" ? nb(j.message) : "";
      playResult();
    }
    else if (now === "error") {
      trackError.value = j.message;
      osub.value = "failed";
    } else startDraw();
  }
});

// --- Clavier : Entrée = bouton principal, Échap = retour, S = signaler ----------------------
const root = ref<HTMLDivElement>();
const progress = ref<InstanceType<typeof WizProgress>>();
function onKey(event: KeyboardEvent): void {
  if (picker.value || storageOpen.value || helpOpen.value || batch.open) return; // le sélecteur de fichiers et les dialogues ont leurs propres touches
  if (playback.open) {
    // réglages de lecture ouverts : le clavier leur appartient ; Échap les ferme, sans changer d'écran
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      playback.open = false;
    }
    return;
  }
  if (dropAsk.value) {
    if (event.key !== "Escape" && event.key !== "Enter") return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Enter") confirmDrop();
    else dropAsk.value = "";
    return;
  }
  if (dialogOpen()) return; // un dialogue est ouvert (détail du récapitulatif, vidéo introuvable…) : le clavier lui appartient
  const target = event.target as HTMLElement;
  const tag = target.tagName;
  const typing = tag === "TEXTAREA" || tag === "SELECT" || (tag === "INPUT" && (target as HTMLInputElement).type === "text");
  if (event.key === "Escape") {
    if (progress.value?.asking) {
      progress.value.asking = false;
      event.stopPropagation();
      return;
    }
    if (following.value) {
      event.stopPropagation(); // le suivi du flou ajouté va à son terme (ou s'arrête par « Annuler »)
      return;
    }
    if (wiz.screen === "verify" && review.sub !== "ask") return; // le lecteur abandonne la correction en cours
    event.stopPropagation();
    event.preventDefault();
    back();
  } else if (event.key === "Enter") {
    if (tag === "BUTTON" || tag === "A" || tag === "TEXTAREA" || tag === "SELECT") return; // le bouton qui a le focus agit lui-même
    const main = root.value?.querySelector<HTMLButtonElement>("[data-primary]:not(:disabled)");
    if (!main) return;
    event.preventDefault();
    event.stopPropagation();
    main.click();
  } else if ((event.key === "s" || event.key === "S") && !typing && review.mode === "sweep" && !sweepEnded.value && !event.ctrlKey && !event.metaKey) {
    void addMark(); // « Il manque un flou ici » : la lecture continue
  } else if ((event.key === "ArrowLeft" || event.key === "ArrowRight") && tag !== "INPUT" && tag !== "SELECT" && tag !== "TEXTAREA" && navSpan.value && !event.ctrlKey && !event.metaKey && !event.altKey) {
    // dans le passage vérifié : image par image (Maj : une seconde), sans en sortir ; le lecteur ne s'en occupe pas
    event.preventDefault();
    event.stopPropagation();
    const fps = current.value?.fps ?? 30;
    stepFrame((event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? Math.round(fps) : 1));
  }
}
// Après un clic à la souris, le bouton ne garde pas le focus : Entrée déclenche toujours le bouton
// principal de l'écran affiché, pas le dernier bouton cliqué. Au clavier, le focus reste où il est.
function releaseFocus(event: MouseEvent): void {
  if (event.detail > 0 && document.activeElement instanceof HTMLButtonElement) document.activeElement.blur();
}

const withVideo = computed(() => {
  if (!p.value || !previewReady.value || batchRunning.value) return false;
  if (wiz.screen === "object") return true;
  if (wiz.screen === "trim") return !advancedMontage.value;
  return wiz.screen === "verify" && (vphase.value === "sweep" || vphase.value === "hand" || inQueue.value);
});
/** La planche des flous occupe toute la largeur. */
const sheetShown = computed(() => state.loaded && !batchRunning.value && !!p.value && !lost.value.length && previewReady.value && wiz.screen === "verify" && vphase.value === "sheet");

// --- Mise en page des écrans avec la vidéo -------------------------------------------------
// La vidéo prend toute la hauteur disponible (vidéo verticale comprise), ses commandes juste
// dessous, les questions à côté ; l'ensemble est centré. Recalculé au redimensionnement seulement.
const MIN_STAGE = 440; // largeur minimale sous la vidéo : les commandes y tiennent sur deux lignes
const STAGE_GAP = 12; // espace entre la vidéo et ses commandes (.wiz-stage)
const mainEl = ref<HTMLElement>();
const underEl = ref<HTMLElement>();
const panelEl = ref<HTMLElement>();
const fitBox = ref<{ stage: number; height: number } | null>(null);
function layout(): void {
  const main = mainEl.value;
  const under = underEl.value;
  const panel = panelEl.value;
  const clip = current.value?.clip ?? trimClip.value;
  if (!withVideo.value || !main || !under || !panel || !clip?.width || !clip.height) {
    fitBox.value = null;
    return;
  }
  const css = getComputedStyle(main);
  const width = main.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight) - panel.offsetWidth - (parseFloat(css.columnGap) || 0);
  const height = main.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom) - under.offsetHeight - STAGE_GAP;
  if (width <= 0 || height <= 0) return;
  const ratio = clip.width / clip.height;
  const video = Math.max(1, Math.min(width, height * ratio)); // largeur de l'image
  const next = { stage: Math.floor(Math.min(width, Math.max(video, MIN_STAGE))), height: Math.floor(video / ratio) };
  const was = fitBox.value;
  if (!was || Math.abs(was.stage - next.stage) > 1 || Math.abs(was.height - next.height) > 1) fitBox.value = next;
}
const stageStyle = computed(() => (fitBox.value ? { flex: "none", width: `${fitBox.value.stage}px` } : undefined));
const playerStyle = computed(() => (fitBox.value ? { flex: "none", height: `${fitBox.value.height}px` } : undefined));
const resizer = new ResizeObserver(() => layout());
watch([mainEl, underEl, panelEl], (now, before) => {
  for (const el of before ?? []) if (el) resizer.unobserve(el);
  for (const el of now) if (el) resizer.observe(el);
  void nextTick(layout);
});
watch([withVideo, () => current.value?.clip.width, () => current.value?.clip.height, () => wiz.screen, vphase], () => void nextTick(layout));
const savedPreview = state.preview;
watch([() => p.value?.path, previewReady], sync);
onMounted(() => {
  window.addEventListener("keydown", onKey, true);
  drop.target = dropped;
  sync();
});
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey, true);
  resizer.disconnect();
  quit();
  alive = false;
  reading.hand = false;
  drop.target = null;
  state.preview = savedPreview === "blur" ? "boxes" : savedPreview;
});
</script>

<template>
  <!-- data-phase : où en est l'étape Vérification, lisible par les essais automatiques -->
  <div ref="root" class="wiz" :data-phase="wiz.screen === 'verify' ? vphase : undefined" :data-hand="wiz.screen === 'verify' && vphase === 'hand' ? hstep : undefined" @click="releaseFocus">
    <header class="wiz-top">
      <span class="brand"><Logo /><strong>Flouto</strong></span>
      <ol class="wsteps" aria-label="Étapes">
        <li
          v-for="(label, i) in steps" :key="label" class="wstep" :class="{ current: step === i + 1, done: step > i + 1 && !skipped(i + 1), skipped: skipped(i + 1) }"
          :aria-current="step === i + 1 ? 'step' : undefined" :data-step-skipped="skipped(i + 1) || undefined"
          :title="skipped(i + 1) ? `${label} : étape passée, la vérification n'est pas complète` : undefined"
        >
          <span class="step-num"><Icon v-if="skipped(i + 1)" name="alert" :size="12" /><Icon v-else-if="step > i + 1" name="check" :size="12" /><template v-else>{{ i + 1 }}</template></span>
          <span class="wstep-label">{{ label }}<small v-if="skipped(i + 1)"> · passée</small></span>
        </li>
      </ol>
      <button
        v-if="p?.history.undo" class="mode-switch wiz-undo" data-undo :disabled="busy" :title="`Annuler : ${p.history.undo}`"
        :aria-label="`Annuler la dernière action : ${p.history.undo}`" @click="undo()"
      >
        <svg class="icon" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M6 3.25 2.75 6.5 6 9.75M3 6.5h6.25a3.5 3.5 0 0 1 0 7H7" /></svg>
        <span class="wiz-undo-label">Annuler la dernière action</span>
      </button>
      <button class="mode-switch" data-help title="Aide : diagnostic, utilisation hors ligne, à propos" aria-label="Aide : diagnostic, utilisation hors ligne, à propos" @click="helpOpen = true"><Icon name="info" /></button>
      <button class="mode-switch" title="Tous les outils : timeline, plusieurs vidéos, réglages. Le projet ouvert est conservé." @click="toAdvanced"><Icon name="sliders" />Passer en mode avancé</button>
    </header>

    <Transition name="toast">
      <div v-if="state.toast" class="toast wiz-toast" :class="state.toastKind" :role="state.toastKind === 'error' ? 'alert' : 'status'" title="Cliquer pour fermer" @click="state.toast = ''">
        <Icon :name="state.toastKind === 'error' ? 'alert' : 'info'" />
        <span class="toast-text">{{ state.toast }}</span>
        <button class="icon-btn bare" aria-label="Fermer le message"><Icon name="close" :size="14" /></button>
      </div>
    </Transition>

    <main ref="mainEl" class="wiz-main" :class="{ 'with-video': withVideo }">
      <button v-if="canBack && !withVideo" class="wiz-back quiet" data-back title="Revenir à l'écran précédent (Échap)" @click="back"><Icon name="arrowLeft" />Retour</button>

      <!-- Vidéo et commandes : seulement sur les écrans qui en ont besoin -->
      <div v-if="withVideo" class="wiz-stage" :style="stageStyle">
        <Player simple :style="playerStyle" />
        <div ref="underEl" class="wiz-under">
          <template v-if="wiz.screen === 'trim' && trimClip">
            <TrimBar
              v-model:start="trim.a" v-model:end="trim.b" :total="trimClip.duration" :step="1 / fpsOf(trimClip)"
:start-text="human(trim.a)" :end-text="human(trim.b)"
              @preview="previewTrim" @commit="saveTrim"
            >
              <button class="wiz-play" @click="playExtract"><Icon :name="state.playing ? 'pause' : 'play'" />{{ state.playing ? "Pause" : "Lire l'extrait" }}</button>
            </TrimBar>
          </template>
          <template v-else-if="wiz.screen === 'object' && osub === 'draw'">
            <label class="wiz-seek">
              <span>Déplacez ce curseur jusqu'à un moment où l'objet se voit bien</span>
              <WizTime kind="slider" @seek="scrub" />
            </label>
          </template>
          <template v-else-if="wiz.screen === 'object' && osub === 'result'">
            <div class="wiz-controls">
              <button class="wiz-play" @click="toggle"><Icon :name="state.playing ? 'pause' : 'play'" />{{ state.playing ? "Pause" : "Lecture" }}</button>
              <WizTime kind="slider" @seek="scrub" />
            </div>
          </template>
          <template v-else-if="wiz.screen === 'verify' && vphase === 'hand'">
            <!-- « Posez vos flous » : lecture libre ; pendant le tracé, le curseur ; pendant le réglage, la barre du flou -->
            <div v-if="hstep === 'watch'" class="wiz-controls">
              <button class="wiz-play" data-hand-play @click="toggle"><Icon :name="state.playing ? 'pause' : 'play'" />{{ state.playing ? "Pause" : "Lecture" }}</button>
              <button class="wiz-rewind" data-rewind title="Revenir 5 secondes en arrière" aria-label="Revenir 5 s en arrière" @click="rewind"><Icon name="stepBack" />5 s</button>
              <WizTime kind="slider" @seek="seekTime" />
              <span class="wiz-speed" role="group" aria-label="Vitesse de lecture">
                <span class="dim">Vitesse</span>
                <span class="joined">
                  <button :class="{ on: review.speed === 1 }" :aria-pressed="review.speed === 1" data-speed="1" @click="review.speed = 1">Normale</button>
                  <button :class="{ on: review.speed === 2 }" :aria-pressed="review.speed === 2" data-speed="2" title="Deux fois plus vite" @click="review.speed = 2">2×</button>
                </span>
              </span>
            </div>
            <label v-else-if="hstep === 'draw'" class="wiz-seek">
              <span>Pas la bonne image&nbsp;? Déplacez ce curseur.</span>
              <WizTime kind="slider" @seek="scrub" />
            </label>
            <template v-else-if="hstep === 'adjust' && editTrack && editing">
              <TrimBar
                v-model:start="span.a" v-model:end="span.b" :origin="span.from" :total="Math.max(span.to - span.from, 1e-3)" :min="span.min" :max="span.max"
                :step="1 / fpsOf(clips.find((c) => c.id === editing!.clip) ?? clips[0])" :start-text="spanClock(span.a)" :end-text="spanClock(span.b)"
                start-label="Début du flou" end-label="Fin du flou" data-hand-span
                @preview="previewSpan" @commit="saveSpan"
              >
                <button class="wiz-play" data-hand-loop @click="toggleLoop"><Icon :name="state.playing ? 'pause' : 'play'" />{{ state.playing ? "Pause" : "Voir le flou" }}</button>
              </TrimBar>
              <p v-if="spanWindow" class="wiz-hint wiz-span-window">{{ spanWindow }}</p>
            </template>
            <div v-else class="wiz-controls"></div>
          </template>
          <template v-else-if="wiz.screen === 'verify' && vphase === 'sweep'">
            <!-- relecture : lecture, retour de 5 s, avancement, vitesse (2× par défaut) -->
            <div class="wiz-controls">
              <button class="wiz-play" @click="toggle"><Icon :name="state.playing ? 'pause' : 'play'" />{{ state.playing ? "Pause" : "Lecture" }}</button>
              <button class="wiz-rewind" data-rewind title="Revenir 5 secondes en arrière" aria-label="Revenir 5 s en arrière" @click="rewind"><Icon name="stepBack" />5 s</button>
              <WizTime kind="bar" />
              <span class="wiz-speed" role="group" aria-label="Vitesse de lecture">
                <span class="dim">Vitesse</span>
                <span class="joined">
                  <button :class="{ on: !fast }" :aria-pressed="!fast" data-speed="1" @click="setFast(false)">Normale</button>
                  <button :class="{ on: fast }" :aria-pressed="fast" data-speed="2" title="Deux fois plus vite, pour tout regarder sans y passer trop de temps" @click="setFast(true)">2×</button>
                </span>
              </span>
            </div>
          </template>
          <template v-else-if="wiz.screen === 'verify'">
            <!-- endroit signalé, alerte : se déplacer dans le passage ; discret, ce n'est pas l'action principale -->
            <div class="wiz-controls wiz-nav">
              <WizSpan v-if="navSpan" :from="navSpan.from" :to="navSpan.to" @seek="scrubPassage" />
              <span v-else class="spacer"></span>
              <span class="wiz-speed" role="group" aria-label="Vitesse de lecture">
                <span class="dim">Vitesse</span>
                <span class="joined">
                  <button :class="{ on: review.speed === 1 }" :aria-pressed="review.speed === 1" @click="review.speed = 1">Normal</button>
                  <button :class="{ on: review.speed !== 1 }" :aria-pressed="review.speed !== 1" @click="review.speed = 0.5">Ralenti</button>
                </span>
              </span>
            </div>
            <div class="wiz-controls">
              <button class="wiz-play" @click="toggle"><Icon :name="state.playing ? 'pause' : 'play'" />{{ state.playing ? "Pause" : "Lecture" }}</button>
              <span class="joined wiz-frames" role="group" aria-label="Image par image">
                <button class="icon-btn" data-frame="-1" title="Image précédente (touche ←)" aria-label="Image précédente" :disabled="!navSpan" @click="stepFrame(-1)"><Icon name="stepBack" /></button>
                <button class="icon-btn" data-frame="1" title="Image suivante (touche →)" aria-label="Image suivante" :disabled="!navSpan" @click="stepFrame(1)"><Icon name="stepForward" /></button>
              </span>
              <button data-replay @click="replay"><Icon name="refresh" />Revoir depuis le début</button>
            </div>
          </template>
        </div>
      </div>

      <section ref="panelEl" class="wiz-panel" :class="[`s-${wiz.screen}`, { sheet: sheetShown }]">
        <!-- à côté de la vidéo, « Retour » est en tête des questions : aucune bande vide au-dessus de l'image -->
        <button v-if="canBack && withVideo" class="wiz-back quiet in-panel" data-back title="Revenir à l'écran précédent (Échap)" @click="back"><Icon name="arrowLeft" />Retour</button>
        <!-- avis du moteur sur le projet (vidéo redressée, projet retrouvé ou rangé ailleurs) : à lire une fois -->
        <NoticeList v-if="state.loaded && p" simple />
        <!-- 1. Vidéo -->
        <template v-if="!state.loaded">
          <span class="spinner large"></span>
          <p class="wiz-lead">Démarrage…</p>
        </template>
        <!-- Plusieurs vidéos sont en cours d'analyse : le logiciel est occupé, rien d'autre n'est possible -->
        <template v-else-if="batchRunning">
          <h1>Vos vidéos sont en cours d'analyse…</h1>
          <p class="wiz-lead" data-batch-item><strong>{{ batchItemText }}</strong></p>
          <div class="wiz-progress" role="status" aria-live="off">
            <p class="wiz-percent mono">{{ batchPercent }}<small> %</small></p>
            <span class="bar tall"><span :style="{ transform: `scaleX(${batchPercent / 100})` }"></span></span>
            <p class="wiz-phase">Vous pouvez laisser l'ordinateur travailler. Ne fermez pas le logiciel.</p>
          </div>
          <div class="wiz-actions">
            <button class="primary big" data-primary data-batch-show @click="openBatch()"><Icon name="layers" :size="18" />Afficher la file</button>
            <button class="big" data-batch-stop @click="openBatch(true)">Arrêter…</button>
          </div>
        </template>
        <template v-else-if="p && lost.length">
          <MissingVideo :clips="lost" simple @other="picker = true" />
        </template>
        <template v-else-if="p && !previewReady">
          <template v-if="previewFailed">
            <span class="wiz-icon warn"><Icon name="alert" :size="34" /></span>
            <h1>L'aperçu n'a pas pu être préparé</h1>
            <p class="wiz-error">{{ job?.message || "La préparation a été arrêtée." }}</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="retryPreview"><Icon name="refresh" :size="18" />Réessayer</button>
              <button class="big" @click="picker = true">Choisir une autre vidéo…</button>
            </div>
          </template>
          <template v-else>
            <h1>Préparation de l'aperçu…</h1>
            <p class="wiz-lead">Le logiciel prépare votre vidéo pour l'afficher sans saccade. C'est fait une seule fois par vidéo.</p>
            <WizProgress v-if="running === 'proxy'" phase="Votre vidéo d'origine n'est pas modifiée." />
            <span v-else class="spinner large"></span>
          </template>
        </template>
        <template v-else-if="wiz.screen === 'video'">
          <span class="wiz-icon"><Icon name="film" :size="34" /></span>
          <h1>Quelle vidéo voulez-vous flouter ?</h1>
          <template v-if="p && clips.length">
            <p class="wiz-lead">Vidéo choisie : <strong>{{ clips[0].name }}</strong> ({{ human(clips[0].duration) }}).</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="show(firstQuestion())">Continuer avec cette vidéo<Icon name="arrowRight" :size="18" /></button>
              <button class="big" @click="picker = true"><Icon name="folder" :size="18" />Choisir une autre vidéo…</button>
            </div>
          </template>
          <template v-else>
            <p class="wiz-lead">Choisissez-la sur cet ordinateur. Elle ne sera pas modifiée, et rien n'est envoyé sur Internet.</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="picker = true"><Icon name="folder" :size="18" />Choisir une vidéo…</button>
            </div>
          </template>
          <RecentList :exclude="p?.path" :disabled="busy" @open="picked" />
          <div class="wiz-links wiz-more">
            <button class="wiz-link" data-batch @click="openBatch()"><Icon name="layers" />Analyser plusieurs vidéos à la suite{{ batch.last ? "\u00a0: voir le résultat" : "" }}</button>
            <button class="wiz-link" data-storage @click="storageOpen = true"><Icon name="drive" />Libérer de la place</button>
          </div>
        </template>

        <!-- 1 bis. Réglages habituels -->
        <template v-else-if="wiz.screen === 'profile'">
          <template v-if="psub === 'running'">
            <h1>Je reprends vos réglages…</h1>
            <p class="wiz-lead">{{ profile?.objects.length ? "Le logiciel cherche vos objets dans cette vidéo, puis les suit." : "Un instant." }}</p>
            <WizProgress ref="progress" vague phase="Vous verrez le résultat juste après." confirm="Arrêter ? Vous choisirez vous-même ce qu'il faut flouter." keep-going="Continuer" />
          </template>
          <template v-else-if="psub === 'result'">
            <span class="wiz-icon" :class="profileError ? 'warn' : 'ok'"><Icon :name="profileError ? 'alert' : 'check'" :size="34" /></span>
            <h1>{{ profileError ? "Vos réglages n'ont pas pu être repris" : "Vos réglages sont repris" }}</h1>
            <p v-if="profileError" class="wiz-error">{{ profileError }}</p>
            <p v-else class="wiz-lead">Vous pourrez encore tout changer aux écrans suivants.</p>
            <ul v-if="profileNotes.length" class="wiz-list wiz-notes">
              <li v-for="n in profileNotes" :key="n.text" :class="{ warn: !n.ok }"><Icon :name="n.ok ? 'check' : 'alert'" /><span class="grow">{{ n.text }}</span></li>
            </ul>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="show('what')">Continuer<Icon name="arrowRight" :size="18" /></button>
            </div>
          </template>
          <template v-else>
            <span class="wiz-icon"><Icon name="gauge" :size="34" /></span>
            <h1>Reprendre vos réglages habituels ?</h1>
            <p v-if="profile" class="wiz-lead">Vous les avez enregistrés {{ dayText(profile.saved_at) }} : flouter <strong>{{ profileText || "vos objets" }}</strong>{{ profile.preset !== "normal" ? `, vidéo de type « ${presetInfo[profile.preset].label} »` : "" }}.</p>
            <p v-if="profile?.objects.length" class="wiz-lead">Le logiciel cherchera {{ profile.objects.length > 1 ? "ces objets" : "cet objet" }} dans cette vidéo et {{ profile.objects.length > 1 ? "les" : "le" }} suivra tant qu'il {{ profile.objects.length > 1 ? "les" : "le" }} voit.</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary :disabled="busy" @click="followProfile(applyProfile)"><Icon name="check" :size="18" />Oui, les reprendre</button>
              <button class="big" :disabled="busy" @click="skipProfile">Non merci</button>
            </div>
          </template>
        </template>

        <!-- 2. Que faut-il flouter ? -->
        <template v-else-if="wiz.screen === 'what'">
          <h1>Que faut-il flouter ?</h1>
          <p class="wiz-lead">Cochez tout ce qui doit être caché dans la vidéo.</p>
          <div class="wiz-cards">
            <label class="wiz-card" :class="{ on: choice.face }">
              <input v-model="choice.face" type="checkbox" />
              <span class="wiz-card-icon"><Icon name="face" :size="30" /></span>
              <span class="wiz-card-name">Les visages</span>
              <span class="wiz-card-text">Ceux des passants, trouvés automatiquement.</span>
            </label>
            <label class="wiz-card" :class="{ on: choice.plate }">
              <input v-model="choice.plate" type="checkbox" />
              <span class="wiz-card-icon"><Icon name="plate" :size="30" /></span>
              <span class="wiz-card-name">Les plaques d'immatriculation</span>
              <span class="wiz-card-text">Celles des véhicules, trouvées automatiquement.</span>
            </label>
            <label class="wiz-card" :class="{ on: choice.object }">
              <input v-model="choice.object" type="checkbox" />
              <span class="wiz-card-icon"><Icon name="target" :size="30" /></span>
              <span class="wiz-card-name">Un objet précis</span>
              <span class="wiz-card-text">Compteur, téléphone, GPS… Vous me le montrerez à l'écran suivant.</span>
            </label>
          </div>
          <!-- un choix à part : rien d'automatique, l'utilisateur entoure lui-même ce qu'il faut cacher -->
          <span class="wiz-or" aria-hidden="true">ou</span>
          <label class="wiz-own" :class="{ on: choice.hand }" data-hand-choice>
            <input v-model="choice.hand" type="checkbox" @change="pickHand" />
            <span class="wiz-card-icon"><Icon name="pen" :size="26" /></span>
            <span class="wiz-own-text">
              <span class="wiz-card-name">Je choisis moi-même</span>
              <span class="wiz-card-text">{{ choice.face || choice.plate ? "Vous entourez vous-même ce qu'il faut cacher, en plus de ce que le logiciel trouve." : "Rien n'est flouté automatiquement : vous entourez vous-même ce qu'il faut cacher." }}</span>
            </span>
          </label>
          <p class="wiz-note" :class="{ shown: !!whatNote }" role="status"><Icon name="info" />{{ whatNote || " " }}</p>
          <div class="wiz-actions">
            <button class="primary big" data-primary :disabled="!whatValid" @click="saveWhat">Continuer<Icon name="arrowRight" :size="18" /></button>
          </div>
        </template>

        <!-- 2 bis. Montrez-moi l'objet -->
        <template v-else-if="wiz.screen === 'object'">
          <template v-if="osub === 'draw'">
            <h1>Montrez-moi l'objet</h1>
            <ol class="wiz-how">
              <li>Avec le curseur sous la vidéo, choisissez un moment où l'objet se voit bien.</li>
              <li><strong>Entourez l'objet avec la souris</strong> : cliquez, glissez, relâchez.</li>
            </ol>
            <p class="wiz-wait"><Icon name="pen" :size="18" />En attente de votre tracé sur la vidéo…</p>
          </template>
          <template v-else-if="osub === 'name'">
            <h1>Quel est cet objet ?</h1>
            <div class="wiz-names">
              <button v-for="n in quickNames" :key="n" class="big" :class="{ on: !customName.trim() && objectName === n }" :aria-pressed="!customName.trim() && objectName === n" @click="objectName = n, customName = ''">{{ capital(n) }}</button>
              <input v-model="customName" type="text" maxlength="40" spellcheck="false" placeholder="Autre nom" aria-label="Nom de l'objet" />
            </div>
            <p v-if="replaces" class="wiz-note shown"><Icon name="info" />« {{ capital(chosenName) }} » existe déjà : son suivi sera corrigé sur ce plan seulement.</p>
            <h2>L'objet bouge-t-il dans l'image ?</h2>
            <div class="wiz-answers">
              <button class="big answer" :disabled="!chosenName" data-answer="track" @click="designate('track')"><span><strong>Oui</strong><small>Le logiciel le suit tant qu'il le voit. S'il le perd (changement de plan, objet caché), il vous demandera de le remontrer.</small></span></button>
              <button class="big answer" :disabled="!chosenName" data-answer="fixed" @click="designate('fixed')"><span><strong>Non, il reste au même endroit</strong><small>Par exemple si la caméra est fixée à la moto.</small></span></button>
            </div>
          </template>
          <template v-else-if="osub === 'tracking'">
            <h1>Je suis l'objet dans la vidéo…</h1>
            <p class="wiz-lead">« {{ capital(fresh?.name ?? "") }} » est recherché image par image.</p>
            <WizProgress phase="Vous verrez le résultat juste après." />
          </template>
          <template v-else-if="osub === 'failed'">
            <h1>Le suivi n'a pas fonctionné</h1>
            <p class="wiz-error">{{ trackError }}</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="startDraw"><Icon name="refresh" :size="18" />Recommencer</button>
            </div>
          </template>
          <template v-else>
            <template v-if="fresh">
              <h1>L'objet est-il bien caché ?</h1>
              <p class="wiz-lead">Regardez ces quelques secondes : « {{ capital(fresh.name) }} » doit rester flouté.</p>
              <p v-if="trackNote" class="wiz-note shown warn" data-track-note role="status"><Icon name="alert" /><span>{{ trackNote }}</span></p>
            </template>
            <template v-else>
              <h1>{{ objects.length > 1 ? "Vos objets à flouter" : "Votre objet à flouter" }}</h1>
              <p class="wiz-lead">Lancez la lecture pour voir le flou.</p>
            </template>
            <ul v-if="!fresh || objects.length > 1" class="wiz-list">
              <li v-for="o in objects" :key="o.clip + o.name">
                <Icon name="check" /><span class="grow">{{ capital(o.name) }}</span>
                <button v-if="!fresh" class="small quiet" :disabled="busy" :aria-label="`Retirer ${o.name}`" @click="removeObject(o)">Retirer</button>
              </li>
            </ul>
            <div class="wiz-actions column">
              <button class="primary big" data-primary :disabled="!objects.length" @click="show('trim')">{{ fresh ? "C'est bon" : "Continuer" }}<Icon name="arrowRight" :size="18" /></button>
              <button v-if="fresh" class="big" :disabled="busy" @click="redo"><Icon name="refresh" :size="18" />Recommencer</button>
              <button class="big" :disabled="busy" @click="startDraw"><Icon name="plus" :size="18" />Ajouter un autre objet</button>
            </div>
          </template>
        </template>

        <!-- 3. Couper -->
        <template v-else-if="wiz.screen === 'trim'">
          <template v-if="advancedMontage">
            <span class="wiz-icon"><Icon name="scissors" :size="34" /></span>
            <h1>Ce montage a été fait en mode avancé</h1>
            <p class="wiz-lead">{{ montageSummary }}</p>
            <p class="wiz-lead">Le mode simple ne sait couper que le début et la fin : il laisse ce montage tel quel.</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="show(afterTrim())">Continuer sans le modifier<Icon name="arrowRight" :size="18" /></button>
              <button class="big" @click="toAdvanced"><Icon name="sliders" :size="18" />Passer en mode avancé</button>
            </div>
          </template>
          <template v-else-if="trimClip">
            <h1>Voulez-vous couper le début ou la fin ?</h1>
            <p class="wiz-lead">Faites glisser les deux poignées orange sous la vidéo. Ce qui est grisé sera retiré.</p>
            <p class="wiz-kept">Vous gardez <strong>{{ human(trim.b - trim.a) }}</strong> sur {{ human(trimClip.duration) }}.</p>
            <div class="wiz-actions column">
              <button v-if="trimmed" class="primary big" data-primary :disabled="busy" @click="keepPart"><Icon name="scissors" :size="18" />Garder cette partie</button>
              <button class="big" :class="{ primary: !trimmed }" :data-primary="trimmed ? undefined : ''" :disabled="busy" @click="keepAll">Ne rien couper</button>
            </div>
          </template>
        </template>

        <!-- 4. Type de vidéo -->
        <template v-else-if="wiz.screen === 'type'">
          <h1>Comment est votre vidéo ?</h1>
          <p class="wiz-lead">Le logiciel règle sa recherche d'après ce choix. Dans le doute, gardez « Normal ».</p>
          <div class="wiz-cards" role="radiogroup" aria-label="Type de vidéo">
            <label v-for="id in presetIds" :key="id" class="wiz-card" :class="{ on: typeChoice === id }" :data-type="id">
              <input v-model="typeChoice" type="radio" name="wiz-type" :value="id" />
              <span class="wiz-card-icon"><Icon :name="presetIcons[id]" :size="30" /></span>
              <span class="wiz-card-name">{{ presetInfo[id].label }}</span>
              <span class="wiz-card-text">{{ nb(presetInfo[id].text) }}</span>
            </label>
          </div>
          <p class="wiz-note" :class="{ shown: !!typeNote }" role="status"><Icon name="info" />{{ typeNote || " " }}</p>
          <div class="wiz-actions">
            <button class="primary big" data-primary :disabled="busy" @click="saveType">Continuer<Icon name="arrowRight" :size="18" /></button>
          </div>
        </template>

        <!-- 4 bis. Analyse -->
        <template v-else-if="wiz.screen === 'analyse'">
          <template v-if="analyseView === 'running'">
            <h1>Analyse en cours…</h1>
            <p class="wiz-lead">Vous pouvez laisser l'ordinateur travailler. Ne fermez pas cette fenêtre.</p>
            <WizProgress ref="progress" :phase="looksFor ? `Recherche : ${looksFor}.` : 'Suivi de vos objets.'" confirm="Arrêter l'analyse ? Ce qui est déjà fait est conservé." keep-going="Continuer l'analyse" />
          </template>
          <template v-else-if="analyseView === 'done'">
            <span class="wiz-icon ok"><Icon name="check" :size="34" /></span>
            <h1>{{ finished ? "Analyse terminée" : "L'analyse est déjà faite" }}</h1>
            <p class="wiz-lead">{{ found }} {{ appliedCount ? "Tout est flouté." : "" }}</p>
            <p v-if="tally.total" class="wiz-lead" data-tally>{{ tallyText() }}</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="show('verify')">Continuer<Icon name="arrowRight" :size="18" /></button>
            </div>
          </template>
          <template v-else-if="analyseView === 'error'">
            <span class="wiz-icon warn"><Icon name="alert" :size="34" /></span>
            <h1>L'analyse a échoué</h1>
            <p class="wiz-error">{{ job?.message }}</p>
            <div class="wiz-actions">
              <button class="primary big" data-primary @click="analyse"><Icon name="refresh" :size="18" />Réessayer</button>
            </div>
          </template>
          <template v-else>
            <span class="wiz-icon"><Icon name="scan" :size="34" /></span>
            <h1>{{ analyseView === "stopped" ? "L'analyse a été arrêtée" : recheckOnly ? "Une vérification rapide" : "Lançons l'analyse" }}</h1>
            <p v-if="analyseView !== 'stopped' && recheckOnly" class="wiz-lead" data-recheck>Le logiciel va revoir chacun de ses flous de près : retirer ceux qui n'ont pas lieu d'être (un arrière de voiture, un panneau, un reflet…), chercher l'objet au début et à la fin de chaque flou pour le poser là où il est, et noter chaque flou : sûr, à vérifier ou douteux. C'est bien plus court qu'une analyse : votre vidéo n'est pas analysée à nouveau.</p>
            <p v-else-if="analyseView === 'stopped'" class="wiz-lead">Ce qui est déjà fait est conservé : l'analyse reprendra là où elle s'est arrêtée.</p>
            <p v-else class="wiz-lead">Le logiciel va regarder votre vidéo ({{ human(duration) }}) image par image pour y trouver {{ looksFor || "vos objets" }}.</p>
            <p v-if="recheckOnly" hidden></p>
            <p v-else-if="estimateText" class="wiz-lead wiz-estimate" data-estimate><Icon name="clock" />L'analyse prendra <strong>{{ estimateText }}</strong> sur cet ordinateur. Le temps restant s'affichera pendant qu'elle avance.</p>
            <p v-else class="wiz-lead dim"><Icon name="clock" />La durée dépend de votre ordinateur : de quelques minutes à plus d'une heure pour une longue vidéo. Le temps restant s'affichera après quelques secondes.</p>
            <p class="wiz-measure" :class="{ shown: measuring || measureFailed }" role="status">
              <template v-if="measuring"><span class="spinner small"></span>{{ measuringText }}</template>
              <template v-else-if="measureFailed">La durée n'a pas pu être mesurée. Lancez l'analyse : le temps restant s'affichera.</template>
              <template v-else>&nbsp;</template>
            </p>
            <div class="wiz-actions">
              <button class="primary big" data-primary :disabled="busy && !measuring" @click="analyse"><Icon name="scan" :size="18" />{{ analyseView === "stopped" ? "Reprendre l'analyse" : recheckOnly ? "Lancer la vérification" : "Lancer l'analyse" }}</button>
              <button v-if="canMeasure && !recheckOnly" class="big" data-measure :disabled="busy" @click="measure"><Icon name="clock" :size="18" />Combien de temps ça va prendre ?</button>
            </div>
          </template>
        </template>

        <!-- 5. Vérification : rien à valider ; une relecture, puis les endroits signalés et les alertes -->
        <template v-else-if="wiz.screen === 'verify'">
          <!-- instants restés nets dans la dernière vidéo créée (contrôle de la vidéo créée) -->
          <FoundBar v-if="vphase === 'intro' || vphase === 'sweep' || (vphase === 'hand' && hstep === 'watch')" simple @seek="seeFound" />
          <!-- planche facultative : jamais sur le chemin principal -->
          <WizSheet v-if="vphase === 'sheet'" @done="vphase = 'intro'" />
          <!-- objets vus mais non floutés, les plus plausibles d'abord -->
          <WizDoubts v-else-if="vphase === 'doubts'" @done="show('export')" />

          <!-- « Posez vos flous » : l'utilisateur entoure lui-même ce qu'il faut cacher -->
          <template v-else-if="vphase === 'hand'">
            <template v-if="hstep === 'draw'">
              <h1>Entourez ce qu'il faut cacher</h1>
              <p class="wiz-lead">Sur la vidéo&nbsp;: cliquez, glissez, relâchez.</p>
              <p class="wiz-wait"><Icon name="pen" :size="18" />En attente de votre tracé sur la vidéo…</p>
              <div class="wiz-actions"><button class="big" data-hand-cancel @click="handDone">Annuler</button></div>
            </template>
            <template v-else-if="hstep === 'kind'">
              <h1>Ce que vous avez entouré bouge-t-il dans l'image&nbsp;?</h1>
              <div class="wiz-answers">
                <button class="big answer primary" data-primary data-hand-kind="follow" :disabled="busy" @click="handFollow"><span><strong>Le flou suit ce que j'ai entouré</strong><small>Pour une personne, une plaque, tout ce qui bouge dans l'image.</small></span></button>
                <button class="big answer" data-hand-kind="fixed" :disabled="busy" @click="handFixed"><span><strong>Le flou reste à cet endroit</strong><small>Pour ce qui ne bouge pas dans l'image&nbsp;: un compteur, un autocollant sur le pare-brise…</small></span></button>
              </div>
              <div class="wiz-actions"><button class="big quiet" data-hand-redraw :disabled="busy" @click="startHandDraw"><Icon name="refresh" :size="18" />Entourer autrement</button></div>
            </template>
            <template v-else-if="hstep === 'follow'">
              <h1>Le flou suit ce que vous avez entouré…</h1>
              <p class="wiz-lead">Il s'arrête seul quand ce que vous avez entouré disparaît, ou au changement de plan.</p>
              <WizProgress ref="progress" phase="Vous réglerez ensuite quand il commence et quand il finit." />
            </template>
            <template v-else-if="hstep === 'adjust' && editTrack && editing">
              <h1>{{ editing.fresh ? "Le flou est posé" : "Réglez ce flou" }}</h1>
              <p class="wiz-lead" data-hand-when>{{ editTrack.source === "tracker" ? "Il suit ce que vous avez entouré" : "Il reste à cet endroit" }}, <strong>{{ spanText(montageTime(editing.clip, editTrack.start) ?? 0, montageTime(editing.clip, editTrack.end) ?? 0) }}</strong> ({{ human(editTrack.end - editTrack.start) }}).</p>
              <p class="wiz-lead">Sous la vidéo, faites glisser les deux poignées orange pour choisir <strong>quand il commence et quand il finit</strong>.</p>
              <p v-if="editTrack.source === 'tracker'" class="wiz-hint" data-hand-shorten>Ce flou suit ce que vous avez entouré&nbsp;: vous pouvez seulement le raccourcir. S'il s'arrête trop tôt, posez un autre flou à cet endroit.</p>
              <div class="wiz-actions column">
                <button class="primary big" data-primary data-hand-ok :disabled="busy" @click="handDone"><Icon name="check" :size="18" />C'est bon</button>
                <button class="big" data-hand-remove :disabled="busy" @click="removeHand(editing.clip, editing.id)"><Icon name="trash" :size="18" />Retirer ce flou</button>
              </div>
            </template>
            <template v-else>
              <h1>{{ handEnded ? "Vous avez tout regardé" : "Posez vos flous" }}</h1>
              <p v-if="handEnded" class="wiz-lead">{{ handBlurs.length ? `Vous avez posé ${plural(handBlurs.length, "flou", "flous")}.` : "Vous n'avez posé aucun flou." }} Vous pouvez encore en ajouter.</p>
              <p v-else-if="handGaps" class="wiz-note shown warn" data-gaps><Icon name="alert" /><span><strong>{{ unwatchedText }}.</strong> Une partie de la vidéo a été sautée.</span><button class="small" data-watch-missing @click="handMissing">Regarder ce qui manque</button></p>
              <template v-else>
                <p class="wiz-lead">{{ kinds.length ? `Le logiciel a flouté ${autoWords}. Pour le reste, regardez la vidéo : quand` : "Regardez la vidéo. Quand" }} quelque chose doit être caché, appuyez sur le bouton.</p>
                <ul v-if="kinds.length" class="wiz-rules compact">
                  <li><Icon name="close" /><span><strong>Un flou en trop&nbsp;?</strong> Cliquez dessus, il disparaît.</span></li>
                </ul>
              </template>
              <div class="wiz-actions column">
                <button class="big signal" :class="{ primary: !handEnded }" :data-primary="handEnded ? undefined : ''" data-hand-add :disabled="busy" @click="blurHere"><Icon name="pen" :size="20" />Flouter quelque chose ici</button>
                <button class="big" :class="{ primary: handEnded }" :data-primary="handEnded ? '' : undefined" data-hand-done @click="finishHand">J'ai terminé<Icon name="arrowRight" :size="18" /></button>
              </div>
              <!-- dernier flou automatique retiré d'un clic (quand visages ou plaques sont aussi floutés) -->
              <div
                v-if="removed" class="wiz-removed" data-removed role="status"
                @pointerenter="holdRemoved(true)" @pointerleave="holdRemoved(false)" @focusin="holdRemoved(true)" @focusout="holdRemoved(false)"
              >
                <p>
                  <Icon name="check" />
                  <span class="grow"><strong>{{ removedInfo.title }}</strong><small>{{ removedInfo.detail }}</small></span>
                  <button class="small" data-restore :disabled="busy" @click="restoreRemoved()">Annuler</button>
                </p>
              </div>
              <!-- les flous posés : discret, pour y revenir, les régler ou les retirer -->
              <div class="wiz-hand-list" data-hand-list>
                <p class="wiz-hand-title">{{ handBlurs.length ? `Vos flous (${handBlurs.length})` : "Aucun flou posé pour l'instant." }}</p>
                <ul v-if="handBlurs.length">
                  <li v-for="(b, i) in handBlurs" :key="`${b.clip}:${b.id}`" :data-hand-blur="b.id">
                    <WizThumb :src="thumbUrl(b.clip, b.id, 160)" :alt="`Flou ${i + 1}`" />
                    <span class="grow"><strong>{{ capital(spanText(b.from, b.to)) }}</strong><small>{{ b.follows ? "suit ce que vous avez entouré" : "reste au même endroit" }}</small></span>
                    <button class="small" data-hand-edit :disabled="busy" :aria-label="`Régler le flou ${i + 1}, ${spanText(b.from, b.to)}`" @click="editHand(b)">Régler</button>
                    <button class="small icon-btn" data-hand-drop :disabled="busy" :title="`Retirer ce flou`" :aria-label="`Retirer le flou ${i + 1}, ${spanText(b.from, b.to)}`" @click="removeHand(b.clip, b.id)"><Icon name="trash" /></button>
                  </li>
                </ul>
              </div>
            </template>
          </template>

          <template v-else-if="vphase === 'intro'">
            <span class="wiz-icon" :class="{ ok: sweepDone }"><Icon :name="sweepDone ? 'check' : 'eye'" :size="34" /></span>
            <template v-if="sweepDone">
              <h1>Vous avez déjà regardé toute la vidéo</h1>
              <p class="wiz-lead">Si vous avez changé des flous depuis, vous pouvez la regarder à nouveau.</p>
              <p v-if="tally.total" class="wiz-lead" data-tally>{{ tallyText() }}</p>
              <div class="wiz-actions">
                <button class="primary big" data-primary @click="afterSweep">Continuer<Icon name="arrowRight" :size="18" /></button>
                <button class="big" data-again @click="beginSweep('start')"><Icon name="refresh" :size="18" />La regarder à nouveau</button>
              </div>
            </template>
            <template v-else>
              <h1>Tout ce dont le logiciel est sûr est flouté</h1>
              <p v-if="sweepRedo" class="wiz-note shown warn" data-redo><Icon name="alert" /><span>{{ redoCount ? `${redoCount} flous ont été retirés` : "Des flous ont été retirés" }} depuis que vous avez regardé la vidéo&nbsp;: regardez-la à nouveau.</span></p>
              <p v-else-if="sweepOld" class="wiz-note shown warn" data-old><Icon name="alert" /><span>{{ OLD_TEXT }}</span></p>
              <p v-else-if="canResume" class="wiz-note shown" data-gaps><Icon name="info" /><span>{{ unwatchedText }}&nbsp;: reprenez là où vous ne l'avez pas encore regardée.</span></p>
              <p v-if="almostItems.length" class="wiz-lead" data-unsure>{{ almostItems.length > 1 ? `${almostItems.length} détections moins sûres ne le sont pas.` : "1 détection moins sûre ne l'est pas." }} Regardez la vidéo une fois pour être sûr.</p>
              <p v-else class="wiz-lead">Regardez la vidéo une fois pour être sûr.</p>
              <p v-if="tally.total" class="wiz-lead" data-tally>{{ tallyText() }}</p>
              <ul class="wiz-rules">
                <li><Icon name="close" :size="18" /><span><strong>Un flou en trop ?</strong> Cliquez dessus, il disparaît.</span></li>
                <li><Icon name="flag" :size="18" /><span><strong>Quelque chose reste lisible ?</strong> Appuyez sur le bouton.</span></li>
              </ul>
              <p class="wiz-hint" data-length>La vidéo dure {{ human(duration) }}.{{ duration >= 30 ? ` Elle est lue deux fois plus vite : comptez ${human(duration / 2)}.` : "" }}</p>
              <div class="wiz-actions">
                <template v-if="canResume">
                  <button class="primary big" data-primary @click="beginSweep('resume')"><Icon name="play" :size="18" />Reprendre à {{ clock(sweepAt) }}</button>
                  <button class="big" data-restart @click="beginSweep('start')">Depuis le début</button>
                </template>
                <button v-else class="primary big" data-primary @click="beginSweep('start')"><Icon name="play" :size="18" />Regarder la vidéo</button>
              </div>
            </template>
            <div class="wiz-links">
              <button v-if="plausibleItems.length" class="wiz-link" data-doubts @click="showDoubts"><Icon name="eye" />{{ plausibleItems.length > 1 ? `Voir les ${plausibleItems.length} objets vus mais non floutés` : "Voir l'objet vu mais non flouté" }}</button>
              <button v-if="appliedCount" class="wiz-link" data-sheet @click="vphase = 'sheet'"><Icon name="grid" />{{ tally.unsure > 1 ? `Voir les ${tally.unsure} flous peu sûrs` : tally.unsure ? "Voir le flou peu sûr" : "Retirer des flous en trop d'un coup" }}</button>
              <button v-if="!sweepDone" class="wiz-link" data-skip @click="show('export')">Passer cette étape<Icon name="chevronRight" /></button>
            </div>
          </template>

          <!-- la relecture : un gros bouton ; un clic sur un flou de la vidéo le retire -->
          <template v-else-if="vphase === 'sweep'">
            <template v-if="sweepEnded && watchedAll">
              <h1>Vous avez tout regardé</h1>
              <p class="wiz-lead">{{ markEntries.length ? `Vous avez signalé ${plural(markEntries.length, "endroit", "endroits")}. Réglons-${markEntries.length > 1 ? "les" : "le"} maintenant.` : "Vous n'avez rien signalé." }}</p>
            </template>
            <!-- fin atteinte par un saut (bande de montage, touche Fin) : ce qui a été sauté reste à voir -->
            <template v-else-if="sweepEnded">
              <h1>Une partie n'a pas été regardée</h1>
              <p class="wiz-lead" data-gaps>{{ unwatchedText }}. Pour que la vérification compte, regardez-la sans sauter de passage.</p>
            </template>
            <template v-else>
              <h1>Regardez la vidéo</h1>
              <ul class="wiz-rules compact">
                <li><Icon name="close" /><span><strong>Un flou en trop ?</strong> Cliquez dessus, il disparaît.</span></li>
                <li><Icon name="flag" /><span><strong>Quelque chose reste lisible ?</strong> Appuyez sur le bouton.</span></li>
              </ul>
            </template>
            <div class="wiz-actions column">
              <button v-if="!sweepEnded" class="primary big signal" data-primary data-mark @click="addMark"><Icon name="flag" :size="20" />Il manque un flou ici<kbd>S</kbd></button>
              <button v-else-if="watchedAll" class="primary big" data-primary @click="afterSweep">Continuer<Icon name="arrowRight" :size="18" /></button>
              <button v-else class="primary big" data-primary data-watch-missing @click="beginSweep('resume')"><Icon name="play" :size="18" />Regarder ce qui manque</button>
              <p class="flash" :class="{ shown: !!review.flash }" role="status">{{ review.flash || " " }}</p>
              <p class="wiz-marks">{{ markEntries.length ? `${plural(markEntries.length, "endroit signalé", "endroits signalés")} : vous ${markEntries.length > 1 ? "les" : "le"} réglerez après` : "Aucun signalement pour l'instant" }}</p>
              <button v-if="sweepEnded && watchedAll" class="big" data-again @click="beginSweep('start')"><Icon name="refresh" :size="18" />Tout regarder à nouveau</button>
              <button v-else-if="sweepEnded" class="big quiet" data-next @click="afterSweep">Continuer sans finir<Icon name="chevronRight" :size="18" /></button>
              <button v-else class="big quiet" data-next @click="afterSweep">Passer à la suite<Icon name="chevronRight" :size="18" /></button>
            </div>
            <!-- dernier flou retiré d'un clic : il s'efface seul, ou au retrait suivant -->
            <div
              v-if="removed" class="wiz-removed" data-removed role="status"
              @pointerenter="holdRemoved(true)" @pointerleave="holdRemoved(false)" @focusin="holdRemoved(true)" @focusout="holdRemoved(false)"
            >
              <p>
                <Icon name="check" />
                <span class="grow"><strong>{{ removedInfo.title }}</strong><small>{{ removedInfo.detail }}</small></span>
                <button class="small" data-restore :disabled="busy" @click="restoreRemoved()">Annuler</button>
              </p>
              <button
                v-if="similarCount" class="small" data-similar :disabled="busy"
                title="D'autres flous du même genre sont au même endroit de l'image, à d'autres moments : c'est sans doute la même erreur qui revient" @click="removeSimilar()"
              >Retirer aussi {{ similarCount > 1 ? `les ${similarCount} flous` : "l'autre flou" }} au même endroit</button>
              <button v-if="neverOffered" class="small" data-never :disabled="busy" title="Le logiciel ne floutera plus rien à cet endroit de l'image, dans toute la vidéo" @click="never">Ne plus jamais flouter cet endroit</button>
            </div>
          </template>

          <!-- après la relecture : les endroits signalés un par un, puis les alertes -->
          <template v-else>
            <template v-if="following">
              <h1>Le flou suit ce que vous avez entouré…</h1>
              <p class="wiz-lead">Il s'arrêtera seul à la fin de ce passage ou au prochain changement de plan.</p>
              <WizProgress ref="progress" phase="Vous verrez le résultat juste après." />
            </template>
            <template v-else-if="running === 'dash'">
              <h1>Je suis l'objet dans ce plan…</h1>
              <p class="wiz-lead">Il est recherché image par image, jusqu'au prochain changement de plan.</p>
              <WizProgress ref="progress" phase="Vous verrez le résultat juste après." />
            </template>
            <template v-else-if="!entry">
              <h1>Cet endroit a changé</h1>
              <p class="wiz-lead">Votre correction l'a modifié. Regardez le résultat sur la vidéo.</p>
              <div class="wiz-actions"><button class="primary big" data-primary @click="settle">Continuer<Icon name="arrowRight" :size="18" /></button></div>
            </template>
            <template v-else-if="review.sub === 'missing'">
              <h1>Entourez ce qui doit être flouté</h1>
              <p class="wiz-lead">Sur la vidéo : cliquez, glissez, relâchez. Le flou suivra ce que vous avez entouré.</p>
              <p class="wiz-hint">Pas la bonne image ? Déplacez le curseur sous la vidéo.</p>
              <div v-if="droppedInPassage" class="wiz-dropped">
                <template v-if="!state.showDropped">
                  <p>Le logiciel avait repéré {{ plural(droppedInPassage, "élément", "éléments") }} ici sans {{ droppedInPassage > 1 ? "les" : "le" }} flouter, par prudence.</p>
                  <button @click="state.showDropped = true"><Icon name="eye" />{{ droppedInPassage > 1 ? "Les montrer" : "Le montrer" }}</button>
                </template>
                <template v-else>
                  <p>{{ droppedInPassage > 1 ? "Ils sont entourés" : "Il est entouré" }} en gris sur la vidéo, avec un numéro. Si l'un d'eux est ce qui manque, floutez-le :</p>
                  <p v-if="!droppedHere.length" class="dim">Rien sur cette image. Avancez avec la touche → du clavier.</p>
                  <ul class="wiz-list">
                    <li v-for="tr in droppedHere.slice(0, 4)" :key="tr.id">
                      <span class="grow">{{ capital(tr.name) }} n° {{ tr.id }}</span>
                      <button class="small" :disabled="busy" @click="forceZone(entry.clip, tr.id)">Flouter</button>
                    </li>
                  </ul>
                </template>
              </div>
              <div class="wiz-actions"><button class="big" data-cancel-sub @click="resume">Annuler</button></div>
            </template>
            <template v-else-if="review.sub === 'object'">
              <h1>Entourez « {{ objectHere }} »</h1>
              <p class="wiz-lead">Sur la vidéo : cliquez, glissez, relâchez autour de « {{ objectHere }} ». Le logiciel le suivra de nouveau à partir d'ici, jusqu'au prochain changement de plan.</p>
              <div class="wiz-actions"><button class="big" data-cancel-sub @click="resume">Annuler</button></div>
            </template>
            <template v-else-if="review.sub === 'extra'">
              <h1>Cliquez sur le flou en trop</h1>
              <p class="wiz-lead">Sur la vidéo, les flous sont entourés. Celui que vous cliquez sera retiré ; vous pourrez le rétablir juste après.</p>
              <div class="wiz-actions"><button class="big" data-cancel-sub @click="resume">Annuler</button></div>
            </template>

            <!-- endroit signalé pendant la relecture : entourer ce qui manque, le flou suit -->
            <template v-else-if="entry.type === 'mark'">
              <p class="wiz-count" data-count="marks"><strong>Endroit signalé {{ currentIndex + 1 }} sur {{ entries.length }}</strong><span class="bar still"><span :style="{ transform: `scaleX(${(currentIndex + 1) / Math.max(1, entries.length)})` }"></span></span></p>
              <template v-if="addedHere">
                <h1>Le flou est ajouté</h1>
                <p class="wiz-lead">Il suit ce que vous avez entouré. Regardez la vidéo : tout est-il bien caché ?</p>
                <div class="wiz-actions column">
                  <button class="primary big" data-primary data-settled :disabled="busy" @click="validate"><Icon name="check" :size="18" />C'est réglé</button>
                  <button class="big" data-missing :disabled="busy" @click="missing"><Icon name="plus" :size="18" />Ajouter un autre flou</button>
                  <button class="big quiet" data-later :disabled="busy" @click="next">Plus tard<Icon name="chevronRight" :size="18" /></button>
                </div>
              </template>
              <template v-else>
                <h1>Vous avez signalé cet endroit</h1>
                <p class="wiz-lead">Ce moment tourne en boucle. Quand vous voyez ce qui reste lisible, appuyez sur le bouton, puis entourez-le.</p>
                <div class="wiz-actions column">
                  <button class="primary big" data-primary data-missing :disabled="busy" @click="missing"><Icon name="pen" :size="18" />Entourer ce qui manque</button>
                  <button class="big" data-settled :disabled="busy" @click="validate">Rien ne manque ici</button>
                  <button class="big quiet" data-later :disabled="busy" @click="next">Plus tard<Icon name="chevronRight" :size="18" /></button>
                </div>
              </template>
            </template>

            <!-- alerte : quelque chose peut rester visible ; une question pour tout le passage -->
            <template v-else>
              <p class="wiz-count" data-count="risks"><strong>Alerte {{ currentIndex + 1 }} sur {{ entries.length }}</strong><span class="bar still"><span :style="{ transform: `scaleX(${(currentIndex + 1) / Math.max(1, entries.length)})` }"></span></span><span v-if="entry.done" class="tag ok"><Icon name="check" :size="12" />déjà regardée</span></p>
              <!-- personne ou véhicule proche que rien ne floute : la regarder, ou y ajouter un flou (rien à retirer) -->
              <template v-if="near">
                <h1 :data-near="near">{{ NEAR_LABEL[near] }}</h1>
                <p v-for="r in reasons" :key="r" class="wiz-lead">{{ r }}</p>
                <div class="wiz-actions column">
                  <button class="primary big" data-primary data-near-ok :disabled="busy" @click="validate"><Icon name="check" :size="18" />J'ai regardé, rien à flouter</button>
                  <button class="big" data-missing data-near-add :disabled="busy" @click="missing"><Icon name="plus" :size="18" />Ajouter un flou ici</button>
                  <button class="big quiet" data-later :disabled="busy" @click="next">Plus tard<Icon name="chevronRight" :size="18" /></button>
                </div>
              </template>
              <template v-else>
              <h1>Tout ce qui doit être flouté <span class="wiz-keep-together">l'est-il ?</span></h1>
              <p v-for="r in reasons" :key="r" class="wiz-lead">{{ r }}</p>
              <div class="wiz-actions column">
                <button class="primary big" data-primary :disabled="busy" @click="validate"><Icon name="check" :size="18" />Oui, c'est bon</button>
                <button v-if="objectHere" class="big" data-object :disabled="busy" @click="showObject"><Icon name="target" :size="18" />Montrer « {{ objectHere }} » ici</button>
                <button class="big" data-missing :disabled="busy" @click="missing">Il manque un flou</button>
                <button v-if="!noBlur" class="big" data-extra :disabled="busy" @click="extra">Un flou est en trop</button>
                <button class="big quiet" data-later :disabled="busy" @click="next">Plus tard<Icon name="chevronRight" :size="18" /></button>
              </div>
              </template>
              <ul v-if="review.removed.length" class="wiz-list">
                <li v-for="r in review.removed" :key="`${r.clip}:${r.id}`">
                  <span class="grow">Flou retiré</span>
                  <button class="small" :disabled="busy" @click="restoreZone(r)">Rétablir</button>
                </li>
              </ul>
            </template>
          </template>
        </template>

        <!-- 6. Enregistrer -->
        <template v-else-if="wiz.screen === 'export'">
          <template v-if="exportView === 'running'">
            <template v-if="checking">
              <!-- la vidéo est écrite : le logiciel la relit ; l'arrêter ne fait que passer ce contrôle -->
              <h1>Contrôle de la vidéo créée…</h1>
              <p class="wiz-lead" data-checking>Votre vidéo est enregistrée. Le logiciel la relit pour vérifier qu'aucun visage ni aucune plaque n'y est resté net.</p>
              <WizProgress ref="progress" :phase="CHECKING_TEXT" :status="checkText" :value="checkPercent" stop="Passer le contrôle" />
            </template>
            <template v-else>
              <h1>{{ extracting ? "Création de l'extrait…" : "Création de la vidéo floutée…" }}</h1>
              <p class="wiz-lead">Ne fermez pas cette fenêtre. Votre vidéo d'origine n'est pas modifiée.</p>
              <WizProgress ref="progress" :phase="extracting ? 'Écriture de l\'extrait.' : 'Écriture de la vidéo.'" :confirm="extracting ? undefined : 'Arrêter ? La vidéo en cours de création sera abandonnée.'" keep-going="Continuer" />
            </template>
          </template>
          <template v-else-if="exportView === 'error'">
            <span class="wiz-icon warn"><Icon name="alert" :size="34" /></span>
            <h1>{{ extracting ? "L'extrait n'a pas pu être créé" : "La vidéo n'a pas pu être créée" }}</h1>
            <p class="wiz-error">{{ job?.message }}</p>
            <div class="wiz-actions">
              <!-- l'export a trouvé la vidéo abîmée là où l'analyse n'avait rien noté : l'analyse est à refaire,
                   et réessayer ne mènerait à rien (le moteur le dit dans son message) -->
              <button v-if="needsAnalysis" class="primary big" data-primary data-redo-analysis @click="show('analyse')">Analyser la vidéo<Icon name="arrowRight" :size="18" /></button>
              <button v-else class="primary big" data-primary @click="extracting ? exportExtract() : exportVideo()"><Icon name="refresh" :size="18" />Réessayer</button>
            </div>
          </template>
          <template v-else-if="p">
            <h1>Enregistrer la vidéo</h1>
            <FoundBar simple @seek="seeFound" />
            <ul class="wiz-summary">
              <li><Icon name="clock" :size="18" /><span>Durée : <strong>{{ human(duration) }}</strong></span></li>
              <li><Icon name="lock" :size="18" /><span>Flouté : <strong>{{ blurred }}</strong></span></li>
              <li v-if="remaining.swept && !leftCount" data-watched><Icon name="check" :size="18" /><span>Vous avez regardé <strong>toute la vidéo</strong></span></li>
            </ul>
            <!-- ce qui ne sera pas flouté : flous retirés, détections non floutées, zones écartées -->
            <ExportRecap simple />
            <!-- tout à la main : la contrepartie, redite sobrement avant d'enregistrer -->
            <p v-if="allByHand && !needsAnalysis && !p.problem" class="wiz-note shown wiz-byhand" :class="{ warn: blurred === 'rien' }" data-by-hand>
              <Icon :name="blurred === 'rien' ? 'alert' : 'info'" /><span>{{ blurred === "rien" ? "Vous n'avez posé aucun flou : la vidéo sera enregistrée sans aucun flou." : "Rien d'autre n'est flouté : ce que vous n'avez pas entouré reste visible." }}</span>
            </p>
            <p v-if="needsAnalysis" class="wiz-note shown warn"><Icon name="alert" />La vidéo a changé depuis l'analyse : il faut l'analyser à nouveau avant de l'enregistrer.</p>
            <p v-else-if="p.problem" class="wiz-error">{{ p.problem }}</p>
            <div v-else-if="unchecked" class="unchecked wiz-unchecked" data-left>
              <p v-if="leftCount">
                <Icon name="alert" /><span><strong>{{ leftText }}</strong>{{ remaining.risks ? "" : " Quelque chose peut rester lisible dans la vidéo." }}</span>
                <button class="small" data-see-left @click="seeLeft">{{ leftCount > 1 ? "Les regarder" : "Le regarder" }}</button>
              </p>
              <p v-if="!remaining.swept" data-unwatched>
                <Icon name="alert" /><span v-if="sweepRedo" data-redo><strong>Des flous ont été retirés depuis que vous avez regardé la vidéo.</strong> Regardez-la à nouveau pour vérifier ce qui reste visible.</span><span v-else-if="sweepOld" data-old>{{ OLD_TEXT }}</span><span v-else><strong>Vous n'avez pas regardé la vidéo en entier{{ canResume ? ` (il reste ${unwatchedLeft})` : "" }}.</strong> {{ allByHand ? "Regardez-la pour être sûr de n'avoir rien oublié." : "C'est le seul moyen de repérer ce que le logiciel n'a jamais vu." }}</span>
                <button class="small" @click="watchAll">La regarder</button>
              </p>
              <label class="check"><input v-model="confirmed" type="checkbox" data-confirm /> Je crée la vidéo quand même</label>
            </div>
            <p v-if="stopped" class="wiz-note shown"><Icon name="info" />La création a été arrêtée. Aucune vidéo n'a été enregistrée.</p>
            <div v-if="wiz.extract" class="wiz-extract" data-extract role="status">
              <p><Icon name="check" /><span><strong>L'extrait est prêt.</strong> Regardez-le, puis créez la vidéo entière.</span></p>
              <p class="mono wiz-extract-path">{{ wiz.extract }}</p>
              <button class="small" @click="reveal(wiz.extract)"><Icon name="folderOpen" />Ouvrir le dossier</button>
              <small v-if="revealError" class="dim">Le dossier n'a pas pu s'ouvrir tout seul : l'extrait est bien à l'emplacement indiqué.</small>
            </div>
            <label class="wiz-field">Nom du fichier
              <input v-model="form.output" type="text" spellcheck="false" :aria-invalid="exportRefusal.code === 'name_too_long'" />
              <span v-if="exportRefusal.code === 'name_too_long'" class="field-error" role="alert" data-name-error>{{ exportRefusal.message }}</span>
            </label>
            <!-- ce que la vidéo contiendra, sa taille, la place libre, le dossier ; garder la date -->
            <ExportPlan v-model:keep-date="form.keepDate" :options="planOptions" simple />
            <div class="wiz-format">
              <span id="wiz-format-label" class="wiz-format-label">Format de la vidéo</span>
              <div class="wiz-format-choices" role="group" aria-labelledby="wiz-format-label">
                <button v-for="f in exportPresets" :key="f.id" :aria-pressed="wiz.format === f.id" :class="{ on: wiz.format === f.id }" :data-format="f.id" @click="pickFormat(f.id)">{{ f.label }}</button>
              </div>
              <small class="dim" role="status">{{ formatText }}</small>
            </div>
            <button class="fold-head" :aria-expanded="options" @click="options = !options"><Icon :name="options ? 'chevronDown' : 'chevronRight'" />Options</button>
            <label v-if="options" class="wiz-field quality">
              <span class="split">Qualité <span class="mono">{{ form.quality }}</span></span>
              <input v-model.number="form.quality" type="range" min="40" max="100" step="5" />
              <span class="split dim"><small>Fichier plus léger</small><small>Meilleure image</small></span>
            </label>
            <!-- le moteur refuse de remplacer un fichier sans confirmation (code « exists ») -->
            <div v-if="clash" class="unchecked wiz-unchecked" role="alert" data-exists>
              <p><Icon name="alert" /><span><strong>Ce fichier existe déjà : le remplacer ?</strong> <span class="mono">{{ clash.path }}</span></span></p>
              <p class="wiz-exists-actions">
                <button v-if="clash.suggested" class="small" data-exists-free :disabled="busy" @click="useFree">Enregistrer sous « {{ clash.suggested }} »</button>
                <button class="small danger" data-exists-replace :disabled="busy" @click="exportVideo(true)">Le remplacer</button>
              </p>
            </div>
            <div class="wiz-actions">
              <button v-if="needsAnalysis" class="primary big" data-primary @click="show('analyse')">Analyser la vidéo<Icon name="arrowRight" :size="18" /></button>
              <button v-else class="primary big" data-primary :disabled="!canExport" @click="exportVideo()"><Icon name="export" :size="18" />Créer la vidéo floutée</button>
              <button v-if="canExtract" class="big" data-try :disabled="busy" @click="exportExtract">Essayer d'abord sur 10 secondes</button>
            </div>
            <p v-if="canExtract" class="wiz-hint">L'essai crée un court extrait, pris au milieu de la vidéo : vous voyez le vrai résultat sans attendre la vidéo entière.</p>
          </template>
        </template>

        <!-- Fin -->
        <template v-else>
          <span v-if="foundInExport" class="wiz-icon warn"><Icon name="alert" :size="34" /></span>
          <span v-else class="wiz-icon ok"><Icon name="check" :size="34" /></span>
          <h1>{{ foundInExport ? "Votre vidéo est enregistrée, mais quelque chose reste net" : "Votre vidéo est prête" }}</h1>
          <p class="wiz-lead">Elle a été enregistrée ici :</p>
          <p class="wiz-path mono" tabindex="0">{{ wiz.output }}</p>
          <!-- contrôle de la vidéo créée (relue par le logiciel) et compte rendu écrit à côté -->
          <ExportCheck :result="wiz.exported" simple @seek="seeFound" />
          <p v-if="wiz.unchecked.length" class="wiz-note shown warn" data-unchecked-done role="note">
            <Icon name="alert" /><span>Elle a été créée sans vérification complète ({{ wiz.unchecked.join(", ") }}). Regardez-la avant de la partager.</span>
          </p>
          <p v-if="revealError" class="wiz-note shown warn" role="alert"><Icon name="alert" /><span>Le dossier n'a pas pu s'ouvrir tout seul. Votre vidéo est bien à l'emplacement indiqué ci-dessus.<small class="dim">{{ revealError }}</small></span></p>
          <div class="wiz-actions">
            <!-- quelque chose reste net : regarder ces instants passe avant le dossier -->
            <template v-if="foundInExport">
              <button class="primary big" data-primary data-see-found @click="seeFound(wiz.exported!.check!.found[0].time)"><Icon name="eye" :size="18" />Voir ces instants</button>
              <button class="big" data-reveal @click="reveal()"><Icon name="folderOpen" :size="18" />Ouvrir le dossier</button>
            </template>
            <template v-else>
              <button class="primary big" data-primary data-reveal @click="reveal()"><Icon name="folderOpen" :size="18" />Ouvrir le dossier</button>
              <button class="big" @click="another">Flouter une autre vidéo</button>
            </template>
          </div>
          <!-- proposition discrète, seulement si les corrections permettent d'améliorer les réglages -->
          <div v-if="tune" class="wiz-tune" data-tune>
            <p><Icon name="sliders" /><span>Le logiciel peut apprendre de vos corrections : {{ tuneGain(tune) }}, sans perdre aucun flou que vous avez gardé.{{ tune.best.new ? ` En échange, ${tune.best.new > 1 ? `${tune.best.new} objets qu'il avait laissés nets seraient floutés` : "1 objet qu'il avait laissé net serait flouté"}.` : "" }}</span></p>
            <button class="small" data-tune-apply :disabled="busy || tuning" @click="improve">Oui, améliorer</button>
          </div>
          <p v-else-if="p && tuned === p.path" class="wiz-note shown wiz-tuned" data-tuned role="status"><Icon name="check" /><span>C'est réglé. Pour en profiter dans vos prochaines vidéos, enregistrez ces réglages ci-dessous.</span></p>
          <div v-if="p" class="wiz-keep">
            <button class="big" data-keep :disabled="savingProfile || profileKept" @click="keepProfile"><Icon :name="profileKept ? 'check' : 'gauge'" :size="18" />{{ profileKept ? "Réglages enregistrés" : "Enregistrer ces réglages pour mes prochaines vidéos" }}</button>
            <small>À la prochaine vidéo, le logiciel vous proposera de flouter les mêmes choses{{ objects.length ? ` et cherchera tout seul ${list(objects.map((o) => `« ${capital(o.name)} »`))}` : "" }}.{{ profile && !profileKept ? " Vos réglages enregistrés auparavant seront remplacés." : "" }}</small>
          </div>
        </template>
      </section>
    </main>

    <Transition name="modal">
      <FilePicker v-if="picker" simple title="Choisir une vidéo" @pick="picked" @close="picker = false" />
    </Transition>
    <Transition name="modal">
      <StorageDialog v-if="storageOpen" @close="storageOpen = false" />
      <HelpDialog v-if="helpOpen" @close="helpOpen = false" />
    </Transition>
    <Transition name="modal">
      <BatchDialog v-if="batch.open" simple @open="picked" />
    </Transition>
    <Transition name="modal">
      <div v-if="dropAsk" class="modal" @pointerdown.self="dropAsk = ''">
        <div ref="dropBox" class="dialog wiz-drop" role="alertdialog" tabindex="-1" aria-modal="true" aria-labelledby="wiz-drop-title">
          <h2 id="wiz-drop-title"><Icon name="film" :size="18" />Ouvrir cette vidéo ?</h2>
          <p><strong>{{ fileName(dropAsk) }}</strong></p>
          <p>La vidéo en cours est enregistrée telle qu'elle est : vous la retrouverez dans vos vidéos récentes.</p>
          <div class="row end">
            <button data-drop-cancel @click="dropAsk = ''">Annuler</button>
            <button class="primary" data-drop-open @click="confirmDrop">Ouvrir</button>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>

<style>
/* Ajouts du mode simple : ils vivent avec l'assistant, la feuille commune n'est pas touchée. */
.wiz-undo { margin-right: 2px; }
.wiz-undo .icon { color: var(--faint); }
.wiz-link { align-self: flex-start; height: 32px; margin-top: 6px; padding: 0 9px 0 6px; background: none; border-color: transparent; color: var(--faint); font-size: 1rem; font-weight: 500; }
.wiz-link .icon { color: var(--faint); }
@media (hover: hover) { .wiz-link:hover:not(:disabled) { background: none; border-color: transparent; color: var(--text); } }

/* « Je choisis moi-même » : un choix à part, sous les trois cartes */
.wiz-or { align-self: stretch; display: flex; align-items: center; gap: 12px; margin: -2px 0; color: var(--faint); font-size: 1rem; }
.wiz-or::before, .wiz-or::after { content: ""; flex: 1; height: 1px; background: var(--line); }
.wiz-own { position: relative; align-self: stretch; display: flex; align-items: center; gap: 16px; padding: 14px 56px 14px 18px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-lg); cursor: pointer; transition: background-color var(--m-out) var(--ease), border-color var(--m-out) var(--ease); }
.wiz-own:hover { border-color: var(--line-strong); background: var(--raised); }
.wiz-own.on { background: var(--accent-soft); border-color: var(--accent); }
.wiz-own input { position: absolute; top: 50%; right: 16px; width: 24px; height: 24px; margin-top: -12px; border-radius: 6px; background-size: 18px; }
.wiz-own .wiz-card-icon { flex: none; margin-bottom: 0; }
.wiz-own.on .wiz-card-icon { background: var(--accent); color: var(--accent-ink); }
.wiz-own-text { display: flex; flex-direction: column; gap: 3px; min-width: 0; }

/* « Posez vos flous » : la liste discrète des flous posés, le réglage du début et de la fin */
.wiz-hand-list { align-self: stretch; display: flex; flex-direction: column; gap: 7px; margin-top: 4px; padding-top: 12px; border-top: 1px solid var(--line); }
.wiz-hand-title { color: var(--dim); font-size: 1rem; }
.wiz-hand-list ul { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; }
.wiz-hand-list li { display: flex; align-items: center; gap: 10px; padding: 6px 8px 6px 6px; background: var(--raised); border-radius: var(--r-md); font-size: 1.0358rem; }
.wiz-hand-list .wiz-thumb { flex: none; width: 60px; border-radius: 6px; }
.wiz-hand-list li strong { display: block; font-weight: 600; }
.wiz-hand-list li small { display: block; color: var(--dim); font-size: .9643rem; }
.wiz-hand-list button.small { flex: none; height: 32px; padding: 0 11px; font-size: 1rem; }
.wiz-hand-list button.icon-btn { width: 32px; padding: 0; }
.wiz-span-window { margin: 0 14px; }
.wiz-panel .wiz-byhand { align-self: stretch; color: var(--dim); }
.wiz-panel .wiz-byhand:not(.warn) .icon { color: var(--faint); }

/* cartes à choix unique : type de vidéo */
.wiz-card input[type="radio"] { appearance: none; -webkit-appearance: none; margin: 0; border-radius: 50%; background: var(--bg); border: 1px solid var(--line-strong); cursor: pointer; transition: border-color var(--m-out) var(--ease), border-width var(--m-out) var(--ease); }
.wiz-card input[type="radio"]:checked { border: 7px solid var(--accent); background: var(--accent-ink); }

.wiz-estimate { color: var(--text); }
.wiz-estimate .icon { color: var(--accent); }
.wiz-measure { display: flex; align-items: center; gap: 9px; min-height: 22px; color: var(--dim); font-size: 1.0358rem; opacity: 0; transition: opacity var(--m-in) var(--ease); }
.wiz-measure.shown { opacity: 1; }
.wiz-notes li { align-items: flex-start; padding: 11px 14px; font-size: 1.1072rem; line-height: 1.45; }
.wiz-notes li > .icon { margin-top: 4px; }
.wiz-notes li.warn > .icon { color: var(--accent); }

/* planche des flous : toute la largeur, la grille défile, les boutons restent visibles */
.wiz-panel.sheet { width: min(1120px, 100%); align-self: stretch; margin: 0 auto; max-height: 100%; }
.wiz-panel.sheet h1 { font-size: 1.8572rem; }
.wiz-panel.sheet .wiz-lead { max-width: none; }
.wiz-panel.sheet .wiz-actions { margin-top: 0; }

/* écrans avec la vidéo : pas de bande vide au-dessus de l'image ; « Retour » en tête des questions.
   La largeur de la vidéo et sa hauteur sont calculées (layout) : vidéo verticale aussi haute que possible. */
.wiz .wiz-main.with-video { justify-content: center; padding: 16px 28px 20px; }
.wiz .wiz-main.with-video .wiz-panel { align-self: stretch; }
.wiz .wiz-stage .stage { align-items: center; }
.wiz-back.in-panel { position: sticky; top: 0; left: auto; z-index: 2; flex: none; margin: 0 0 2px; background: var(--bg); }
.wiz .wiz-under { gap: 10px; }
.wiz .wiz-under .wiz-controls { flex-wrap: wrap; row-gap: 8px; }
.wiz-nav { min-height: 26px; }
.wiz .wiz-timebar { min-width: 40px; }
.wiz-rewind .icon { color: var(--dim); }
.wiz-frames .icon-btn { width: 40px; height: 40px; padding: 0; justify-content: center; }
.wiz-frames .icon-btn .icon { color: var(--dim); }

/* vérification : la règle du jeu en deux lignes, les liens discrets, le bandeau « Flou retiré » */
.wiz-rules { align-self: stretch; margin: 2px 0 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 8px; color: var(--dim); font-size: 1.2143rem; line-height: 1.45; }
.wiz-rules li { display: flex; align-items: flex-start; gap: 12px; padding: 12px 14px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); }
.wiz-rules li > .icon { flex: none; margin-top: 4px; color: var(--accent); }
.wiz-rules strong { color: var(--text); font-weight: 600; }
.wiz-rules.compact { gap: 6px; font-size: 1.0715rem; }
.wiz-rules.compact li { gap: 10px; padding: 8px 11px; }
.wiz-rules.compact li > .icon { margin-top: 3px; }
.wiz-keep-together { white-space: nowrap; }
.wiz-links { display: flex; flex-wrap: wrap; gap: 2px 18px; margin-top: 2px; }
.wiz-links .wiz-link { margin-top: 0; }
.wiz-removed { align-self: stretch; display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; background: var(--raised); border: 1px solid var(--line-strong); border-radius: var(--r-md); font-size: 1.0715rem; animation: rise 200ms var(--ease-enter); }
.wiz-removed p { display: flex; align-items: center; gap: 9px; }
.wiz-removed p > .icon { flex: none; color: var(--face); }
.wiz-removed p strong { font-weight: 600; }
.wiz-removed p small { margin-left: 8px; color: var(--dim); font-size: 1rem; }
.wiz-removed button.small { height: auto; min-height: 34px; padding: 5px 12px; font-size: 1rem; white-space: normal; text-align: left; line-height: 1.3; }
.wiz-removed p button.small { flex: none; }
.wiz-panel .wiz-hint + .wiz-actions { margin-top: 6px; }

/* enregistrement : format, extrait d'essai, relecture oubliée */
.wiz-format { align-self: stretch; display: flex; flex-direction: column; gap: 7px; }
.wiz-format-label { color: var(--dim); font-size: 1rem; }
.wiz-format-choices { display: flex; flex-wrap: wrap; gap: 8px; }
.wiz-format-choices button { height: 40px; padding: 0 14px; border-radius: 10px; font-size: 1.0715rem; }
.wiz-format small { min-height: 20px; font-size: 1rem; }
.wiz-panel .wiz-unwatched { align-self: stretch; align-items: center; color: var(--dim); }
.wiz-panel .wiz-unwatched .icon { margin-top: 0; color: var(--faint); }
.wiz-unwatched span { flex: 1; min-width: 0; }
.wiz-unwatched button.small, .wiz-unchecked button.small { flex: none; height: 32px; padding: 0 12px; font-size: 1rem; }
.wiz-unchecked p span { flex: 1; min-width: 0; }
.wiz-unchecked p.wiz-exists-actions { flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
.wiz-unchecked .mono { overflow-wrap: anywhere; }
.wiz-extract { align-self: stretch; display: flex; flex-direction: column; align-items: flex-start; gap: 8px; padding: 12px 14px; background: rgba(74, 222, 128, .08); border: 1px solid rgba(74, 222, 128, .4); border-radius: var(--r-md); font-size: 1.0715rem; }
.wiz-extract p { display: flex; gap: 9px; }
.wiz-extract p .icon { margin-top: 4px; color: var(--face); }
.wiz-extract-path { font-size: 1rem; overflow-wrap: anywhere; user-select: text; -webkit-user-select: text; }
.wiz-extract button.small { height: 32px; padding: 0 12px; font-size: 1rem; }
.wiz-hint { max-width: 62ch; color: var(--faint); font-size: 1rem; }

/* accueil : liens discrets sous les vidéos récentes */
.wiz-more { margin-top: 6px; }
/* fin : régler d'après les corrections (proposition discrète) */
.wiz-tune { align-self: stretch; display: flex; align-items: center; gap: 12px; margin-top: 10px; color: var(--dim); font-size: 1.0358rem; line-height: 1.45; }
.wiz-tune p { flex: 1; min-width: 0; display: flex; gap: 9px; }
.wiz-tune p .icon { flex: none; margin-top: 3px; color: var(--faint); }
.wiz-tune button.small { flex: none; height: 34px; padding: 0 13px; font-size: 1rem; }
.wiz-panel .wiz-tuned { margin-top: 10px; color: var(--dim); font-size: 1.0358rem; }
.wiz-panel .wiz-tuned .icon { color: var(--face); }

/* fin : retenir ces réglages */
.wiz-keep { align-self: stretch; display: flex; flex-direction: column; align-items: flex-start; gap: 8px; margin-top: 14px; padding-top: 18px; border-top: 1px solid var(--line); }
.wiz-keep button.big { height: auto; min-height: 52px; padding: 8px 20px; white-space: normal; text-align: left; }
.wiz-keep small { max-width: 62ch; color: var(--dim); font-size: 1rem; line-height: 1.45; }

.wiz-drop { width: min(460px, 92vw); font-size: 1rem; }
.wiz-drop p { overflow-wrap: anywhere; line-height: 1.5; }
.wiz-drop p strong { color: var(--text); }
.wiz-drop button { height: 34px; padding: 0 14px; }

@media (max-width: 1280px), (max-height: 800px) {
  .wiz .wiz-main.with-video { padding: 12px 20px 14px; }
  .wiz-rules.compact { font-size: 1.0358rem; }
}
@media (max-width: 1100px) {
  .wiz-undo-label { display: none; }
}
</style>
