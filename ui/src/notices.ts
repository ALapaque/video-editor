// Ce que le moteur signale sur le projet et sur l'export, commun aux deux modes : avis à lire une
// fois (vidéo redressée, projet retrouvé, projet rangé ailleurs), vidéo introuvable (la retrouver
// ou recréer le projet), enregistrement refusé (disque plein : réessayer, ou enregistrer
// ailleurs), plan de l'export (ce que la vidéo floutée contiendra, sa taille, la place libre) et
// refus de l'export reconnus à leur code (`name_too_long`, `disk_full`).
import { computed, reactive, watch } from "vue";
import { ApiError, call, type ExportPlan, type Notice, type RenderOptions } from "./api";
import { getPref, setPref, whenPrefsLoaded } from "./prefs";
import { notify, project, refresh, state } from "./store";

// --- Avis à lire une fois -------------------------------------------------------

const CLOSED = "moto-blur:avis-fermes";
const closed = reactive<{ keys: string[] }>({ keys: [] });
whenPrefsLoaded(() => {
  const saved = getPref(CLOSED);
  closed.keys = Array.isArray(saved) ? saved.filter((k): k is string => typeof k === "string") : [];
});

function noticeKey(path: string, n: Notice): string {
  return [path, n.code, n.clip ?? "", n.folder ?? "", n.project ?? ""].join("|");
}

/** Avis du projet ouvert pas encore fermés : chacun n'est montré qu'une fois. */
export const notices = computed(() => {
  const p = project.value;
  if (!p) return [] as (Notice & { key: string })[];
  return (p.notices ?? []).map((n) => ({ ...n, key: noticeKey(p.path, n) })).filter((n) => !closed.keys.includes(n.key));
});

/** Ferme un avis : il ne revient pas, même après un nouveau lancement. */
export function closeNotice(key: string): void {
  if (closed.keys.includes(key)) return;
  closed.keys = [...closed.keys, key].slice(-200);
  setPref(CLOSED, closed.keys);
}

// --- Vidéo introuvable ------------------------------------------------------------

/** Rattache le clip à sa vidéo déplacée ou renommée. Renvoie "" si c'est fait, sinon la raison
 *  du refus (autre vidéo, fichier introuvable, traitement en cours), à afficher sur place. */
export async function relinkClip(clip: string, path: string): Promise<string> {
  try {
    await call("POST", "/api/clip/relink", { clip, path });
  } catch (error) {
    if (error instanceof ApiError && error.code === "unreachable") return "";
    if (error instanceof ApiError && error.code === "fingerprint_mismatch") return `Ce n'est pas la même vidéo : ${error.message}`;
    if (error instanceof ApiError && error.code === "busy") return "Un traitement est en cours : attendez qu'il soit fini, puis recommencez.";
    return (error as Error).message;
  }
  await refresh();
  return "";
}

/** Recrée le projet à partir de ses vidéos ; l'ancien est mis de côté (renvoyé), jamais effacé. */
export async function recreateProject(): Promise<string | null> {
  try {
    const done = await call<{ set_aside: string | null }>("POST", "/api/project/recreate", {});
    await refresh();
    return done.set_aside;
  } catch (error) {
    if (!(error instanceof ApiError && error.code === "unreachable")) notify((error as Error).message, "error");
    return null;
  }
}

// --- Enregistrement refusé (disque plein…) ------------------------------------------
// Un traitement (analyse…) a fini mais le projet n'a pas pu être enregistré (codes `disk_full`,
// `read_only`) : le travail reste dans le moteur tant que Flouto est ouvert. On propose de
// réessayer, ou d'enregistrer ailleurs, jusqu'à ce que ce soit fait.

export const unsaved = reactive({ on: false, message: "" });
let handled = "";
watch(() => state.data.job, (j) => {
  if (!j || j.state !== "error" || j.kind === "render" || !["disk_full", "read_only"].includes(j.code ?? "")) return;
  const key = `${j.kind}:${j.created ?? ""}:${j.finished ?? ""}`;
  if (key === handled) return;
  handled = key;
  Object.assign(unsaved, { on: true, message: j.message });
});
// un autre projet ouvert : l'avis ne le concerne pas (au premier état reçu, rien n'est effacé)
watch(() => project.value?.path, (path, before) => {
  if (before !== undefined && path !== before) Object.assign(unsaved, { on: false, message: "" });
});

/** Réessaie d'enregistrer le projet, ou l'enregistre dans `folder` (un autre disque). Renvoie ""
 *  si c'est fait, sinon la raison du refus. */
export async function saveAgain(folder?: string): Promise<string> {
  const p = project.value;
  if (!p) return "";
  let path: string | undefined;
  if (folder) {
    const sep = folder.includes("\\") && !folder.includes("/") ? "\\" : "/";
    path = folder.endsWith(sep) ? folder + p.name : folder + sep + p.name;
  }
  try {
    await call("POST", "/api/save", path ? { path } : {});
  } catch (error) {
    if (error instanceof ApiError && error.code === "unreachable") return "";
    return (error as Error).message;
  }
  Object.assign(unsaved, { on: false, message: "" });
  await refresh();
  return "";
}

// --- Export : plan et refus -------------------------------------------------------

/** Taille lisible, en Mo ou Go. */
export function bytesText(bytes: number): string {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1).replace(".", ",")} Go`;
  return `${Math.max(1, Math.round(bytes / 1e6))} Mo`;
}

/** Liste en français : « a, b et c ». */
export function listText(items: string[]): string {
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} et ${items[items.length - 1]}`;
}

/** Refus de l'export reconnu à son code, montré à côté du champ concerné. */
export const exportRefusal = reactive({ code: "", message: "", needed: 0, free: 0 });
export function clearRefusal(): void {
  Object.assign(exportRefusal, { code: "", message: "", needed: 0, free: 0 });
}
/** Erreur de l'export à montrer sur place (nom trop long, disque plein) : vrai si elle l'est. */
export function refusalShown(error: unknown): boolean {
  if (!(error instanceof ApiError) || !["name_too_long", "disk_full"].includes(error.code)) return false;
  Object.assign(exportRefusal, {
    code: error.code, message: error.message,
    needed: Number(error.data.needed_bytes ?? 0), free: Number(error.data.free_bytes ?? 0),
  });
  return true;
}

/** Plan de l'export pour ces réglages : `plan` (ou null), `error` (refus du moteur, sinon "").
 *  `name_too_long` est aussi rangé dans `exportRefusal` pour s'afficher près du nom. */
export async function fetchPlan(options: Partial<RenderOptions> & { output: string }): Promise<{ plan: ExportPlan | null; error: string }> {
  try {
    const plan = await call<ExportPlan>("POST", "/api/export/plan", options);
    if (exportRefusal.code === "name_too_long") clearRefusal();
    return { plan, error: "" };
  } catch (error) {
    if (error instanceof ApiError && error.code === "unreachable") return { plan: null, error: "" };
    if (refusalShown(error)) return { plan: null, error: "" };
    return { plan: null, error: (error as Error).message };
  }
}
