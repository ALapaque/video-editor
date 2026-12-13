# Journal des versions

Ce qui change pour vous d'une version de Flouto à l'autre, de la plus récente à la plus
ancienne. Une version n'est proposée aux applications installées qu'après avoir été essayée
sur un PC Windows et sur un Mac ; avant cela, elle est publiée comme « pré-version » sur la
page des versions.

## Prochaine version

Pas encore diffusée. Une partie de ces changements se trouve dans les pré-versions publiées
pour essai depuis la 0.0.5.

### Des flous précis, et moins de flous sans raison

- Le flou serre l'objet de près. Il était agrandi à chaque étape du calcul (stabilisation,
  marge, prolongation, raccords) et couvrait souvent plusieurs fois l'objet : le flou d'une
  plaque emportait le phare et la calandre. Sur une vidéo d'essai filmée en roulant, la surface
  floutée est divisée par cinq. La marge de départ passe de 20 % à 10 %.
- Un objet qui se déplace vite est flouté là où il est, et non plus sur toute la bande qu'il
  vient de parcourir.
- Deux flous voisins ne sont plus réunis en un grand rectangle qui couvrait aussi tout ce qui
  se trouvait entre eux.
- Chaque objet à flouter est remontré au détecteur avec ce qui l'entoure, et plus seulement les
  objets douteux. L'arrière d'une voiture pris pour un visage, un panneau pris pour une plaque
  ne sont plus floutés ; ils restent dans « Non floutés à regarder », d'où vous pouvez les
  flouter quand même.
- Un objet aperçu un instant n'est plus flouté longtemps avant et après. Le flou était
  prolongé de 0,3 seconde de chaque côté sans rien voir : pour un objet vu une seule image,
  cela faisait une vingtaine d'images de flou posé sur la route, un mur ou une autre voiture,
  là où l'objet n'était pas. Le flou ne se prolonge plus au-delà du temps pendant lequel l'objet
  a été vu (plus deux images). Sur une vidéo d'essai filmée en roulant, un cinquième de ces
  flous prolongés disparaît, et aucun de ceux qui couvraient réellement l'objet. Un objet vu
  plus longtemps garde sa prolongation, et les boutons « Avant » et « Après » d'un flou
  restent à votre main.
- Un objet perdu puis retrouvé un peu plus loin n'est plus flouté trois fois. Le trajet entre
  les deux endroits était déjà flouté ; s'y ajoutaient deux flous prolongés sans rien voir, un
  de chaque côté, qui partaient chacun dans sa direction. Sur ce trajet il n'en reste qu'un.
  Avec le changement précédent, sur la même vidéo d'essai, près de quatre flous prolongés sur
  dix disparaissent. Là où le détecteur, en y regardant de plus près, retrouve l'objet, il
  reste couvert ; une seule image y perd un peu : une plaque lointaine couverte à 87 % au lieu
  de 100 %.
- Au début et à la fin de chaque flou, l'objet est cherché de près au lieu d'être deviné.
  Après la dernière image où il a été vu, et avant la première, le logiciel le remontre au
  détecteur en gros plan, image par image. Tant qu'il le retrouve, le flou est posé là où
  l'objet est ; quand il ne le retrouve plus, le flou s'arrête deux images plus loin, au lieu
  de continuer sur le décor. Sur la vidéo d'essai filmée en roulant, les flous posés sans rien
  voir sont presque divisés par deux, et des plaques lointaines sont floutées jusqu'à deux
  secondes plus tôt qu'avant. Là où le détecteur, en y regardant de plus près, retrouve
  l'objet, il reste couvert, à une image près (une plaque couverte à 83 % au lieu de 100 %).
  L'analyse y dure environ un dixième de plus. Quand la recherche ne peut pas conclure (objet
  au bord de l'image, passage illisible), le flou garde sa prolongation d'avant.
- Vos projets existants prennent ces réglages à l'ouverture, et une vérification vous est
  proposée, bien plus courte qu'une analyse et sans la refaire. Un réglage que vous aviez
  changé vous-même est gardé.

### Un bilan après l'analyse : de quels flous le logiciel est sûr

