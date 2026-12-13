<script setup lang="ts">
// Mode avancé : toute l'interface de montage (timeline, panneau latéral, dialogues).
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import BatchDialog from "./BatchDialog.vue";
import ExportDialog from "./ExportDialog.vue";
import FilePicker from "./FilePicker.vue";
import JobDialog from "./JobDialog.vue";
import Icon from "./Icon.vue";
import Logo from "./Logo.vue";
import MissingVideo from "./MissingVideo.vue";
import NoticeList from "./NoticeList.vue";
import Player from "./Player.vue";
import PresetChoice from "./PresetChoice.vue";
import RemovedBar from "./RemovedBar.vue";
import Shortcuts from "./Shortcuts.vue";
import HelpDialog from "./HelpDialog.vue";
import SidePanel from "./SidePanel.vue";
import Timeline from "./Timeline.vue";
import WelcomeArt from "./WelcomeArt.vue";
import { batch, batchItemText, batchJob, batchRunning, openBatch } from "../batch";
import { followBlur, formatDuration, manualOnly, MANUAL_WARNING, measureEstimate, redo, undo } from "../extras";
import { panels } from "../blurs";
import { dialogOpen, useDialog } from "../dialog";
import { openProject } from "../recovery";
import { addMark, allClear, guided, leave, remaining, remainingList, resume, resumeSweep, review, startQueue, sweepRedo, sweepResume, tallyText, validate } from "../review";
import { begun, OLD_TEXT, sweepOld, unwatchedText } from "../watched";
import {
  addMute, busy, current, deleteSegment, duration, formatTime, job, moveSegment, needsAnalysis, notify, player, project, refresh, saveManual, segments, send,
  seekTime, setMode, splitAtPlayhead, start, state, time,
} from "../store";
import { checking, checkPercent, checkText } from "../exported";

const picker = ref<"" | "open" | "add">("");
const exporting = ref(false);
const missing = computed(() => project.value?.clips.filter((c) => c.missing) ?? []);
const percent = computed(() => (checking.value ? checkPercent.value : job.value ? Math.min(100, Math.round((100 * job.value.done) / Math.max(1, job.value.total))) : 0));
const eta = computed(() => {
  const j = job.value;
  if (!j || j.fps <= 0) return "";
  const s = Math.round((j.total - j.done) / j.fps);
  return s > 90 ? `reste ${Math.round(s / 60)} min` : `reste ${s} s`;
});

// --- Guide en quatre étapes ---------------------------------------------------
// Le guide indique quoi faire maintenant ; il ne verrouille rien : chaque étape est cliquable
// et tous les outils restent utilisables à tout moment.
const steps = [
  { id: 1, label: "Montage" },
  { id: 2, label: "Analyse" },
  { id: 3, label: "Vérification" },
  { id: 4, label: "Export" },
];
const analysing = computed(() => busy.value && job.value?.kind === "analyze");
const analysed = computed(() => segments.value.length > 0 && !needsAnalysis.value);
// Tout à la main (aucun flou automatique) : il n'y a rien à analyser. L'étape « Analyse » quitte le
// guide, et la troisième s'appelle « Vos flous » : on y pose les flous, puis on relit la vidéo.
const byHand = computed(() => manualOnly.value && !needsAnalysis.value && !analysing.value);
const shownSteps = computed(() => (byHand.value ? [steps[0], { id: 3, label: "Vos flous" }, steps[3]] : steps));
/** Numéro affiché d'une étape (les étapes gardent leur identifiant, 1 à 4, même quand « Analyse » n'est pas montrée). */
function stepNumber(id: number): number {
  return shownSteps.value.findIndex((s) => s.id === id) + 1 || id;
}
/** Flous posés à la main dans le projet. */
const handCount = computed(() => Object.values(project.value?.tracks ?? {}).reduce((n, list) => n + list.filter((t) => t.source !== "auto" && !t.disabled).length, 0));
/** « Ajouter un flou » depuis le guide : onglet « Flous », outil de tracé en main. */
function addBlur(): void {
  if (review.mode !== "home") leave();
  state.step = 3;
  state.tab = "zones";
  player.pause();
  state.tool = "manual";
}
// Projet analysé avant la contre-vérification actuelle : « Analyser » ne fait que revoir les flous.
const recheck = computed(() => needsAnalysis.value && !!project.value?.recheck_only);
const recheckText = "Le logiciel peut revoir chacun de ses flous de près : retirer ceux qui n'ont pas lieu d'être (arrière de voiture, panneau, reflet…), chercher l'objet au début et à la fin de chaque flou pour le poser là où il est, et noter chaque flou (sûr, à vérifier, douteux). C'est bien plus court qu'une analyse : rien n'est analysé à nouveau.";
/** Étape déduite de l'état du projet. */
const autoStep = computed(() => {
  if (analysing.value) return 2;
  if (!analysed.value) return 1;
  return allClear.value ? 4 : 3; // relecture à faire, alertes ou signalements : on reste à la vérification
});
const step = computed(() => {
  const chosen = state.step || autoStep.value;
  return byHand.value && chosen === 2 ? 3 : chosen; // « Analyse » n'existe pas quand tout se pose à la main
});
function stepDone(id: number): boolean {
  if (id <= 2) return analysed.value && !analysing.value;
  if (id === 3) return analysed.value && allClear.value;
  return false;
}
function goStep(id: number): void {
  state.step = id;
  if (id === 3) state.tab = "review";
  else if (review.mode !== "home") leave(); // on quitte la vérification guidée en changeant d'étape
}
function analyse(): void {
  state.step = 2;
  void start("/api/analyze");
}
/** Vers la vérification : l'écran de choix, qui met la relecture en avant. Rien ne démarre seul. */
function beginReview(): void {
  if (review.mode !== "home") leave();
  goStep(3);
}
/** Un instant de la vidéo exportée où le contrôle a trouvé quelque chose de net : la vérification,
 *  tête de lecture à cet instant du montage (les instants restent listés en tête de l'onglet). */
