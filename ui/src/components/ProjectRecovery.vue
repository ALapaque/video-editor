<script setup lang="ts">
// Projet abîmé ou venu d'une version plus récente de Flouto (fiche R8) : ce qui s'est passé en
// une phrase, puis les issues que le moteur propose. Commun aux deux modes (monté dans App).
import { computed, nextTick, ref, watch } from "vue";
import { useDialog } from "../dialog";
import { closeRecovery, recover, recovery, savedText } from "../recovery";
import Icon from "./Icon.vue";

const ask = computed(() => recovery.ask);
const what = computed(() => {
  const a = ask.value;
  if (!a) return "";
  if (a.code === "project_newer") return "Les corrections de cette vidéo ont été enregistrées par une version plus récente de Flouto : celle-ci ne sait pas les relire.";
  const state = a.reason === "empty" ? "est vide" : a.reason === "incomplete" ? "est incomplet" : "est abîmé";
  return `Le fichier qui garde les corrections de cette vidéo ${state} : il ne peut pas être relu.`;
});
const box = ref<HTMLDivElement | null>(null);
// comportement commun des dialogues ; Échap revient à « Ne pas ouvrir cette vidéo » (rien n'est
// changé sur le disque), jamais pendant une reprise en cours
useDialog(box, { open: () => !!ask.value, escape: () => !recovery.working && closeRecovery(), initial: "button.primary:not(:disabled), button:not(:disabled)" });
watch(() => !!recovery.done, () => void nextTick(() => box.value?.querySelector<HTMLButtonElement>("button.primary, button")?.focus()));
function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}
</script>

<template>
  <div v-if="ask" class="modal recovery" data-recovery>
    <div ref="box" class="dialog recovery-dialog" role="alertdialog" tabindex="-1" aria-modal="true" aria-labelledby="recovery-title" aria-describedby="recovery-what">
      <template v-if="recovery.done">
        <h3 id="recovery-title"><Icon name="check" :size="18" />La vidéo est ouverte</h3>
        <p id="recovery-what">{{ recovery.done.action === "backup" ? "Vos corrections ont été reprises depuis la copie de secours." : "La vidéo repart de zéro, sans correction : il faudra l'analyser à nouveau." }}</p>
        <p v-if="recovery.done.set_aside" class="recovery-aside" data-set-aside>
          <Icon name="folder" /><span>L'ancien fichier n'a pas été effacé : il a été mis de côté, sous le nom <strong class="mono">{{ fileName(recovery.done.set_aside) }}</strong>.<small class="mono dim">{{ recovery.done.set_aside }}</small></span>
        </p>
        <div class="row end"><button class="primary" data-recovery-close @click="closeRecovery">Continuer</button></div>
      </template>
      <template v-else>
        <h3 id="recovery-title"><Icon name="alert" :size="18" />{{ ask.code === "project_newer" ? "Projet d'une version plus récente" : "Projet illisible" }}</h3>
        <p id="recovery-what" data-recovery-what>{{ what }}</p>
        <p v-if="ask.code === 'project_newer'" class="recovery-advice"><strong>Le plus sûr : mettez Flouto à jour, puis rouvrez la vidéo.</strong> Vos corrections sont intactes dans ce fichier.</p>
        <p class="dim">Que voulez-vous faire&nbsp;?</p>
        <div class="recovery-choices">
          <button
            v-if="ask.choices.includes('backup') && ask.backup" class="recovery-choice primary" data-recover="backup"
            :disabled="recovery.working" @click="recover('backup')"
          >
            <strong>Reprendre la copie de secours du {{ savedText(ask.backup.saved) }}</strong>
            <small>Les corrections faites après cette date sont perdues. L'ancien fichier est mis de côté, jamais effacé.</small>
          </button>
          <button
            v-if="ask.choices.includes('fresh')" class="recovery-choice" data-recover="fresh"
            :disabled="recovery.working" @click="recover('fresh')"
          >
            <strong>Repartir de zéro&nbsp;: l'ancien fichier est mis de côté</strong>
            <small>{{ ask.code === "project_newer" ? "La vidéo s'ouvre sans correction. Les corrections de la version plus récente restent dans l'ancien fichier." : "La vidéo s'ouvre sans aucune correction ; il faudra l'analyser à nouveau." }}</small>
          </button>
        </div>
        <p v-if="recovery.error" class="error" role="alert">{{ recovery.error }}</p>
        <div class="row end"><button data-recovery-cancel :disabled="recovery.working" @click="closeRecovery">Ne pas ouvrir cette vidéo</button></div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.recovery { z-index: 90; }
.recovery-dialog { width: min(520px, calc(100vw - 32px)); max-height: calc(100vh - 32px); overflow-y: auto; }
.recovery-dialog h3 .icon { color: var(--danger); }
.recovery-choices { display: flex; flex-direction: column; gap: 8px; }
.recovery-choice { display: flex; flex-direction: column; align-items: flex-start; gap: 3px; height: auto; padding: 10px 12px; text-align: left; white-space: normal; }
.recovery-choice small { color: var(--dim); font-size: .9286rem; font-weight: 400; }
.recovery-choice.primary small { color: inherit; opacity: .85; }
.recovery-aside { display: flex; gap: 8px; align-items: flex-start; color: var(--text); }
.recovery-aside span { display: flex; flex-direction: column; gap: 4px; overflow-wrap: anywhere; }
.recovery-advice { color: var(--text); }
</style>
