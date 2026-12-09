"""Flouto : floutage automatique (visages, plaques, objets) et montage simple de vidéos."""

# Seule source du numéro de version (pyproject.toml le lit ici). Dans le dépôt, il reste à
# 0.0.0 : c'est une copie de développement. Le flux de fabrication des installeurs
# (.github/workflows/installeurs.yml) y écrit le numéro de la version qu'il publie, si bien que
# le moteur empaqueté annonce le même numéro que l'application.
__version__ = "0.0.0"

# Vrai pour une copie de développement (dépôt, `uv run flouto`), faux dans un installeur publié.
DEVELOPMENT = __version__ == "0.0.0"