function seeFound(at: number): void {
  beginReview();
  player.pause();
  void nextTick(() => seekTime(at));
}
/** La chose à faire maintenant : la relecture, puis les signalements, puis les alertes. */
const nextTodo = computed<"sweep" | "marks" | "alerts" | "">(() => {
  const r = remaining.value;
  return !r.swept ? "sweep" : r.marks ? "marks" : r.risks ? "alerts" : "";
});
function doNext(): void {
  goStep(3);
  if (nextTodo.value === "sweep") resumeSweep();
  else if (nextTodo.value === "marks") startQueue("marks");
  else if (nextTodo.value === "alerts") startQueue("doubt");
}
const nextLabel = computed(() => {
  if (nextTodo.value === "sweep") return sweepResume.value !== null ? "Reprendre la relecture" : "Commencer la relecture";
  if (nextTodo.value === "marks") return remaining.value.marks > 1 ? "Traiter les signalements" : "Traiter le signalement";
  return remaining.value.risks > 1 ? "Regarder les alertes" : "Regarder l'alerte";
});
// un autre projet : le guide repart de l'étape déduite
watch(() => project.value?.path, () => {
  state.step = 0;
  leave();
});

const guide = computed(() => {
  const empty = !segments.value.length;
  const plural = (n: number, one: string, many: string) => `${n} ${n > 1 ? many : one}`;
  if (empty) return { text: "Le montage est vide. Ajoutez un clip pour commencer.", action: "add" };
  switch (step.value) {
    case 1:
      if (recheck.value) return { text: recheckText, action: "analyse" };
      if (byHand.value) return { text: "Coupez ce que vous ne voulez pas garder. Ensuite, posez vos flous : rien n'est flouté automatiquement.", action: "continue" };
      return needsAnalysis.value
        ? { text: "Coupez ce que vous ne voulez pas garder, puis lancez l'analyse.", action: "analyse" }
        : { text: "Le montage est analysé. Si vous ajoutez un passage, il faudra relancer l'analyse.", action: "continue" };
    case 2:
      if (recheck.value) return { text: recheckText, action: "analyse" };
      return needsAnalysis.value
        ? { text: "Des passages gardés n'ont pas encore été analysés : ils sortiraient sans flou.", action: "analyse", warn: true }
        : { text: ["Analyse terminée.", tallyText(), "Vérifiez maintenant le floutage."].filter(Boolean).join(" "), action: "review" };
    case 3:
      if (recheck.value) return { text: recheckText, action: "analyse" };
      if (needsAnalysis.value) return { text: "Analysez d'abord le montage : la vérification porte sur ce que l'analyse a trouvé.", action: "analyse", warn: true };
      if (review.mode === "queue") return { text: "Regardez le passage en boucle et répondez dans le panneau de droite : tout ce qui doit être flouté l'est-il ?", action: "" };
      if (review.mode === "end") return { text: allClear.value ? "Relecture faite : vous pouvez exporter." : "Choisissez la suite dans le panneau de droite.", action: allClear.value ? "toExport" : "" };
      if (review.mode === "sweep") return { text: byHand.value ? "Touche S si quelque chose reste lisible : vous y ajouterez un flou à la fin." : "Cliquez un flou en trop pour le retirer. Touche S si quelque chose reste lisible.", action: "" };
      // tout à la main, aucun flou posé : c'est par là qu'on commence
      if (byHand.value && !handCount.value) return { text: `${MANUAL_WARNING} Arrêtez la vidéo sur ce qu'il faut cacher, puis ajoutez un flou.`, action: "addBlur" };
      return { text: byHand.value && !allClear.value ? `${plural(handCount.value, "flou posé", "flous posés")}. ${todoText(plural)}` : todoText(plural), action: allClear.value ? "toExport" : "todo" };
    default:
      if (recheck.value) return { text: recheckText, action: "analyse" };
      if (needsAnalysis.value) return { text: "Des passages gardés n'ont pas encore été analysés : ils sortiraient sans flou.", action: "analyse", warn: true };
      return allClear.value
        ? { text: "Relecture faite : vous pouvez exporter.", action: "export" }
        : { text: `Avant d'exporter : ${remainingList().join(", ")}.`, action: "resume", warn: true };
  }
});
/** Étape 3 : ce qui reste vraiment, en une phrase. */
function todoText(plural: (n: number, one: string, many: string) => string): string {
  const r = remaining.value;
  const parts: string[] = [];
  if (!r.swept && sweepRedo.value) parts.push("Des flous ont été retirés après votre relecture : regardez la vidéo à nouveau.");
  else if (!r.swept && sweepOld.value) parts.push(OLD_TEXT);
  else if (!r.swept) parts.push(begun.value && unwatchedText.value ? `${unwatchedText.value} à regarder avant d'exporter.` : "Regardez la vidéo une fois avant d'exporter.");
  if (r.marks) parts.push(`${plural(r.marks, "signalement", "signalements")} à traiter.`);
  if (r.risks) parts.push(`${plural(r.risks, "alerte", "alertes")} à regarder.`);
  return parts.length ? parts.join(" ") : "Relecture faite : vous pouvez exporter.";
}

