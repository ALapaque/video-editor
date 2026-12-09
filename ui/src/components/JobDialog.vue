<script setup lang="ts">
// Dialogue de progression : il s'ouvre au lancement d'un traitement (aperçu, analyse, suivi,
// export), se réduit à l'indicateur de la ligne de guide, et montre le résultat à la fin.
// Le traitement continue qu'il soit ouvert ou réduit.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { job, project, send, state } from "../store";
import { checkCount, checking, checkPercent, CHECKING_TEXT } from "../exported";
import ExportCheck from "./ExportCheck.vue";
import Icon from "./Icon.vue";

const emit = defineEmits<{ review: []; seek: [time: number] }>();
const box = ref<HTMLDivElement>();
const confirming = ref(false);
let opener: Element | null = null;

const j = computed(() => job.value!);
const running = computed(() => j.value.state === "running");
const percent = computed(() => (checking.value ? checkPercent.value : Math.min(100, Math.round((100 * j.value.done) / Math.max(1, j.value.total)))));
const downloading = computed(() => j.value.stage === "download");
const eta = computed(() => {
  if (j.value.fps <= 0) return "";
  const s = Math.round((j.value.total - j.value.done) / j.value.fps);
  if (s > 90) return `environ ${Math.round(s / 60)} min`;
  return `${s} s`;
});
/** Nom de l'objet suivi (donné par le moteur). */
const objectName = computed(() => j.value.object ?? "");
const title = computed(() => {
  switch (j.value.kind) {
    case "proxy": return "Préparation de l'aperçu";
    case "analyze": return "Analyse du montage";
    case "dash": return objectName.value ? `Suivi de l'objet « ${objectName.value} »` : "Suivi d'un objet";
    case "render": return "Export de la vidéo";
    case "follow": return "Suivi du flou ajouté";
    case "estimate": return "Estimation de la durée d'analyse";
    case "profile": return "Application de votre profil";
    case "contour": return "Contour précis";
    case "dataset": return "Images d'entraînement";
    default: return "Traitement en cours";
  }
});
/** Étape en cours, en clair : les identifiants de clip sont remplacés par le nom du fichier. */
const phase = computed(() => {
  if (downloading.value) return `${j.value.label} (une seule fois, puis il reste sur cette machine)`;
  if (j.value.kind === "dash") return "Recherche de l'objet image par image, vers l'avant et l'arrière.";
  if (checking.value) return CHECKING_TEXT;
  if (j.value.kind === "render") return "Écriture de la vidéo floutée.";
  if (j.value.kind === "follow") return "Suivi de ce que vous avez entouré, image par image, dans ce passage.";
  if (j.value.kind === "estimate") return "Mesure de la vitesse sur quelques images de la vidéo.";
  if (j.value.kind === "profile") return "Recherche des objets de votre profil dans la vidéo.";
  if (j.value.kind === "contour") return "Calcul du contour de l'objet, image par image. C'est long : comptez plusieurs fois la durée du passage suivi.";
  if (j.value.kind === "dataset") return "Enregistrement des images des plaques vérifiées.";
  const clip = project.value?.clips.find((c) => c.id === j.value.clip)?.name ?? "";
  if (j.value.stage === "analyze") return clip ? `Recherche des visages et des plaques : ${clip}` : "Recherche des visages et des plaques.";
  if (j.value.stage === "recheck") return clip ? `Contre-vérification des flous douteux : ${clip}` : "Contre-vérification des flous douteux.";
  return j.value.label;
});
const after = computed(() => {
  switch (j.value.kind) {
    case "proxy": return "Ensuite, la lecture sera fluide. Ce n'est fait qu'une fois par vidéo.";
    case "analyze": return "L'analyse terminée, tout ce qui a été détecté sera flouté : il restera à regarder la vidéo une fois.";
    case "dash": return "L'objet est flouté tant que le logiciel le voit. S'il le perd (coupure, objet caché), le flou s'arrête et une alerte vous demandera de le remontrer.";
    case "render": return checking.value
      ? "La vidéo est déjà écrite : le logiciel la relit pour vérifier qu'aucun visage ni aucune plaque n'y est resté net. Passer le contrôle garde la vidéo."
      : "La vidéo sera écrite dans le dossier du projet. Vos fichiers d'origine ne sont pas modifiés.";
    case "follow": return "Le suivi s'arrête seul à un changement de plan.";
    case "estimate": return "La durée estimée s'affichera à côté du bouton « Analyser ».";
    case "profile": return "À la fin, vous saurez quels objets ont été retrouvés.";
    case "contour": return "Le calcul terminé, le flou épousera la forme de l'objet.";
    case "dataset": return "À la fin, le dossier des images sera indiqué.";
    default: return "";
  }
});
// pendant le contrôle, la vidéo est écrite : l'arrêter ne fait que le passer, sans rien perdre
const needsConfirm = computed(() => j.value.kind === "analyze" || (j.value.kind === "render" && !checking.value));
watch(checking, (on) => on && (confirming.value = false)); // « la vidéo sera abandonnée » ne vaut plus

