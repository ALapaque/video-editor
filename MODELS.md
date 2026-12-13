# Modèles utilisés et licences

Flouto ne contient aucun modèle dans son dépôt ni dans ses installeurs. Chaque modèle est
téléchargé la première fois qu'il sert, dans `~/.flouto/models` (ou le dossier indiqué par la
variable `FLOUTO_MODELS`), depuis l'adresse figée ci-dessous, et son empreinte SHA-256 est
vérifiée. La première analyse en télécharge quatre, environ 115 Mo : les détecteurs par défaut
(`yolo11s-face`, `yolo-v9-s-608`), `yolox-s`, qui repère les personnes et les véhicules, et
`retinaface-mv2`, qui relit chaque visage (second regard) ; les autres arrivent quand la
fonction qui en a besoin sert pour la première fois.
« Préparer l'utilisation hors ligne » (dans l'aide de l'application) ou `flouto models` les
téléchargent tous d'un coup. Les autres échanges avec Internet sont décrits dans
[SECURITY.md](SECURITY.md).

Le certificat du site est vérifié avec les autorités de certification reconnues par le système
(trousseau de macOS, magasin de Windows), puis, si elles le refusent, avec la liste livrée dans
Flouto (paquet `certifi`) ; il n'est jamais accepté sans vérification. Pour un dépannage, la
variable `FLOUTO_TRUST` ne garde qu'une des deux listes : `system` ou `bundled`. Le journal du
moteur (`flouto journal`) note chaque refus.

État des vérifications : novembre 2026 ; licences des poids de plaques et de la conversion de
SAM 2.1 revues le 9 décembre 2026. Ce document n'est pas un avis juridique.

## Modèles disponibles

### Visages — YOLO11-face (dépôt Hugging Face `deepghs/yolo-face`)

| Nom dans Flouto | Taille | Entrée | Usage |
|---|---|---|---|
| `yolo11n-face` | 10 Mo | 640 px | le plus rapide, moins bon sur les petits visages |
| `yolo11s-face` (défaut) | 36 Mo | 640 px | compromis |
| `yolo11m-face` | 77 Mo | 640 px | le plus précis, le plus lent |

- Source : <https://huggingface.co/deepghs/yolo-face> (révision `e3662574830c534dfcc9c3b7ea4d89272f8aae4e`),
  conversions ONNX des poids de <https://github.com/akanametov/yolo-face>.
