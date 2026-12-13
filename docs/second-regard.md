# Second regard sur les visages : audit, choix et mesures

Ce document explique pourquoi Flouto relit chaque visage détecté avec d'autres modèles, comment
la décision est prise, et ce que cela change, mesuré sur des vidéos étiquetées à l'œil. Le code
est dans `src/flouto/second.py` (relecture), `src/flouto/postprocess.py` (`second_verdict`,
`track_state`) et `src/flouto/tracking.py` (`CutDetector`).

## 1. Audit de la détection existante

Chaîne d'analyse d'un visage, avant ce travail :

1. **Détection** (`detect.py`) : YOLO11-face (`yolo11s-face` par défaut, `yolo11m-face` en
   « Conditions difficiles », `yolo11n-face` en « Rapide »), sur l'image entière réduite et sur
   des tuiles qui se chevauchent ; fond gris 114, couleurs RVB ramenées entre 0 et 1 ; doublons
   supprimés entre tuiles (recouvrement 0,5, ou inclusion 0,7).
2. **Suivi** (`tracking.py`) : une piste naît d'une détection d'au moins 0,20 (`conf_new`) et se
   prolonge avec des détections d'au moins 0,05 (`conf_keep`) ; une piste perdue plus d'une
   seconde est close ; les morceaux d'un objet rapide sont rechaînés.
