// Types et appels vers le moteur local (serveur Python sur 127.0.0.1).

export interface Clip {
  id: string;
  name: string;
  path: string;
  width: number;
  height: number;
  fps_num: number;
  fps_den: number;
  frames: number;
  duration: number;
  codec: string;
  pix_fmt: string;
  has_audio: boolean;
  proxy: boolean;
  /** Aperçu net (1080 pixels sur le petit côté) déjà fabriqué pour ce clip. */
  proxy_fine: boolean;
  /** L'aperçu net apporte quelque chose : la source est plus grande que l'aperçu rapide. */
  fine_useful: boolean;
  missing: boolean;
  needs_analysis: boolean;
}

/** Passage gardé ou muet : secondes depuis le début du clip source. */
export interface Range {
  clip: string;
  start: number;
  end: number;
}

export interface ReviewItem extends Range {
  /** Identifiant stable du passage ; il change si le passage change (il est alors redemandé). */
  key: string;
  /** Validé par l'utilisateur pendant la vérification guidée. */
  done: boolean;
  kinds: string[];
  reasons: string[];
  tracks: number[];
  /** Vrai : quelque chose peut rester visible ici (objet suivi perdu, flou posé sur un autre
   *  objet) : c'est une alerte à regarder. Faux : flou douteux mais appliqué, donc sans risque ;
   *  le vérifier est facultatif. */
  risk: boolean;
  /** Raisons propres à chaque flou du passage (clé : identifiant du flou). */
  reasons_by_track?: Record<string, string[]>;
  /** Vrai : images illisibles dans la vidéo (vidéo abîmée), sautées par l'analyse. */
  unreadable?: boolean;
  /** Personne (`person`) ou véhicule (`vehicle`) proche que rien ne floute (codes `near_person`,
   *  `near_vehicle`) : passage sans flou, comme les images illisibles. */
  near?: "person" | "vehicle";
}

export interface Track {
  id: number;
  kind: string;
  /** Nom à afficher : celui de l'objet désigné à la main (« compteur », « téléphone »…), sinon la catégorie. */
  name: string;
  source: "auto" | "tracker" | "manual";
  disabled: boolean;
  /** Floutée même si son score est sous le minimum. */
  forced: boolean;
  /** Détection écartée : son meilleur score n'atteint pas le minimum, elle n'est pas floutée. */
  below_min_score: boolean;
  best_score: number;
  start: number;
  end: number;
  /** Prolongation réglée à la main pour ce flou (secondes), ou null : automatique. */
  extend_before_s: number | null;
  extend_after_s: number | null;
  /** Prolongation réellement appliquée : celle réglée à la main, sinon le réglage général,
   *  sans dépasser la durée pendant laquelle l'objet a été vu. */
  blur_before_s?: number;
  blur_after_s?: number;
  /** Morceau d'objet suivi que le logiciel a « retrouvé » tout seul après une coupure ou une
   *  perte : une supposition, qui se retire d'un clic comme un flou automatique. */
  reacquired?: boolean;
  /** Objet suivi dont le contour précis a été calculé (flou qui épouse l'objet). */
  contour?: boolean;
  score: number;
  /** Note de certitude donnée par le moteur (0 à 1) quand il a revu le flou tout au long de sa
   *  durée ; null ou absente tant qu'il ne l'a pas fait (projet d'avant, flou pas encore noté). */
  trust?: number | null;
  count: number;
  /** Place du flou à l'écran, en % de l'image. */
  area: number;
  /** Gêne du flou s'il est inutile : taille (% de l'image) × durée (jusqu'à 5 s). */
  nuisance: number;
  keyframes?: number[][];
}

/** Signalement posé pendant la relecture complète : instant d'un clip, en secondes de temps source. */
export interface Mark {
  id: number;
  clip: string;
  time: number;
}

export interface Settings {
  analysis: Record<string, string | number | boolean | string[]>;
  blur: Record<string, string | number | boolean>;
}

