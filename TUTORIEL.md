# Tutoriel : Flouto depuis le code source

Ce document s'adresse à qui veut faire tourner Flouto depuis son code source, l'utiliser en
ligne de commande, le modifier ou le publier.

**Pour simplement utiliser Flouto, installez l'application : tout est expliqué dans
[GUIDE.md](GUIDE.md)**, de l'installeur à la première vidéo floutée, sans ligne de commande.
L'interface décrite dans le guide est exactement celle que donne `uv run flouto ui`.

> **Avant de publier une vidéo** : aucun logiciel automatique ne garantit « zéro fuite ». Un
> objet que le détecteur n'a jamais vu n'est ni flouté ni signalé. Regardez toujours le résultat.

## 1. Installer depuis le code source

Il faut deux outils : `git` pour récupérer le projet et `uv` qui installe Python et tout le
reste. Node et Rust ne servent que pour recompiler l'interface ou fabriquer l'application de
bureau (section 5).

### macOS

Ouvrez l'application **Terminal** et collez ces lignes une par une :

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Fermez puis rouvrez le Terminal, et continuez :

```sh
git clone -b main https://github.com/ALapaque/video-editor.git
cd video-editor
uv sync
```

Si macOS propose d'installer les « outils de ligne de commande » au moment du `git clone`,
acceptez, attendez la fin, puis relancez la commande.

### Windows 10 ou 11

Ouvrez **PowerShell** (menu Démarrer, tapez « PowerShell ») et collez :

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
winget install --id Git.Git -e
```

Fermez puis rouvrez PowerShell, et continuez :

```powershell
git clone -b main https://github.com/ALapaque/video-editor.git
cd video-editor
uv sync
```

Sans `git`, vous pouvez aussi télécharger le projet en ZIP depuis la page GitHub (bouton
« Code », puis « Download ZIP »), le décompresser, et lancer `uv sync` dans le dossier.

### Vérifier la machine

```sh
uv run flouto info
```

Regardez la ligne « ONNX Runtime » :

| Machine | Vous devez lire | Sinon |
|---|---|---|
| Mac | `CoreML` | l'analyse tournera sur le processeur, beaucoup plus lentement |
| Windows | `Dml` | idem ; vérifiez que le pilote de la carte graphique est à jour |

Les encodeurs listés (`hevc_videotoolbox`, `hevc_amf`…) sont ceux que le logiciel essaiera ; il
se replie seul sur un encodeur logiciel si le matériel refuse.

Pour mettre à jour : `git pull` puis `uv sync` dans le dossier `video-editor`.

## 2. Lancer l'interface

Créez un dossier `samples` dans `video-editor` et mettez-y une vidéo (ce dossier n'est jamais
envoyé sur GitHub). Puis :

```sh
uv run flouto ui                       # écran d'accueil
uv run flouto ui samples/ma-video.mp4  # ouvre directement une vidéo ou un projet
```

Le navigateur s'ouvre sur l'interface, servie par le moteur sur `127.0.0.1` uniquement.
Laissez le terminal ouvert : c'est lui qui fait tourner le moteur. `Ctrl+C` dans le terminal
arrête tout. Utilisez Chrome, Edge ou Safari. Le mode d'emploi est dans [GUIDE.md](GUIDE.md),
à partir de sa partie 2.

## 3. En ligne de commande

Tout ce que fait l'interface existe aussi en commandes, pour traiter une vidéo sans y toucher :

```sh
uv run flouto probe samples/a.mp4                          # caractéristiques de la vidéo
uv run flouto run samples/a.mp4 -o samples/a_floute.mp4    # analyse + rendu (+ contrôle et compte rendu)
uv run flouto run samples/a.mp4 -o samples/a_debug.mp4 --debug
uv run flouto run samples/a.mp4 -o samples/out.mp4 --trim-start 12.5 --trim-end 8
uv run flouto report samples/a.flouto.json                 # passages à vérifier
uv run flouto dash samples/a.flouto.json --at 0:05 --box 1500,1700,600,300
uv run flouto models                                       # tous les modèles, pour le hors-ligne
uv run flouto journal                                      # chemin et fin du journal du moteur
```

Le détail des options et des réglages est dans le [README](README.md).

## 4. Problèmes fréquents (depuis le code source)

| Symptôme | Cause et solution |
|---|---|
| `uv : commande introuvable` | fermez et rouvrez le terminal après l'installation de uv |
| La page ne s'ouvre pas | copiez dans le navigateur l'adresse `http://127.0.0.1:…` affichée dans le terminal |
| La vidéo reste noire dans l'interface | l'aperçu est encore en préparation (barre en haut) ; sinon essayez Chrome ou Edge |
| L'analyse est très lente et la fenêtre de progression dit `CPU` | l'accélération n'a pas été utilisée ; regardez la sortie de `uv run flouto info` et les messages du terminal |
| L'export refuse : des passages ne sont pas analysés | lancez l'analyse (étape « Analyse » du mode avancé) |