3. **Décision, piste par piste, sur toute la vidéo** (`postprocess.below_min_score`) : flouté si
   le score atteint 0,40 sur au moins 3 images (ou une fois 0,65), et si la contre-vérification
   (`confirm.py` : l'objet remontré au **même** détecteur, de plus près) et le contexte
   (`context.py` : une personne ou un véhicule autour) ne le démentent pas.
4. **Zones** : boîtes lissées, marge, prolongation courte, couloirs entre deux morceaux d'une
   même piste (`TrackZones`, `ZoneIndex`).

Vérifications faites : coordonnées des tuiles et de l'image réduite, remise à l'échelle,
fond, normalisation et suppression des doublons sont justes (seuls des arrondis d'un
demi-pixel). Les fausses détections ne viennent pas de la chaîne : elles viennent du modèle,
qui donne un score de visage à des formes qui en ont l'air.

## 2. Causes des faux visages et des visages manqués

Sur la vidéo d'essai « caméra embarquée en ville » (10 s, 1080p, 93 pistes de visage, chaque
piste étiquetée à l'œil) :

- **3 faux flous sur 12** : le dos d'un motard (piste vue sur 8 images, score 0,68, une personne
  autour, donc le contexte ne l'écarte pas) et deux autocollants de lunette arrière. La
  contre-vérification ne pouvait rien y faire : elle remontre l'objet au même modèle, qui y voit
  toujours un visage.
- **7 vrais visages sur 16 non floutés** : des visages lointains de 6 à 10 pixels (un enfant
  sur un scooter), que le modèle voit avec des scores sous le minimum. Seuls 65 % des instants où
  un vrai visage est à l'écran étaient sous un flou.
- **Aucune gestion des changements de plan** : une piste pouvait se prolonger ou être rechaînée
  par-dessus une coupe, sur un autre objet du plan suivant.

## 3. Ce qui a été fait

### Deux modèles indépendants relisent chaque visage

Chaque piste de visage est remontrée à d'autres modèles, entraînés autrement, sur quelques
images seulement : ses 3 meilleures et sa première apparition (6 en « Conditions difficiles »).
Pour chaque image, deux vues carrées de 160 pixels centrées sur la détection, avec une marge de
25 % et de 100 % du côté. Le score d'un modèle est celui du meilleur visage qu'il trouve à la
même place (recouvrement d'au moins 0,3 : les modèles ne cadrent pas le visage de la même façon,
front et menton compris ou non).

- **Veto** : un visage qui serait flouté, que RetinaFace ne retrouve sur aucune vue (score sous
  0,40, `second_min`), n'est pas flouté, **s'il mesure au moins 24 pixels** (`second_veto_px`).
- **Repêchage** : un visage écarté que RetinaFace **et** YuNet reconnaissent tous deux (au moins
  0,60 chacun, `second_rescue`) est flouté. Un seul modèle à ce seuil repêchait trop de faux
  visages.
- Le repêchage l'emporte sur le veto (deux modèles contre un : flouté).
- Un visage qui n'a pas pu être revu en entier (image illisible, modèle indisponible) ne reçoit
  aucun verdict : il garde le sort que lui donnaient l'analyse et la contre-vérification.
- Un visage flouté ou retiré à la main n'est jamais revu ni jugé. Un visage écarté par le veto
  reste dans « Non floutés à regarder », d'où on peut le flouter quand même.

**Pourquoi un garde-fou de taille.** Sur une vidéo filmée en plongée (couloir), RetinaFace ne
reconnaissait pas un vrai visage de profil de 13 pixels : sans garde-fou, le veto lui retirait
son flou et la part des instants de vrais visages couverts tombait de 79/79 à 44/79. Sur toutes
nos vidéos, les erreurs du juge portaient sur des visages de 10 à 16 pixels, et les faux visages
qu'il écartait à raison mesuraient 39 et 57 pixels. En dessous de 24 pixels, son « pas de
visage » ne compte donc pas (la piste est marquée « incertaine » dans le mode debug).

**Points caractéristiques (yeux, nez, bouche).** Mesuré : les modèles en placent cinq aussi sur
les faux visages (autocollants, dos). Ils ne départagent rien : ils sont dessinés dans le mode
debug, jamais utilisés pour décider. Un visage de profil ou caché n'est donc jamais écarté faute
de points.

### Choix des modèles et licences

| Modèle | Licence | Rôle | Retenu ? |
|---|---|---|---|
| RetinaFace MobileNetV2 (`yakhyo/retinaface-pytorch`) | MIT, poids compris | juge du veto, premier témoin du repêchage | oui, téléchargé (12,5 Mo) |
| YuNet 2023mar (OpenCV Zoo) | MIT | second témoin du repêchage | oui, téléchargé (0,2 Mo) |
| SCRFD-10G avec points (InsightFace, `det_10g.onnx`) | code MIT, **poids réservés à la recherche non commerciale** | juge, s'il est installé par l'utilisateur | jamais téléchargé ni livré |
| RetinaFace ResNet-34 (`yakhyo`) | MIT | — | non : pas meilleur que MobileNetV2 sur nos vidéos, 7 fois plus lourd |

SCRFD-10G était le modèle proposé au départ. Ses poids ne peuvent pas être distribués par
Flouto (usage commercial possible du logiciel) : Flouto l'utilise comme juge seulement si
l'utilisateur le pose lui-même dans `~/.flouto/models/perso/second/` (fichier ONNX à neuf
sorties). Sur la vidéo en ville, il écartait un faux visage de plus (un autocollant que
RetinaFace et YuNet prennent pour un visage).

Temps par vue de 160 pixels, processeur 4 cœurs : RetinaFace 35 ms (13 ms par vue en lot),
YuNet 50 ms, SCRFD 45 à 57 ms, RetinaFace ResNet-34 125 ms.

### Coût maîtrisé

- Pas de seconde détection sur toute l'image : seulement des vues centrées sur les visages
  détectés, quelques images par visage.
- YuNet ne regarde que les visages écartés que RetinaFace reconnaît déjà (sinon le repêchage
  est impossible) : pas de double inférence systématique.
- Les modèles sont chargés une fois par analyse ; YuNet seulement s'il sert.
- Sur le processeur, volontairement : quelques centaines de vues au plus, et une session de
  plus sur la carte graphique n'apporterait qu'un risque d'échec de chargement. Le détecteur
  principal garde son accélération (CoreML sur Mac, DirectML sur Windows).
- Le résultat est gardé dans la piste (`Track.second`, fichier projet) : une nouvelle analyse
  ne relit que les pistes qui ont changé.

### États d'une piste et décision rétroactive

