<script setup lang="ts">
// « À propos », dans l'aide des deux modes : version, licence (AGPL-3.0), adresse du code source
// et mentions des tiers. Le texte vient du moteur (GET /api/about, fichier embarqué) : il se lit
// hors ligne. L'adresse n'est pas un lien : dans l'application de bureau, un lien ouvrirait le
// site à la place de Flouto. Elle se copie.
import { onMounted, ref } from "vue";
import { call } from "../api";

interface About {
  version: string;
  development: boolean;
  license: string;
  source: string;
  mentions: string;
}
const about = ref<About | null>(null);
const error = ref("");
const copied = ref("");

onMounted(async () => {
  try {
    about.value = await call<About>("GET", "/api/about");
  } catch (e) {
    error.value = (e as Error).message;
  }
});

const address = ref<HTMLInputElement | null>(null);
async function copySource(): Promise<void> {
  if (!about.value) return;
  try {
    await navigator.clipboard.writeText(about.value.source);
    copied.value = "Adresse copiée : collez-la dans votre navigateur.";
  } catch {
    // presse-papiers refusé : l'adresse est sélectionnée, à copier soi-même
    address.value?.focus();
    address.value?.select();
    copied.value = "L'adresse est sélectionnée : copiez-la (Ctrl+C, ou Cmd+C sur Mac).";
  }
}
</script>

<template>
  <section class="help-part" data-about>
    <h4>À propos</h4>
    <p v-if="error" class="error">{{ error }}</p>
    <template v-if="about">
      <p data-about-version>
        Flouto, version {{ about.development ? `de développement (${about.version})` : about.version }}.
      </p>
      <p data-about-license>
        Flouto est un logiciel libre, sous licence GNU AGPL version 3 ou ultérieure ({{ about.license }}) :
        vous pouvez l'utiliser, l'étudier, le modifier et le partager selon ses conditions. Il est fourni sans
        garantie.
      </p>
      <label class="about-source">
        <span>Code source :</span>
        <input ref="address" readonly spellcheck="false" :value="about.source" data-about-source @focus="($event.target as HTMLInputElement).select()" />
        <button type="button" data-about-copy @click="copySource">Copier l'adresse</button>
      </label>
      <p v-if="copied" class="help-note" role="status" data-about-copied>{{ copied }}</p>
      <details class="help-details" data-about-mentions>
        <summary>Licences des logiciels inclus dans Flouto</summary>
        <pre v-if="about.mentions" class="about-mentions" tabindex="0" data-about-text>{{ about.mentions }}</pre>
        <p v-else class="help-note warn" data-about-missing>
          Le texte des licences est introuvable dans cette installation. Il se trouve aussi dans le code source
          (fichier src/flouto/MENTIONS.md).
        </p>
      </details>
    </template>
  </section>
</template>

<style>
.about-source { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.about-source input { flex: 1 1 220px; min-width: 0; font-family: var(--mono); font-size: .9286rem; }
.about-mentions {
  max-height: 260px; overflow: auto; margin: 6px 0 0; padding: 8px; white-space: pre-wrap; word-break: break-word;
  font-family: var(--mono); font-size: .8929rem; line-height: 1.45; border: 1px solid var(--line);
  border-radius: 6px;
}
</style>
