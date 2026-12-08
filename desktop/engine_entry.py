"""Point d'entrée du moteur embarqué dans l'application de bureau (construit par PyInstaller)."""

import multiprocessing
import sys

# Avant tout import lourd : sous Windows, l'application sans console peut lancer le moteur
# sans sortie d'erreur ni sortie standard (elles valent alors `None`) ; on les remplace par
# des flux valides pour qu'aucune écriture ne fasse échouer un traitement.
from flouto.journal import ensure_streams

ensure_streams()

from flouto.cli import main  # noqa: E402 - après la protection des sorties

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
