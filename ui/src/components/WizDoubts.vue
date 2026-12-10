<script setup lang="ts">
// Mode simple : les objets que le logiciel a vus sans les flouter (trop peu sûr), les plus
// plausibles d'abord (fiches I5 et Z4). Deux réponses par objet : « Flouter » ou « Ce n'est rien ».
// Ce ne sont pas des flous : on ne les présente jamais comme « le flou de ce passage ».
import { computed, ref } from "vue";
import { blurAnyway, nothingThere, thumbUrl } from "../extras";
import { plausibleItems, type PlausibleItem } from "../review";
import { busy } from "../store";
import { clock } from "../wizard";
import Icon from "./Icon.vue";
import WizThumb from "./WizThumb.vue";

const emit = defineEmits<{ done: [] }>();
const items = plausibleItems;
const working = ref("");
const answered = ref({ blurred: 0, nothing: 0 });

// une adresse de vignette par objet, gardée : la liste ne se recharge pas à chaque réponse
const urls = new Map<string, string>();
function url(item: PlausibleItem): string {
  let u = urls.get(item.key);
  if (!u) urls.set(item.key, (u = thumbUrl(item.clip, item.track.id, 240)));
  return u;
}
function what(item: PlausibleItem): string {
  return item.track.kind === "plate" ? "Plaque possible" : "Visage possible";
}
function lasts(item: PlausibleItem): string {
  const t = item.track.end - item.track.start;
  return t < 1 ? "un instant" : `${t < 9.95 ? t.toFixed(1).replace(".", ",") : Math.round(t)} s`;
}
async function answer(item: PlausibleItem, blur: boolean): Promise<void> {
  if (working.value) return;
  working.value = item.key;
  const ok = blur ? await blurAnyway(item.clip, item.track.id) : await nothingThere(item.clip, item.track.id);
  if (ok) answered.value[blur ? "blurred" : "nothing"]++;
  working.value = "";
}
const tally = computed(() => {
  const { blurred, nothing } = answered.value;
  const parts = [];
  if (blurred) parts.push(`${blurred} ${blurred > 1 ? "objets floutés" : "objet flouté"}`);
  if (nothing) parts.push(`${nothing} ${nothing > 1 ? "écartés" : "écarté"}`);
  return parts.join(", ");
});
</script>

<template>
  <h1>Le logiciel a vu ceci sans le flouter</h1>
  <p v-if="items.length" class="wiz-lead" data-doubts-lead>
    Il n'en était pas assez sûr. Un vrai visage ou une vraie plaque peut s'y cacher&nbsp;: regardez chaque image, le plus probable d'abord.
  </p>
  <p v-else class="wiz-lead" data-doubts-none>Il ne reste rien à regarder ici.</p>
  <div v-if="items.length" class="sheet-scroll">
    <ul class="sheet-grid doubts-grid" aria-label="Objets vus mais non floutés">
      <li v-for="item in items" :key="item.key" class="doubt-item" :data-doubt="item.track.id">
        <WizThumb :src="url(item)" :alt="`${what(item)} à ${clock(item.at)}`" />
        <span class="sheet-caption" :title="item.info.reason"><span>{{ what(item) }}</span><span class="mono">{{ clock(item.at) }}</span></span>
        <span class="sheet-level">non flouté, pendant {{ lasts(item) }}</span>
        <span class="doubt-actions">
          <button class="small primary" data-doubt-blur :disabled="busy || !!working" @click="answer(item, true)">Flouter</button>
          <button class="small" data-doubt-nothing :disabled="busy || !!working" @click="answer(item, false)">Ce n'est rien</button>
        </span>
      </li>
    </ul>
  </div>
  <p class="sheet-status" :class="{ shown: !!tally }" role="status"><template v-if="tally"><Icon name="check" />{{ tally }}. « Annuler la dernière action », en haut, revient en arrière.</template><template v-else>&nbsp;</template></p>
  <div class="wiz-actions">
    <button class="primary big" data-primary data-doubts-done :disabled="!!working" @click="emit('done')">{{ items.length ? "Continuer sans les flouter" : "Continuer" }}<Icon name="arrowRight" :size="18" /></button>
  </div>
</template>

<style>
.doubts-grid { grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); }
.doubt-item { display: flex; flex-direction: column; gap: 5px; padding: 5px 5px 7px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--r-md); font-size: 1rem; }
.doubt-actions { display: flex; gap: 6px; padding: 0 2px; }
.doubt-actions button { flex: 1; padding: 0 6px; }
</style>
