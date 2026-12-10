<script lang="ts">
// Les choix du dialogue sont gardés tant que le même projet reste ouvert : après un essai sur un
// extrait, on retrouve le nom du fichier et le format pour lancer l'export complet.
import { reactive } from "vue";
import type { ExportPreset } from "../api";

const kept = reactive({
  path: "", output: "", preset: "source" as ExportPreset, custom: false, quality: 80, codec: "source", encoder: "auto", debug: false, details: false, keepDate: false,
  proposed: "", // nom proposé par le moteur ; tant que l'utilisateur ne l'a pas changé, il suit le nom libre
});
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useDialog } from "../dialog";
import type { RenderOptions } from "../api";
import { exportPresets, manualOnly, render, renderExtract, type OutputExists } from "../extras";
import { allClear, openSheet, remaining, sweepRedo } from "../review";
import { begun, OLD_TEXT, sweepOld, unwatchedText } from "../watched";
import { clearRefusal, exportRefusal } from "../notices";
import ExportPlan from "./ExportPlan.vue";
import ExportRecap from "./ExportRecap.vue";
import { duration, formatTime, project, time } from "../store";
import { getPref, setPref } from "../prefs";
import Icon from "./Icon.vue";

const REPORT_KEY = "moto-blur:compte-rendu";
const emit = defineEmits<{ close: [] }>();
const p = project.value!;
// Nom proposé d'emblée : un nom libre, donné par le moteur (`trajet_floute.mp4`, sinon `trajet_floute_2.mp4`…).
const free = p.default_output || `${p.name.replace(/\.(flouto|motoblur)\.json$/, "").replace(/\.json$/, "")}_floute.mp4`;
if (kept.path !== p.path) {
  Object.assign(kept, { path: p.path, output: free, proposed: free, preset: "source", custom: false, quality: 80, codec: "source", encoder: "auto", debug: false, details: false, keepDate: false });
} else if (kept.output === kept.proposed) {
  Object.assign(kept, { output: free, proposed: free }); // nom pas changé à la main : il reste libre (un export a pu le prendre)
}
// La vidéo de contrôle n'est pas floutée : elle n'est jamais gardée cochée d'une ouverture à l'autre.
kept.debug = false;
const form = kept;
// Contrôle de la vidéo exportée : un filet, recoché à chaque ouverture (jamais mémorisé). Le compte
// rendu, lui, garde le choix d'un lancement à l'autre (préférence `moto-blur:compte-rendu`).
const check = ref(true);
const report = ref(getPref(REPORT_KEY) !== false);
watch(report, (on) => setPref(REPORT_KEY, on));
const presetText = computed(() => exportPresets.find((e) => e.id === form.preset)?.text ?? "");

// Export alors qu'il reste quelque chose (relecture non faite, alertes, signalements) : il faut
// le confirmer explicitement. Si rien ne reste, rien n'est demandé.
const confirmed = ref(false);

/** Réglages envoyés au moteur : le format choisi, et la qualité ou le codec seulement s'ils ont été réglés à la main. */
function options(): RenderOptions {
  const output = form.debug && !/debug/i.test(form.output) ? form.output.replace(/(\.\w+)?$/, "_debug$1") : form.output;
  return {
    output, preset: form.preset, encoder: form.encoder, debug: form.debug, keep_date: form.keepDate, check: check.value, report: report.value,
    ...(form.custom ? { quality: form.quality, codec: form.codec } : {}),
  };
}
/** Réglages qui changent le plan de l'export (le plan est redemandé quand ils changent). */
const planOptions = computed(() => {
  const { encoder: _encoder, debug: _debug, keep_date: _keep, check: _check, report: _report, ...rest } = options();
  return rest;
});

/** Le fichier de sortie existe déjà : le moteur a refusé de le remplacer sans confirmation. */
const clash = ref<OutputExists | null>(null);
watch(() => form.output, () => (clash.value = null));
clearRefusal();
onBeforeUnmount(clearRefusal);