L'analyse se fait d'une traite, puis chaque piste est jugée sur toute sa durée : un visage
confirmé tard est flouté dès sa première image. États (`postprocess.track_state`, mode debug et
export) : **confirmée** (un autre modèle ou la contre-vérification l'a nettement reconnue),
**incertaine** (floutée par prudence sans confirmation nette), **en attente** (revue pas encore
faite), **écartée** (pas floutée), et, image par image, **suivie sans détection** (trou comblé
ou prolongation). Chaque état vient avec sa raison en clair.

### Changements de plan

`CutDetector` compare chaque image analysée à la précédente (histogramme teinte-saturation et
écart moyen sur une vignette de 64 × 36) : coupe si la corrélation tombe sous 0,5 **et** l'écart
moyen dépasse 20. Mesuré sur 8 vidéos d'essai : les vraies coupes (une seule vidéo en a, à
83,6 s, 138,6 s et 143,6 s) ont une corrélation d'au plus 0,10 et un écart d'au moins 79 ; un
mouvement rapide de caméra embarquée reste à 0,97 et 30, un fondu au noir sous 3 d'écart.
À une coupe, toutes les pistes s'arrêtent ; aucun rechaînage, couloir de flou ou prolongation
ne la traverse.

### Mode debug et export des événements

`flouto render PROJET --debug` dessine, à la place du flou : la détection dans la couleur de
l'état de la piste (vert confirmée, orange incertaine ou en attente, rouge écartée, bleu suivie
sans détection), le contour jaune de la zone réellement floutée, la boîte blanche et les cinq
points violets trouvés par le second regard (à l'image où il les a trouvés), et pour chaque
objet son numéro, sa catégorie, son score et ceux du second regard (R RetinaFace, Y YuNet,
S SCRFD) ; pour un visage, son état, sa raison et le recouvrement entre modèles.

`flouto events PROJET` écrit `<projet>.events.json` : pour chaque piste, catégorie, début, fin,
nombre de détections, scores, contre-vérification, contexte, second regard (score et
recouvrement de chaque modèle), note de certitude, état, raison et décision ; et un bilan
(pistes par état et par catégorie, visages revus, écartés et repêchés, changements de plan).

## 4. Réglages

Les réglages demandés au départ sont rattachés à ceux qui existaient déjà, pour ne pas avoir
deux réglages qui disent la même chose :

| Réglage demandé | Dans Flouto | Valeur |
|---|---|---|
| minimumConfidence | `conf_new` (naissance d'une piste), `conf_keep` (prolongation), `face_min_score` (flou) | 0,20 ; 0,05 ; 0,40 |
| highConfidenceThreshold | une seule image suffit à `face_min_score` + 0,25 | 0,65 |
| secondaryConfidenceThreshold | `second_min` (veto), `second_rescue` (repêchage) | 0,40 ; 0,60 |
| nmsIouThreshold | suppression des doublons du détecteur ; du second regard (`second.NMS_IOU`) | 0,5 ; 0,4 |
| validationIouThreshold | `second.MATCH_IOU` | 0,3 |
| roiPaddingRatio | `second.PADS` (deux vues) | 0,25 et 1,0 |
| validateNewTracks | la première apparition de chaque visage est toujours revue | oui |
| confirmationWindowFrames / minimumConfirmationFrames | `min_hits`, sur toute la piste (décision après coup) | 3 |
| maxLostFrames | piste close après une seconde sans détection | 1 s |
| sceneCutReset | `CutDetector`, `ClipAnalysis.cuts` | toujours |
| boundingBoxSmoothing | `smooth` (zones lissées) | oui |
| secondaryValidationEnabled | `second` ; `--no-second` en ligne de commande | oui |
| validationCacheEnabled | `Track.second` gardé dans le projet | toujours |
| hardwareAcceleration | `--device auto` pour le détecteur ; second regard sur le processeur | auto |
| debug | `--debug` au rendu, `flouto events` | — |
| `second_veto_px` (ajouté) | taille minimale pour que le veto compte | 24 px |
| `second_samples` | images revues par visage (plus la première) | 3 (6 en « difficile ») |

Profils : **Rapide** (`--preset rapide`) sans second regard ; **Normal**, par défaut, 3 images
par visage ; **Conditions difficiles** (`--preset difficile`), modèle de visages le plus précis
et 6 images par visage.

## 5. Mesures avant / après

Chaque piste de visage de quatre vidéos a été étiquetée à l'œil : vrai visage, douteux (de dos,
trop flou pour trancher) ou pas un visage. « Faux flous » : pistes floutées qui ne sont pas un
visage (les douteuses ne comptent ni comme faux ni comme vrais) ; « manqués » : vrais visages
dont la piste n'est pas floutée ; « couverture » : instants où un vrai visage est détecté et se
trouve sous un flou (un visage manqué peut être couvert par le flou d'une autre piste).

| Vidéo | Pistes | Faux flous | Manqués | Précision | Rappel | F1 | Couverture |
|---|---|---|---|---|---|---|---|
| Ville, caméra embarquée, 10 s 1080p (Normal) — avant | 93 | 3 | 7 / 16 | 0,75 | 0,56 | 0,64 | 28/43 (65 %) |
| — après | | **2** | **0** | **0,89** | **1,00** | **0,94** | **43/43 (100 %)** |
| Piétons filmés à pied, 61 s (Difficile) — avant | 18 | 0 | 4 / 11 | 1,00 | 0,64 | 0,78 | 540/540 |
| — après | | 0 | 3 | 1,00 | 0,73 | 0,84 | 540/540 |
| Couloir filmé en plongée (Difficile) — avant | 10 | 0 | 0 / 3 | 1,00 | 1,00 | 1,00 | 79/79 |
| — après | | 0 | 0 | 1,00 | 1,00 | 1,00 | 79/79 |
| Parking vu d'en haut, vélos (Difficile) — avant | 15 | 0 | 2 / 6 | 1,00 | 0,67 | 0,80 | 149/173 (86 %) |
| — après | | 0 | 2 | 1,00 | 0,67 | 0,80 | 149/173 (86 %) |

Sans le garde-fou de taille, le couloir passait à 44/79 instants couverts (un vrai visage de
profil perdu) : c'est ce qui l'a fait ajouter. Les deux faux flous restants en ville sont un
autocollant que RetinaFace prend pour un visage et une tache repêchée par les deux témoins. Les
deux visages manqués du parking mesurent 5 à 7 pixels : aucun modèle n'y voit un visage net.

Coût, processeur 4 cœurs, second regard seul (relecture des images comprise) :

| Vidéo | Visages revus | Vues | Durée | Durée de l'analyse elle-même |
|---|---|---|---|---|
| Ville, 10 s | 93 | 478 | 5,9 s | — |
| Piétons, 61 s | 18 | 110 | 1,2 s | 1 024 s |
| Couloir | 10 | 64 | 0,7 s | 469 s |
| Parking | 15 | 78 | 0,8 s | 491 s |

Mémoire : au plus 267 Mo pour le processus qui fait le second regard (projet et modèles
compris), contre environ 1 260 Mo au plus fort de l'analyse : le pic de mémoire ne change pas.
La vitesse de l'analyse image par image ne change pas : le second regard vient après.

**Recherche plein cadre (« haute précision » avec un second détecteur sur toute l'image).**
Essayée avec SCRFD sur les images analysées : en ville, ses 9 détections hors de tout flou
n'étaient pas des visages ; sur les piétons, il n'en a trouvé aucune. Elle n'apportait rien
pour un coût d'environ 50 ms par image : non intégrée.

## 6. Limites

- Quatre vidéos courtes, étiquetées par une seule personne : les chiffres disent la tendance,
  pas une garantie. Nuit, pluie, foules denses et visages masqués n'ont pas été mesurés.
- Les visages de moins de 24 pixels ne sont jamais écartés par le second regard : les faux
  visages de cette taille restent floutés (choix « zéro fuite »).
- Le repêchage dépend de RetinaFace et YuNet : un vrai visage que ni l'un ni l'autre ne
  reconnaît (profil très marqué, quelques pixels) reste écarté s'il l'était.