export interface Project {
  path: string;
  name: string;
  clips: Clip[];
  timeline: Range[];
  mutes: Range[];
  settings: Settings;
  review: ReviewItem[];
  marks: Mark[];
  tracks: Record<string, Track[]>;
  problem: string | null;
  /** Les clips du montage n'ont pas tous le même format. */
  mismatch: boolean;
  /** Choix d'alignement : "" (pas encore choisi), "first" ou "largest". */
  conform: string;
  /** Préréglage d'analyse : "normal", "difficile" (conditions difficiles), "rapide", ou "perso"
   *  quand les réglages de détection ont été modifiés à la main. */
  preset: Preset;
  /** Relecture complète (fiche I1, voir `watched.ts` et `project.read_sweep` côté moteur) :
   *  `position` : dernière position (secondes du montage) ; `done` : décidé par le moteur, tous les
   *  passages gardés au montage ont été réellement lus ; `seen` : passages lus, par clip, en secondes
   *  du clip ; `run` : identifiant de la relecture en cours (absent après une remise à zéro) ;
   *  `left` : secondes du montage non regardées ; `old` : notée faite par une ancienne version, sans
   *  passages lus (à refaire) ; `redo` : nombre de flous retirés après la relecture, qui l'ont remise
   *  « à refaire » (absent sinon) ; `applied` : usage interne du moteur. */
  sweep: {
    position: number; done: boolean; seen?: Record<string, [number, number][]>; run?: string; left?: number;
    old?: boolean; redo?: number; applied?: number;
  };
  /** « Analyser » ne fera que revoir les flous avec ce qui les entoure (court) : rien n'est à analyser. */
  recheck_only: boolean;
  /** Zones à ne jamais flouter, par clip : rectangles [x1, y1, x2, y2] en pixels de l'image source. */
  ignore: Record<string, number[][]>;
  /** Nom de la modification que « Annuler » / « Rétablir » défera ou refera (null : rien). */
  history: { undo: string | null; redo: string | null };
  /** Dernière estimation de durée d'analyse encore valable (null : pas mesurée ou périmée). */
  estimate: Estimate | null;
  /** Nom libre proposé pour la vidéo floutée, relatif au dossier du projet (`trajet_floute.mp4`,
   *  sinon `trajet_floute_2.mp4`…). */
  default_output?: string;
  /** Avis à lire une fois, à fermer (codes `rotation_redressed`, `project_relinked`,
   *  `project_elsewhere`) ; absent d'un moteur plus ancien. */
  notices?: Notice[];
  /** Dossier où la vidéo floutée est enregistrée quand on ne donne qu'un nom de fichier. */
  export_folder?: string;
  /** Objets vus mais non floutés, par clip (absent d'un moteur plus ancien). */
  unblurred?: Record<string, Unblurred>;
  /** Code stable des raisons de relecture, par texte exact de la raison (`server.REASON_CODES` :
   *  `low_confidence`, `gap_filled`, `tiny`, `short`, `edge`, `lost_end`, `lost_start`, `dropped`,
   *  `unreadable`, `object_uncertain`, `object_found`, `object_lost`). */
  reason_codes?: Record<string, string>;
  /** Objet suivi que nomme une raison de relecture, par texte exact de la raison. */
  reason_objects?: Record<string, string>;
}

/** Objets vus mais non floutés d'un clip, calculés par le moteur (fiches Z4, Z8). */
export interface Unblurred {
  /** Objets douteux qui ne seront pas floutés : `dropped.length + ignored.length`. */
  count: number;
  /** Détections écartées (trop peu sûres) mais plausibles : de vrais visages ou plaques possibles. */
  dropped: number[];
  /** Objets vraisemblables retirés parce qu'ils sont dans une zone « à ne jamais flouter ». */
  ignored: number[];
  /** Les détections écartées les plus plausibles (20 au plus), la plus plausible d'abord. */
  plausible: UnblurredItem[];
}

export interface UnblurredItem {
  track: number;
  kind: string;
  /** Secondes de temps source du clip. */
  start: number;
  end: number;
  /** Vraisemblance, de 0 à 1. */
  plausibility: number;
  best_score: number;
  /** Raison technique (en infobulle seulement). */
  reason: string;
}