async function picked(path: string): Promise<void> {
  const mode = picker.value;
  picker.value = "";
  if (mode === "open") await openProject(path);
  else await send("POST", "/api/clips", { path });
  void refresh();
}

function muteMark(): void {
  if (state.muteIn === null) {
    state.muteIn = time.value;
    notify("Début du son coupé posé. Placez la tête de lecture à la fin puis cliquez « Couper le son : fin » (ou M).");
  } else {
    const from = state.muteIn;
    state.muteIn = null;
    void addMute(from, time.value);
  }
}

// --- Objet désigné à la main (compteur, téléphone, GPS…) --------------------
const quickNames = ["compteur", "téléphone", "GPS"];
const objectName = ref("");
/** Noms des objets déjà désignés dans le clip du rectangle en attente. */
const existingObjects = computed(() => {
  const clip = state.pendingDash?.clip;
  const tracks = clip ? (project.value?.tracks[clip] ?? []) : [];
  return [...new Set(tracks.filter((t) => t.kind === "dash").map((t) => t.name))];
});
/** Nom retenu : celui d'un objet existant s'il ne diffère que par la casse, sinon le texte saisi. */
const chosenName = computed(() => {
  const typed = objectName.value.trim();
  return existingObjects.value.find((n) => n.toLowerCase() === typed.toLowerCase()) ?? typed;
});
const replaces = computed(() => !!chosenName.value && existingObjects.value.includes(chosenName.value));
watch(() => state.pendingDash, (pending) => {
  // premier objet du clip : « compteur » proposé ; ensuite le nom est à donner
  if (pending) objectName.value = existingObjects.value.length ? "" : "compteur";
});
function capital(name: string): string {
  return name.charAt(0).toUpperCase() + name.slice(1);
}

async function dashChoice(mode: "track" | "fixed" | "cancel"): Promise<void> {
  const pending = state.pendingDash;
  const label = chosenName.value;
  if (mode !== "cancel" && !label) return;
  state.pendingDash = null;
  if (!pending || mode === "cancel") return;
  await start("/api/dash", { ...pending, mode, label, direction: "both" });
}

// --- Flou ajouté à la main : il suit ce qui est entouré, ou reste fixe ----------
/** Suivi lancé depuis le dialogue : clip du flou à sélectionner à la fin, et retour à la boucle de vérification. */
let followed: { clip: string; guided: boolean } | null = null;
// les deux questions posées après un tracé : comportement commun des dialogues ; Échap annule le
// tracé (rien n'est ajouté ni retiré), Entrée choisit le bouton qui a le focus
const dashBox = ref<HTMLDivElement>();
const blurBox = ref<HTMLDivElement>();
useDialog(dashBox, { open: () => !!state.pendingDash, escape: () => void dashChoice("cancel"), initial: "input[type='text']" });
useDialog(blurBox, { open: () => !!state.pendingBlur, escape: () => void blurChoice("cancel"), initial: "button.primary" }); // Entrée = le choix par défaut

async function blurChoice(mode: "follow" | "fixed" | "cancel"): Promise<void> {
  const pending = state.pendingBlur;
  state.pendingBlur = null;
  if (!pending) return;
  const retry = () => {
    // vérification guidée : on reste sur « Il manque un flou », prêt pour un nouveau tracé
    if (pending.guided && review.sub === "missing") state.tool = "manual";
  };
  if (mode === "cancel") return retry();
  if (mode === "follow") {
    followed = { clip: pending.clip, guided: pending.guided };
    await followBlur(pending.clip, pending.time, pending.box, pending.start, pending.end);
    if (!busy.value) {
      followed = null; // refusé par le moteur : son message est affiché
      retry();
    }
    return;
  }
  await saveManual(pending.clip, pending.fixed);
  if (pending.guided) {
    notify("Flou ajouté sur tout le passage. Regardez la boucle : si l'objet bouge, retracez-le à un autre instant avec « Déplacer ici… » dans l'onglet « Flous ».");
    resume();
  } else {
    state.tab = "zones"; // le flou est sélectionné : son début et sa fin se règlent là
    notify("Flou ajouté pour 2 s. Réglez son début et sa fin dans l'onglet « Flous » : « Début = cette image », « Fin = cette image ».");
  }
}

// Fin d'un traitement court : le suivi d'un flou ajouté et la mesure de vitesse n'ont pas besoin
// d'un écran de résultat. Leur dialogue se ferme seul ; en cas d'échec il reste, avec le message.
watch(() => job.value?.state, (now, before) => {
  const j = job.value;
  if (before !== "running" || !j || now === "running") return;
  if (j.kind === "follow") {
    const from = followed;
    followed = null;
    if (j.state === "done") {
      state.jobOpen = false;
      state.jobFinished = false;
      if (from && j.created !== null && j.created !== undefined) state.selectedTrack = { clip: from.clip, id: j.created };
      notify(`${j.message} ${from?.guided ? "Regardez la boucle : s'il ne couvre pas tout, ajoutez-en un autre." : "Il est sélectionné : réglez-le dans l'onglet « Flous »."}`);
      if (from?.guided) resume();
      else if (from) state.tab = "zones"; // le flou est sélectionné : il se règle (et se raccourcit) là
    } else if (from?.guided && review.sub === "missing") state.tool = "manual";
  } else if (j.kind === "estimate" && j.state === "done") {
    state.jobOpen = false; // le résultat s'affiche à côté du bouton « Analyser »
    state.jobFinished = false;
  }
});

