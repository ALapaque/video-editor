// Ouverture d'une vidéo ou d'un projet, avec reprise d'un projet abîmé ou venu d'une version plus
// récente de Flouto (fiche R8). Le moteur refuse alors l'ouverture (409, code `project_damaged` ou
// `project_newer`) et dit quelles issues existent (`choices`) : reprendre la dernière copie saine
// (« backup ») ou repartir de zéro (« fresh »). Dans les deux cas l'ancien fichier est mis de côté,
// jamais effacé. Le dialogue (ProjectRecovery.vue, dans App) est commun aux deux modes.

import { reactive } from "vue";
import { ApiError, call, type State } from "./api";
import { apply, notify } from "./store";

export type RecoverChoice = "backup" | "fresh";

/** Projet qui n'a pas pu être relu, tel que le moteur le décrit. */
export interface Unreadable {
  /** Ce qui a été demandé (vidéo ou fichier projet) : la reprise refait la même demande. */
  path: string;
  code: "project_damaged" | "project_newer";
  /** `unreadable`, `empty`, `incomplete` ou `newer`. */
  reason: string;
  /** Fichier projet en cause. */
  project: string;
  /** Dernière copie saine : chemin et date ISO locale (`2026-12-08T10:15:00`), sinon null. */
  backup: { path: string; saved: string } | null;
  choices: RecoverChoice[];
}

export const recovery = reactive({
  ask: null as Unreadable | null,
  working: false,
  error: "",
  /** Après une reprise : où l'ancien fichier a été rangé (null : il n'y en avait pas). */
  done: null as { action: RecoverChoice; set_aside: string | null } | null,
});
let answer: ((ok: boolean) => void) | null = null;

function unreadable(error: unknown, path: string): Unreadable | null {
  if (!(error instanceof ApiError) || (error.code !== "project_damaged" && error.code !== "project_newer")) return null;
  const d = error.data as Partial<Unreadable>;
  const choices = (Array.isArray(d.choices) ? d.choices : ["fresh"]).filter((c): c is RecoverChoice => c === "backup" || c === "fresh");
  return { path, code: error.code, reason: String(d.reason ?? ""), project: String(d.project ?? ""), backup: d.backup ?? null, choices };
}

/** Ouvre une vidéo ou un projet. Projet illisible : le dialogue de reprise s'affiche et la promesse
 *  attend la réponse. Vrai si un projet est ouvert à la fin (directement ou après reprise). */
export async function openProject(path: string): Promise<boolean> {
  try {
    apply(await call<State>("POST", "/api/open", { path }));
    return true;
  } catch (error) {
    const ask = unreadable(error, path);
    if (!ask) {
      if (!(error instanceof ApiError && error.code === "unreachable")) notify((error as Error).message, "error");
      return false;
    }
    answer?.(false); // une demande précédente restée sans réponse est abandonnée
    Object.assign(recovery, { ask, working: false, error: "", done: null });
    return new Promise<boolean>((resolve) => (answer = resolve));
  }
}

/** Reprise choisie par l'utilisateur : la même ouverture, avec `recover`. */
export async function recover(choice: RecoverChoice): Promise<void> {
  const ask = recovery.ask;
  if (!ask || recovery.working) return;
  recovery.working = true;
  recovery.error = "";
  try {
    const next = await call<State & { recovered?: { action: RecoverChoice; set_aside: string | null } }>("POST", "/api/open", { path: ask.path, recover: choice });
    apply(next);
    recovery.done = next.recovered ?? { action: choice, set_aside: null };
  } catch (error) {
    if (error instanceof ApiError && error.code === "no_backup") {
      // la copie a disparu entre-temps : seule reste l'issue « repartir de zéro »
      recovery.ask = { ...ask, backup: null, choices: ["fresh"] };
      recovery.error = "La copie de secours n'est plus disponible.";
    } else if (!(error instanceof ApiError && error.code === "unreachable")) {
      recovery.error = (error as Error).message;
    }
  } finally {
    recovery.working = false;
  }
}

/** Ferme le dialogue : après une reprise, l'ouverture continue ; sinon elle est abandonnée. */
export function closeRecovery(): void {
  const ok = !!recovery.done;
  Object.assign(recovery, { ask: null, working: false, error: "", done: null });
  const done = answer;
  answer = null;
  done?.(ok);
}

/** « 08/12/2026 à 10:15 » d'après une date ISO locale. */
export function savedText(iso: string): string {
  const [day, hour = ""] = iso.split("T");
  return `${day.slice(8, 10)}/${day.slice(5, 7)}/${day.slice(0, 4)} à ${hour.slice(0, 5)}`;
}
