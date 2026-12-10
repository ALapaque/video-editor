// Après l'écriture de la vidéo exportée, le moteur la relit avec le détecteur (contrôle, fiche Z7)
// et écrit un compte rendu à côté (fiche N2) : voir `Job.export`. Ce module dit, pour les deux
// modes, si l'on en est à ce contrôle, et garde les instants où quelque chose est resté net pour
// qu'on puisse y revenir pendant la correction. Tout est reconnu au code, jamais à la phrase.
import { computed, reactive, watch } from "vue";
import type { ExportFound, ExportResult } from "./api";
import { job, project, segments } from "./store";
import { clock } from "./wizard";

/** Instants montés au plus dans la liste (le reste : « et N autres »). */
export const FOUND_SHOWN = 10;

/** La vidéo est écrite ; le contrôle (ou le compte rendu) est en cours : arrêter ne fait que le passer. */
export const checking = computed(() => {
  const j = job.value;
  return !!j && j.kind === "render" && j.state === "running" && (!!j.export?.pending || j.stage === "check");
});

/** Avancement du contrôle : images regardées et à regarder. Avant la première image (chargement
 *  du détecteur), la tâche porte encore les nombres de l'encodage : on compte alors zéro. */
export const checkCount = computed(() => {
  const j = job.value;
  return j && checking.value && j.stage === "check" ? { done: j.done, total: j.total } : { done: 0, total: 0 };
});
export const checkPercent = computed(() => (checkCount.value.total ? Math.min(100, Math.round((100 * checkCount.value.done) / checkCount.value.total)) : 0));
/** « 3 images regardées sur 12 », ou « Préparation du contrôle… » avant la première. */
export const checkText = computed(() => {
  const { done, total } = checkCount.value;
  if (!total) return "Préparation du contrôle…";
  return `${done} ${done > 1 ? "images regardées" : "image regardée"} sur ${total}`;
});

/** Phrase de l'avancement pendant le contrôle, la même dans les deux modes. */
export const CHECKING_TEXT = "Vidéo écrite. Contrôle de la vidéo exportée…";

/** Un instant à montrer : « visage à 0:04 ». Un même genre d'objet au même instant affiché n'est dit qu'une fois. */
export interface Instant {
  key: string;
  time: number;
  kind: ExportFound["kind"];
  label: string;
}

export function instants(found: ExportFound[]): Instant[] {
  const out: Instant[] = [];
  const seen = new Set<string>();
  for (const f of found) {
    const at = clock(f.time);
    const key = `${f.kind}@${at}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ key, time: f.time, kind: f.kind, label: `${f.kind === "plate" ? "plaque" : "visage"} à ${at}` });
  }
  return out;
}

/** Nom du fichier d'un chemin (Windows ou Mac). */
export function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}

/** Montage du projet ouvert, image par image : c'est lui qui place chaque instant de la vidéo exportée. */
const montage = computed(() => segments.value.map((s) => `${s.clip.id}:${s.inFrame}-${s.outFrame}`).join(" "));

/** Dernier contrôle qui a trouvé quelque chose de net, pour le projet ouvert : la liste reste
 *  sous la main pendant la correction, jusqu'au prochain export complet ou à sa fermeture.
 *  `montage` : le montage qui a donné cette vidéo (ses instants se comptent dans ce montage-là). */
export const lastFound = reactive({ path: "", output: "", montage: "", found: [] as ExportFound[] });

export function keepExport(result: ExportResult | null | undefined): void {
  const found = result?.check?.code === "check_found" ? result.check.found : [];
  Object.assign(lastFound, { path: project.value?.path ?? "", output: result?.output ?? "", montage: montage.value, found: [...found] });
}
export function dropFound(): void {
  Object.assign(lastFound, { path: "", output: "", montage: "", found: [] });
}
/** Quelque chose est resté net dans le dernier export du projet ouvert. */
const kept = computed(() => !!lastFound.path && lastFound.path === project.value?.path && lastFound.found.length > 0);
/** Vrai : le montage a changé depuis cet export (coupe, passage retiré ou déplacé). Ses instants ne
 *  tombent plus au même endroit de la vidéo : ils ne sont plus proposés (un instant faux ferait
 *  croire qu'il n'y a rien à voir), on dit à la place d'exporter de nouveau. Le montage remis
 *  comme il était (annulation), ils reviennent. */
export const foundMoved = computed(() => kept.value && lastFound.montage !== montage.value);
/** Instants nets du dernier export du projet ouvert (aucun dès que le montage a changé : `foundMoved`). */
export const foundNow = computed(() => (kept.value && !foundMoved.value ? instants(lastFound.found) : []));

// Fin d'un export complet (dans les deux modes) : ses instants remplacent ceux d'avant.
watch(() => job.value?.state, (now, before) => {
  const j = job.value;
  if (!j || before !== "running" || now !== "done" || j.kind !== "render" || j.result !== "video") return;
  keepExport(j.export);
});
