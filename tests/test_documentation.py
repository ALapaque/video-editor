"""La documentation ne contredit pas le code.

- Les valeurs par défaut du tableau « Réglages utiles » de README.md sont celles du code : soit la
  valeur par défaut de l'option de la ligne de commande, soit, quand l'option n'en a pas (elle
  laisse alors le réglage du projet), celle du réglage du même nom (`AnalysisSettings`,
  `BlurSettings`).
- Le numéro de version n'a qu'une source, `flouto.__version__` : pyproject.toml le lit, la ligne
  de commande et le moteur l'annoncent.
- Chaque modèle que Flouto peut télécharger est décrit dans MODELS.md, avec son empreinte.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import fields
from pathlib import Path

import pytest

import flouto
from flouto import cli
from flouto import project as pj

ROOT = Path(__file__).resolve().parents[1]


def _table(markdown: str, heading: str) -> list[list[str]]:
    """Lignes (cellules) du premier tableau qui suit le titre `heading`."""
    text = markdown.split(heading, 1)[1]
    rows = []
    started = False
    for line in text.splitlines():
        if line.startswith("|"):
            started = True
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not set("".join(cells)) <= set("-: "):
                rows.append(cells)
        elif started:
            break
    return rows[1:]  # sans la ligne d'en-tête


def _documented_defaults() -> dict[str, str]:
    rows = _table((ROOT / "README.md").read_text(encoding="utf-8"), "### Réglages utiles")
    out = {}
    for option, default, *_ in rows:
        name = re.fullmatch(r"`(--[a-z0-9-]+)`", option)
        assert name, f"option illisible dans README.md : {option!r}"
        out[name.group(1)] = default.strip("`")
    return out


def _cli_defaults() -> dict[str, object]:
    """Valeurs par défaut des options de `flouto run` (analyse et rendu)."""
    parser = cli.build_parser()
    run = parser._subparsers._group_actions[0].choices["run"]  # noqa: SLF001
    return {opt: action.default for action in run._actions for opt in action.option_strings}  # noqa: SLF001


def _settings_defaults() -> dict[str, object]:
    values = {}
    for cls in (pj.AnalysisSettings, pj.BlurSettings):
        instance = cls()
        for f in fields(cls):
            values[f.name] = getattr(instance, f.name)
    return values


def test_readme_table_is_not_empty():
    documented = _documented_defaults()
    assert {"--margin", "--conf-new", "--face-model", "--quality"} <= set(documented)


@pytest.mark.parametrize("option", sorted(_documented_defaults()))
def test_documented_default_is_the_code_default(option):
    documented = _documented_defaults()[option]
    code = _cli_defaults()[option]
    if code is None:
        name = option[2:].replace("-", "_")
        settings = _settings_defaults()
        if name in settings:
            code = settings[name]
        elif option == "--only":
            code = None  # pas d'option : toutes les catégories (`AnalysisSettings.kinds`)
            assert pj.AnalysisSettings().kinds == list(pj.KINDS)
        else:
            pytest.fail(f"{option} n'a de valeur par défaut ni dans la ligne de commande ni dans les réglages")
    if code is None or code is False:
        assert documented == "", f"{option} : README.md annonce {documented!r}, le code n'en a pas"
    elif isinstance(code, float):
        assert float(documented) == pytest.approx(code), f"{option} : README.md {documented}, code {code}"
    else:
        assert documented == str(code), f"{option} : README.md {documented!r}, code {code!r}"


def test_command_line_help_announces_the_code_defaults():
    """Les « (défaut X) » chiffrés des aides de `flouto run` sont les valeurs du code."""
    parser = cli.build_parser()
    run = parser._subparsers._group_actions[0].choices["run"]  # noqa: SLF001
    settings = _settings_defaults()
    checked = []
    for action in run._actions:  # noqa: SLF001
        announced = re.search(r"\(défaut ?:? ?([0-9]+(?:\.[0-9]+)?)", action.help or "")
        if not announced or not action.option_strings:
            continue
        option = action.option_strings[-1]
        code = action.default if action.default is not None else settings[option[2:].replace("-", "_")]
        assert float(announced.group(1)) == pytest.approx(float(code)), (
            f"{option} : l'aide annonce {announced.group(1)}, le code {code}")
        checked.append(option)
    assert {"--margin", "--extend-s", "--conf-new", "--min-hits", "--quality"} <= set(checked)


def test_version_has_a_single_source():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in project["project"], "le numéro ne doit être écrit que dans __init__.py"
    assert "version" in project["project"]["dynamic"]
    assert project["tool"]["hatch"]["version"]["path"] == "src/flouto/__init__.py"
    # Le flux de publication réécrit cette ligne exacte (installeurs.yml) : sa forme compte.
    init = (ROOT / "src/flouto/__init__.py").read_text(encoding="utf-8")
    assert re.search(r'^__version__ = "[^"]*"', init, re.M)
    assert (flouto.__version__ == "0.0.0") == flouto.DEVELOPMENT


def test_command_line_announces_the_version(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--version"])
    assert capsys.readouterr().out.strip() == f"flouto {flouto.__version__}"


def test_every_downloadable_model_is_described_in_models_md():
    from flouto.contour import SAM_FILES
    from flouto.models import MODELS

    text = (ROOT / "MODELS.md").read_text(encoding="utf-8")
    for spec in MODELS.values():
        assert f"`{spec.name}`" in text, f"{spec.name} absent de MODELS.md"
        assert spec.sha256 in text, f"empreinte de {spec.name} absente de MODELS.md"
    assert "`sam2.1-tiny`" in text
    for name, _url, sha, _mb in SAM_FILES:
        assert sha in text, f"empreinte de SAM 2.1 ({name}) absente de MODELS.md"
