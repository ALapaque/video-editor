# Flouto

Floutage automatique des visages et des plaques d'immatriculation dans des vidéos (moto, vélo,
balade, rue…), avec un montage simple : rogner, supprimer des passages, assembler plusieurs
clips, couper le son. Les vidéos d'une caméra 360 exportées « à plat », d'une caméra d'action ou
d'un téléphone conviennent.

Site et téléchargement : https://alapaque.github.io/video-editor/

- **Utiliser l'application (Windows, Mac) : [GUIDE.md](GUIDE.md)**, de l'installation à la
  première vidéo floutée, sans ligne de commande.
- Ce qui change d'une version à l'autre : [CHANGELOG.md](CHANGELOG.md).
- Signaler un problème de sécurité, savoir ce qui passe par le réseau : [SECURITY.md](SECURITY.md).
- Travailler depuis le code source, ligne de commande, publication : [TUTORIEL.md](TUTORIEL.md)
  et la suite de ce document.

**Tout le traitement est local** : aucune vidéo, aucune image, aucun son ne quitte la machine,
et il n'y a ni compte ni mesure d'audience. Flouto ne se connecte à Internet que pour :

1. télécharger un modèle de détection la première fois qu'il sert (trois modèles, environ
   100 Mo, à la première analyse ; les autres seulement si vous utilisez la fonction qui en a
   besoin ; « Préparer l'utilisation hors ligne », dans l'aide, ou `flouto models` les
   téléchargent tous d'un coup) ;
2. dans l'application de bureau, demander au démarrage s'il existe une version plus récente
   (désactivable : `FLOUTO_NO_UPDATE=1`) ;
3. avec la commande `flouto train` seulement, télécharger l'outil d'entraînement (voir
   [docs/ENTRAINEMENT.md](docs/ENTRAINEMENT.md)).

> **À lire avant de publier une vidéo.** Aucun logiciel automatique ne garantit « zéro fuite ».
> Flouto comble les trous de détection, prolonge les flous, élargit les zones et relit la vidéo
> exportée, mais un objet que le détecteur n'a **jamais** vu (plaque minuscule, de nuit, sous la
> pluie) n'est ni flouté ni signalé. Regardez la vidéo finale avant de la publier.

## Ce qui a été vérifié, et où

Le développement se fait sur une machine Linux sans carte graphique et sans vraies vidéos de
moto. Les tests du moteur tournent aussi sous Windows et sous macOS (machines de GitHub, sans
carte graphique) avant chaque publication, et le moteur empaqueté y floute un vrai visage et
une plaque de référence : une version dont le moteur laisse l'un des deux net n'est pas publiée.

- **Windows** : sur un PC Windows 10 avec une Radeon RX 7900 XT, DirectML fonctionne :
  8,4 images par seconde sur une vidéo 1440 × 2560 à 30 i/s (retour d'essai de l'utilisateur,
  une seule vidéo). Sur les machines de GitHub, DirectML ne trouve pas de carte graphique et le
  moteur se replie correctement sur le processeur et l'encodeur logiciel.
- **Mac** : sur les machines de GitHub, CoreML se charge et les encodeurs VideoToolbox H.264 et
  H.265 fonctionnent. La vitesse sur un vrai Mac reste à mesurer.
- Restent à mesurer sur de vraies machines : l'encodeur AMF sur Radeon, la vitesse du contour
  précis, et l'efficacité de la détection sur de vraies vidéos de moto (voir « Limites connues »).

## Installation depuis le code source

