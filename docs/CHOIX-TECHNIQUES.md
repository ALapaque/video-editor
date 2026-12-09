# Choix techniques

Document pour qui veut comprendre ou modifier Flouto. Le mode d'emploi est dans
[GUIDE.md](../GUIDE.md) ; l'état des vérifications sur de vraies machines, dans le
[README](../README.md).

## Compteur et autres objets désignés : trois modes possibles

| Mode | État | Quand l'utiliser |
|---|---|---|
| 1. Zone fixe | fait | caméra fixée à la moto, cadrage constant : le compteur ne bouge pas dans l'image |
| 2. Suivi à partir d'un rectangle tracé sur une image | fait, avec VitTrack | cadrage recalculé depuis le 360 : le compteur se déplace dans l'image |
| 3. Détecteur entraîné sur votre compteur | non fait | seulement si le mode 2 décroche trop souvent sur vos vidéos |

**Le mode 2 est le mode par défaut.**

- VitTrack (OpenCV, Apache-2.0, 0,7 Mo) tourne sur le processeur, sur une image réduite à
  640 pixels de large : le compteur est un grand objet. Il renvoie à chaque image un rectangle
  et un score.
- Un suiveur seul ne sait pas qu'il a décroché. Le suivi s'arrête donc à chaque changement de
  plan, et quand la zone suivie ne ressemble plus à l'objet désigné ; la dernière position sûre
  est gardée au plus une seconde, puis l'objet est déclaré perdu. Le flou s'arrête là et le
  passage est signalé à la vérification, pour que l'utilisateur remontre l'objet. La recherche
  automatique de l'objet après une coupure existe, mais elle est coupée par défaut
  (`BlurSettings.dash_reacquire`) : elle peut se tromper d'objet.
- Limite : VitTrack rend un rectangle, pas un contour. Pour une silhouette exacte, le « contour
  précis » utilise SAM 2.1 « tiny » (Apache-2.0), image par image toutes les 0,25 s, avec la
  boîte du suivi comme indication ; il n'est calculé qu'à la demande et revient à la forme
  habituelle quand il n'est pas fiable. Le mode « vidéo » de SAM 2 (mémoire entre images) n'est
  pas utilisé : son pipeline en cinq graphes ONNX n'est annoncé testé ni sur CoreML ni sur
  DirectML. SAM 3 est écarté (licence à restrictions d'usage, suivi vidéo limité à CUDA).
- Le suivi n'a été essayé que sur des vidéos de synthèse : sa tenue sur de vraies séquences de
  plusieurs minutes (vibrations, soleil sur l'écran, compteur qui sort du cadre) reste à
  mesurer sur vos vidéos.

## Lecture fluide dans l'interface : les aperçus

Un navigateur (et la vue web d'une application Tauri) ne lit pas de façon fluide du H.265 4K
10 bits, et pas du tout sur certaines machines. Chaque clip est donc converti une fois en
**aperçu** (fichier proxy, rangé dans `<projet>.proxies/`) : H.264 8 bits, une image clé toutes
les demi-secondes, sans images B. Deux qualités, mesurées sur le petit côté de l'image (une
vidéo verticale garde autant de détail qu'une horizontale) : 540 pixels (aperçu rapide,
fabriqué d'office) et 1080 pixels (aperçu net, fabriqué à la demande). Conséquences :

- La lecture est fluide et le placement sur n'importe quelle image est immédiat.
- L'aperçu a exactement les mêmes images aux mêmes instants que la source : le numéro d'image
  affiché est celui de la source, les coupes restent exactes à l'image près.
- L'aperçu ne sert qu'à l'affichage. L'analyse et l'export lisent toujours les originaux.
- Pour juger un détail (petite plaque), le mode « image exacte » décode l'image source en
  pleine résolution et lui applique le flou réel du rendu.
- Coût : une passe de décodage par clip, une seule fois, et de la place sur le disque (environ
  30 Mo par minute pour l'aperçu rapide, mesuré sur une vidéo d'essai). « Libérer de la place »
  supprime les aperçus des projets ; ils se refabriquent à la réouverture.

## Application de bureau : comment embarquer le moteur

| | Moteur Python embarqué (retenu) | Réécriture en Rust |
|---|---|---|
| Travail | fait : le moteur est empaqueté tel quel avec PyInstaller | réécrire détection, suivi, zones, rendu, audio, serveur |
| Risque | faible : un seul code, celui qui est testé | élevé : deux implémentations à garder identiques pendant la transition, là où une divergence produit une fuite |
| Taille de l'application | installeur Windows d'environ 85 Mo (v0.0.4) | de l'ordre de 50 à 100 Mo (estimation) |
| Bibliothèques | ONNX Runtime, PyAV, OpenCV : stables | liaisons ONNX Runtime et FFmpeg moins confortables en Rust |
| Évolutions | rapides, en Python | plus lentes |

**Le moteur Python reste embarqué.** L'application Tauri n'est qu'une coque : elle lance le
moteur, attend qu'il annonce l'adresse locale de son interface et l'affiche ; elle surveille le
moteur, tient un journal, propose les mises à jour et arrête le moteur à la fermeture.
L'interface est la même qu'avec `flouto ui`, ce qui permet de tout développer et tester dans un
navigateur.

Une réécriture ne se justifierait que si la taille de l'application devenait un vrai frein à
la distribution. Elle pourrait alors être partielle : le rendu d'abord, le reste ensuite.

Les installeurs macOS (`.dmg`) et Windows (`.exe`) sont fabriqués par le flux
`.github/workflows/installeurs.yml`, qui fait d'abord passer les tests et essaie le moteur
empaqueté sur ces deux systèmes (analyse, suivi du compteur, export, vrai visage et plaque de
référence). Chaque fabrication est publiée en pré-version ; une version n'est proposée aux
applications installées qu'après essai sur un vrai PC et un vrai Mac (flux « Promotion »).
L'application n'est pas signée (voir [GUIDE.md](../GUIDE.md) pour les avertissements du
système).
