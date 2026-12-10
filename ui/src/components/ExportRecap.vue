<script setup lang="ts">
// Avant l'export, dans les deux modes (fiche I2) : ce qui ne sera PAS flouté, en trois lignes
// courtes et cliquables. Chaque ligne ouvre l'endroit où l'on peut revenir dessus : les flous
// retirés (à remettre), les objets vus mais non floutés (à flouter), les zones « à ne jamais
// flouter » (à lever). Rien n'est affiché si tout ce que le logiciel a vu est flouté.
import { computed, ref } from "vue";
import { useDialog } from "../dialog";
import type { Track } from "../api";
import { blurAllDoubtful, blurAnyway, blurName, blurSpan, nothingThere, removeIgnoreZone, setTracksDisabled, thumbUrl } from "../extras";
import { exportRecap, plausibleItems } from "../review";
import { busy, clipById, mapRange, project } from "../store";
import Icon from "./Icon.vue";
import WizThumb from "./WizThumb.vue";

const props = defineProps<{ simple?: boolean }>();
const emit = defineEmits<{ almost: [] }>(); // mode avancé : ouvrir la planche « Non floutés à regarder »
const r = exportRecap;
const open = ref<"" | "removed" | "unblurred" | "zones">("");
const shown = computed(() => r.value.removed + r.value.unblurred + r.value.zones > 0);

function n(count: number, one: string, many: string): string {
  return `${count} ${count > 1 ? many : one}`;
}

/** Flous du logiciel retirés à la main, encore dans le montage. */
const removedList = computed(() => {
  const out: { clip: string; track: Track }[] = [];
  for (const [clip, tracks] of Object.entries(project.value?.tracks ?? {})) {
    for (const t of tracks) {
      if (t.disabled && (t.source === "auto" || t.reacquired) && !t.below_min_score && mapRange({ clip, start: t.start, end: t.end }).length) out.push({ clip, track: t });
    }
  }
  return out;
});
async function putBackAll(): Promise<void> {
  const byClip = new Map<string, number[]>();
  for (const x of removedList.value) byClip.set(x.clip, [...(byClip.get(x.clip) ?? []), x.track.id]);
  for (const [clip, ids] of byClip) await setTracksDisabled(clip, ids, false);
}
/** Zones à ne jamais flouter des clips du montage. */
const zoneList = computed(() => {
  const out: { clip: string; index: number; name: string }[] = [];
  for (const clip of new Set((project.value?.timeline ?? []).map((s) => s.clip))) {
    (project.value?.ignore?.[clip] ?? []).forEach((_, index) => out.push({ clip, index, name: clipById(clip)?.name ?? clip }));
  }
  return out;
});
const others = computed(() => Math.max(0, r.value.unblurred - r.value.plausible));
function close(): void {
  open.value = "";
}
// détail ouvert par-dessus le dialogue d'export ou l'écran du mode simple : comportement commun
// des dialogues, Échap le ferme et rend le focus à la ligne cliquée
const box = ref<HTMLDivElement>();
useDialog(box, { open: () => !!open.value, escape: close });
</script>

