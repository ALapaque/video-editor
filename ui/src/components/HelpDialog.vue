<script setup lang="ts">
// Aide, dans les deux modes : « Copier le diagnostic » (versions, accélération, modèles, fin du
// journal, sans rien de la vidéo, dossier personnel abrégé en « ~ »), « Ouvrir le dossier du
// journal », et « Préparer l'utilisation hors ligne » (modèles téléchargés d'un coup, la place
// nécessaire annoncée avant). En bas, « À propos » (version, licence, code source, mentions des tiers).
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { ApiError, call } from "../api";
import { bytesText } from "../notices";
import { busy, startQuiet, state } from "../store";
import AboutPanel from "./AboutPanel.vue";
import Icon from "./Icon.vue";

const emit = defineEmits<{ close: [] }>();

interface Diagnostic {
  text: string;
  log_folder: string;
  offline: { missing: { name: string; mb: number }[]; missing_bytes: number; free_bytes: number | null };
}
const info = ref<Diagnostic | null>(null);
const error = ref("");
const copied = ref("");
const folderNote = ref("");

async function load(): Promise<void> {
  try {
    info.value = await call<Diagnostic>("GET", "/api/diagnostic");
    error.value = "";
  } catch (e) {
    error.value = (e as Error).message;
  }
}
onMounted(load);

const area = ref<HTMLTextAreaElement | null>(null);
async function copy(): Promise<void> {
  if (!info.value) return;
  try {
    await navigator.clipboard.writeText(info.value.text);
    copied.value = "Diagnostic copié : collez-le dans votre message.";
  } catch {
    // presse-papiers refusé par le navigateur : le texte est sélectionné, à copier soi-même
    area.value?.focus();
    area.value?.select();
    copied.value = "Le texte est sélectionné : copiez-le (Ctrl+C, ou Cmd+C sur Mac), puis collez-le dans votre message.";
  }
}
async function openLog(): Promise<void> {
  try {
    const done = await call<{ folder: string }>("POST", "/api/journal/open", {});
    folderNote.value = `Dossier ouvert : ${done.folder}`;
  } catch (e) {
    const where = e instanceof ApiError ? String(e.data.folder ?? info.value?.log_folder ?? "") : "";
    folderNote.value = `Le dossier n'a pas pu s'ouvrir tout seul. Il se trouve ici : ${where || info.value?.log_folder || ""}`;
  }
}

const missing = computed(() => info.value?.offline.missing ?? []);
const short = computed(() => {
  const o = info.value?.offline;
  return !!o && o.free_bytes !== null && o.free_bytes < o.missing_bytes;
});
const job = computed(() => (state.data.job?.kind === "offline" ? state.data.job : null));
const running = computed(() => job.value?.state === "running");
const percent = computed(() => (job.value && job.value.total ? Math.round((100 * job.value.done) / job.value.total) : 0));
async function prepare(): Promise<void> {
  await startQuiet("/api/offline");
}
// fini : la liste de ce qui manque est relue
watch(() => job.value?.state, (now, before) => {
  if (before === "running" && now !== "running") void load();
});

function onKey(event: KeyboardEvent): void {
  if (event.key === "Escape") emit("close");
}
onMounted(() => window.addEventListener("keydown", onKey));
onBeforeUnmount(() => window.removeEventListener("keydown", onKey));
</script>

<template>
  <div class="modal" @pointerdown.self="emit('close')">
    <div class="dialog help-dialog" role="dialog" aria-modal="true" aria-labelledby="help-title" data-help-dialog>
      <h3 id="help-title"><Icon name="info" :size="18" />Aide</h3>
      <p v-if="error" class="error">{{ error }}</p>

      <section class="help-part">
        <h4>Signaler un problème</h4>
        <p class="dim">Le diagnostic décrit Flouto et cet ordinateur, avec la fin du journal. Il ne contient rien de vos vidéos.</p>
        <div class="row">
          <button class="primary" data-copy-diagnostic :disabled="!info" @click="copy">Copier le diagnostic</button>
          <button data-open-log @click="openLog"><Icon name="folderOpen" />Ouvrir le dossier du journal</button>
        </div>
        <p v-if="copied" class="help-note" role="status" data-copied>{{ copied }}</p>
        <p v-if="folderNote" class="help-note" role="status" data-log-folder>{{ folderNote }}</p>
        <details class="help-details">
          <summary>Voir le diagnostic</summary>
          <textarea ref="area" readonly spellcheck="false" rows="8" :value="info?.text ?? ''" data-diagnostic-text></textarea>
        </details>
      </section>

      <section class="help-part" data-offline>
        <h4>Utilisation hors ligne</h4>
        <template v-if="running && job">
          <p role="status" data-offline-running>Téléchargement des modèles… {{ percent }}&nbsp;%</p>
          <span class="bar"><span :style="{ transform: `scaleX(${percent / 100})` }"></span></span>
        </template>
        <template v-else>
          <p v-if="job && job.state !== 'running'" class="help-note" :class="{ warn: job.result === 'partial' || job.state === 'error' }" role="status" data-offline-result>{{ job.message }}</p>
          <ul v-if="job?.notes?.length" class="help-notes"><li v-for="n in job.notes" :key="n.object">{{ n.object }} : {{ n.message }}</li></ul>
          <p v-if="info && !missing.length" data-offline-ready><Icon name="check" :size="14" /> Tout est prêt : Flouto fonctionne sans Internet.</p>
          <template v-else-if="info">
            <p data-offline-needs>Pour travailler sans Internet, Flouto doit télécharger {{ missing.length > 1 ? `${missing.length} modèles` : "1 modèle" }}&nbsp;: environ <strong>{{ bytesText(info.offline.missing_bytes) }}</strong>{{ info.offline.free_bytes !== null ? `, il reste ${bytesText(info.offline.free_bytes)} sur ce disque` : "" }}.</p>
            <p v-if="short" class="help-note warn" role="alert" data-offline-short>Pas assez de place : libérez-en avant de télécharger.</p>
            <button class="primary" data-offline-start :disabled="busy || short" @click="prepare"><Icon name="drive" />Préparer l'utilisation hors ligne</button>
          </template>
        </template>
      </section>

      <AboutPanel />

      <div class="row end"><button @click="emit('close')">Fermer</button></div>
    </div>
  </div>
</template>

<style>
.help-dialog { width: min(560px, calc(100vw - 32px)); overflow-y: auto; }
.help-part { display: flex; flex-direction: column; gap: 8px; padding-top: 4px; }
.help-part h4 { margin: 0; font-size: 13.5px; }
.help-part p { margin: 0; line-height: 1.45; }
.help-part .row { flex-wrap: wrap; }
.help-note { font-size: 12.5px; color: var(--dim); word-break: break-word; }
.help-note.warn { color: var(--danger); }
.help-notes { margin: 0; padding-left: 20px; font-size: 12.5px; color: var(--dim); }
.help-details textarea { width: 100%; font-family: var(--mono); font-size: 11.5px; resize: vertical; }
</style>
