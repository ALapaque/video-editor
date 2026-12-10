<script setup lang="ts">
// Pendant la correction, dans les deux modes : les instants où le contrôle de la dernière vidéo
// exportée a trouvé un visage ou une plaque nets. Un clic place la tête de lecture à l'instant ;
// la liste reste jusqu'au prochain export complet, ou jusqu'à ce qu'on la ferme. Si le montage a
// changé depuis l'export, ses instants ne tombent plus au même endroit : une phrase les remplace.
import { computed } from "vue";
import { dropFound, FOUND_SHOWN, foundMoved, foundNow } from "../exported";
import Icon from "./Icon.vue";

const props = defineProps<{ simple?: boolean }>();
const emit = defineEmits<{ seek: [time: number] }>();
const shown = computed(() => foundNow.value.slice(0, FOUND_SHOWN));
const more = computed(() => foundNow.value.length - shown.value.length);
</script>

<template>
  <div v-if="foundNow.length" class="found-bar" :class="{ simple: props.simple }" data-found-bar>
    <p><Icon name="alert" /><span class="grow"><strong>Reste net dans la vidéo exportée&nbsp;:</strong></span>
      <button class="icon-btn bare" title="Ne plus afficher cette liste" aria-label="Ne plus afficher cette liste" data-found-close @click="dropFound"><Icon name="close" :size="14" /></button>
    </p>
    <ul>
      <li v-for="i in shown" :key="i.key"><button class="small" :data-found="i.kind" :data-found-time="i.time" @click="emit('seek', i.time)">{{ i.label }}</button></li>
      <li v-if="more > 0" class="dim">et {{ more }} {{ more > 1 ? "autres" : "autre" }}</li>
    </ul>
    <small>Ajoutez un flou là où quelque chose reste reconnaissable, puis {{ props.simple ? "créez de nouveau la vidéo" : "exportez de nouveau" }}.</small>
  </div>
  <!-- le montage a changé depuis l'export : ses instants ne sont plus les bons, on ne les propose plus -->
  <div v-else-if="foundMoved" class="found-bar" :class="{ simple: props.simple }" data-found-bar data-found-moved>
    <p><Icon name="alert" /><span class="grow"><strong>Quelque chose restait net dans la dernière vidéo exportée.</strong></span>
      <button class="icon-btn bare" title="Ne plus afficher ce rappel" aria-label="Ne plus afficher ce rappel" data-found-close @click="dropFound"><Icon name="close" :size="14" /></button>
    </p>
    <small>Le montage a changé depuis : les instants relevés ne tombent plus au même endroit. {{ props.simple ? "Créez de nouveau la vidéo : elle sera contrôlée." : "Exportez de nouveau : la nouvelle vidéo sera contrôlée." }}</small>
  </div>
</template>

<style>
.found-bar { display: flex; flex-direction: column; gap: 7px; padding: 9px 10px; background: var(--danger-soft); border: 1px solid var(--danger-line); border-radius: 8px; text-align: left; }
.found-bar p { display: flex; align-items: center; gap: 8px; font-size: .9643rem; }
.found-bar p > .icon { color: var(--danger); }
.found-bar ul { display: flex; flex-wrap: wrap; gap: 5px; margin: 0; padding: 0; list-style: none; align-items: center; }
.found-bar small { color: var(--dim); font-size: .9286rem; line-height: 1.4; }
.found-bar.simple p { font-size: 1rem; }
</style>