Fichiers créés à côté de votre vidéo et dans `~/.flouto` : voir [GUIDE.md](GUIDE.md), partie 7.

## 5. Développer, fabriquer, publier

### Tests et interface

```sh
uv run ruff check src tests
uv run pytest -q                      # tests du moteur

cd ui
npm ci
npm run build                         # recompile l'interface dans src/flouto/ui (commitée)
NODE_PATH=$(npm root -g) npm run e2e  # parcours d'interface : Playwright et Chromium installés à part
```

Quand une dépendance change (`uv.lock`, `ui/package-lock.json`,
`desktop/src-tauri/Cargo.lock`), relancez `python3 scripts/mentions.py` : il réécrit
`src/flouto/MENTIONS.md`, la liste des licences des tiers affichée dans « À propos », et un
test vérifie qu'il est à jour.

### Numéro de version

Une seule source : `__version__` dans `src/flouto/__init__.py`, qui vaut `0.0.0` dans le dépôt
(copie de développement). Le flux de fabrication y écrit le numéro publié, ainsi que dans
`desktop/src-tauri/tauri.conf.json` : l'application et son moteur annoncent le même numéro.

### Publier une nouvelle version

Une seule fois : dans GitHub, **Settings > Secrets and variables > Actions > New repository
secret**, créez le secret `TAURI_SIGNING_PRIVATE_KEY` avec le contenu de la clé privée de
signature des mises à jour. **Gardez une copie de cette clé ailleurs** (gestionnaire de mots de
passe) : sans elle, les applications déjà installées ne pourront plus se mettre à jour (il
faudrait les réinstaller à la main).

Ensuite :

1. Chaque fusion dans `main` qui modifie l'application, le moteur ou l'interface lance le flux
   « Installeurs » : les tests d'abord, puis la fabrication de l'installeur Windows et de
   l'image Mac, et leur essai réel (le moteur empaqueté doit flouter un vrai visage et une
   plaque). Si tout réussit, une **pré-version** est publiée sous le numéro suivant.
   Une pré-version n'est **jamais** proposée aux applications installées.
2. Installez la pré-version sur le PC Windows et sur le Mac, et faites les essais listés dans
   ses notes (installer par-dessus, ouvrir une vraie vidéo, analyser, relire, exporter,
   fermer et rouvrir).
3. Si tout va bien : onglet **Actions**, « Promotion », « Run workflow », saisissez la version
   (ou rien pour la plus récente). Elle devient alors la version proposée au démarrage des
   applications installées.
4. Dans [CHANGELOG.md](CHANGELOG.md), donnez à la section « Prochaine version » le numéro de la
   version diffusée et sa date.

Une fusion qui ne touche que la documentation ne fabrique rien. Pour passer à un autre numéro
(v0.1.0, v1.0.0…), poussez vous-même l'étiquette voulue depuis `main` ; les numéros suivants
repartiront de là :

```sh
git tag v0.1.0
git push origin v0.1.0
```

Pour seulement fabriquer les installeurs sans rien publier : onglet **Actions**,
« Installeurs », « Run workflow » ; ils sont téléchargeables en bas de la page de l'exécution
(« Artifacts »).

Pour les fabriquer sur sa propre machine (il faut Node et Rust) :

```sh
uv run --with pyinstaller==6.22.3 pyinstaller desktop/engine.spec --distpath desktop/engine-dist --workpath desktop/engine-build -y
cd desktop && npm ci && TAURI_SIGNING_PRIVATE_KEY="$(cat chemin/vers/la/cle)" npx tauri build
```

## 6. Retours utiles après un essai

Sur chacune des deux machines, avec un extrait court :

1. Le diagnostic (aide de l'application, « Copier le diagnostic »), ou la sortie de
   `uv run flouto info` et de `uv run flouto probe samples/votre-video.mp4`.
2. Ce que dit la fenêtre de progression à la fin de l'analyse (vitesse et accélération utilisée).
3. La ligne « Encodeur vidéo » affichée dans le terminal pendant un export en ligne de commande.
4. Ce que le logiciel a manqué : plaques ou visages lisibles sans cadre dans la vidéo de
   contrôle, et dans quelles conditions (distance, nuit, pluie, vitesse).
5. Le comportement du suivi du compteur : tient-il sur toute la séquence ?