// --- Résultat ---
const resultTitle = computed(() => {
  if (j.value.state === "error") return "Le traitement a échoué";
  if (j.value.state === "cancelled") return "Traitement annulé";
  switch (j.value.kind) {
    case "analyze": return j.value.result === "complete" ? "Analyse terminée" : "Analyse interrompue";
    case "render": return extract.value ? "Extrait terminé" : found.value ? "Export terminé : quelque chose reste net" : "Export terminé";
    case "dash": return "Suivi terminé";
    case "follow": return "Flou ajouté";
    case "estimate": return "Durée estimée";
    case "profile": return "Profil appliqué";
    case "contour": return "Contour précis calculé";
    case "dataset": return "Images d'entraînement enregistrées";
    default: return "Traitement terminé";
  }
});
/** Export d'un extrait de contrôle (« Essayer sur un extrait de 10 s »), et non de la vidéo entière. */
const extract = computed(() => j.value.result === "extract");
/** Chemin du fichier écrit par l'export, pour le montrer à part (texte sélectionnable). */
const outputPath = computed(() => (j.value.state === "done" ? (j.value.output ?? "") : ""));
/** Message du moteur, une information par ligne (vitesse, accélération utilisée…). */
const lines = computed(() => {
  if (outputPath.value) return [extract.value ? "L'extrait a été écrit ici. Regardez-le, puis lancez l'export complet :" : "La vidéo a été écrite ici :"];
  // une information par ligne : notes de l'analyse, objets du profil (« compteur » : retrouvé…)
  const notes = j.value.state === "done" ? (j.value.notes ?? []) : [];
  if (notes.length || (j.value.kind === "analyze" && j.value.result === "complete")) return notes.map((n) => n.message);
  const text = j.value.message || (j.value.state === "cancelled" ? "Traitement annulé." : "");
  return text ? [text] : [];
});
/** Contrôle et compte rendu d'un export de la vidéo entière (jamais d'un extrait d'essai). */
const exportResult = computed(() => (j.value.kind === "render" && j.value.state === "done" && j.value.result === "video" ? (j.value.export ?? null) : null));
/** Le contrôle a trouvé quelque chose de net dans la vidéo exportée. */
const found = computed(() => exportResult.value?.check?.code === "check_found" && exportResult.value.check.found.length > 0);
/** Un instant de la vidéo exportée : le dialogue se ferme, la vérification s'ouvre à cet instant. */
function seek(time: number): void {
  close();
  emit("seek", time);
}
const canReview = computed(() => j.value.kind === "analyze" && j.value.state === "done" && j.value.result === "complete");

function close(): void {
  confirming.value = false;
  state.jobOpen = false;
  if (!running.value) state.jobFinished = false; // résultat lu
}
function cancel(): void {
  if (needsConfirm.value && !confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  void send("POST", "/api/cancel");
}
function review(): void {
  close();
  emit("review");
}

// --- Clavier : focus retenu dans le dialogue tant qu'il est ouvert, rendu à la fermeture ---
function focusables(): HTMLElement[] {
  return [...(box.value?.querySelectorAll<HTMLElement>("button:not(:disabled), [tabindex='0']") ?? [])];
}
function onKey(event: KeyboardEvent): void {
  if (event.key === "Escape") {
    event.stopPropagation();
    if (confirming.value) confirming.value = false;
    else close();
  } else if (event.key === "Tab") {
    const list = focusables();
    if (!list.length) return;
    const index = list.indexOf(document.activeElement as HTMLElement);
    const next = event.shiftKey ? (index <= 0 ? list.length - 1 : index - 1) : index === list.length - 1 || index < 0 ? 0 : index + 1;
    event.preventDefault();
    list[next].focus();
  }
}
function focusMain(): void {
  void nextTick(() => (box.value?.querySelector<HTMLElement>("[data-main]") ?? box.value)?.focus());
}
onMounted(() => {
  opener = document.activeElement;
  window.addEventListener("keydown", onKey, true);
  if (state.jobConfirm) confirming.value = needsConfirm.value;
  state.jobConfirm = false;
  focusMain();
});
watch(running, focusMain); // passage à l'écran de résultat : le bouton principal change
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey, true);
  if (opener instanceof HTMLElement && document.contains(opener)) opener.focus({ preventScroll: true });
  else (document.activeElement as HTMLElement | null)?.blur?.();
});
</script>

