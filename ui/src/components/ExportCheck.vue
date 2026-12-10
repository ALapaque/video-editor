<script setup lang="ts">
// Fin d'un export, dans les deux modes : le contrôle de la vidéo exportée (le moteur l'a relue
// avec le détecteur) et le compte rendu écrit à côté. La présentation est choisie par le code du
// contrôle, jamais par sa phrase, qui s'affiche telle quelle. Rien n'est affiché sans contrôle
// ni compte rendu (extrait d'essai, vidéo de contrôle).
import { computed } from "vue";
import type { ExportResult } from "../api";
import { FOUND_SHOWN, fileName, instants } from "../exported";
import Icon from "./Icon.vue";

const props = defineProps<{ result: ExportResult | null | undefined; simple?: boolean }>();
const emit = defineEmits<{ seek: [time: number] }>();

const check = computed(() => props.result?.check ?? null);
const report = computed(() => props.result?.report ?? "");
const reportError = computed(() => props.result?.report_error ?? "");
const list = computed(() => (check.value?.code === "check_found" ? instants(check.value.found) : []));
const shown = computed(() => list.value.slice(0, FOUND_SHOWN));
const more = computed(() => list.value.length - shown.value.length);
</script>

<template>
  <div v-if="check || report || reportError" class="export-check" :class="{ simple: props.simple }" data-export-check>
    <template v-if="check">
      <!-- quelque chose est resté net : bloc d'alerte, jamais une simple pastille -->
      <div v-if="check.code === 'check_found'" class="check-alert" role="alert" data-check="check_found" :data-chosen="check.chosen">
        <p class="check-title"><Icon name="alert" /><strong>Contrôle de la vidéo exportée : quelque chose reste net</strong></p>
        <p class="check-message" data-check-message>{{ check.message }}</p>
        <ul class="check-found">
          <li v-for="i in shown" :key="i.key"><button class="small" :data-found="i.kind" :data-found-time="i.time" @click="emit('seek', i.time)">{{ i.label }}</button></li>
          <li v-if="more > 0" class="dim" data-found-more>et {{ more }} {{ more > 1 ? "autres" : "autre" }}</li>
        </ul>
        <p class="check-todo" data-check-todo>
          Regardez ces instants, ajoutez un flou là où quelque chose reste reconnaissable, puis {{ props.simple ? "créez de nouveau la vidéo" : "exportez de nouveau" }}.
          Ne publiez pas la vidéo déjà écrite sans avoir regardé ces instants.
        </p>
      </div>
      <p v-else-if="check.code === 'check_clean'" class="check-line ok" role="status" data-check="check_clean" :data-chosen="check.chosen">
        <Icon name="check" /><span><strong>Contrôle de la vidéo exportée.</strong> <span data-check-message>{{ check.message }}</span></span>
      </p>
      <p v-else class="check-line" role="status" data-check="check_failed">
        <Icon name="info" /><span><strong>Contrôle de la vidéo exportée.</strong> <span data-check-message>{{ check.message }}</span></span>
      </p>
    </template>
    <p v-if="report" class="check-line" data-report><Icon name="steps" /><span>Compte rendu écrit à côté de la vidéo : <span class="mono">{{ fileName(report) }}</span></span></p>
    <p v-else-if="reportError" class="check-line" data-report-error><Icon name="info" /><span>{{ reportError }}</span></p>
  </div>
</template>

<style>
.export-check { display: flex; flex-direction: column; gap: 8px; text-align: left; }
.export-check .check-line { display: flex; gap: 9px; color: var(--dim); font-size: .9643rem; line-height: 1.45; }
.export-check .check-line .icon { flex: none; margin-top: 2px; color: var(--faint); }
.export-check .check-line strong { color: var(--text); font-weight: 600; }
.export-check .check-line.ok .icon { color: var(--face); }
.export-check .check-alert { display: flex; flex-direction: column; gap: 8px; padding: 11px 12px; background: var(--danger-soft); border: 1px solid var(--danger-line); border-radius: 8px; }
.export-check .check-title { display: flex; gap: 9px; color: var(--text); line-height: 1.45; }
.export-check .check-title .icon { flex: none; margin-top: 2px; color: var(--danger); }
.export-check .check-message, .export-check .check-todo { color: var(--text); font-size: .9643rem; line-height: 1.45; }
.export-check .check-found { display: flex; flex-wrap: wrap; gap: 6px; margin: 0; padding: 0; list-style: none; align-items: center; }
.export-check.simple .check-message, .export-check.simple .check-todo, .export-check.simple .check-line { font-size: 1rem; }
</style>