/** "perso" : réglages de détection modifiés à la main, qui ne correspondent à aucun préréglage. */
export type Preset = "normal" | "difficile" | "rapide" | "perso";

export interface Estimate {
  frames: number; // images restant à analyser
  seconds: number; // durée estimée de l'analyse
  fps: number; // vitesse mesurée, en images par seconde
}

/** Profil « ma moto » enregistré sur cet ordinateur. */
export interface Profile {
  saved_at: number; // secondes Unix
  preset: Preset;
  kinds: string[];
  objects: string[]; // noms des objets suivis mémorisés (« compteur », « téléphone »…)
}

export interface Recent {
  path: string;
  name: string;
  folder: string;
  modified: number; // secondes Unix
}

export interface Storage {
  previews: { path: string; name: string; size: number; current: boolean; orphan: boolean }[];
  models: number; // octets
  freed?: number;
}

/** Préréglages d'export : même format que la source, qualité maximale, réseaux sociaux, fichier léger. */
export type ExportPreset = "source" | "youtube" | "social" | "leger";

export interface RenderOptions {
  output: string;
  preset?: ExportPreset;
  quality?: number;
  codec?: string;
  encoder?: string;
  max_side?: number;
  debug?: boolean;
  /** Extrait de contrôle : début et durée, en secondes du montage. Le fichier prend le suffixe « _extrait ». */
  window?: { start: number; duration: number };
  /** Remplacer le fichier de sortie s'il existe déjà (sinon le moteur refuse : code `exists`). */
  overwrite?: boolean;
  /** Recopier la date de tournage dans la vidéo floutée (sinon elle est retirée). */
  keep_date?: boolean;
  /** Relire la vidéo écrite avec le détecteur (vrai par défaut côté moteur ; seul `false` l'éteint). */
  check?: boolean;
  /** Écrire le compte rendu `<vidéo>_flouto.txt` à côté de la vidéo (vrai par défaut côté moteur). */
  report?: boolean;
}

/** Avis du moteur sur le projet ouvert. */
export interface Notice {
  code: string;
  message: string;
  clip?: string;
  folder?: string;
  project?: string;
}

/** Réponse de `POST /api/export/plan` : ce que l'export produira, avant de le lancer. */
export interface ExportPlan {
  output: string;
  codec: string;
  width: number;
  height: number;
  duration: number;
  copy_audio: boolean;
  /** Taille probable du fichier (estimation : à dire « environ »). */
  estimated_bytes: number;
  /** Place exigée avant de lancer l'export. */
  needed_bytes: number;
  /** Place libre dans le dossier de sortie (null : inconnue). */
  free_bytes: number | null;
  /** Ce que l'export change (codes `audio_downmix`, `odd_size`, `codec_changed`, `interlaced`,
   *  `chroma_420`, `unreadable_skipped`), phrases du moteur. */
  notes: { code: string; message: string; clip?: string }[];
  /** Ce que l'export retire des sources (codes `audio_tracks`, `subtitles`, `data_tracks`,
   *  `attachments`, `chapters`, `date`, `gps`, `device`, `title`). */
  removed: { code: string; message: string }[];
  /** Date de tournage recopiée (option `keep_date`), sinon null. */
  date: string | null;
}

