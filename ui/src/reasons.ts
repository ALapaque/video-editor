// Raisons des passages à vérifier (fiche I15). Le moteur les rédige, et donne pour chacune un code
// stable (`project.reason_codes`, liste dans `server.REASON_CODES`) et l'objet suivi qu'elle nomme
// (`project.reason_objects`). L'interface les reconnaît à ce code, jamais à leur texte ; une raison
// sans code est montrée telle quelle.

import { project } from "./store";

/** Code stable d'une raison de relecture ("" : inconnue). */
export function reasonCode(raw: string): string {
  return project.value?.reason_codes?.[raw] ?? "";
}

/** Objet suivi que nomme une raison de relecture ("" : aucun). */
export function reasonObject(raw: string): string {
  return project.value?.reason_objects?.[raw] ?? "";
}

/** Même nature de raison (même code, même objet), quels que soient les chiffres de la phrase. */
export function reasonKind(raw: string): string {
  const code = reasonCode(raw);
  return code ? `${code}|${reasonObject(raw)}` : raw;
}