- Après l'analyse, le logiciel revoit chacun de ses flous : il remontre l'objet au détecteur à
  neuf moments répartis sur toute la durée du flou, et lui donne une note. Un objet reconnu
  presque à chaque fois est « sûr » ; un objet reconnu une partie du temps est « à vérifier » ;
  un objet rarement reconnu est « douteux ».
- L'étape de vérification commence par ce bilan, par exemple : « Le logiciel a revu ses 69
  flous de près : 36 sont sûrs (52 %), 33 sont peu sûrs. » Le pourcentage parle des flous
  posés. Il ne dit rien de ce que le logiciel n'a jamais vu : regarder la vidéo une fois reste
  le seul moyen de s'en assurer.
- La planche des flous s'ouvre sur les flous peu sûrs, le moins sûr d'abord : c'est surtout
  parmi eux que se trouvent les flous en trop. En mode simple, « Voir les flous peu sûrs » ;
  en mode avancé, « Flous peu sûrs ». La vue « Tous » va du moins sûr au plus sûr, et la vue
  des flous qui se voient le plus est toujours là.
- Sur la vidéo d'essai filmée en roulant (69 flous, regardés un par un), aucun flou sans
  raison n'est classé « sûr » : les quatre flous sans raison (le dos d'un motard, un
  autocollant, une inscription sur un bus, une tache dans un fondu) sont « douteux » ou « à
  vérifier ». Le niveau affiché jusque-là, tiré du score de l'analyse, classait « sûrs » deux
  de ces quatre flous, et « douteuses » de vraies plaques.
- Un flou peu sûr n'est pas un flou faux : la plupart sont de vraies plaques ou de vrais
  visages, lointains ou peu nets. Le logiciel ne retire donc rien de lui-même : tout reste
  flouté, et c'est vous qui retirez ce qui est en trop.
- La note prend environ un dixième du temps de l'analyse. Pour un projet déjà analysé, elle
  est calculée pendant la vérification courte proposée à l'ouverture, sans refaire l'analyse.

### Un flou qui ne sautille plus

- La taille du flou ne change plus à chaque image. Elle suivait la détection, qui bouge de
  quelques pixels d'une image à l'autre même sur un objet immobile : le flou grossissait et
  rétrécissait sans arrêt. Elle est maintenant tenue, et ne change que lorsque l'objet grossit
  ou rétrécit vraiment. Sur les vidéos d'essai, ces va-et-vient sont cinq à dix fois plus rares.
- Le motif de la mosaïque reste le même d'une image à l'autre pour un même objet. Il basculait
  d'un coup (deux rangées de carreaux, puis trois, puis deux) dès que les proportions de la
  zone changeaient d'un rien : jusqu'à une image sur cinq sur une vidéo filmée en roulant.
- Quand le détecteur manque l'objet le temps d'une image, le flou garde sa taille au lieu de
  grossir pour cette image. Avec le préréglage rapide, qui n'analyse qu'une image sur deux, il
  grossissait une image sur deux.
- Une secousse de la caméra est suivie : le flou reste sur l'objet. La détection de chaque
  image reste toujours couverte, avec la moitié de la marge au moins.
- L'aperçu montre le même motif de mosaïque que la vidéo enregistrée.

### Chaque visage relu par deux autres modèles

- Chaque visage détecté est remontré, sur quelques images, à deux autres détecteurs de visages
  (RetinaFace et YuNet, licence MIT, téléchargés au premier usage, 13 Mo). Un « visage » que le
  premier ne retrouve pas n'est plus flouté : le dos d'un motard, un autocollant sur une lunette
  arrière. Un vrai visage lointain, trop faible pour être flouté, que les deux reconnaissent,
  l'est désormais. Sur une vidéo d'essai filmée en ville, les vrais visages couverts passent de
  65 % à 100 % des instants, et les faux flous de 3 à 2 ; sur trois autres vidéos, rien de ce
  qui était bien flouté ne se perd.
- Un visage de moins de 24 pixels n'est jamais retiré par cette relecture : à cette taille, les
  autres modèles se trompaient sur de vrais visages de profil.
