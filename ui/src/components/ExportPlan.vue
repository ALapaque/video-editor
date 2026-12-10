<script setup lang="ts">
// Avant l'export, dans les deux modes : ce que la vidéo floutée contiendra (et ne contiendra
// plus), sa taille probable, la place libre et le dossier où elle sera enregistrée. Le plan est
// demandé au moteur à l'ouverture et à chaque changement des réglages, jamais en boucle.
import { computed, onBeforeUnmount, ref, watch } from "vue";
import type { ExportPlan, RenderOptions } from "../api";
import { bytesText, exportRefusal, fetchPlan, listText } from "../notices";
import { project } from "../store";
import Icon from "./Icon.vue";

const props = defineProps<{ options: Partial<RenderOptions> & { output: string }; simple?: boolean }>();
const keepDate = defineModel<boolean>("keepDate", { default: false });

const plan = ref<ExportPlan | null>(null);
const error = ref("");
let asked = 0;
let timer = 0;

const request = computed(() => JSON.stringify({ ...props.options, keep_date: keepDate.value }));
async function ask(body: string): Promise<void> {
  const n = ++asked;
  const answer = await fetchPlan(JSON.parse(body));
  if (n !== asked) return; // réglages changés entre-temps : la réponse suivante compte
  plan.value = answer.plan;
  error.value = answer.error;
}
// à l'ouverture, puis seulement quand les réglages changent (la saisie du nom est regroupée)
watch(request, (body, before) => {
  window.clearTimeout(timer);
  if (!props.options.output.trim()) return;
  if (before === undefined) void ask(body);
  else timer = window.setTimeout(() => void ask(body), 300);
}, { immediate: true });
onBeforeUnmount(() => window.clearTimeout(timer));

const removedText = computed(() => listText((plan.value?.removed ?? []).map((r) => r.message)));
const short = computed(() => {
  const p = plan.value;
  return !!p && p.free_bytes !== null && p.free_bytes < p.needed_bytes;
});
/** Dossier où la vidéo sera réellement écrite : celui du plan (recalculé à chaque demande) ; en
 *  attendant le plan, le dossier d'export du projet pour un nom seul. */
const folder = computed(() => {
  if (plan.value) return plan.value.output.replace(/[\\/][^\\/]*$/, "");
  return /[\\/]/.test(props.options.output) ? "" : project.value?.export_folder ?? "";
});
const full = computed(() => exportRefusal.code === "disk_full");
</script>

<template>
  <div class="export-plan" :class="{ simple: props.simple }" data-export-plan>
    <p v-if="folder" class="plan-line" data-export-folder><Icon name="folder" /><span>Elle sera enregistrée dans <span class="mono">{{ folder }}</span></span></p>
    <p v-if="plan" class="plan-line" data-export-size>
      <Icon name="film" /><span>Taille&nbsp;: environ <strong>{{ bytesText(plan.estimated_bytes) }}</strong></span>
    </p>
    <p v-if="short && !full" class="plan-line warn" role="alert" data-space-short>
      <Icon name="alert" /><span><strong>Pas assez de place sur ce disque.</strong> Il faut {{ bytesText(plan!.needed_bytes) }}, il reste {{ bytesText(plan!.free_bytes!) }}. Libérez de la place, ou enregistrez la vidéo sur un autre disque.</span>
    </p>
    <p v-if="full" class="plan-line warn" role="alert" data-disk-full>
      <Icon name="alert" /><span><strong>{{ exportRefusal.message }}</strong><template v-if="exportRefusal.needed"> Il faut {{ bytesText(exportRefusal.needed) }}, il reste {{ bytesText(exportRefusal.free) }}.</template></span>
    </p>
    <p v-if="plan && removedText" class="plan-line ok" data-export-removed>
      <Icon name="lock" /><span>La vidéo floutée ne contiendra plus&nbsp;: {{ removedText }}.</span>
    </p>
    <ul v-if="plan?.notes.length" class="plan-notes" data-export-notes>
      <li v-for="n in plan.notes" :key="n.code + (n.clip ?? '')" :data-note="n.code">{{ n.message }}</li>
    </ul>
    <label class="check" data-keep-date><input v-model="keepDate" type="checkbox" /> Garder la date de tournage dans la vidéo floutée</label>
    <p v-if="error" class="plan-line warn" role="alert" data-plan-error><Icon name="alert" /><span>{{ error }}</span></p>
  </div>
</template>

<style>
.export-plan { display: flex; flex-direction: column; gap: 5px; font-size: .9643rem; color: var(--dim); }
.export-plan.simple { font-size: 1rem; }
.plan-line { display: flex; align-items: flex-start; gap: 8px; margin: 0; line-height: 1.45; }
.plan-line > svg { flex: none; margin-top: 2px; }
.plan-line strong { color: var(--text); font-weight: 600; }
.plan-line.warn { color: var(--text); }
.plan-line.warn > svg { color: var(--danger); }
.plan-line.ok > svg { color: var(--accent); }
.plan-line .mono { word-break: break-all; }
.plan-notes { margin: 0; padding: 0 0 0 24px; display: flex; flex-direction: column; gap: 2px; }
.export-plan .check { margin-top: 2px; color: var(--text); }
.field-error { color: var(--danger); font-size: .9643rem; line-height: 1.4; }
</style>