// --- Estimation de la durée d'analyse -------------------------------------------
const estimateText = computed(() => {
  const e = project.value?.estimate;
  if (!e) return "";
  const speed = e.fps > 0 ? `, à ${e.fps.toFixed(1).replace(".", ",")} images par seconde` : "";
  return `Analyse : ${formatDuration(e.seconds)}${speed}`;
});

// --- File d'attente : plusieurs vidéos analysées à la suite ---------------------------------
// Elle a son propre dialogue. Tant qu'elle tourne, le moteur est occupé : le bouton de la barre
// du haut et l'indicateur (ligne de guide, ou écran d'accueil sans projet) disent où elle en est.
const batchLabel = computed(() => {
  const item = batchJob.value?.item;
  if (batchRunning.value) return item ? `File : vidéo ${item[0]} sur ${item[1]}` : "File en cours…";
  return batch.last ? "Résultat de la file" : "File d'attente…";
});
/** Libellé de l'indicateur de progression : pour la file, la vidéo en cours plutôt que l'étape technique. */
const jobLabel = computed(() => (batchRunning.value ? `File d'attente · ${batchItemText.value}` : checking.value ? "Contrôle de la vidéo exportée" : (job.value?.label ?? "")));
function openJob(): void {
  if (job.value?.kind === "batch") openBatch();
  else state.jobOpen = true;
}
/** Ouvre une vidéo analysée par la file, depuis la liste des résultats. */
async function openAnalysed(path: string): Promise<void> {
  if (await openProject(path)) void refresh();
}

/** « Annuler » de l'indicateur réduit : l'analyse et l'export demandent une confirmation, dans le dialogue. */
function cancelJob(): void {
  const kind = job.value?.kind;
  if (kind === "batch") openBatch(true);
  else if (checking.value) void send("POST", "/api/cancel"); // vidéo écrite : seul le contrôle est passé
  else if (kind === "analyze" || kind === "render") {
    state.jobConfirm = true;
    state.jobOpen = true;
  } else void send("POST", "/api/cancel");
}

/** Pendant la relecture, les alertes et les signalements, le montage ne se modifie pas : aucun risque de couper par erreur. */
const locked = computed(() => guided.value);
const lockedTip = "Quittez la vérification pour modifier le montage";
const muteTip = "Couper le son d'un passage : posez le début, puis la fin (M)";

/** Vers le mode simple : la vérification guidée en cours est quittée, le projet reste ouvert. */
function toSimple(): void {
  leave();
  state.tool = "none";
  state.pendingDash = null;
  state.pendingBlur = null;
  review.sheet = false;
  if (review.speed > 1) review.speed = 1; // l'assistant ne propose que « Normal » et « Ralenti »
  setMode("simple");
}

function onKey(event: KeyboardEvent): void {
  const target = event.target as HTMLElement;
  if (target.tagName === "INPUT" || target.tagName === "SELECT" || target.tagName === "TEXTAREA") return;
  if (dialogOpen() || picker.value || exporting.value || state.pendingDash || state.pendingBlur || review.sheet || state.jobOpen || panels.shortcuts || panels.help || batch.open) return; // un dialogue est ouvert
  if (event.key === "?" && !event.ctrlKey && !event.metaKey) {
    event.preventDefault();
    panels.shortcuts = true;
    return;
  }
  // S pose un signalement pendant la relecture, même pendant un traitement (aperçu net en préparation…) :
  // le moteur l'accepte, il ne touche pas aux flous
  if ((event.key === "s" || event.key === "S") && review.mode === "sweep" && !event.ctrlKey && !event.metaKey && !event.altKey) {
    void addMark();
    return;
  }
  if (busy.value) return;
  if (event.ctrlKey || event.metaKey || event.altKey) return; // Ctrl+Z, Ctrl+C… ne sont pas des raccourcis de montage
  // Entrée répond « Oui, c'est bon » à l'alerte ou au signalement affiché, S pose un signalement pendant la relecture
  if (event.key === "Enter" && review.mode === "queue" && target.tagName !== "BUTTON" && target.tagName !== "A") {
    event.preventDefault();
    void validate();
    return;
  }
  if ((event.key === "s" || event.key === "S") && review.mode === "sweep") {
    void addMark();
    return;
  }
  if (locked.value) return; // C, Suppr et M sont neutralisés pendant la vérification guidée
  if (event.key === "c" || event.key === "C") void splitAtPlayhead();
  else if ((event.key === "Delete" || event.key === "Backspace") && state.selected >= 0) void deleteSegment(state.selected);
  else if (event.key === "m" || event.key === "M") muteMark();
}

// --- Vidéo verticale (1440 × 2560…) -----------------------------------------------
// La vidéo prend toute la hauteur de la fenêtre ; la consigne, les barres « Lecture » et
// « Montage », la légende et la timeline passent à sa droite au lieu de la réduire par-dessous.
const left = ref<HTMLDivElement>();
const portrait = computed(() => {
  const c = current.value?.clip;
  return !!c && c.height > c.width * 1.05;
});
const stageWidth = ref(0);
function layout(): void {
  const el = left.value;
  const c = current.value?.clip;
  if (!el || !c || !portrait.value) return;
  const style = getComputedStyle(el);
  const padX = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  const padY = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  const height = el.clientHeight - padY;
  const width = el.clientWidth - padX;
  const side = Math.min(600, Math.max(520, width * 0.45)); // place gardée à droite : commandes et timeline
  stageWidth.value = Math.round(Math.max(180, Math.min((height * c.width) / c.height, width - side - 14)));
}
const resizer = new ResizeObserver(layout);
watch(portrait, () => void nextTick(layout));
watch(() => [current.value?.clip.width, current.value?.clip.height], () => void nextTick(layout));
watch(left, (el, before) => {
  if (before) resizer.unobserve(before);
  if (el) resizer.observe(el);
});

