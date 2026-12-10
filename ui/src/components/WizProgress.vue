<script setup lang="ts">
// Progression d'un traitement, affichée dans la page de l'assistant (mode simple) :
// grand pourcentage, barre, temps restant mesuré, et « Annuler » avec confirmation si demandé.
// `vague` : traitement dont l'avancement ne se mesure pas (recherche d'objets) ; un simple
// indicateur d'attente remplace le pourcentage, qui serait trompeur.
// `stop` : libellé du bouton d'arrêt (« Annuler » par défaut) ; `status` : à la place du temps
// restant (contrôle de la vidéo exportée : images regardées, sans vitesse mesurée) ; `value` : à
// la place du pourcentage calculé sur la tâche.
import { computed, ref, watch } from "vue";
import { job, send } from "../store";

const props = defineProps<{ phase: string; confirm?: string; keepGoing?: string; vague?: boolean; stop?: string; status?: string; value?: number }>();
const asking = ref(false);
// la confirmation demandée ne vaut plus (la vidéo est écrite : l'arrêt ne fait que passer le contrôle)
watch(() => props.confirm, (text) => !text && (asking.value = false));
const percent = computed(() => props.value ?? (job.value ? Math.min(100, Math.round((100 * job.value.done) / Math.max(1, job.value.total))) : 0));
const downloading = computed(() => job.value?.stage === "download");
const left = computed(() => {
  const j = job.value;
  if (!j || downloading.value) return "";
  if (props.status !== undefined) return props.status;
  if (j.fps <= 0 || j.done <= 0) return "Calcul du temps restant…";
  const s = Math.round((j.total - j.done) / j.fps);
  if (s > 5400) return `Temps restant : environ ${Math.floor(s / 3600)} h ${String(Math.round((s % 3600) / 60)).padStart(2, "0")}`;
  if (s > 90) return `Temps restant : environ ${Math.round(s / 60)} min`;
  return s > 50 ? "Temps restant : environ 1 min" : `Temps restant : ${Math.max(1, s)} s`;
});
function cancel(): void {
  if (props.confirm && !asking.value) {
    asking.value = true;
    return;
  }
  asking.value = false;
  void send("POST", "/api/cancel");
}
defineExpose({ asking });
</script>

<template>
  <div class="wiz-progress" role="status" aria-live="off">
    <template v-if="vague && !downloading">
      <span class="spinner large"></span>
      <p class="wiz-phase">{{ phase }}</p>
    </template>
    <template v-else>
      <p class="wiz-percent mono">{{ percent }}<small> %</small></p>
      <span class="bar tall"><span :style="{ transform: `scaleX(${percent / 100})` }"></span></span>
      <p class="wiz-phase">{{ downloading ? "Téléchargement des modèles… (une seule fois)" : phase }}</p>
      <p class="wiz-left">{{ left || " " }}</p>
    </template>
    <div v-if="asking" class="confirm wiz-confirm">
      <span class="grow">{{ confirm }}</span>
      <button @click="asking = false">{{ keepGoing ?? "Continuer" }}</button>
      <button class="danger" data-stop @click="cancel">Oui, arrêter</button>
    </div>
    <button v-else class="quiet" data-cancel @click="cancel">{{ stop ?? "Annuler" }}</button>
  </div>
</template>