<template>
  <div v-if="shown" class="recap" :class="{ simple: props.simple }" data-recap>
    <p class="recap-title"><Icon name="eye" />Ne sera pas flouté&nbsp;:</p>
    <ul>
      <li v-if="r.removed"><button class="recap-line" data-recap-line="removed" @click="open = 'removed'">{{ n(r.removed, "flou retiré à la main", "flous retirés à la main") }}<Icon name="chevronRight" /></button></li>
      <li v-if="r.unblurred">
        <button class="recap-line" data-recap-line="unblurred" @click="open = 'unblurred'">{{ n(r.unblurred, "détection non floutée", "détections non floutées") }}{{ r.plausible ? ` (dont ${r.plausible} ${r.plausible > 1 ? "plausibles" : "plausible"})` : "" }}<Icon name="chevronRight" /></button>
      </li>
      <li v-if="r.zones"><button class="recap-line" data-recap-line="zones" @click="open = 'zones'">{{ n(r.zones, "zone jamais floutée", "zones jamais floutées") }}{{ r.hidden ? ` (${n(r.hidden, "objet vraisemblable écarté", "objets vraisemblables écartés")})` : "" }}<Icon name="chevronRight" /></button></li>
    </ul>
    <button v-if="r.doubtful" class="small recap-all" data-blur-all :disabled="busy" title="Les objets douteux comptés par le logiciel seront floutés" @click="blurAllDoubtful()">Flouter quand même {{ r.doubtful > 1 ? `les ${r.doubtful} objets douteux` : "l'objet douteux" }}</button>
  </div>

  <div v-if="open" class="modal recap-modal" @pointerdown.self="close">
    <div ref="box" class="dialog recap-dialog" role="dialog" tabindex="-1" aria-modal="true" aria-labelledby="recap-title" :data-recap-detail="open">
      <template v-if="open === 'removed'">
        <h3 id="recap-title"><Icon name="close" :size="18" />Flous retirés à la main</h3>
        <p>Le logiciel les avait posés ; vous les avez retirés. Ils ne seront pas dans la vidéo.</p>
        <ul class="recap-items">
          <li v-for="x in removedList.slice(0, 60)" :key="`${x.clip}:${x.track.id}`">
            <WizThumb :src="thumbUrl(x.clip, x.track.id, 160)" alt="" />
            <span class="grow"><strong>{{ blurName(x.track) }}</strong><small>{{ blurSpan(x.track) }}</small></span>
            <button class="small" data-put-back :disabled="busy" @click="setTracksDisabled(x.clip, [x.track.id], false)">Remettre</button>
          </li>
        </ul>
        <p v-if="!removedList.length" data-recap-empty>Il n'y en a plus.</p>
        <div class="row end">
          <button v-if="removedList.length > 1" data-put-back-all :disabled="busy" @click="putBackAll">Tout remettre</button>
          <button class="primary" @click="close">Fermer</button>
        </div>
      </template>
      <template v-else-if="open === 'unblurred'">
        <h3 id="recap-title"><Icon name="eye" :size="18" />Vus mais non floutés</h3>
        <p>Le logiciel n'en était pas assez sûr. {{ plausibleItems.length ? "Les plus probables d'abord : flouter, ou dire que ce n'est rien." : "" }}</p>
        <ul class="recap-items">
          <li v-for="x in plausibleItems" :key="x.key" :data-doubt="x.track.id">
            <WizThumb :src="thumbUrl(x.clip, x.track.id, 160)" alt="" />
            <span class="grow"><strong>{{ x.track.kind === "plate" ? "Plaque possible" : "Visage possible" }}</strong><small>{{ blurSpan(x.track) }}</small></span>
            <button class="small primary" data-doubt-blur :disabled="busy" @click="blurAnyway(x.clip, x.track.id)">Flouter</button>
            <button class="small" data-doubt-nothing :disabled="busy" @click="nothingThere(x.clip, x.track.id)">Ce n'est rien</button>
          </li>
        </ul>
        <p v-if="others">{{ others > 1 ? `${others} autres détections, peu probables, ne sont pas floutées.` : "1 autre détection, peu probable, n'est pas floutée." }}</p>
        <div class="row end">
          <button v-if="!props.simple && r.unblurred" data-open-almost @click="close(); emit('almost')">Voir toutes les détections non floutées</button>
          <button class="primary" @click="close">Fermer</button>
        </div>
      </template>
      <template v-else>
        <h3 id="recap-title"><Icon name="ban" :size="18" />Zones jamais floutées</h3>
        <p>À ces endroits de l'image, le logiciel ne floute rien, même un vrai visage ou une vraie plaque.</p>
        <ul class="recap-items">
          <li v-for="z in zoneList" :key="`${z.clip}:${z.index}`" data-zone>
            <span class="grow"><strong>Endroit {{ z.index + 1 }}</strong><small>{{ z.name }}</small></span>
            <button class="small" :disabled="busy" @click="removeIgnoreZone(z.clip, z.index)">Le flouter de nouveau</button>
          </li>
        </ul>
        <div class="row end"><button class="primary" @click="close">Fermer</button></div>
      </template>
    </div>
  </div>
</template>

<style>
.recap { display: flex; flex-direction: column; gap: 6px; padding: 10px 12px; background: var(--raised, var(--surface)); border: 1px solid var(--line); border-radius: 8px; }
.recap-title { display: flex; align-items: center; gap: 8px; color: var(--text); font-weight: 600; }
.recap ul { margin: 0; padding: 0 0 0 24px; display: flex; flex-direction: column; gap: 2px; list-style: none; }
.recap-line { height: auto; padding: 2px 0; background: none; border: 0; color: var(--text); text-decoration: underline; text-underline-offset: 3px; text-align: left; white-space: normal; font-weight: 500; }
.recap-line:hover { color: var(--accent); }
.recap-all { align-self: flex-start; margin-left: 24px; }
.recap.simple { font-size: 1.0715rem; }
.recap-modal { z-index: 40; }
.recap-dialog { width: min(520px, calc(100vw - 32px)); }
.recap-items { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; overflow-y: auto; min-height: 0; }
.recap-items li { display: flex; align-items: center; gap: 10px; }
.recap-items .wiz-thumb { width: 72px; flex: none; }
.recap-items .grow { display: flex; flex-direction: column; flex: 1; min-width: 0; }
.recap-items small { color: var(--dim); }
</style>
