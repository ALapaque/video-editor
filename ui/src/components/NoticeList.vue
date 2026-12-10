<script setup lang="ts">
// Dans les deux modes, en tête de l'écran : les avis du moteur sur le projet ouvert (vidéo
// redressée, projet retrouvé, projet rangé dans le dossier de Flouto), montrés une fois et à
// fermer ; et le projet qui n'a pas pu être enregistré (disque plein…), avec « Réessayer
// d'enregistrer » et « Enregistrer ailleurs… » tant que ce n'est pas fait.
import { ref } from "vue";
import { closeNotice, notices, saveAgain, unsaved } from "../notices";
import { busy, notify } from "../store";
import FilePicker from "./FilePicker.vue";
import Icon from "./Icon.vue";

const props = defineProps<{ simple?: boolean }>();
const picking = ref(false);
const working = ref(false);
const error = ref("");

async function save(folder?: string): Promise<void> {
  picking.value = false;
  working.value = true;
  error.value = await saveAgain(folder);
  working.value = false;
  if (!error.value) notify(folder ? `Projet enregistré dans « ${folder} ».` : "Projet enregistré.");
}
</script>

<template>
  <div v-if="notices.length || unsaved.on" class="notice-list" :class="{ simple: props.simple }">
    <div v-if="unsaved.on" class="banner error notice" role="alert" data-unsaved>
      <Icon name="alert" />
      <div class="notice-text">
        <span><strong>Le projet n'a pas pu être enregistré.</strong> {{ unsaved.message }} Votre travail est gardé tant que Flouto reste ouvert.</span>
        <span v-if="error" class="field-error" data-save-error>{{ error }}</span>
        <span class="row">
          <button class="small primary" data-save-again :disabled="busy || working" @click="save()">Réessayer d'enregistrer</button>
          <button class="small" data-save-elsewhere :disabled="busy || working" @click="picking = true">Enregistrer ailleurs…</button>
        </span>
      </div>
    </div>
    <div v-for="n in notices" :key="n.key" class="banner notice" role="status" :data-notice="n.code">
      <Icon name="info" />
      <div class="notice-text">{{ n.message }}</div>
      <button class="icon-btn bare" aria-label="Fermer l'avis" title="Fermer" data-notice-close @click="closeNotice(n.key)"><Icon name="close" :size="14" /></button>
    </div>
    <FilePicker v-if="picking" title="Enregistrer le projet dans quel dossier ?" folder :simple="props.simple" @pick="save" @close="picking = false" />
  </div>
</template>

<style>
.notice-list { display: flex; flex-direction: column; gap: 6px; }
.notice-list .banner.notice { display: flex; align-items: flex-start; gap: 10px; }
.notice-list .notice-text { flex: 1; min-width: 0; line-height: 1.45; display: flex; flex-direction: column; gap: 6px; align-items: flex-start; }
.notice-list .notice-text .row { flex-wrap: wrap; }
.notice-list.simple { margin-bottom: 12px; font-size: 1rem; }
</style>