onMounted(() => {
  window.addEventListener("keydown", onKey);
  // le mode avancé s'ouvre sur l'aperçu du flou ; « Voir les contours », sous la vidéo, pour les régler
  if (review.mode === "home") state.preview = "blur";
});
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey);
  resizer.disconnect();
  panels.shortcuts = false;
  panels.help = false;
});
</script>

<template>
  <div class="app">
    <header class="top">
      <h1 class="sr-only">Flouto, mode avancé</h1>
      <span class="brand"><Logo /><strong>Flouto</strong></span>
      <span v-if="project" class="project" :title="project.path">{{ project.name }}</span>
      <nav v-if="project" class="steps" aria-label="Étapes">
        <button
          v-for="(s, i) in shownSteps" :key="s.id" class="step" :class="{ current: step === s.id, done: stepDone(s.id) }"
          :aria-current="step === s.id ? 'step' : undefined" :title="`Étape ${i + 1} : ${s.label}`" @click="goStep(s.id)"
        >
          <span class="step-num"><Icon v-if="stepDone(s.id)" name="check" :size="12" /><template v-else>{{ i + 1 }}</template></span>
          <span class="step-label">{{ s.label }}</span>
        </button>
      </nav>
      <span class="spacer"></span>
      <span v-if="project" class="joined history">
        <button
          class="icon-btn" :disabled="busy || !project.history?.undo" :title="project.history?.undo ? `Annuler : ${project.history.undo} (Ctrl+Z)` : 'Rien à annuler'"
          :aria-label="project.history?.undo ? `Annuler : ${project.history.undo}` : 'Annuler (rien à annuler)'" @click="undo()"
        ><Icon name="undo" /></button>
        <button
          class="icon-btn" :disabled="busy || !project.history?.redo" :title="project.history?.redo ? `Rétablir : ${project.history.redo} (Ctrl+Y)` : 'Rien à rétablir'"
          :aria-label="project.history?.redo ? `Rétablir : ${project.history.redo}` : 'Rétablir (rien à rétablir)'" @click="redo()"
        ><Icon name="redo" /></button>
      </span>
      <button class="icon-btn" data-help title="Aide : diagnostic, utilisation hors ligne, à propos" aria-label="Aide : diagnostic, utilisation hors ligne, à propos" @click="panels.help = true"><Icon name="info" /></button>
      <button class="icon-btn keys-btn" title="Raccourcis clavier (?)" aria-label="Raccourcis clavier" @click="panels.shortcuts = true">?</button>
      <!-- fenêtre étroite (moins de 1 100 px) : ces boutons ne montrent plus que leur icône ; leur nom
           reste lu par les lecteurs d'écran et s'affiche en infobulle -->
      <button class="top-btn" :disabled="busy" title="Ouvrir une vidéo ou un projet" @click="picker = 'open'"><Icon name="folder" /><span class="top-label">Ouvrir…</span></button>
      <button v-if="project" class="top-btn" :disabled="busy" title="Ajouter un clip au montage" @click="picker = 'add'"><Icon name="plus" /><span class="top-label">Ajouter un clip…</span></button>
      <button
        class="batch-btn" :class="{ on: batchRunning }" data-batch
        :aria-label="batchRunning ? `${batchLabel} : afficher la file` : batch.last ? 'Résultat de la dernière file d\'attente' : 'File d\'attente : analyser plusieurs vidéos à la suite'"
        :title="batchRunning ? 'Des vidéos sont en cours d\'analyse : afficher la file' : batch.last ? 'Afficher le résultat de la dernière file' : 'Analyser plusieurs vidéos à la suite, sans rester devant l\'écran'"
        @click="openBatch()"
      ><span v-if="batchRunning" class="spinner small"></span><Icon v-else name="layers" /><span class="batch-btn-label"><template v-if="batchRunning && batchJob?.item">File : <span class="batch-btn-long">vidéo </span>{{ batchJob.item[0] }} sur {{ batchJob.item[1] }}</template><template v-else>{{ batchLabel }}</template></span></button>
      <button class="mode-switch" title="L'assistant pas à pas, une question à la fois. Le projet ouvert est conservé." data-to-simple @click="toSimple"><Icon name="steps" /><span class="top-long">Passer en mode simple</span><span class="top-short" aria-hidden="true">Mode simple</span></button>
    </header>

    <Transition name="toast">
      <div v-if="state.toast" class="toast" :class="state.toastKind" :role="state.toastKind === 'error' ? 'alert' : 'status'" title="Cliquer pour fermer" @click="state.toast = ''">
        <Icon :name="state.toastKind === 'error' ? 'alert' : 'info'" />
        <span class="toast-text">{{ state.toast }}</span>
        <button class="icon-btn bare" aria-label="Fermer le message"><Icon name="close" :size="14" /></button>
      </div>
    </Transition>

    <main v-if="project" class="work">
      <div ref="left" class="left" :class="{ portrait }" :style="portrait && stageWidth ? { '--stage-w': `${stageWidth}px` } : undefined">
        <!-- avis du moteur sur le projet (vidéo redressée, projet retrouvé ou rangé ailleurs) : à lire une fois -->
        <NoticeList />
        <MissingVideo v-if="missing.length" :clips="missing" />
        <div v-else-if="project.mismatch && !project.conform" class="banner">
          <Icon name="alert" />
          <div>
            Les clips du montage n'ont pas tous la même résolution ou la même fréquence d'images. Comment les assembler ?
            <span class="row">
              <button :disabled="busy" @click="send('PUT', '/api/settings', { conform: 'first' })">Aligner sur le premier clip</button>
              <button :disabled="busy" @click="send('PUT', '/api/settings', { conform: 'largest' })">Aligner sur la plus grande résolution et la plus haute fréquence</button>
            </span>
            <small class="dim">Mise à l'échelle avec bandes noires si le rapport d'image diffère ; images dupliquées ou supprimées si la fréquence diffère.</small>
          </div>
        </div>
        <!-- Guide : une phrase sur ce qu'il y a à faire maintenant, et le bouton de l'action suivante -->
        <div class="guide" :class="{ warn: guide.warn && !busy }">
          <template v-if="job && job.state === 'running'">
            <button class="job" title="Afficher le détail de la progression" @click="openJob">
              <span class="job-text">
                <span class="job-label">{{ jobLabel }}</span>
                <span class="job-num">{{ percent }} %</span>
                <span class="job-meta"><template v-if="checking">{{ checkText }}</template><template v-else><template v-if="job.fps">{{ job.fps }} i/s</template><template v-if="job.fps && eta"> · </template><template v-if="eta">{{ eta }}</template></template></span>
              </span>
              <span class="bar"><span :style="{ transform: `scaleX(${percent / 100})` }"></span></span>
            </button>
            <button data-job-cancel @click="cancelJob">{{ checking ? "Passer le contrôle" : "Annuler" }}</button>
          </template>
          <template v-else-if="job && state.jobFinished">
            <button class="job done" :class="job.state" title="Afficher le résultat" @click="state.jobOpen = true">
              <Icon :name="job.state === 'done' ? 'check' : 'alert'" />
              <span class="job-label">{{ job.state === "error" ? "Le traitement a échoué" : job.state === "cancelled" ? "Traitement annulé" : "Traitement terminé" }} : afficher le résultat</span>
            </button>
          </template>
          <!-- relecture : après un clic qui retire un flou, la ligne propose la suite, sans rien bloquer -->
          <RemovedBar v-else-if="state.lastRemoved" />
          <template v-else>
            <span class="guide-step">Étape {{ stepNumber(step) }}</span>
            <p class="guide-text">{{ guide.text }}</p>
            <button v-if="guide.action === 'add'" class="primary" @click="picker = 'add'"><Icon name="plus" />Ajouter un clip…</button>
            <button v-else-if="guide.action === 'addBlur'" class="primary" data-next="add-blur" @click="addBlur"><Icon name="plus" />Ajouter un flou</button>
            <template v-else-if="guide.action === 'analyse'">
              <span v-if="estimateText" class="estimate" title="Durée estimée d'après la vitesse mesurée sur quelques images, avec les réglages actuels"><Icon name="clock" />{{ estimateText }}</span>
              <button v-else title="Mesurer la vitesse de l'analyse sur quelques images pour savoir combien de temps elle prendra. Quelques secondes." @click="measureEstimate()"><Icon name="clock" />Estimer la durée</button>
              <button class="primary" title="Détecter les visages et les plaques dans les passages gardés qui ne l'ont pas encore été" @click="analyse"><Icon name="scan" />Analyser</button>
            </template>
            <button v-else-if="guide.action === 'continue'" class="primary" @click="goStep(autoStep)">Continuer<Icon name="arrowRight" /></button>
            <button v-else-if="guide.action === 'review'" class="primary" @click="beginReview">Vérifier le floutage<Icon name="arrowRight" /></button>
            <button v-else-if="guide.action === 'todo'" class="primary" data-next @click="doNext">{{ nextLabel }}<Icon name="arrowRight" /></button>
            <button v-else-if="guide.action === 'toExport'" class="primary" @click="goStep(4)">Passer à l'export<Icon name="arrowRight" /></button>
            <template v-else-if="guide.action === 'resume'">
              <button @click="exporting = true">Exporter quand même…</button>
              <button class="primary" data-next @click="doNext">{{ nextLabel }}<Icon name="arrowRight" /></button>
            </template>
            <button v-else-if="guide.action === 'export'" class="primary" @click="exporting = true"><Icon name="export" />Exporter…</button>
          </template>
        </div>
        <!-- là où on lance l'analyse : le préréglage, avec son avertissement -->
        <div v-if="guide.action === 'analyse' && !busy && !(job && state.jobFinished)" class="analysis-bar"><PresetChoice compact /></div>
        <Player />
        <div class="tools" role="group" aria-labelledby="group-montage">
          <span id="group-montage" class="group-name">Montage</span>
          <button :disabled="busy || locked" :title="locked ? lockedTip : 'Couper le passage à la tête de lecture (C)'" @click="splitAtPlayhead"><Icon name="scissors" />Couper ici</button>
          <button :disabled="busy || locked || state.selected < 0" :title="locked ? lockedTip : 'Supprimer le passage sélectionné (Suppr)'" @click="deleteSegment(state.selected)"><Icon name="trash" />Supprimer le passage</button>
          <span class="joined">
            <button :disabled="busy || locked || state.selected <= 0" :title="locked ? lockedTip : 'Déplacer le passage sélectionné vers le début'" @click="moveSegment(state.selected, -1)"><Icon name="arrowLeft" />Déplacer à gauche</button>
            <button :disabled="busy || locked || state.selected < 0 || state.selected >= project.timeline.length - 1" :title="locked ? lockedTip : 'Déplacer le passage sélectionné vers la fin'" @click="moveSegment(state.selected, 1)">Déplacer à droite<Icon name="arrowRight" /></button>
          </span>
          <button class="mute-btn" :class="{ on: state.muteIn !== null }" :disabled="busy || locked" :title="locked ? lockedTip : muteTip" @click="muteMark"><Icon name="volumeOff" />{{ state.muteIn === null ? "Couper le son : début" : "Couper le son : fin" }}</button>
          <span class="spacer"></span>
          <span class="dim total">Durée du montage : <span class="mono">{{ formatTime(duration) }}</span></span>
          <label class="dim zoom" title="Zoom de la timeline (tout à gauche : tout le montage visible)"><Icon name="zoom" /><span>Zoom</span> <input v-model.number="state.zoom" type="range" min="0" max="400" step="5" aria-label="Zoom de la timeline" /></label>
        </div>
        <Timeline />
      </div>
      <SidePanel />
    </main>

    <main v-else-if="state.loaded" class="welcome">
      <WelcomeArt />
      <h1>Flouto</h1>
      <p class="lead">Floutage automatique des visages, des plaques et du compteur, avec un montage simple. Tout reste sur cette machine.</p>
      <button class="primary large" :disabled="busy" @click="picker = 'open'"><Icon name="folder" />Ouvrir une vidéo ou un projet…</button>
      <!-- sans projet ouvert, pas de ligne de guide : la file en cours se montre ici -->
      <div v-if="batchRunning && job" class="guide welcome-job">
        <button class="job" title="Afficher le détail de la file" @click="openJob">
          <span class="job-text">
            <span class="job-label">{{ jobLabel }}</span>
            <span class="job-num">{{ percent }} %</span>
            <span class="job-meta"><template v-if="eta">{{ eta }}</template></span>
          </span>
          <span class="bar"><span :style="{ transform: `scaleX(${percent / 100})` }"></span></span>
        </button>
        <button @click="cancelJob">Annuler</button>
      </div>
      <button v-else class="quiet welcome-batch" data-batch-welcome @click="openBatch()"><Icon name="layers" />{{ batch.last ? "Voir le résultat de la dernière file" : "Analyser plusieurs vidéos à la suite…" }}</button>
      <ul class="points">
        <li><Icon name="face" />Visages</li>
        <li><Icon name="plate" />Plaques</li>
        <li><Icon name="gauge" />Compteur</li>
        <li><Icon name="scissors" />Montage simple</li>
        <li><Icon name="lock" />Aucun envoi en ligne</li>
      </ul>
    </main>

    <main v-else class="welcome loading">
      <span class="spinner large"></span>
      <p class="dim">Connexion au moteur…</p>
    </main>

    <Transition name="modal">
      <FilePicker v-if="picker" :title="picker === 'open' ? 'Ouvrir une vidéo ou un projet' : 'Ajouter un clip au montage'" @pick="picked" @close="picker = ''" />
    </Transition>
    <Transition name="modal">
      <JobDialog v-if="job && state.jobOpen && job.kind !== 'batch'" @review="beginReview" @seek="seeFound" />
    </Transition>
    <Transition name="modal">
      <BatchDialog v-if="batch.open" @open="openAnalysed" />
    </Transition>
    <Transition name="modal">
      <ExportDialog v-if="exporting" @close="exporting = false" />
    </Transition>
    <Transition name="modal">
      <Shortcuts v-if="panels.shortcuts" @close="panels.shortcuts = false" />
      <HelpDialog v-if="panels.help" @close="panels.help = false" />
    </Transition>
    <Transition name="modal">
      <div v-if="state.pendingDash" class="modal">
        <div ref="dashBox" class="dialog" role="dialog" tabindex="-1" aria-modal="true" aria-labelledby="dash-title">
          <h2 id="dash-title"><Icon name="target" :size="18" />Flouter un objet</h2>
          <label>Quel est cet objet ?
            <span class="row quick">
              <button v-for="n in quickNames" :key="n" type="button" class="small" :class="{ on: chosenName.toLowerCase() === n.toLowerCase() }" @click="objectName = n">{{ capital(n) }}</button>
              <input v-model="objectName" type="text" maxlength="40" spellcheck="false" placeholder="Autre nom" aria-label="Nom de l'objet" />
            </span>
          </label>
          <p v-if="replaces" class="note warn"><Icon name="alert" />« {{ chosenName }} » existe déjà dans ce clip : son flou sera remplacé à partir de cette image.</p>
          <p v-else-if="!chosenName" class="note"><Icon name="info" />Donnez un nom à l'objet pour continuer.</p>
          <p>Que faire du rectangle que vous venez de tracer ?</p>
          <div class="choices">
            <button class="primary" :disabled="!chosenName" @click="dashChoice('track')"><span>Suivre l'objet<small>Il est suivi image par image, vers l'avant et l'arrière, tant que le logiciel le voit. S'il le perd (coupure, objet caché), le flou s'arrête et une alerte vous demande de le remontrer. À choisir s'il bouge dans l'image.</small></span></button>
            <button :disabled="!chosenName" @click="dashChoice('fixed')"><span>Flou fixe<small>Le même rectangle sur tout le clip. À choisir si l'objet ne bouge pas dans l'image (caméra fixée à la moto, cadrage constant).</small></span></button>
          </div>
          <div class="row end"><button @click="dashChoice('cancel')">Annuler</button></div>
        </div>
      </div>
    </Transition>
    <Transition name="modal">
      <div v-if="state.pendingBlur" class="modal">
        <div ref="blurBox" class="dialog" role="dialog" tabindex="-1" aria-modal="true" aria-labelledby="blur-title">
          <h2 id="blur-title"><Icon name="plus" :size="18" />Ajouter un flou</h2>
          <p>Que faire du rectangle que vous venez de tracer ?</p>
          <div class="choices">
            <button class="primary" @click="blurChoice('follow')"><span>Suivre ce que j'ai entouré<small>Le flou suit ce que vous avez entouré, image par image, dans tout ce passage du montage. Il s'arrête seul à un changement de plan. À choisir pour une personne, une plaque, tout ce qui bouge dans l'image.</small></span></button>
            <button @click="blurChoice('fixed')"><span>Flou fixe<small>{{ state.pendingBlur.guided ? "Le même rectangle, immobile, pendant tout le passage vérifié." : "Le même rectangle, immobile, pendant 2 s. Vous réglerez son début et sa fin dans l'onglet « Flous »." }}</small></span></button>
          </div>
          <div class="row end"><button @click="blurChoice('cancel')">Annuler</button></div>
        </div>
      </div>
    </Transition>
  </div>