export interface Job {
  kind: string;
  label: string;
  done: number;
  total: number;
  fps: number;
  state: "running" | "done" | "error" | "cancelled";
  message: string;
  /** Identifiant de la zone créée par le traitement (flou ajouté qui suit), sinon null. */
  created: number | null;
  /** File d'attente (`kind === "batch"`) : rang de la vidéo en cours, nombre de vidéos, son nom. */
  item?: [number, number, string] | null;
  /** File d'attente : un résultat par vidéo, connu à la fin du traitement. */
  results?: BatchResult[] | null;
  /** Heure de fin du traitement (secondes Unix), null tant qu'il tourne. */
  finished?: number | null;
  /** Code stable d'un échec (`disk_full`, `video_unreadable`…), sinon "". */
  code?: string;
  /** Étape en cours, en code (`server.STAGES`) : `models`, `download`, `analyze`, `recheck`,
   *  `ends`, `trust`, `proxy`, `proxy_fine`, `profile_search`, `follow_object`, `follow` ; "" sinon. */
  stage?: string;
  /** Clip concerné par l'étape en cours (identifiant), sinon "". */
  clip?: string;
  /** Objet concerné (objet suivi, objet du profil), sinon "". */
  object?: string;
  /** Issue d'un traitement terminé (`server.RESULTS`) : `complete` / `partial` (analyse),
   *  `video` / `extract` (export), `followed` / `lost` (suivi d'un objet) ; "" sinon. */
  result?: string;
  /** Fichier écrit par l'export, sinon "". */
  output?: string;
  /** Ce que le traitement a à dire, une information par élément : notes de l'analyse
   *  (`analysis`), objets du profil (`settings`, `fixed`, `no_template`, `not_found`, `found`). */
  notes?: JobNote[];
  /** Export (`kind === "render"`) : null pendant l'encodage ; dès la vidéo écrite, le contrôle et
   *  le compte rendu (`pending` vrai tant qu'ils sont en cours, étape `check`). */
  export?: ExportResult | null;
}

/** Ce qui suit l'écriture de la vidéo exportée : contrôle (fiche Z7) et compte rendu (fiche N2). */
export interface ExportResult {
  output: string;
  /** null : contrôle non demandé (ou extrait d'essai, vidéo de contrôle). */
  check: ExportCheck | null;
  /** Chemin du compte rendu écrit, sinon null. */
  report: string | null;
  /** Phrase du moteur quand le compte rendu n'a pas pu être écrit, sinon "". */
  report_error: string;
  /** Vrai : la vidéo est écrite, le contrôle ou le compte rendu est en cours. */
  pending: boolean;
}

export interface ExportCheck {
  /** Seul ce code décide de la présentation ; `message` s'affiche tel quel. */
  code: "check_clean" | "check_found" | "check_failed";
  message: string;
  /** Objets restés nets (50 au plus, dans l'ordre du temps). */
  found: ExportFound[];
  /** Choix reconnus (flous retirés à la main, zones jamais floutées), qui ne sont pas des alertes. */
  chosen: number;
  looked: number;
  step_s: number;
  seconds: number;
  export_seconds: number;
}

export interface ExportFound {
  /** Secondes du montage (= de la vidéo exportée). */
  time: number;
  kind: "face" | "plate";
  score: number;
  /** Pixels de la vidéo exportée. */
  box: number[];
}

export interface JobNote {
  code: string;
  /** Objet concerné, "" sinon. */
  object: string;
  /** Phrase rédigée par le moteur, à afficher telle quelle. */
  message: string;
}

/** Résultat d'une vidéo de la file d'attente. `path` : le projet créé à côté de la vidéo. */
export interface BatchResult {
  path: string;
  name: string;
  ok: boolean;
  message: string;
  seconds: number;
  /** `analyzed`, `interrupted` (projet gardé, analyse à reprendre), `cancelled`, ou la raison d'un
   *  échec : `not_found`, `unreadable`, `not_video`, `error` (absent d'un moteur plus ancien). */
  code?: string;
  /** Objets du profil non retrouvés (phrases du moteur). */
  notes?: string[];
}

/** Effet d'un réglage de flou sur les corrections déjà faites (voir `Tune`). */
export interface TuneCount {
  kept: number; // flous gardés qui le resteraient
  lost: number; // flous gardés qui seraient perdus
  wrong_avoided: number; // flous retirés qui ne seraient plus produits
  wrong_left: number; // flous retirés qui le seraient encore
  new: number; // objets jamais regardés qui deviendraient floutés
}

/** « Régler d'après mes corrections » : réglages de flou proposés d'après les flous retirés. */
export interface Tune {
  usable: boolean;
  /** Pourquoi rien n'est proposé, quand `usable` est faux. */
  reason: string;
  /** Flous que l'utilisateur a retirés : les erreurs du logiciel. */
  corrections: number;
  kept: number;
  now: TuneCount;
  best: TuneCount;
  /** Seulement les réglages à changer. */
  settings: { face_min_score?: number; plate_min_score?: number; min_hits?: number };
}

