<script setup lang="ts">
// Vidéo du projet introuvable (déplacée ou renommée), dans les deux modes : la retrouver (le
// moteur vérifie que c'est bien la même vidéo), ou recréer le projet à partir des vidéos encore
// présentes, après confirmation (l'ancien projet est mis de côté, jamais effacé).
import { computed, ref } from "vue";
import { useDialog } from "../dialog";
import type { Clip } from "../api";
import { recreateProject, relinkClip } from "../notices";
import { busy, notify } from "../store";
import FilePicker from "./FilePicker.vue";
import Icon from "./Icon.vue";

const props = defineProps<{ clips: Clip[]; simple?: boolean }>();
const emit = defineEmits<{ other: [] }>(); // mode simple : choisir une autre vidéo
const clip = computed(() => props.clips[0]);
const picking = ref(false);
const asking = ref(false);
const error = ref("");
const working = ref(false);

// confirmation « Recréer le projet ? » : comportement commun des dialogues, le focus sur
// « Annuler », Échap annule
const askBox = ref<HTMLDivElement>();
useDialog(askBox, { open: () => asking.value, escape: () => (asking.value = false), initial: "[data-recreate-cancel]" });

/** Dossier de départ du sélecteur : celui où la vidéo était. */
const start = computed(() => clip.value?.path.replace(/[\\/][^\\/]*$/, "") || undefined);

async function picked(path: string): Promise<void> {
  picking.value = false;
  working.value = true;
  error.value = await relinkClip(clip.value.id, path);
  working.value = false;
  if (!error.value) notify(`Vidéo retrouvée : « ${clip.value?.name ?? ""} ».`);
}
async function recreate(): Promise<void> {
  asking.value = false;
  working.value = true;
  const aside = await recreateProject();
  working.value = false;
  if (aside) notify(`Projet recréé. L'ancien a été mis de côté : ${aside}`, "info", true);
}
</script>

<template>
  <div v-if="clip" class="missing-video" :class="{ simple: props.simple }" data-missing>
    <template v-if="props.simple">
      <span class="wiz-icon warn"><Icon name="alert" :size="34" /></span>
      <h1>La vidéo est introuvable</h1>
      <p class="wiz-lead">Elle a été déplacée ou renommée : <span class="mono">{{ clip.path }}</span></p>
    </template>
    <p v-else class="missing-text"><Icon name="alert" /><span><strong>Vidéo introuvable{{ props.clips.length > 1 ? ` (${props.clips.length})` : "" }}&nbsp;:</strong> <span class="mono">{{ clip.path }}</span>. Elle a été déplacée ou renommée.</span></p>
    <p v-if="error" class="field-error" role="alert" data-relink-error>{{ error }}</p>
    <div :class="props.simple ? 'wiz-actions' : 'row'">
      <button class="primary" :class="{ big: props.simple }" data-primary data-relink :disabled="busy || working" @click="picking = true"><Icon name="folder" :size="props.simple ? 18 : 14" />Retrouver la vidéo…</button>
      <button :class="{ big: props.simple }" data-recreate :disabled="busy || working" @click="asking = true">Recréer le projet</button>
      <button v-if="props.simple" class="big quiet" @click="emit('other')">Choisir une autre vidéo…</button>
    </div>
    <FilePicker v-if="picking" :title="`Où est « ${clip.name} » ?`" :start="start" :simple="props.simple" @pick="picked" @close="picking = false" />
    <div v-if="asking" class="modal" @pointerdown.self="asking = false">
      <div ref="askBox" class="dialog" role="alertdialog" tabindex="-1" aria-modal="true" aria-labelledby="recreate-title" data-recreate-ask>
        <h3 id="recreate-title"><Icon name="alert" :size="18" />Recréer le projet&nbsp;?</h3>
        <p>Un projet neuf sera créé à partir des vidéos encore présentes. L'analyse et vos corrections seront à refaire.</p>
        <p class="dim">Le projet actuel est mis de côté, jamais effacé.</p>
        <div class="row end">
          <button data-recreate-cancel @click="asking = false">Annuler</button>
          <button class="primary" data-recreate-confirm @click="recreate">Recréer le projet</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style>
.missing-video:not(.simple) { display: flex; flex-direction: column; gap: 8px; padding: 9px 12px; background: var(--danger-soft); border: 1px solid var(--danger-line); border-radius: 8px; }
.missing-video .missing-text { display: flex; gap: 10px; margin: 0; line-height: 1.45; }
.missing-video .missing-text > .icon { margin-top: 2px; color: var(--danger); flex: none; }
.missing-video .mono { word-break: break-all; }
.missing-video .row { flex-wrap: wrap; }
</style>