</template>

<style>
/* === 12 points : barre « Montage », vidéo verticale === */
.tools { flex-wrap: wrap; row-gap: 6px; }
.tools .zoom input { width: 84px; }
/* la durée du montage est déjà affichée sous la vidéo (« / 00:08.00 ») : elle ne s'ajoute ici
   que sur les grands écrans, pour garder la barre « Montage » sur une ligne */
@media (max-width: 1600px) { .tools .total { display: none; } }
@media (max-width: 1280px) {
  .tools button { padding: 0 8px; }
  .tools .zoom input { width: 64px; }
}
.keys-btn { font-weight: 650; font-size: 1rem; color: var(--dim); }
/* file d'attente : bouton de la barre du haut, indicateur de l'écran d'accueil */
.batch-btn { flex: none; white-space: nowrap; }
.batch-btn .spinner { margin: 0 2px; }
/* fenêtre étroite : l'icône seule au repos, « File : 1 sur 3 » pendant la file ; le nom du logiciel ne se replie pas */
.top .brand, .top .icon-btn { flex: none; white-space: nowrap; }
@media (max-width: 1420px) {
  .batch-btn:not(.on) .batch-btn-label, .batch-btn.on .batch-btn-long { display: none; }
  .batch-btn:not(.on) { width: 32px; padding: 0; }
}
/* En-tête replié sous 1 100 px de large : les étapes gardent leur numéro, « Ouvrir… » et
   « Ajouter un clip… » leur icône (le nom reste lu par les lecteurs d'écran, l'infobulle le
   montre), « Passer en mode simple » devient « Mode simple ». Tous les boutons restent dans la
   fenêtre jusqu'à 750 px de large. */
