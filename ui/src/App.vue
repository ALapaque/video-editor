<script setup lang="ts">
// Racine de l'application : écran de choix du mode au premier lancement, puis l'assistant
// (mode simple) ou l'interface complète (mode avancé). Le projet ouvert vit dans le moteur et
// dans `store` : changer de mode ne le ferme pas et ne perd rien.
import { onBeforeUnmount, onMounted } from "vue";
import Advanced from "./components/Advanced.vue";
import Icon from "./components/Icon.vue";
import LinkLost from "./components/LinkLost.vue";
import ModeChoice from "./components/ModeChoice.vue";
import ProjectRecovery from "./components/ProjectRecovery.vue";
import Wizard from "./components/Wizard.vue";
import { dropToBatch } from "./batch";
import { historyShortcut, installDrop, redo, undo } from "./extras";
import { connection, loadMode, refresh, state, watchLink } from "./store";
import { drop, droppedFile } from "./wizard";
import { openProject } from "./recovery";

/** Fichiers déposés sur la fenêtre (application installée) : la file d'attente les prend si son
 *  dialogue est ouvert ; sinon l'assistant décide ; en mode avancé, le premier s'ouvre simplement. */
async function onDrop(paths: string[]): Promise<void> {
  if (dropToBatch(paths)) return;
  if (drop.target) return drop.target(paths);
  const file = droppedFile(paths);
  if (file && (await openProject(file))) await refresh();
}

/** Ctrl+Z / Ctrl+Y : annuler et rétablir, dans les deux modes. */
function onHistoryKey(event: KeyboardEvent): void {
  const target = event.target;
  // Une case à cocher ou un curseur garde le focus après le clic mais n'a rien à annuler lui-même
  // (ce n'est pas une saisie de texte) : le raccourci y annule bien la dernière modification.
  if (target instanceof HTMLInputElement && ["checkbox", "radio", "range"].includes(target.type)) {
    if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
    const key = event.key.toLowerCase();
    const back = key === "z" && !event.shiftKey;
    if (!back && key !== "y" && key !== "z") return;
    event.preventDefault();
    void (back ? undo() : redo());
    return;
  }
  historyShortcut(event);
}

loadMode();
onMounted(() => {
  void refresh();
  watchLink(); // liaison avec le moteur surveillée : écran « liaison perdue » s'il ne répond plus
  installDrop((paths) => void onDrop(paths));
  window.addEventListener("keydown", onHistoryKey);
});
onBeforeUnmount(() => window.removeEventListener("keydown", onHistoryKey));
</script>

<template>
  <ModeChoice v-if="!state.mode" />
  <Wizard v-else-if="state.mode === 'simple'" />
  <Advanced v-else />
  <!-- Flous de l'aperçu pas encore chargés après un échec : on ne laisse pas croire qu'il n'y en a aucun. -->
  <div v-if="state.zonesUnavailable && !connection.lost" class="zones-unavailable" role="status" data-zones-unavailable>
    <Icon name="alert" />
    <span>Aperçu des flous indisponible pour le moment, nouvel essai en cours. La vidéo enregistrée sera floutée normalement.</span>
  </div>
  <ProjectRecovery />
  <LinkLost />
</template>

<style scoped>
.zones-unavailable {
  position: fixed; z-index: 31; top: 58px; left: 50%; transform: translateX(-50%); display: flex; align-items: center; gap: 8px;
  max-width: min(640px, calc(100vw - 32px)); padding: 7px 12px; background: #2a181b; border: 1px solid var(--danger-line);
  border-radius: var(--r-md); color: #ffd9dc; font-size: .9643rem; box-shadow: 0 12px 32px rgba(0, 0, 0, .45); pointer-events: none;
}
.zones-unavailable .icon { color: var(--danger); flex: none; }
</style>
