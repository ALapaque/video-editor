<script setup lang="ts">
// Écran « liaison avec le moteur perdue » : un seul état, en plein écran, par-dessus tout le reste.
// Le moteur (le programme qui fait les calculs) ne répond plus : de nouveaux essais partent seuls,
// de plus en plus espacés ; « Réessayer maintenant » en lance un tout de suite. À la reprise, le
// message de reprise (store.ts) dit ce qui a été interrompu.
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useDialog } from "../dialog";
import Icon from "./Icon.vue";
import { checkLink, connection, jobPhrase } from "../store";

const now = ref(Date.now());
const ticker = window.setInterval(() => (now.value = Date.now()), 500);
onBeforeUnmount(() => window.clearInterval(ticker));

const wait = computed(() => Math.max(0, Math.ceil((connection.nextTry - now.value) / 1000)));
const status = computed(() => {
  if (connection.checking) return "Nouvel essai en cours…";
  return wait.value > 0 ? `Nouvel essai dans ${wait.value} s.` : "Nouvel essai en cours…";
});

// comportement commun des dialogues : le focus va sur « Réessayer maintenant » et reste dans
// l'écran ; Échap ne le ferme pas (il n'y a rien derrière qui marche tant que le moteur ne répond pas)
const box = ref<HTMLDivElement>();
const { refocus } = useDialog(box, { open: () => connection.lost, initial: "[data-retry]" });
// le bouton est inactif pendant un essai : il reprend le focus dès qu'il redevient actif
watch(() => connection.checking, (now) => !now && document.activeElement === box.value && void nextTick(refocus));
</script>

<template>
  <Transition name="modal">
    <div v-if="connection.lost" class="modal link-lost" data-link-lost>
      <div ref="box" class="dialog link-dialog" role="alertdialog" tabindex="-1" aria-modal="true" aria-labelledby="link-title" aria-describedby="link-text">
        <div class="link-head">
          <Icon name="alert" />
          <h1 id="link-title">Flouto ne répond plus</h1>
        </div>
        <p id="link-text">
          La liaison avec le moteur de Flouto, la partie qui fait les calculs, est perdue.
          <template v-if="connection.interrupted">
            Ce qui était en cours ({{ jobPhrase(connection.interrupted) }}) est peut-être interrompu.
          </template>
        </p>
        <p class="dim">Vos corrections sont enregistrées au fur et à mesure : elles ne sont pas perdues.</p>
        <p class="link-status" role="status" aria-live="polite">{{ status }}</p>
        <div class="link-actions">
          <button class="primary" data-retry :disabled="connection.checking" @click="checkLink()">Réessayer maintenant</button>
        </div>
        <p class="dim link-help">
          Si cela dure : si Flouto vous propose de relancer le moteur, acceptez ; sinon, fermez Flouto puis
          rouvrez-le.
        </p>
      </div>
    </div>
  </Transition>
</template>

<style scoped>
.link-lost { z-index: 100; background: rgba(5, 6, 7, .9); }
.link-dialog { display: flex; flex-direction: column; gap: 12px; width: min(480px, calc(100vw - 32px)); padding: 22px 24px; }
.link-head { display: flex; align-items: center; gap: 10px; }
.link-head .icon { color: var(--danger); }
.link-head h1 { font-size: 1.2858rem; font-weight: 600; }
.link-status { color: var(--text); font-variant-numeric: tabular-nums; }
.link-actions { display: flex; gap: 8px; }
.link-help { font-size: .9286rem; }
</style>