- Un visage retiré reste dans « Non floutés à regarder », d'où vous pouvez le flouter quand
  même. La relecture prend quelques secondes ; le préréglage « Rapide » s'en passe, et
  `--no-second` la coupe en ligne de commande.
- Un changement de plan arrête tous les flous : un flou ne déborde plus sur le plan suivant.
- Le mode debug dit, pour chaque objet, s'il est confirmé, incertain, écarté ou suivi sans
  détection, et pourquoi ; `flouto events` écrit tout cela dans un fichier.

### Moins de risques de laisser passer un visage ou une plaque

- Un objet qui traverse l'image très vite, ou que le détecteur perd une fraction de seconde,
  reste flouté de bout en bout : les morceaux d'un même objet sont raccordés et les trous
  comblés.
- Quand un flou s'arrête alors que l'objet est peut-être encore visible, la vérification le
  signale au lieu de se taire.
- Une personne ou un véhicule proche sur lequel aucun flou n'est posé est signalé à la
  vérification : son visage ou sa plaque est peut-être visible.
- Après l'enregistrement, Flouto relit la vidéo écrite avec son détecteur et dit s'il y
  retrouve un visage ou une plaque encore net, avec les instants à regarder. Ce que vous avez
  choisi de laisser net ne donne pas d'alerte.
- Un compte rendu en texte simple est écrit à côté de chaque vidéo enregistrée : ce qui a été
  flouté, retiré, laissé de côté, si la relecture a été faite, et le résultat du contrôle.
- Un objet douteux que Flouto n'a pas pu revoir garde son flou : un examen incomplet ne retire
  jamais un flou.
- Les objets vus mais non floutés faute de certitude sont proposés à la vérification, au lieu
  d'un « tout est flouté » trompeur.
- La relecture n'est comptée comme faite que si toute la vidéo a vraiment été regardée ; elle
  redevient « à refaire » après des retraits de flous ou un changement du montage. Les deux
  modes disent la même chose, jusque dans l'écran d'enregistrement.
- L'écran d'enregistrement rappelle ce qui ne sera pas flouté, et ce que l'export retire du
  fichier d'origine (position GPS, date de tournage, appareil…). La date de tournage peut être
  gardée sur demande.

### Le téléchargement des modèles fonctionne dans l'application installée

- Sur Mac, l'application installée ne pouvait pas télécharger ses modèles de détection :
  l'analyse échouait dès le départ avec « pas de connexion à Internet », alors que la connexion
  marchait. Il lui manquait la liste des autorités qui permettent de vérifier le certificat
  de sécurité des sites. Flouto se fie maintenant aux autorités reconnues par votre système,
  comme un navigateur, et emporte en plus sa propre liste.
- Quand un téléchargement échoue, le message dit la vraie raison : pas de connexion,
  certificat de sécurité du site refusé (date de l'ordinateur fausse, antivirus ou réseau
  d'entreprise qui surveille les connexions), disque plein ou dossier interdit.

### Vidéos de toutes sortes

- Les vidéos de téléphone filmées debout sont redressées : analysées et enregistrées dans le
  bon sens.
- Les vidéos abîmées (carte mémoire arrachée, fichier tronqué) s'ouvrent, s'analysent et
  s'enregistrent ; les passages illisibles sont signalés, et rien n'y sort sans flou.
- Formats acceptés en plus : `.m2ts` et `.ts`. Les vidéos aux dimensions impaires, celles qui
  ne commencent pas à zéro, à cadence d'images variable, HDR, entrelacées ou à pixels non
  carrés sont mieux prises en charge ; leurs couleurs et leur affichage sont gardés à l'export.
- Les vidéos ni H.264 ni HEVC sont enregistrées en H.264 ; la taille du fichier est estimée
  avant l'export. Le son sans disposition nommée s'exporte, le MP3 est recopié, un son 5.1
  réduit est signalé.
- Une vidéo renommée ou déplacée se retrouve : Flouto propose de la désigner à son nouvel
  endroit, sans perdre vos corrections.
- Une vidéo rangée dans un dossier protégé en écriture (carte verrouillée, partage réseau)
  s'ouvre : son projet est rangé dans le dossier de Flouto.

### Votre travail est mieux protégé

- Le projet est enregistré sans risque, avec une copie de secours. S'il devient illisible,
  Flouto propose de reprendre cette copie ou de repartir de zéro, sans jamais effacer l'ancien
  fichier. Un projet enregistré par une version plus récente n'est plus perdu.
- Une analyse interrompue (erreur, annulation, panne) garde ce qui était fait et reprend là où
  elle s'était arrêtée.
- La place disponible est vérifiée avant une analyse, un aperçu ou un enregistrement ; un
  disque plein est dit clairement, sans perdre l'analyse.
- L'enregistrement propose un nom libre et demande avant de remplacer un fichier existant.
- L'ordinateur ne se met plus en veille pendant un long traitement.
- Si la fenêtre perd le contact avec le moteur, elle le dit (« Flouto ne répond plus ») et
  propose de réessayer ; l'application surveille son moteur et propose de le relancer. Elle
  demande confirmation avant de se fermer pendant un traitement.

### Confort

- Les réglages de l'interface (mode, qualité de l'aperçu, affichage, son) sont gardés d'un
  lancement à l'autre.