export interface State {
  project: Project | null;
  job: Job | null;
  version: number;
  /** Numéro de révision : monte à chaque changement de ce que l'état contient (flous, relecture,
   *  signalements, passages validés, traitements…), jamais quand rien n'a changé. */
  revision?: number;
  created?: number;
  profile: Profile | null;
  /** Fonctions disponibles sur cette installation (contour précis des objets suivis…). */
  features?: { contour: boolean };
  /** Modèles utilisables, y compris ceux ajoutés par l'utilisateur. */
  models?: { face: string[]; plate: string[] };
  undone?: string;
  redone?: string;
}

/** Zone sur une image : x1, y1, x2, y2, forme, rayon, catégorie, piste, score (null si interpolée),
 *  pistes réunies dans la zone, puis — pour la forme "contour", sinon null — le contour précis :
 *  liste de points [x, y] en pixels de l'image source, à tracer comme un polygone fermé ; enfin,
 *  quand l'objet a les siennes, les cellules de mosaïque [en largeur, en hauteur]. */
export type ZoneTuple = [
  number, number, number, number, string, number, string, number, number | null,
  number[]?, (number[][] | null)?, [number, number]?,
];

/** Détection écartée sur une image : x1, y1, x2, y2 (boîte brute), catégorie, piste, score. */
export type DroppedTuple = [number, number, number, number, string, number, number | null];

export interface Browse {
  dir: string;
  parent: string | null;
  home: string;
  folders: string[];
  files: { name: string; size: number }[];
  roots: string[];
  sep: string;
}

/** Erreur d'un appel au moteur. `code` : code stable renvoyé par le moteur (`exists`, `busy`,
 *  `not_found`…) pour reconnaître le cas sans lire le texte, ou `unreachable` quand la liaison
 *  elle-même est perdue (aucune réponse) ; `status` : statut HTTP, 0 sans réponse ; `data` : le
 *  reste de la réponse du moteur. */
export class ApiError extends Error {
  code: string;
  status: number;
  data: Record<string, unknown>;
  constructor(message: string, code: string, status: number, data: Record<string, unknown> = {}) {
    super(message);
    this.code = code;
    this.status = status;
    this.data = data;
  }
}

/** Réponse de `GET /api/progress` : le moteur répond-il, et où en est son traitement ?
 *  Légère : ni verrou ni lecture du projet côté moteur. */
export interface Progress {
  ok: boolean;
  /** Traitement en cours ou dernier traitement (mêmes champs que `State.job`), sinon null. */
  job: Job | null;
  /** Numéro de l'état du projet (`State.version`) : l'état complet n'est à redemander que s'il change. */
  state_version: number;
  /** Révision de l'état (`State.revision`). */
  state_revision?: number;
  /** Identifiant de ce démarrage du moteur : il change quand le moteur a été relancé. */
  engine: string;
}

/** Suivi de la liaison avec le moteur et filtre des états périmés, branchés par `store.ts`.
 *  `seq` : numéro d'ordre de la demande, attribué à son envoi. */
export const link = {
  reached: (): void => {},
  lost: (): void => {},
  filter: (data: unknown, _seq: number): unknown => data,
};
let sequence = 0;

export async function call<T>(method: string, url: string, body?: unknown, timeoutMs = 0): Promise<T> {
  const seq = ++sequence;
  const abort = timeoutMs ? new AbortController() : null;
  const timer = abort ? window.setTimeout(() => abort.abort(), timeoutMs) : 0;
  let response: Response;
  try {
    response = await fetch(url, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: abort?.signal,
    });
  } catch {
    // aucune réponse : moteur arrêté, ou trop long à répondre
    link.lost();
    throw new ApiError("La liaison avec le moteur de Flouto est perdue.", "unreachable", 0);
  } finally {
    if (timer) window.clearTimeout(timer);
  }
  link.reached();
  const data = await response.json().catch(() => ({ error: `Réponse illisible du moteur (erreur ${response.status}).` }));
  if (!response.ok) throw new ApiError(data.error ?? `Erreur ${response.status} du moteur.`, data.code ?? "", response.status, data);
  return link.filter(data, seq) as T;
}