async function run(overwrite = false): Promise<void> {
  const exists = await render({ ...options(), ...(overwrite ? { overwrite: true } : {}) });
  if (exists) {
    clash.value = exists;
    return;
  }
  if (exportRefusal.code) return; // nom trop long, disque plein : dit dans le dialogue
  emit("close");
}
/** Autre issue : enregistrer sous le nom libre proposé par le moteur. */
function useFree(): void {
  if (!clash.value?.suggested) return;
  form.output = clash.value.suggested;
  void run();
}

/** Essai : 10 s autour de la tête de lecture, avec exactement les réglages de l'export complet.
 *  Près de la fin du montage, l'extrait est reculé pour durer quand même 10 s. */
const around = computed(() => Math.max(0, Math.min(time.value, duration.value - 5)));
async function tryExtract(): Promise<void> {
  const { output, ...rest } = options();
  await renderExtract(output, around.value, 10, rest);
  if (!exportRefusal.code) emit("close");
}

// Clavier : comportement commun des dialogues ; le focus entre sur le dialogue (lu par son titre),
// Tab parcourt ses champs, Échap le ferme sans rien exporter.
const box = ref<HTMLDivElement>();
useDialog(box, { escape: () => emit("close") });
</script>

<template>
  <div class="modal" @pointerdown.self="emit('close')">
    <div ref="box" class="dialog export-dialog" role="dialog" tabindex="-1" aria-modal="true" aria-labelledby="export-title">
      <h2 id="export-title"><Icon name="export" :size="18" />Exporter la vidéo</h2>
      <p v-if="p.problem" class="error">{{ p.problem }}</p>
      <div v-if="!allClear" class="unchecked">
        <p><Icon name="alert" /><span><strong>Avant d'exporter, il reste :</strong></span></p>
        <ul class="unchecked-list">
          <li v-if="!remaining.swept && sweepRedo" data-left="sweep" data-redo><strong>La relecture est à refaire&nbsp;: des flous ont été retirés après elle.</strong> Regardez la vidéo à nouveau pour vérifier ce qui reste visible.</li>
          <li v-else-if="!remaining.swept && sweepOld" data-left="sweep" data-old>{{ OLD_TEXT }}</li>
          <li v-else-if="!remaining.swept && begun && unwatchedText" data-left="sweep" data-gaps><strong>La relecture n'est pas finie&nbsp;: {{ unwatchedText.charAt(0).toLowerCase() + unwatchedText.slice(1) }}.</strong> Regarder toute la vidéo est le seul moyen de voir ce que le logiciel n'a jamais détecté.</li>
          <li v-else-if="!remaining.swept" data-left="sweep"><strong>La relecture n'est pas faite.</strong> Regarder la vidéo une fois est le seul moyen de voir ce que le logiciel n'a jamais détecté.</li>
          <li v-if="remaining.marks" data-left="marks"><strong>{{ remaining.marks > 1 ? `${remaining.marks} signalements ne sont pas traités` : "1 signalement n'est pas traité" }}.</strong> Vous y avez vu quelque chose de lisible.</li>
          <li v-if="remaining.risks" data-left="alerts"><strong>{{ remaining.risks > 1 ? `${remaining.risks} alertes ne sont pas regardées` : "1 alerte n'est pas regardée" }}.</strong> À ces endroits, quelque chose peut rester visible.</li>
        </ul>
        <label class="check"><input v-model="confirmed" type="checkbox" /> J'exporte quand même</label>
      </div>
      <!-- ce qui ne sera pas flouté : flous retirés, détections non floutées, zones écartées -->
      <ExportRecap @almost="emit('close'); openSheet(undefined, 'almost')" />
      <!-- tout à la main : la contrepartie, rappelée sobrement -->
      <p v-if="manualOnly" class="note" data-manual-note><Icon name="info" /><span>Aucun flou automatique dans ce projet : seul ce que vous avez entouré est flouté. Ce que vous n'avez pas entouré reste visible.</span></p>
      <label>Fichier de sortie (dans le dossier d'export, ou chemin complet)
        <input v-model="form.output" type="text" spellcheck="false" :aria-invalid="exportRefusal.code === 'name_too_long'" />
        <span v-if="exportRefusal.code === 'name_too_long'" class="field-error" role="alert" data-name-error>{{ exportRefusal.message }}</span>
      </label>
      <!-- ce que la vidéo contiendra, sa taille, la place libre, le dossier ; garder la date -->
      <ExportPlan v-model:keep-date="form.keepDate" :options="planOptions" />
      <label>Format de la vidéo
        <select v-model="form.preset" aria-describedby="export-preset-text">
          <option v-for="e in exportPresets" :key="e.id" :value="e.id">{{ e.label }}</option>
        </select>
        <span id="export-preset-text" class="preset-text">{{ presetText }}</span>
      </label>
      <!-- après l'écriture : relire la vidéo avec le détecteur, écrire le compte rendu à côté -->
      <label class="check" data-option="check"><input v-model="check" type="checkbox" /> Contrôler la vidéo exportée (recommandé)</label>
      <label class="check" data-option="report"><input v-model="report" type="checkbox" /> Écrire un compte rendu à côté de la vidéo</label>
      <div class="fold" :class="{ open: form.details }">
        <button class="fold-head" type="button" :aria-expanded="form.details" @click="form.details = !form.details">
          <Icon :name="form.details ? 'chevronDown' : 'chevronRight'" :size="14" />Réglages détaillés
        </button>
        <template v-if="form.details">
          <label class="check"><input v-model="form.custom" type="checkbox" /> Régler moi-même la qualité et le codec (sinon : ceux du format choisi)</label>
          <template v-if="form.custom">
            <label><span class="split">Qualité <span class="mono value">{{ form.quality }}</span></span>
              <input v-model.number="form.quality" type="range" min="40" max="100" step="5" />
            </label>
            <label>Codec
              <select v-model="form.codec"><option value="source">comme la source</option><option value="h264">H.264</option><option value="hevc">H.265</option></select>
            </label>
          </template>
          <label>Encodeur
            <select v-model="form.encoder"><option value="auto">automatique (matériel si possible)</option><option value="hardware">matériel uniquement</option><option value="software">logiciel uniquement</option></select>
          </label>
          <label class="check"><input v-model="form.debug" type="checkbox" /> Vidéo de contrôle : contours des flous dessinés (avec leur score) à la place du flou</label>
        </template>
      </div>
      <div class="try">
        <button :disabled="!!p.problem" title="Exporte seulement 10 secondes, autour de la tête de lecture, avec ces réglages" @click="tryExtract"><Icon name="film" />Essayer sur un extrait de 10 s</button>
        <span>Autour de <span class="mono">{{ formatTime(around, 0) }}</span>, pour vérifier le résultat réel avant le rendu complet.</span>
      </div>
      <!-- le moteur refuse de remplacer un fichier sans confirmation (code « exists ») -->
      <div v-if="clash" class="unchecked" role="alert" data-exists>
        <p><Icon name="alert" /><span><strong>Ce fichier existe déjà : le remplacer ?</strong> <span class="mono">{{ clash.path }}</span></span></p>
        <div class="row end">
          <button v-if="clash.suggested" data-exists-free @click="useFree">Enregistrer sous « {{ clash.suggested }} »</button>
          <button class="danger" data-exists-replace @click="run(true)">Le remplacer</button>
        </div>
      </div>
      <div class="row end">
        <button @click="emit('close')">Annuler</button>
        <button class="primary" :disabled="!!p.problem || (!allClear && !confirmed)" data-export @click="run()"><Icon name="export" />{{ form.debug ? "Créer la vidéo de contrôle (non floutée)" : "Exporter" }}</button>
      </div>
    </div>
  </div>
</template>

<style>
/* === nouveau flux : ce qui reste avant d'exporter === */
.unchecked-list { margin: -3px 0 0; padding: 0 0 0 41px; display: flex; flex-direction: column; gap: 4px; color: var(--dim); font-size: .9643rem; line-height: 1.45; }
.unchecked-list strong { color: var(--text); font-weight: 600; }
</style>