- Licence du code d'entraînement : GPL-3.0 (dépôt akanametov), sur une base Ultralytics en AGPL-3.0.
- Licence des poids : les fichiers ONNX déclarent eux-mêmes, dans leurs métadonnées,
  « AGPL-3.0 License (https://ultralytics.com/license) ». Le dépôt Hugging Face est étiqueté
  « other », sans texte de licence.
- Données d'entraînement : WIDER FACE (indiqué dans les métadonnées des fichiers).
- Compatibilité : AGPL-3.0, identique à la licence de Flouto.
- **Zone grise** : WIDER FACE est décrit par plusieurs sources tierces comme réservé à la
  recherche non commerciale ; le site du jeu de données était inaccessible lors de la
  vérification. La question de savoir si les conditions d'un jeu de données s'imposent aux poids
  entraînés dessus n'est pas tranchée juridiquement. Tous les détecteurs de visages performants
  et ouverts sont dans ce cas.

Empreintes SHA-256 :

```
yolo11n-face  7b4b3a098ac15a5ccd0d048e7949b63275e4a9657c374ad9e4730632d9f01829
yolo11s-face  de2d0582451a323af9a0fb05da70f32b4f26fcf411657c2dd491037ecd18efe6
yolo11m-face  0136c7938193241ebde248abc0678455c01120976dacea425af53d72fc4a70a3
```

### Plaques — YOLOv9 (projet `open-image-models`)

| Nom dans Flouto | Taille | Entrée | Rappel annoncé par l'auteur |
|---|---|---|---|
| `yolo-v9-t-640` | 7,5 Mo | 640 px | 0,896 |
| `yolo-v9-s-608` (défaut) | 27 Mo | 608 px | 0,917 |

- Source : <https://github.com/ankandrew/open-image-models> (fichiers de la publication `assets`).
- Licence du dépôt : MIT.
- Licence des poids : **à confirmer**. Ce qui est établi (vérifié le 9 décembre 2026) : le
  dépôt porte un fichier `LICENSE` MIT (« Copyright (c) 2024 ankandrew ») et son `pyproject.toml`
  déclare `license = "MIT"` ; les fichiers ONNX ne portent aucune métadonnée de licence ; ni le
  README du dépôt ni la page de la publication `assets` ne donnent de licence distincte pour
  les poids. Ce qui ne l'est pas : que la licence MIT du dépôt couvre explicitement les poids
  publiés à part. Un projet tiers (OpenScrub) les décrit comme MIT. Seul l'auteur peut trancher.
- Données d'entraînement : **non documentées** ; présence de plaques européennes non confirmée.
- Le code d'entraînement YOLOv9 d'origine est, de mémoire, sous GPL-3.0 (non revérifié) ;
  compatible avec l'AGPL dans tous les cas.
- Les rappels annoncés sont mesurés sur le jeu de test de l'auteur, pas sur des vidéos
  d'action cam. À mesurer sur vos propres vidéos.
- Particularité technique : la suppression des doublons est intégrée au modèle, avec un seuil de
  score de 0,001 (vérifié dans le graphe) ; elle ne bride donc pas les seuils bas de Flouto.

Empreintes SHA-256 :

```
yolo-v9-t-640  c3c1026ca7d0585dd88084d68182dd897113712fa734ae1557ca70174440c076
yolo-v9-s-608  2b878b38d9aa07b6ddc3ea75c4ffcb39869bc5c218e0a14002f60ab2f7b0be9a
```

### Compteur — VitTrack (OpenCV Zoo)

| Nom dans Flouto | Taille | Usage |
|---|---|---|
| `vittrack` | 0,7 Mo | suivi du compteur à partir d'un rectangle tracé sur une image |

- Source : <https://huggingface.co/opencv/object_tracking_vittrack>
  (révision `868e4c941984c6363594ec34ee1c3ba0b75378a3`, fichier `object_tracking_vittrack_2023sep.onnx`).
- Licence : Apache-2.0 (fichier LICENSE du dépôt).
- Exécuté par le module de réseaux de neurones d'OpenCV, sur le processeur.

```
vittrack  2990f0b7cd44d92afa48cd97db6de7be113fc1d9594fddb74e2725c10478e91d
```

### Contour précis — SAM 2.1 « tiny » (Meta, conversion ONNX `onnx-community`)

| Nom dans Flouto | Taille | Usage |
|---|---|---|
| `sam2.1-tiny` | 155 Mo (4 fichiers) | silhouette exacte d'un objet suivi, à la demande (« Contour précis ») |

- Source : <https://huggingface.co/onnx-community/sam2.1-hiera-tiny-ONNX>
  (révision `814a066640debee5a91e70aa401fb8e17e030503`, dossier `onnx/`, version non quantifiée).
- Modèle d'origine : SAM 2.1 de Meta, <https://github.com/facebookresearch/sam2>, licence
  Apache-2.0 (la fiche `facebook/sam2.1-hiera-tiny` déclare aussi Apache-2.0).
- Licence de la conversion : Apache-2.0, **déclarée** par la fiche du dépôt `onnx-community`
  depuis sa révision `b9034919` (5 décembre 2026 : `license: apache-2.0`,
  `base_model: facebook/sam2.1-hiera-tiny`). La révision utilisée par Flouto, plus ancienne
  (`814a0666`), n'avait pas encore de fiche ; les quatre fichiers utilisés sont identiques dans
  les deux révisions (mêmes empreintes, vérifié le 9 décembre 2026). Le dépôt ne contient pas de
  fichier `LICENSE` séparé.
- Téléchargé seulement si vous demandez un contour précis. Utilisé image par image : la boîte
  donnée par le suivi (VitTrack) sert d'indication, le modèle renvoie la silhouette. Le mode
  « vidéo » de SAM 2 (mémoire entre images) n'est pas utilisé.
- Exécution : processeur ; sous Windows, DirectML est essayé d'abord, avec repli automatique sur
  le processeur. **Non vérifié sur une Radeon ni sur un Mac** : seule l'exécution sur processeur
  (Linux) a été mesurée, à environ 1,2 s par silhouette sur une machine lente.

```
vision_encoder.onnx                    4f30aacd3aaefbca81a0b7fe4c1fc96345570ea0a6f80ced599493d1b3be2e8c
vision_encoder.onnx_data               e83df9866a5afe68ea7f0f721f18f65137fc3acbf0da1c74e946d363e09c69cc
prompt_encoder_mask_decoder.onnx       874414704c5d686db7d206a35f6e15d26563d50c8c4468fccc6739bd7e491dcf
prompt_encoder_mask_decoder.onnx_data  e9874d900dd4134ed60eab1e97910327c2419e0b2954485d8fd6e7f1a1470f47
```

### Contexte — YOLOX-S (OpenCV Zoo)

| Nom dans Flouto | Taille | Usage |
|---|---|---|
| `yolox-s` | 36 Mo | repère les personnes et les véhicules autour d'un objet douteux : un « visage » sans personne dessous, une « plaque » hors de tout véhicule, n'est pas flouté |

- Source : <https://huggingface.co/opencv/object_detection_yolox>
  (révision `78c368f74ce73ee28fc7a1be418a598c71b58b52`, fichier `object_detection_yolox_2022nov.onnx`).
- Modèle d'origine : YOLOX de Megvii, <https://github.com/Megvii-BaseDetection/YOLOX>.
- Licence : Apache-2.0 (fichier LICENSE du dépôt). Données d'entraînement : COCO.
- Exécuté sur le processeur, seulement sur les meilleures images des objets douteux.

```
yolox-s  c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063
```

### Second regard sur les visages — RetinaFace MobileNetV2 et YuNet

| Nom dans Flouto | Taille | Usage |
|---|---|---|
| `retinaface-mv2` | 12,5 Mo | relit chaque visage détecté : un « visage » qu'il ne retrouve pas n'est pas flouté |
| `yunet` | 0,2 Mo | second témoin : un visage écarté que RetinaFace et YuNet reconnaissent tous deux est flouté |

- RetinaFace : <https://github.com/yakhyo/retinaface-pytorch>, publication `v0.0.1`, fichier
  `retinaface_mv2.onnx`. Licence MIT (fichier LICENSE du dépôt, aucune restriction propre aux
  poids). Entraîné sur WIDER FACE.
- YuNet : <https://huggingface.co/opencv/face_detection_yunet> (révision
  `3cc26e7f1014a5ee5d74a42acee58bafc9d0a310`, fichier `face_detection_yunet_2023mar.onnx`).
  Licence MIT (OpenCV Zoo).