L'application installée ne demande rien de tout cela : voir [GUIDE.md](GUIDE.md). Depuis le
code source, il faut [uv](https://docs.astral.sh/uv/), qui installe la bonne version de Python
et les dépendances. La branche à prendre est `main`.

**macOS** (Terminal) :

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone -b main https://github.com/ALapaque/video-editor.git
cd video-editor
uv sync
```

**Windows 10 ou 11** (PowerShell) :

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone -b main https://github.com/ALapaque/video-editor.git
cd video-editor
uv sync
```

Vérifiez ensuite ce que la machine sait accélérer :

```sh
uv run flouto info
```

La ligne « ONNX Runtime » doit contenir `CoreML` sur Mac et `Dml` (DirectML) sur Windows.
Sinon l'analyse tourne sur le processeur, beaucoup plus lentement.

## Utilisation

Placez vos vidéos dans `samples/` (ce dossier n'est jamais commité).

### Interface

```sh
uv run flouto ui                      # écran d'accueil
uv run flouto ui samples/sortie.mp4   # ouvre directement une vidéo ou un projet
```

L'interface s'ouvre dans le navigateur, servie par le moteur sur `127.0.0.1` uniquement. C'est
la même que dans l'application de bureau : son mode d'emploi est dans [GUIDE.md](GUIDE.md).

### Ligne de commande

```sh
# Caractéristiques d'une vidéo (codec, résolution, fréquence, 8 ou 10 bits, audio)
uv run flouto probe samples/sortie.mp4

# Tout enchaîner : analyse, puis rendu flouté
uv run flouto run samples/sortie.mp4 -o samples/sortie_floutee.mp4

# La même chose en mode debug : cadres de détection et scores dessinés, pas de flou
uv run flouto run samples/sortie.mp4 -o samples/sortie_debug.mp4 --debug
```

Les deux passes peuvent être lancées séparément. L'analyse écrit un fichier projet
(`samples/sortie.flouto.json`) ; le rendu le relit sans rien réanalyser :

```sh
uv run flouto analyze samples/sortie.mp4
uv run flouto render samples/sortie.flouto.json -o samples/sortie_floutee.mp4
uv run flouto render samples/sortie.flouto.json -o samples/sortie_debug.mp4 --debug
uv run flouto report samples/sortie.flouto.json
```

En mode debug, chaque objet est encadré de la couleur de son état : vert confirmé, orange
flouté sans confirmation nette (ou revue pas encore faite), rouge écarté (pas flouté), bleu
suivi sans détection à cet instant ; le contour jaune est la zone réellement floutée, la boîte
blanche et les points violets ce qu'a trouvé le second regard sur les visages. `flouto events
PROJET` écrit, pour chaque objet, ses scores, son état et la raison de la décision
(`<projet>.events.json`). Voir [docs/second-regard.md](docs/second-regard.md).

Après un rendu (sauf en mode debug), Flouto relit la vidéo écrite avec le détecteur et dit
s'il y retrouve un visage ou une plaque net (`--no-check` pour s'en passer), puis écrit un
compte rendu `<vidéo>_flouto.txt` à côté d'elle (`--no-report` pour s'en passer).

Autres commandes : `flouto models` télécharge d'un coup tous les modèles (utilisation hors
ligne ; suivi de noms de modèles, seulement ceux-là), `flouto journal` affiche le chemin du journal du moteur et ses dernières lignes,
`flouto dataset` exporte des images d'entraînement (plaques) depuis un projet vérifié.
`uv run flouto --help` et `uv run flouto <commande> --help` donnent toutes les options.

### Montage

```sh
# Rogner 12,5 s au début et 8 s à la fin
uv run flouto run samples/a.mp4 -o samples/out.mp4 --trim-start 12.5 --trim-end 8

# Ne garder que deux passages (supprime ce qu'il y a entre les deux)
uv run flouto run samples/a.mp4 -o samples/out.mp4 --keep 0:10-1:30 --keep 2:00-3:15

# Assembler plusieurs clips, dans l'ordre donné
uv run flouto run samples/a.mp4 samples/b.mp4 -p samples/sortie.flouto.json -o samples/out.mp4
```

Pour le reste (ordre des passages, passages muets, plusieurs passages sur plusieurs clips),
éditez le fichier projet. Les temps sont en secondes depuis le début de chaque clip source :

```json
"timeline": [
  { "clip": "c2", "start": 0.0,  "end": 42.0 },
  { "clip": "c1", "start": 10.0, "end": 95.5 }
],
"mutes": [
  { "clip": "c1", "start": 30.0, "end": 41.2 }
]
```

Puis relancez `analyze` (seules les parties jamais analysées le sont) et `render`.

Règles du montage :

- Les fichiers d'origine ne sont jamais modifiés ; le rendu refuse d'écraser une source.
- Les coupes sont précises à l'image près.
- Coupes et flous sont appliqués dans le même rendu : la vidéo n'est encodée qu'une fois.
- Sans aucune coupe (un clip entier, sans passage muet), l'audio est recopié sans réencodage.
  Sinon il est réencodé en AAC, avec un fondu de 8 ms à chaque coupe pour éviter les clics.
- Si les clips assemblés n'ont pas la même résolution, la même fréquence d'images ou la même
  profondeur de couleur, le rendu s'arrête et demande un choix : `--conform first` (aligner sur
  le premier clip) ou `--conform largest` (plus grande résolution et plus haute fréquence). Les
  autres clips sont mis à l'échelle avec bandes noires, leurs images dupliquées ou sautées.

### Compteur, téléphone et autres objets

```sh
# Suivre le compteur à partir du rectangle donné sur l'image située à 5 s (x, y, largeur, hauteur)
uv run flouto dash samples/sortie.flouto.json --at 0:05 --box 1500,1700,600,300

# Zone fixe sur tout le clip (caméra fixée à la moto)
uv run flouto dash samples/sortie.flouto.json --fixed --box 1500,1700,600,300

# Suivre un autre objet, désigné par son nom (chaque nom est suivi séparément)
uv run flouto dash samples/sortie.flouto.json --name téléphone --at 0:05 --box 900,1200,300,500

# Supprimer les zones d'un objet (sans --name : de tous les objets)
uv run flouto dash samples/sortie.flouto.json --name téléphone --clear
```

Dans l'interface, le rectangle se trace à la souris (onglet « Flous », bouton « Suivre un
objet… »), puis un dialogue demande le nom de l'objet.

Le suivi s'arrête à chaque changement de plan et quand l'objet est perdu : le passage où il
n'est plus suivi est signalé à la vérification, pour qu'on le remontre. La recherche
automatique de l'objet dans le plan suivant existe (`--reacquire`, ou « Rechercher l'objet
tout seul après une coupure » dans l'interface) mais elle est **coupée par défaut** : elle peut
se tromper d'objet. Désigner de nouveau un objet déjà suivi ne refait que le plan concerné
(`--scope shot`, choix par défaut dans ce cas) ; `--scope all` refait tout le clip.

### Réglages utiles

La colonne « Par défaut » est relue par les tests (`tests/test_documentation.py`) : elle doit
rester égale aux valeurs du code.

| Option | Par défaut | Effet |
|---|---|---|
| `--device` | `auto` | Accélération de l'analyse : `auto`, `gpu` ou `cpu`. `gpu` échoue au lieu de se replier sur le processeur. |
| `--face-model` | `yolo11s-face` | Modèle de visages (liste : `flouto info`, licences : `MODELS.md`). |
| `--plate-model` | `yolo-v9-s-608` | Modèle de plaques. |
| `--only` | | `face` ou `plate` : n'analyser qu'une catégorie. Sans cette option, les deux. |
| `--conf-new` | `0.20` | Score minimal pour commencer à suivre un objet. Plus bas : moins de fuites, plus de faux flous. |
| `--conf-keep` | `0.05` | Score minimal pour continuer à suivre un objet déjà vu. |
| `--tile-size` | `0` | Côté des tuiles d'analyse, en pixels source. `0` = automatique (un tiers du grand côté de l'image), `-1` = pas de tuiles. Plus petit : meilleures chances sur les objets lointains, plus lent. |
| `--detect-every` | `1` | Détecter une image sur N et interpoler entre les deux. Plus rapide ; plus risqué pour les objets qui n'apparaissent que brièvement. |
| `--margin` | `0.10` | Marge autour de chaque zone, en fraction de sa taille, de chaque côté. |
| `--extend-s` | `0.30` | Durée de flou ajoutée avant l'apparition et après la disparition, en secondes. |
| `--min-hits` | `3` | Nombre d'images où une détection doit atteindre le score minimal pour être floutée. |
| `--face-min-score` | `0.40` | Score minimal qu'un visage doit atteindre pour être flouté. |
| `--plate-min-score` | `0.25` | Score minimal qu'une plaque doit atteindre pour être floutée. |
| `--no-second` | | Sans second regard sur les visages : chaque visage détecté est sinon relu par deux autres modèles (RetinaFace, YuNet), qui écartent les faux visages et repêchent les vrais visages trop faibles (voir `docs/second-regard.md`). |
| `--style` | `pixelate` | `pixelate` (mosaïque grossière lissée) ou `solid` (aplat de couleur). |
| `--quality` | `80` | Qualité d'encodage, de 0 à 100. |
| `--codec` | `source` | Codec de sortie : `source`, `h264` ou `hevc`. |
| `--encoder` | `auto` | `auto` essaie le matériel (VideoToolbox sur Mac, AMF sur Radeon) puis se replie sur le logiciel ; `hardware`, `software` ou un nom précis. |

Dans l'interface, trois préréglages d'analyse regroupent ces réglages : « Normal », « Conditions
difficiles » (modèle de visages le plus précis, seuils plus bas, tuiles plus petites : nettement
plus lent, davantage de flous à vérifier) et « Rapide » (modèles légers, une image sur deux :
environ deux fois plus court, moins sûr, sans second regard sur les visages) ; en ligne de
commande, `--preset normal`, `difficile` ou `rapide`. L'interface peut mesurer la vitesse sur quelques
images et annoncer la durée avant de lancer l'analyse.

Les réglages d'analyse sont enregistrés dans le fichier projet. En changer un refait toute
l'analyse ; changer un réglage de flou ou de rendu ne refait rien.

Si l'analyse est trop lente, dans l'ordre du moins risqué au plus risqué : `--face-model
yolo11n-face` et `--plate-model yolo-v9-t-640`, puis `--tile-size` plus grand, puis
`--detect-every 2` (raisonnable à 60 i/s). `Ctrl+C` pendant l'analyse conserve ce qui est fait ;
relancer la même commande reprend là où elle s'est arrêtée.

### Plusieurs vidéos à la suite, mesure d'un réglage, modèle personnel

```sh
# File d'attente : analyser plusieurs vidéos l'une après l'autre, chacune dans son projet
uv run flouto batch samples/a.mp4 samples/b.mp4 --preset normal --profile

# Seuils de flou proposés d'après vos corrections (rien n'est réanalysé)
uv run flouto measure samples/sortie.flouto.json

# Comparer un autre réglage d'analyse au projet corrigé (le projet n'est pas modifié)
uv run flouto measure samples/sortie.flouto.json --tile-every 2
uv run flouto measure samples/sortie.flouto.json --plate-model mes-plaques

# Entraîner un modèle de plaques sur vos projets vérifiés et l'installer
uv run flouto train samples/sortie1.flouto.json samples/sortie2.flouto.json --name mes-plaques
```

Un modèle de plaques entraîné sur vos propres vidéos s'installe dans
`~/.flouto/models/perso/plate/` et s'utilise comme les autres. L'outil d'entraînement
(Ultralytics) est téléchargé à part par la commande `train` : [docs/ENTRAINEMENT.md](docs/ENTRAINEMENT.md).

## Comment ça marche

1. **Analyse.** Chaque image est découpée en tuiles qui se chevauchent, plus une passe sur
   l'image entière. Un détecteur de visages et un détecteur de plaques passent sur chaque
   tuile, avec un seuil de confiance bas. Un suivi relie les détections d'une image à l'autre
   en « pistes ». Le résultat est écrit dans le fichier projet, indexé sur le temps du fichier
   source : modifier le montage n'invalide jamais l'analyse. Les vidéos de téléphone filmées
   debout sont redressées dès la lecture.
   Les objets qui seraient floutés sont ensuite remontrés au même détecteur, en petit et donc
   avec ce qui les entoure (contre-vérification) : celui qui n'y est pas retrouvé n'est pas
   flouté. Un visage, ou une plaque douteuse, retrouvé faiblement doit en plus être dans son
   contexte (un visage est sur une personne, une plaque sur un véhicule). Un objet écarté reste
   listé parmi les objets non floutés. Chaque objet flouté est ensuite cherché de près, image
   par image, avant sa première détection et après sa dernière : retrouvé, la détection
   rejoint sa piste ; plus retrouvé, le flou s'arrête là. Chaque objet flouté reçoit enfin une
   note de certitude : il est remontré au détecteur à neuf moments répartis sur sa durée, et la
   note est la moyenne des scores retrouvés (sûr à partir de 0,60, à vérifier à partir de 0,40,
   douteux en dessous). La note ne décide de rien : elle donne le bilan affiché après l'analyse
   et l'ordre des planches de flous. Enfin, une personne ou un véhicule proche que rien ne
   floute est signalé à la vérification.
2. **Zones de flou.** Pour chaque piste : la boîte détectée sur l'image, stabilisée, plus une
   marge ; interpolation dans les trous de détection, élargie au-delà de la première image
   manquée ; prolongation avant et après, jamais plus longue que le temps pendant lequel
   l'objet a été vu, et de deux images seulement du côté où il a été cherché de près sans être
   retrouvé. Chaque étape n'ajoute que ce dont elle a besoin : le flou serre l'objet. Ces zones sont recalculées à chaque rendu à partir des pistes et des
   réglages de flou.
3. **Rendu.** Les passages gardés sont décodés dans l'ordre du montage, floutés et encodés une
   seule fois. Le flou remplace la zone par cinq cellules de couleur moyenne au plus,
   ré-agrandies en lissant : l'information d'origine est détruite, pas atténuée. Les visages
   sont floutés en ellipse, les plaques et le compteur en rectangle arrondi ; la forme contient
   toujours toute la boîte détectée. Les zones sont stabilisées sans jamais découvrir la
   détection de l'image : la position est lissée (un petit écart est tenu pour du tremblement,
   un grand est suivi), la taille est tenue et ne change que par crans, et le motif de la
   mosaïque reste le même d'une image à l'autre pour un même objet. Pour un objet suivi, un contour
   précis peut être calculé à la demande : le flou épouse alors la silhouette de l'objet. Tout
   ce qui est hors des zones reste identique à la source avant encodage ; le 10 bits et les
   métadonnées de couleur sont conservés. Les métadonnées personnelles (position GPS, date de
   tournage, appareil) et les pistes autres que l'image et la première piste son sont
   retirées ; l'export le dit avant, et la date de tournage peut être gardée sur demande.
4. **Contrôle et compte rendu.** La vidéo écrite est relue par le détecteur, une image de temps
   en temps : un visage ou une plaque encore net y est signalé. Un compte rendu en français
   simple est écrit à côté (`<vidéo>_flouto.txt`).
5. **Rapport.** Les pistes fragiles sont listées avec leurs horodatages : confiance faible,
   suivi perdu puis retrouvé, objet très petit, piste très courte, objet partiel au bord de
   l'image. Ces passages sont floutés comme les autres ; le rapport dit où regarder.

Le fichier projet est un JSON unique : clips, montage (`timeline`, `mutes`), réglages, pistes
(`analysis`) et passages à vérifier (`review`). Une copie de secours `<projet>.bak` garde la
dernière version relue sans erreur.

## Limites connues

- Les détecteurs n'ont pas été évalués sur vos vidéos. Le rappel réel sur petites plaques
  belges et françaises, de nuit ou sous la pluie, est inconnu tant que vous ne l'avez pas mesuré.
- Les occultations partielles ne sont pas détectées en tant que telles ; seul le cas « objet
  coupé par le bord de l'image » est signalé.
- Seule la première piste audio est conservée (l'export le signale).
- Le contrôle de la vidéo exportée ne regarde qu'une partie des images, sans tuiles : il
  repère un défaut systématique (flou décalé, image oubliée), pas un petit visage lointain
  jamais détecté.
- Les formes de flou des visages et des plaques suivent la boîte de détection (ellipse, rectangle
  arrondi), pas le contour réel : les détecteurs utilisés ne donnent que des boîtes.
- Le suivi d'objet n'a été essayé que sur des vidéos de synthèse. Le contour précis (à la
  demande, pour un objet suivi) aussi : il est calculé toutes les 0,25 s et reporté entre deux ;
  il protège moins qu'un rectangle large (un contour serré laisse voir ce qui dépasse), revient
  de lui-même à la forme habituelle quand il n'est pas fiable, et doit être vérifié sur la vidéo.
  Sa vitesse sur Mac et sur Radeon n'a pas été mesurée.
- La contre-vérification a été réglée sur trois vidéos d'essai, hors du dépôt : une caméra
  embarquée en ville (12 fausses détections écartées sur 81 objets : arrières de voiture, sac à
  dos, panneau, feux ; aucun vrai visage ni vraie plaque perdu), une scène de piétons (6 visages,
  tous gardés) et des gros plans d'une voiture (16 fausses détections écartées sur 17). Elle
  n'a pas été mesurée sur de vraies vidéos de moto : on ne sait pas encore si elle perd de vrais
  visages lointains, casqués ou en partie cachés. Elle se coupe dans les réglages de flou.
- La note de certitude a été mise au point sur une seule vidéo jugée à l'œil (caméra embarquée
  en ville, 69 objets floutés : aucun flou sans raison parmi les 36 « sûrs », les quatre flous
  sans raison parmi les 33 autres), et essayée sur quatre autres. Une note basse dit que
  l'objet est mal reconnu, pas qu'il est faux : la plupart des flous peu sûrs sont de vrais
  objets lointains. Le bilan ne parle que des flous posés ; il ne dit rien de ce qui n'a
  jamais été détecté.
- Vitesse, mesurée sur la même scène de rue (foule de petits visages, processeur seul), par
  rapport au réglage normal : le préréglage « Rapide » va 4 fois plus vite et perd environ 5
  petits visages sur 120 ; des tuiles fines une image sur deux (`--tile-every 2`) vont 2 fois
  plus vite et en perdent autant. Sur vos vidéos, `flouto measure PROJET --preset rapide` le dit
  sans rien modifier.
- La vérification ne demande pas de valider les flous : un flou inutile peut donc rester dans
  la vidéo si vous ne le retirez pas pendant la relecture. Rien ne fuit pour autant.
- Les préréglages « Conditions difficiles » et « Rapide » n'ont pas été évalués sur de vraies
  vidéos : leur effet réel sur les plaques manquées est inconnu. « Rapide » est par construction
  moins sûr.
- Le profil « ma moto » retrouve un objet par son aspect : il peut se tromper d'objet si un autre
  lui ressemble. Les objets retrouvés sont à confirmer à la vérification.
- Le gain de vitesse du traitement des plaques « par lot » sur carte graphique n'a pas été mesuré
  (aucun gain sur processeur).
- L'application de bureau n'est pas signée : Windows et macOS affichent un avertissement au
  premier lancement (voir [GUIDE.md](GUIDE.md)).
- Avec `--codec h264` sur une source 10 bits, la sortie est en 8 bits.

## Développement

```sh
uv sync
uv run ruff check src tests
uv run pytest -q     # tests du moteur

cd ui && npm ci && npm run build        # recompile l'interface dans src/flouto/ui
NODE_PATH=$(npm root -g) npm run e2e    # parcours d'interface (Playwright et Chromium installés à part)

python3 scripts/mentions.py             # régénère src/flouto/MENTIONS.md (licences des tiers)
```

Les tests qui demandent un vrai modèle le téléchargent dans `~/.flouto/models` (ou le dossier
donné par `FLOUTO_MODELS`) : plusieurs centaines de Mo à la première exécution, réutilisés
ensuite. Les autres fabriquent leurs vidéos eux-mêmes.

Organisation : `src/flouto` (moteur et serveur local), `ui` (interface Vue + TypeScript, dont
la version compilée est commitée dans `src/flouto/ui` pour que `flouto ui` fonctionne sans
Node), `desktop` (coque Tauri et empaquetage du moteur), `tests`, `scripts`. Choix techniques :
[docs/CHOIX-TECHNIQUES.md](docs/CHOIX-TECHNIQUES.md).

Le numéro de version n'a qu'une source : `__version__` dans `src/flouto/__init__.py`
(`0.0.0` dans le dépôt). Le flux de publication y écrit le numéro de la version publiée.

## Licence

AGPL-3.0-or-later (fichier [LICENSE](LICENSE)). Les bibliothèques embarquées dans
l'application et leurs licences : [src/flouto/MENTIONS.md](src/flouto/MENTIONS.md), aussi
affiché dans l'application (« À propos », dans l'aide). Les modèles téléchargés ont leurs
propres licences : voir [MODELS.md](MODELS.md).
