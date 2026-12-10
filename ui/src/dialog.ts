// Comportement commun des dialogues (fiche I14) : le focus entre dans le dialogue à l'ouverture,
// Tab et Maj+Tab restent dedans, Échap le ferme quand c'est sans danger, et le focus revient à
// l'élément d'origine à la fermeture. Les dialogues ouverts forment une pile : seul celui du
// dessus répond au clavier (un détail ouvert depuis le dialogue d'export, par exemple).
//
// Tant qu'un dialogue est ouvert, les raccourcis de la page derrière lui (lecture, image par
// image, Entrée de l'assistant…) ne s'appliquent pas : `dialogOpen()` le dit aux écouteurs de la
// page, et un écouteur posé sur le document arrête les touches avant ceux de la fenêtre.
import { nextTick, onBeforeUnmount, onMounted, ref, watch, type Ref } from "vue";

export interface DialogOptions {
  /** Échap : ce qu'il faut faire. Absent : Échap ne ferme pas ce dialogue (rien de sûr à faire). */
  escape?: () => void;
  /** Élément qui reçoit le focus à l'ouverture (sélecteur, cherché dans le dialogue). Par défaut :
   *  `[data-main]` s'il est actif, sinon le dialogue lui-même (lu par son titre). */
  initial?: string;
  /** Dialogue affiché à l'intérieur d'un composant qui reste monté (`v-if` interne) : il n'est
   *  dans la pile que tant que cette valeur est vraie. Absent : ouvert tant que le composant l'est. */
  open?: () => boolean;
}

interface Entry {
  box: Ref<HTMLElement | null | undefined>;
  options: DialogOptions;
  opener: Element | null;
}

const stack: Entry[] = [];
/** Nombre de dialogues ouverts (réactif). */
const count = ref(0);

/** Un dialogue modal est ouvert : le clavier lui appartient. */
export function dialogOpen(): boolean {
  return count.value > 0;
}

// `summary` : en-tête d'un bloc repliable (« Voir le diagnostic », licences), atteignable par Tab comme hors
// d'un dialogue
const FOCUSABLE = "button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], summary, [tabindex]:not([tabindex='-1'])";

/** Éléments atteignables par Tab dans le dialogue, dans l'ordre du document (cachés exclus). */
export function focusables(box: HTMLElement): HTMLElement[] {
  return [...box.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((e) => e.getClientRects().length > 0 && !e.closest("[inert]"));
}

function top(): Entry | null {
  return stack[stack.length - 1] ?? null;
}

function onKey(event: KeyboardEvent): void {
  const entry = top();
  const box = entry?.box.value;
  if (!entry || !box) return;
  if (event.key === "Tab") {
    const list = focusables(box);
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!list.length) {
      box.focus();
      return;
    }
    const index = list.indexOf(document.activeElement as HTMLElement);
    const next = event.shiftKey ? (index <= 0 ? list.length - 1 : index - 1) : index < 0 || index === list.length - 1 ? 0 : index + 1;
    list[next].focus();
  } else if (event.key === "Escape") {
    // Échap n'atteint jamais la page derrière un dialogue (elle quitterait un écran, abandonnerait
    // une correction…) ; il ferme le dialogue seulement quand c'est sans danger.
    event.preventDefault();
    event.stopImmediatePropagation();
    entry.options.escape?.();
  }
}
/** Après le dialogue lui-même : les autres touches ne vont pas plus loin que le document, donc
 *  jamais jusqu'aux raccourcis posés sur la fenêtre (lecture, image par image…). */
function stopBehind(event: KeyboardEvent): void {
  if (count.value > 0) event.stopPropagation();
}
window.addEventListener("keydown", onKey, true);
document.addEventListener("keydown", stopBehind);

function focusInitial(entry: Entry): void {
  void nextTick(() => {
    const box = entry.box.value;
    if (!box || top() !== entry) return;
    if (box.contains(document.activeElement) && document.activeElement !== box) return; // déjà dedans (champ choisi par le dialogue)
    let wanted = entry.options.initial ? box.querySelector<HTMLElement>(entry.options.initial) : box.querySelector<HTMLElement>("[data-main]:not(:disabled)");
    if (wanted && (wanted as HTMLButtonElement).disabled) wanted = null; // inactif pour l'instant : le dialogue lui-même
    if (!box.hasAttribute("tabindex")) box.setAttribute("tabindex", "-1");
    (wanted ?? box).focus({ preventScroll: true });
  });
}

function push(entry: Entry, focus = true): void {
  if (stack.includes(entry)) return;
  entry.opener = document.activeElement;
  stack.push(entry);
  count.value = stack.length;
  if (focus) focusInitial(entry);
}
function pop(entry: Entry): void {
  const index = stack.indexOf(entry);
  if (index < 0) return;
  const wasTop = index === stack.length - 1;
  stack.splice(index, 1);
  count.value = stack.length;
  const opener = entry.opener;
  entry.opener = null;
  if (!wasTop) {
    // fermé sous un autre dialogue (l'export qui se ferme quand sa progression s'ouvre) : le focus
    // reste dans celui du dessus, qui rendra plus tard le focus à l'élément d'origine
    for (const above of stack.slice(index)) {
      if (!(above.opener instanceof Node) || !document.contains(above.opener) || entry.box.value?.contains(above.opener)) above.opener = opener;
    }
    return;
  }
  // le focus revient à l'élément d'origine s'il est encore là, sinon au dialogue du dessous
  if (opener instanceof HTMLElement && document.contains(opener) && opener !== document.body) opener.focus({ preventScroll: true });
  else {
    const below = top()?.box.value;
    if (below) (focusables(below)[0] ?? below).focus({ preventScroll: true });
  }
}

/** Pose le comportement commun sur un dialogue. `box` : l'élément `role="dialog"`. Renvoie
 *  `refocus()` : remet le focus initial (le contenu du dialogue a changé d'écran). */
export function useDialog(box: Ref<HTMLElement | null | undefined>, options: DialogOptions = {}): { refocus: () => void } {
  const entry: Entry = { box, options, opener: null };
  if (options.open) {
    const open = options.open;
    // `flush: "sync"` : l'élément qui avait le focus est noté avant que le dialogue ne s'affiche ;
    // le focus entre dans le dialogue une fois celui-ci affiché (`flush: "post"`)
    watch(() => open(), (now) => (now ? push(entry, false) : pop(entry)), { flush: "sync" });
    watch(() => open(), (now) => now && focusInitial(entry), { flush: "post" });
    onMounted(() => open() && push(entry));
  } else {
    // noté dès la création : un clic sur un bouton d'ouverture garde le focus sur ce bouton
    entry.opener = document.activeElement;
    onMounted(() => {
      const opener = entry.opener;
      push(entry);
      if (opener) entry.opener = opener;
    });
  }
  onBeforeUnmount(() => pop(entry));
  return { refocus: () => top() === entry && (entry.box.value?.focus(), focusInitial(entry)) };
}