<template>
  <div class="modal" @pointerdown.self="close">
    <div ref="box" class="dialog job-dialog" role="dialog" aria-modal="true" aria-labelledby="job-title" tabindex="-1">
      <!-- Traitement en cours -->
      <template v-if="running">
        <h3 id="job-title"><span class="spinner"></span>{{ title }}</h3>
        <p class="job-phase">{{ phase }}</p>
        <div class="job-big" role="status" aria-live="off">
          <span class="job-percent mono">{{ percent }}<small> %</small></span>
          <dl class="job-facts">
            <template v-if="checking"><dt>Images regardées</dt><dd class="mono">{{ checkCount.total ? `${checkCount.done} / ${checkCount.total}` : "…" }}</dd></template>
            <template v-else-if="!downloading && j.kind !== 'profile'"><dt>Images</dt><dd class="mono">{{ j.done }} / {{ j.total }}</dd></template>
            <template v-if="j.fps > 0 && !checking"><dt>Vitesse</dt><dd class="mono">{{ j.fps }} i/s</dd></template>
            <template v-if="eta && !checking"><dt>Temps restant</dt><dd class="mono">{{ eta }}</dd></template>
          </dl>
        </div>
        <span class="bar tall"><span :style="{ transform: `scaleX(${percent / 100})` }"></span></span>
        <p class="note"><Icon name="info" />{{ after }} Vous pouvez réduire cette fenêtre : le traitement continue.</p>
        <div v-if="confirming" class="row end confirm">
          <span class="grow">{{ j.kind === "render" ? "Arrêter l'export ? La vidéo en cours d'écriture sera abandonnée." : "Arrêter l'analyse ? Ce qui est déjà analysé est conservé." }}</span>
          <button @click="confirming = false">Continuer</button>
          <button class="danger" @click="cancel">Oui, arrêter</button>
        </div>
        <div v-else class="row end">
          <button data-cancel @click="cancel">{{ checking ? "Passer le contrôle" : "Annuler" }}</button>
          <button class="primary" data-main title="Fermer cette fenêtre sans arrêter le traitement (Échap)" @click="close">Réduire</button>
        </div>
      </template>

      <!-- Résultat -->
      <template v-else>
        <h3 id="job-title" :class="found ? 'error' : j.state"><Icon :name="j.state === 'done' && !found ? 'check' : 'alert'" :size="18" />{{ resultTitle }}</h3>
        <div class="job-result" :class="j.state">
          <p v-for="l in lines" :key="l">{{ l }}</p>
          <p v-if="outputPath" class="job-path mono" tabindex="0">{{ outputPath }}</p>
        </div>
        <!-- contrôle de la vidéo exportée et compte rendu -->
        <ExportCheck v-if="exportResult" :result="exportResult" @seek="seek" />

        <div class="row end">
          <template v-if="found">
            <button @click="close">Fermer</button>
            <button class="primary" data-main data-see-found @click="seek(exportResult!.check!.found[0].time)">Voir ces instants<Icon name="arrowRight" /></button>
          </template>
          <template v-else-if="canReview">
            <button @click="close">Fermer</button>
            <button class="primary" data-main @click="review">Commencer la vérification<Icon name="arrowRight" /></button>
          </template>
          <button v-else class="primary" data-main @click="close">{{ j.kind === "dash" && j.state === "done" ? "Voir le résultat" : "Fermer" }}</button>
        </div>
      </template>
    </div>
  </div>
</template>