/* Fenêtre basse (petit écran, zoom à 200 %…) : la vidéo garde une hauteur utile, jamais 0 × 0 ;
   la colonne de gauche défile pour atteindre la barre « Montage » et la timeline. */
@media (max-height: 700px) {
  .work > .left:not(.portrait) { overflow-y: auto; }
  .work > .left:not(.portrait) > .player { flex: 1 0 auto; }
  .work > .left:not(.portrait) .stage { flex: 1 0 180px; min-height: 180px; }
}
.top-short { display: none; }
@media (max-width: 1100px) {
  .top .step-label, .top .top-label, .top .top-long { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
  .top .top-short { display: inline; }
  .top .top-btn { width: 32px; padding: 0; }
  .top .step { padding: 0 6px; }
  .top .step + .step { margin-left: 8px; }
  .top .step + .step::before { left: -7px; width: 6px; }
  .top { gap: 6px; padding: 0 10px; }
  .top .mode-switch { margin-left: 0; padding: 0 7px; }
  /* barre « Lecture » : le minutage n'est jamais recouvert, le volume passe à la ligne s'il le faut */
  .left .transport { flex-wrap: wrap; row-gap: 6px; }
  .left .transport .timecode { flex: 1 0 auto; }
}
.welcome .welcome-job { align-self: stretch; text-align: left; }
.welcome .welcome-batch { height: 32px; color: var(--dim); }
.welcome .welcome-batch .icon { color: var(--faint); }
/* Vidéo verticale : la vidéo occupe toute la hauteur ; la consigne, les barres « Lecture » et
   « Montage », la légende et la timeline se rangent dans la colonne à sa droite. */
.left.portrait {
  display: grid; grid-template-columns: var(--stage-w, 40%) minmax(0, 1fr);
  grid-template-rows: repeat(7, auto) minmax(0, 1fr); gap: 10px 16px;
}
.left.portrait > .player { display: contents; }
.left.portrait .stage { grid-column: 1; grid-row: 1 / 9; }
/* La timeline suit directement les barres ; la place restante, s'il y en a, est en bas. */
.left.portrait > .timeline { grid-column: 2; grid-row: 7; }
.left.portrait > :not(.player), .left.portrait .transport, .left.portrait .legend { grid-column: 2; min-width: 0; }
.left.portrait .timecode { flex: 1 0 150px; }
.left.portrait .legend { grid-column: 2; min-width: 0; }
.left.portrait .legend { height: auto; flex-wrap: wrap; white-space: normal; overflow: visible; }
.left.portrait .legend-tip { margin-left: 0; }
.left.portrait .transport, .left.portrait .tools { padding: 8px 10px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); }
.left.portrait .group-name { flex-basis: 100%; }
.left.portrait .guide { flex-wrap: wrap; }
.left.portrait .guide-text { flex-basis: 200px; }
/* bandeau après un retrait : sur une ligne sous la vidéo horizontale (elle ne bouge pas), replié à côté de la vidéo verticale */
.left.portrait .removed-bar { flex-wrap: wrap; }
.left.portrait .removed-bar .spacer { display: none; }
</style>