- Une aide, dans les deux modes : copier un diagnostic à joindre à un message (rien de vos
  vidéos), ouvrir le dossier du journal, préparer l'utilisation sans Internet en téléchargeant
  d'un coup tous les modèles.
- Flouto tient un journal sur votre ordinateur, utile pour comprendre une panne.
- Les téléchargements de modèles reprennent après une coupure et ne restent plus bloqués.
- L'aperçu montre le flou tel qu'il sera (style, bord adouci) et dit quand les flous ne sont
  pas encore connus ; après une correction, seules les images touchées sont refaites.
- Les corrections sont nettement plus rapides sur les longues vidéos.
- Mode simple : retirer un groupe de flous se fait en une seule demande ; « Passer cette
  étape » demande une confirmation, comme en mode avancé.
- Un signalement « il manque un flou » est accepté même pendant un traitement.
- Les messages sont en français simple, y compris pour les formats non pris en charge et les
  échecs.
- Sur Mac, deux vidéos de tailles différentes s'analysent l'une après l'autre avec
  l'accélération ; une accélération qui ne sait pas calculer laisse la main au processeur.
- L'installeur Windows est en français ; macOS 14 est annoncé comme version minimale.
- Au clavier seul : dans chaque fenêtre (export, progression, confirmations, aide, sélecteur de
  fichiers, raccourcis, « Libérer de la place », planche des flous…), le focus se place à
  l'ouverture, Tab reste dans la fenêtre, Échap la ferme quand c'est sans danger et le focus
  revient au bouton d'origine ; la page derrière ne réagit plus aux touches. Le sélecteur de
  fichiers se parcourt aux flèches, et l'image de la vidéo s'atteint par Tab.
- Petite fenêtre : en mode avancé, l'en-tête se replie sous 1 100 pixels de large et la vidéo
  garde une taille utile ; les fenêtres trop hautes défilent au lieu de cacher leurs boutons.
- Textes plus lisibles : les plus petits sont agrandis, et les tailles suivent le réglage de
  taille du texte du système ; titres et noms des boutons relus pour les lecteurs d'écran.

### Mises à jour plus sûres

- Une nouvelle version n'est plus proposée aussitôt fabriquée : elle est d'abord publiée en
  pré-version, essayée sur un PC et un Mac, puis seulement proposée.
- La mise à jour ne télécharge rien sans votre accord ; « Ignorer cette version » ne la propose
  plus. Elle attend la fin d'un traitement avant d'installer.
- Avant publication, le moteur de l'application est essayé sur Windows et sur macOS, et doit
  flouter un vrai visage et une plaque.

## 0.0.4 — 14 novembre 2026

La version actuellement proposée aux applications installées (les versions 0.0.1 à 0.0.3 ont été publiées le même jour ; les
deux premières portaient encore le nom « moto-blur »). Floutage automatique des visages et des plaques,
suivi d'un compteur ou d'un objet désigné, montage simple, mode simple pas à pas et mode
avancé, relecture, export, mises à jour proposées au démarrage, applications pour Windows et
pour Mac à puce Apple.