- Exécutés sur le processeur, sur de petites vues (160 × 160 pixels) centrées sur chaque
  visage, quelques images par visage : voir [docs/second-regard.md](docs/second-regard.md).

```
retinaface-mv2  3ca44c045651cabeed1193a1fae8946ad1f3a55da8fa74b341feab5a8319f757
yunet           8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
```

**SCRFD (InsightFace), seulement si vous l'installez vous-même.** Le code d'InsightFace est
sous licence MIT, mais ses poids pré-entraînés (dont `det_10g.onnx`, SCRFD-10G avec points) sont
réservés à la recherche non commerciale : Flouto ne les télécharge pas et ne les livre pas. Si
votre usage le permet, posez le fichier ONNX (neuf sorties) dans
`~/.flouto/models/perso/second/` : il devient alors le juge du second regard à la place de
RetinaFace (sur notre vidéo d'essai, il écartait un faux visage de plus). Le repêchage reste
l'affaire de RetinaFace et YuNet.

### Modèles personnels

Un modèle entraîné par vous (voir `docs/ENTRAINEMENT.md`) se pose dans
`~/.flouto/models/perso/plate/` (ou `perso/face/`) : fichier ONNX exporté par Ultralytics,
une seule classe. Il apparaît alors dans la liste des modèles. Flouto ne le télécharge ni ne
l'envoie nulle part. Sa licence dépend de l'outil d'entraînement : un modèle entraîné avec
Ultralytics est sous AGPL-3.0, comme Flouto.

### Conversion locale des modèles de plaques

Les modèles de plaques sont publiés avec la suppression des doublons intégrée et une seule image
par appel. Au premier usage, Flouto en tire sur votre machine une version « par lot »
(`<nom>.lot.onnx`, à côté du fichier téléchargé) qui traite toutes les tuiles d'une image en un
appel ; la suppression des doublons est alors faite par Flouto, comme pour les visages. Les
poids sont inchangés. Si la conversion échoue, le fichier d'origine est utilisé tel quel.

## Modèles étudiés et écartés

| Modèle | Raison |
|---|---|
| SCRFD / RetinaFace (InsightFace) | Poids explicitement réservés à la recherche non commerciale : jamais téléchargés par Flouto. SCRFD peut servir de juge au second regard si vous l'installez vous-même (voir plus haut). |
| YuNet (OpenCV Zoo, MIT) comme détecteur principal | Nettement plus faible sur les petits visages (WIDER FACE « hard » 75,0). Utilisé seulement comme second témoin du second regard (voir plus haut). |
| RetinaFace ResNet-34 (`yakhyo`, MIT) | Pas meilleur que la version MobileNetV2 sur nos vidéos d'essai (même faux visage non écarté) pour 7 fois sa taille et 3,5 fois son temps de calcul. |
| YOLOv5-face (GPL-3.0) | Meilleur score publié (« hard » 85,3 pour la variante m) mais pas de fichier ONNX officiel. À comparer en phase ultérieure si YOLO11-face ne suffit pas. |
| MediaPipe BlazeFace (Apache-2.0) | Conçu pour les visages proches, inadapté aux piétons lointains. |
| YOLOv11 plaques, `morsetechlab` (AGPL-3.0) | Utilisable ; la fiche du modèle reconnaît une contamination entre données d'entraînement et de test. Non intégré en phase 1. |
| RF-DETR plaques, `autolane` (Apache-2.0) | Aucune métrique publiée, provenance des données inconnue. Non intégré en phase 1. |
| EgoBlur Gen2 (Meta, Apache-2.0) | Environ 1,5 s par image sur processeur, format TorchScript sans export ONNX, téléchargement derrière un formulaire. Peut servir à étiqueter des vidéos pour un réentraînement. |
| SAM 2.1 en mode vidéo (Apache-2.0) | Pipeline en cinq graphes ONNX jamais annoncé testé sur CoreML ou DirectML. Non intégré : le suivi reste fait par VitTrack, et SAM 2.1 n'est utilisé qu'image par image pour le contour précis (voir plus haut). |
| SAM 3 / 3.1 (pour le compteur) | Licence « SAM License » avec restrictions d'usage, et suivi vidéo limité à CUDA. |

## Bibliothèques

Les bibliothèques embarquées dans l'application (FFmpeg par PyAV, ONNX Runtime, OpenCV, NumPy,
Tauri, Vue…) et leurs licences sont listées dans [src/flouto/MENTIONS.md](src/flouto/MENTIONS.md),
fichier aussi affiché dans l'application (« À propos », dans l'aide). Sur Windows, ONNX Runtime
vient du paquet `onnxruntime-directml`, figé à 1.24.4 (dernière version publiée de ce paquet) ;
macOS et Linux utilisent `onnxruntime`, dont la version est fixée par `uv.lock`.
