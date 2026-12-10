# Guide de Flouto

Flouto floute automatiquement les visages et les plaques d'immatriculation de vos vidéos, et
tout autre objet que vous lui montrez (compteur, téléphone, GPS…). Il permet aussi un montage
simple : couper le début et la fin, retirer des passages, assembler plusieurs vidéos.

Tout se passe sur votre ordinateur : vos vidéos ne sont envoyées nulle part.

> **Avant de publier une vidéo.** Aucun logiciel ne garantit que rien n'échappe au flou. Flouto
> floute ce qu'il a détecté ; un objet qu'il n'a **jamais** vu (une plaque minuscule, de nuit,
> sous la pluie) n'est ni flouté ni signalé. Regardez toujours la vidéo finale avant de la
> publier.

Ce guide suit l'ordre de l'application. Les images marquées « Capture à ajouter » sont des
emplacements réservés : elles seront ajoutées plus tard.

**Sommaire** : 1. Installer · 2. Premier lancement · 3. Le mode simple · 4. Le mode avancé ·
5. Lecture et réglages · 6. L'aide et « À propos » · 7. Où sont rangées vos données ·
8. Sans Internet · 9. Mises à jour · 10. Désinstaller · 11. En cas de problème

## 1. Installer

Il faut un PC sous Windows 10 ou 11 (64 bits), ou un Mac à puce Apple (M1 ou plus récent) sous
macOS 14 ou plus récent. Les Mac à processeur Intel ne sont pas pris en charge.

1. Ouvrez la page des versions : <https://github.com/ALapaque/video-editor/releases/latest>
   (pas besoin de compte), ou le site <https://alapaque.github.io/video-editor/>.
2. Téléchargez le fichier qui correspond à votre ordinateur (détails ci-dessous).
3. Au premier lancement, le système affiche un avertissement : c'est normal, voici pourquoi.

**Pourquoi un avertissement ?** Windows et macOS font confiance aux applications « signées »
par un certificat d'éditeur. Flouto n'en a pas encore (un certificat coûte cher ou demande une
démarche en cours). Le système ne sait donc pas qui a fabriqué l'application et vous demande
de confirmer. L'avertissement n'apparaît qu'au premier lancement.

### Windows

1. Téléchargez le fichier qui finit par `_x64-setup.exe` et lancez-le.
2. Si Windows affiche « Windows a protégé votre ordinateur », cliquez « Informations
   complémentaires », puis « Exécuter quand même ».
3. Suivez l'installation. Flouto s'ouvre ensuite depuis le menu Démarrer. Si votre Windows
   n'a pas le composant WebView2 de Microsoft (il est présent d'origine sur Windows 11 et sur
   la plupart des Windows 10 à jour), l'installeur le télécharge : il faut alors Internet.

> [Capture à ajouter : `guide/windows-protection.png` — l'écran « Windows a protégé votre
> ordinateur », avec « Informations complémentaires » entouré.]

Le navigateur peut aussi prévenir au moment du téléchargement que le fichier « n'est pas
couramment téléchargé » : choisissez de le conserver. Un antivirus peut examiner longuement le
moteur de Flouto au premier démarrage (la fenêtre dit alors que le démarrage prend plus de
temps que d'habitude), ou le mettre en quarantaine : dans ce cas, rétablissez-le dans
l'antivirus, ou réinstallez Flouto.

### Mac (puce Apple)

1. Téléchargez le fichier `.dmg`, ouvrez-le, et faites glisser Flouto dans le dossier
   Applications.
2. Lancez Flouto depuis Applications. La première fois, macOS refuse de l'ouvrir.
3. Ouvrez Réglages Système, « Confidentialité et sécurité », descendez jusqu'au message
   concernant Flouto et cliquez « Ouvrir quand même ». Confirmez.
4. Si macOS dit que l'application est « endommagée » : elle ne l'est pas, c'est la façon dont
   macOS traite une application téléchargée sans signature. Ouvrez l'application Terminal,
   tapez `xattr -cr /Applications/Flouto.app`, appuyez sur Entrée, puis relancez Flouto.

> [Capture à ajouter : `guide/mac-ouvrir-quand-meme.png` — Réglages Système, « Confidentialité
> et sécurité », bouton « Ouvrir quand même ».]

Après une mise à jour, macOS peut redemander certaines autorisations : à vérifier sur votre
Mac.

## 2. Premier lancement

Flouto démarre son moteur (la partie qui fait les calculs) : quelques secondes, parfois plus
au tout premier lancement. Il demande ensuite comment vous voulez travailler :

- **Mode simple** (recommandé pour commencer) : un assistant vous guide pas à pas, une question
  par écran, un seul gros bouton à la fois. Pas de timeline, pas de réglages.
- **Mode avancé** : tous les outils (timeline, coupes au milieu, plusieurs vidéos, réglages).

Le choix est mémorisé. Vous pouvez changer à tout moment avec « Passer en mode avancé » ou
« Passer en mode simple » : le projet ouvert reste ouvert et rien n'est perdu.

> [Capture à ajouter : `guide/choix-du-mode.png` — l'écran « Comment voulez-vous travailler ? ».]

Au tout premier usage, Flouto télécharge ses modèles de détection (environ 100 Mo). Il faut
donc Internet la première fois ; ensuite, il peut travailler sans (voir la partie 8).

## 3. Le mode simple, pas à pas

Six étapes s'affichent en haut de la fenêtre : Vidéo, Quoi flouter, Couper, Analyse,
Vérification, Enregistrer. Sur chaque écran : une question, un bouton orange (la touche
Entrée fait la même chose) et « Retour » en haut à gauche (ou la touche Échap).

**Pour un premier essai, prenez une vidéo courte**, ou ne gardez qu'une minute à l'étape 3 :
l'analyse ne porte que sur la partie gardée.

> [Capture à ajouter : `guide/simple-etapes.png` — l'assistant, avec les six étapes en haut.]

### Étape 1 : la vidéo

Cliquez « Choisir une vidéo… » puis votre vidéo ; vous pouvez aussi la faire glisser sur la
fenêtre. Flouto prépare un aperçu, une seule fois par vidéo. **Votre vidéo d'origine n'est
jamais modifiée.** Si vous avez déjà travaillé sur cette vidéo, vous reprenez où vous en
étiez ; vos projets récents sont listés sous le bouton. « Libérer de la place » supprime les
fichiers d'aperçu des anciens projets (ils se refabriquent si vous les rouvrez).

Si vous avez enregistré vos **réglages habituels** (voir l'étape 6), l'assistant propose de les
reprendre pour une nouvelle vidéo : il cherche alors lui-même vos objets (compteur…) et les
suit. Vérifiez quand même qu'il a trouvé le bon objet.

Si Flouto ne retrouve plus une vidéo (déplacée ou renommée), il le dit : « Retrouver la
vidéo… » permet de la désigner à son nouvel endroit, et vos corrections sont gardées.

### Étape 2 : que faut-il flouter ?

Cochez « Les visages », « Les plaques d'immatriculation » et/ou « Un objet précis »
(compteur, téléphone, GPS…), puis « Continuer ».

Si vous avez coché « Un objet précis » : avec le curseur sous la vidéo, choisissez un moment
où l'objet se voit bien, puis **entourez-le avec la souris** (cliquez, glissez, relâchez).
Donnez-lui un nom et répondez à « L'objet bouge-t-il dans l'image ? » : « Oui » (Flouto le
suit dans toute la vidéo) ou « Non, il reste au même endroit » (caméra fixée à la moto). Le
résultat est montré quelques secondes : « C'est bon », « Recommencer » ou « Ajouter un autre
objet ».

Vous préférez **tout choisir vous-même** ? Cochez « Je choisis moi-même » (sous les trois
cartes) : voir « Tout à la main » plus bas.

### Étape 3 : couper le début ou la fin

Faites glisser les deux poignées orange sous la vidéo ; ce qui est grisé sera retiré. « Lire
l'extrait » montre ce qui reste. Puis « Garder cette partie », ou « Ne rien couper ».

### Étape 4 : l'analyse

« Comment est votre vidéo ? » : « Normal » convient presque toujours. « Conditions
difficiles » (nuit, pluie, contre-jour, plaques lointaines) cherche plus finement : analyse
nettement plus longue, davantage de flous en trop. « Rapide » divise environ par deux la durée,
mais peut manquer un visage ou une plaque furtifs.

« Combien de temps ça va prendre ? » mesure la vitesse sur quelques images et annonce la durée.
Cliquez « Lancer l'analyse ». Flouto cherche les visages et les plaques image par image. La
durée dépend de l'ordinateur (de quelques minutes à plus d'une heure pour une longue vidéo) ;
le temps restant s'affiche après quelques secondes. Vous pouvez laisser l'ordinateur
travailler ; à la fin, l'assistant passe seul à la suite.

### Étape 5 : la vérification

Il n'y a rien à valider : **tout ce que Flouto a trouvé est flouté**. Il reste à regarder la
vidéo une fois : c'est le seul moyen de repérer ce que le logiciel n'a jamais vu. Cliquez
« Regarder la vidéo ». Elle est lue deux fois plus vite ; « 5 s » revient cinq secondes en
arrière, la barre d'espace met en pause.

- **Un flou en trop ?** Cliquez dessus sur la vidéo : il disparaît, la lecture continue. Un
  bandeau « Flou retiré » propose « Annuler » pendant quelques secondes et, si le logiciel se
  trompe plusieurs fois au même endroit, de retirer d'un coup les flous au même endroit, ou
  « Ne plus jamais flouter cet endroit » (attention : un visage ou une plaque qui s'y
  tiendrait ne serait plus flouté non plus).
- **Quelque chose reste lisible ?** Appuyez sur « Il manque un flou ici » (ou la touche S). La
  lecture continue : vous réglerez chaque endroit signalé juste après.

Si vous vous arrêtez en route (« Retour »), l'assistant propose ensuite de reprendre où vous en
étiez. « Passer cette étape » demande une confirmation, puis va directement à l'enregistrement,
qui vous rappellera que la vidéo n'a pas été regardée.

Après la relecture, chaque **endroit signalé** tourne en boucle : « Entourer ce qui manque »,
puis entourez sur la vidéo ce qui doit être caché ; le flou **suit** ensuite ce que vous avez
entouré, jusqu'au prochain changement de plan. « C'est réglé » passe au suivant. Sous la vidéo,
une petite barre et les boutons « Image précédente / suivante » (touches ← →) permettent de se
placer sur la bonne image ; la molette zoome.

S'il y en a, viennent enfin les **alertes** : les endroits où quelque chose peut rester
visible. Par exemple un objet suivi que le logiciel a perdu, un passage de la vidéo abîmé, ou
une personne ou un véhicule proche sur lequel aucun flou n'est posé. La question est « Tout ce
qui doit être flouté l'est-il ? » :

- « Oui, c'est bon » : on passe à la suite.
- « Montrer « compteur » ici » : entourez l'objet ; il est suivi de nouveau sur ce plan.
- « Il manque un flou » : entourez ce qui doit être caché ; le flou le suit.
- « Un flou est en trop » : cliquez-le sur la vidéo ; il est retiré.
- « Plus tard » : l'enregistrement vous le rappellera.

Pour une personne ou un véhicule proche sur lequel aucun flou n'est posé, l'écran s'intitule
« Personne proche sans flou » ou « Véhicule proche sans flou ». Regardez le passage : « J'ai
regardé, rien à flouter » si le visage ou la plaque ne se reconnaît pas ; sinon « Ajouter un
flou ici », puis entourez ce qui doit être caché.

Sur le premier écran de l'étape, « Retirer des flous en trop d'un coup » ouvre une planche
facultative : **les flous qui se voient le plus** (gros ou longs), en vignettes. Touchez ceux qui
sont en trop (un reflet, une affiche), puis retirez-les d'un coup. « Voir tous les flous »
montre aussi les petits.

### Étape 6 : enregistrer la vidéo

L'écran « Enregistrer la vidéo » rappelle la durée et ce qui est flouté, ce qui **ne sera pas
flouté** (les flous que vous avez retirés, ce que le logiciel a vu sans en être assez sûr, vos
zones « à ne jamais flouter ») et ce que l'export retire du fichier d'origine (position GPS,
date de tournage, marque de l'appareil…). S'il reste un endroit signalé ou une alerte, ou si
vous n'avez pas regardé la vidéo en entier, Flouto le dit, propose d'y retourner (« Le
regarder », « La regarder ») et vous demande de cocher « Je crée la vidéo quand même ».

Vous choisissez le format : « Comme l'original » (par défaut), « YouTube », « Réseaux sociaux »
ou « Fichier léger ». « Essayer d'abord sur 10 secondes » crée un court extrait, pris au milieu
de la vidéo : vous voyez le résultat réel sans attendre la vidéo entière. « Créer la vidéo
floutée » lance l'enregistrement. La vidéo est enregistrée à côté de votre vidéo d'origine
(si ce dossier est protégé en écriture, dans votre dossier Vidéos), sous un nouveau nom :
l'original n'est jamais remplacé.

**Après l'enregistrement, Flouto contrôle la vidéo écrite** : il la relit avec son détecteur,
une image de temps en temps, et dit s'il y a retrouvé un visage ou une plaque encore net.
Pendant ce contrôle, l'écran s'intitule « Contrôle de la vidéo créée… » : votre vidéo est déjà
enregistrée, et « Passer le contrôle » l'arrête sans rien perdre. Ce contrôle ne remplace pas
votre relecture : il ne regarde qu'une partie des images et ne voit pas ce que le logiciel n'a
jamais détecté. Ce que vous avez choisi de laisser net (un flou retiré, une zone « à ne jamais
flouter ») ne donne pas d'alerte.

Le dernier écran donne le résultat :

- **« Votre vidéo est prête »** : le contrôle n'a rien trouvé de net (ou n'a pas pu se faire :
  l'écran le dit). « Ouvrir le dossier » montre la vidéo.
- **« Votre vidéo est enregistrée, mais quelque chose reste net »** : le contrôle a retrouvé un
  visage ou une plaque. L'écran donne les instants (« visage à 0:04 », « plaque à 1:12 »…).
  Cliquez un instant, ou « Voir ces instants » : la vidéo s'ouvre à cet endroit. Ajoutez un flou
  là où quelque chose reste reconnaissable, puis créez de nouveau la vidéo. **Ne publiez pas la
  vidéo déjà écrite sans avoir regardé ces instants.** La liste reste affichée pendant que vous
  corrigez. Si vous coupez la vidéo entre-temps, ces instants ne tombent plus au même endroit :
  Flouto ne les propose plus et vous demande de créer la vidéo de nouveau ; elle sera contrôlée
  à son tour.

Flouto écrit aussi, à côté de la vidéo, un petit **compte rendu** : un fichier texte qui porte
le nom de la vidéo suivi de `_flouto.txt` (le dernier écran donne son nom). Il dit ce qui a été
flouté, ce qui a été retiré à la main, ce qui n'a pas été flouté faute de certitude, si la
relecture a été faite, ce que l'export a retiré du fichier d'origine, et le résultat du
contrôle. Il ne contient aucune image. Gardez-le avec la vidéo : il dit ce qui a été vérifié.

Sur le dernier écran, « Enregistrer ces réglages pour mes prochaines vidéos » mémorise ce qu'il
faut flouter, le type de vidéo, vos réglages de flou et l'aspect de vos objets.

« Annuler la dernière action », en haut de l'écran, défait la dernière modification (flou
retiré, flou ajouté, coupe…).

### Tout à la main : « Je choisis moi-même »

Avec ce choix, Flouto ne cherche rien tout seul : pas de flou posé à tort, pas de liste à
vérifier. En contrepartie, **ce que vous n'entourez pas reste visible**. Les étapes deviennent :
Vidéo, Quoi flouter, Couper, Vos flous, Enregistrer.

1. Regardez la vidéo. Quand quelque chose doit être caché, cliquez **« Flouter quelque chose
   ici »** : la vidéo s'arrête.
2. **Entourez** ce qu'il faut cacher avec la souris. Pas la bonne image ? Déplacez le curseur
   sous la vidéo avant d'entourer.
3. Répondez : **« Le flou suit ce que j'ai entouré »** (une personne, une plaque, tout ce qui
   bouge dans l'image) ou **« Le flou reste à cet endroit »** (un compteur, un autocollant sur le
   pare-brise).
4. Réglez **quand il commence et quand il finit** en faisant glisser les deux poignées orange
   sous la vidéo ; le passage est lu en boucle pour contrôler. Un flou qui suit ne peut qu'être
   raccourci : s'il s'arrête trop tôt, posez-en un autre à cet endroit. « C'est bon » reprend la
   lecture là où vous en étiez.
5. Recommencez autant de fois que nécessaire. La liste **« Vos flous »** permet de revenir sur
   un flou (« Régler ») ou de le retirer (corbeille).
6. « J'ai terminé » mène à l'enregistrement, qui rappelle que seul ce que vous avez entouré est
   flouté.

Vous pouvez aussi mélanger : cochez les visages ou les plaques **et** « Je choisis moi-même ».
Flouto floute alors ce qu'il trouve, et vous ajoutez vous-même le reste.

Le mode simple ne coupe que le début et la fin d'une seule vidéo. Pour couper au milieu,
assembler plusieurs vidéos, couper le son d'un passage ou changer les réglages, passez en mode
avancé.

## 4. Le mode avancé

En haut de la fenêtre, quatre étapes : **Montage, Analyse, Vérification, Export**. À leur
droite : annuler / rétablir (flèches), l'aide (« i »), les raccourcis clavier (« ? »),
« Ouvrir… », « Ajouter un clip… », la file d'attente et « Passer en mode simple ». Sur une
fenêtre de moins de 1 100 pixels de large, l'en-tête se replie : les étapes ne gardent que
leur numéro, « Ouvrir » et « Ajouter un clip » n'affichent que leur icône (leur nom apparaît
en survolant), et « Passer en mode simple » devient « Mode simple ». Juste au-dessus de la
vidéo, une ligne dit quoi faire maintenant et propose le bouton de l'action suivante. Ce
guide ne bloque rien : vous pouvez cliquer n'importe quelle étape à tout moment.

> [Capture à ajouter : `guide/avance-ecran.png` — le mode avancé, avec les quatre étapes, la
> vidéo, la timeline et l'onglet « Flous ».]

**Commencez par un extrait de 30 secondes à 1 minute.** L'analyse ne porte que sur les
passages gardés : il suffit de ne garder qu'un court passage pour essayer vite.

1. **Ouvrir.** Cliquez « Ouvrir une vidéo ou un projet… » et choisissez la vidéo. Un fichier
   projet `ma-video.flouto.json` est créé à côté d'elle (voir la partie 7).
2. **Attendre l'aperçu.** Flouto fabrique une copie légère de la vidéo pour une lecture fluide.
   Une fenêtre de progression s'ouvre : pourcentage, vitesse, temps restant. « Réduire » (ou
   Échap) la ferme sans arrêter le traitement ; un clic sur la barre de progression au-dessus de
   la vidéo la rouvre.
3. **Ne garder qu'un extrait.** Placez la tête de lecture (clic dans la timeline) au début du
   passage voulu, cliquez « Couper ici ». Placez-la à la fin, « Couper ici » encore. Cliquez les
   passages à jeter puis « Supprimer le passage ».
4. **Analyser.** Cliquez « Analyser » (bouton orange, au-dessus de la vidéo). Flouto mesure
   d'abord, pendant quelques secondes, l'accélération de la carte graphique contre le
   processeur, et garde le plus rapide.
5. **Vérifier.** Cliquez « Commencer la relecture ». Tout ce que Flouto a trouvé est déjà
   flouté ; vous regardez la vidéo une fois, à 2× : un clic sur un flou en trop le retire, la
   touche S signale ce qui reste lisible.
6. **Exporter.** Cliquez « Passer à l'export » puis « Exporter… ». Deux cases sont cochées
   d'avance : « Contrôler la vidéo exportée (recommandé) » et « Écrire un compte rendu à côté
   de la vidéo » (voir l'étape 6 du mode simple). Si le contrôle retrouve un visage ou une
   plaque encore net, la fenêtre de fin le dit (« Export terminé : quelque chose reste net »)
   et « Voir ces instants » ouvre la vérification au bon endroit ; les instants restent listés
   en haut du panneau de vérification pendant que vous corrigez.

### Montage

| Vous voulez | Faites |
|---|---|
| Rogner le début ou la fin | glissez le bord gauche ou droit du passage dans la timeline |
| Supprimer un passage au milieu | « Couper ici » au début et à la fin, cliquez le passage, « Supprimer le passage » (ou touche Suppr) |
| Récupérer ce qui a été coupé | glissez le bord du passage voisin vers l'extérieur |
| Ajouter un autre clip | « Ajouter un clip… » ; il se place à la fin |
| Changer l'ordre | faites glisser le passage par sa poignée, à gauche de son nom ; ou cliquez-le, puis « Déplacer à gauche » ou « Déplacer à droite » |
| Couper le son sur un passage | tête de lecture au début, « Couper le son : début » (ou M) ; tête à la fin, « Couper le son : fin » |

Chaque modification est enregistrée aussitôt dans le fichier projet ; Ctrl+Z l'annule. Si vous
rallongez un passage après une analyse, seule la partie ajoutée sera analysée.

Si vous assemblez des vidéos de taille ou de fréquence d'images différentes, un bandeau vous
demande comment les assembler : sur le format de la première, ou sur la plus grande taille et
la plus haute fréquence. Rien n'est choisi à votre place.

### Vérification

**Il n'y a rien à valider.** Tout ce que Flouto a détecté est flouté : un flou douteux qui reste
en place ne fait courir aucun risque, il est au pire inutile. L'onglet « Vérification »
propose, par ordre d'importance :

| Entrée | À quoi elle sert |
|---|---|
| **Relecture** (bouton orange) | la seule étape qui protège vraiment : elle seule montre ce que le logiciel n'a jamais détecté |
| Signalements à traiter | les endroits que vous avez signalés pendant la relecture |
| Alertes | les endroits où quelque chose peut rester visible (objet suivi perdu, passage abîmé, personne ou véhicule proche sans flou) |
| Flous gênants | facultatif : retirer d'un coup les flous inutiles qui se voient |
| Non floutés à regarder | facultatif : ce que le logiciel a vu mais n'a pas flouté, faute de certitude |

**Relecture.** « Commencer la relecture » lit tout le montage, flou affiché, à 2×. Un clic sur un
flou en trop le retire ; la touche S (ou « Signaler ici ») pose un repère sans arrêter la
lecture. Pendant la relecture, le montage est verrouillé pour éviter une coupe par erreur. À la
fin, chaque signalement tourne en boucle : « Il manque un flou », tracez un rectangle, puis
« Suivre ce que j'ai entouré » ou « Flou fixe » ; « C'est réglé » retire le signalement. La
relecture n'est comptée comme faite que si toute la vidéo a vraiment été lue ; si vous changez
ensuite le montage ou retirez des flous, elle peut être marquée « à refaire ».

**Non floutés à regarder** montre ce que Flouto a vu sans le flouter : objets trop peu sûrs, ou
que la contre-vérification n'a pas retrouvés. Si un vrai visage s'y trouve, cochez-le puis
« Flouter quand même ».

**Ne jamais flouter un endroit.** Si Flouto prend toujours le même morceau de votre moto pour un
visage : onglet « Flous », « Ne jamais flouter ici… », tracez un rectangle. **Attention** : un
vrai visage ou une vraie plaque qui se tiendrait dans cette zone ne serait pas flouté.

### Les flous à la main

L'onglet « Flous » liste les flous présents sur l'image affichée. Cliquez un flou dans la liste
ou dans l'image pour le sélectionner.

| Vous voulez | Faites |
|---|---|
| Ajouter un flou qui suit un objet | « Ajouter un flou », tracez un rectangle, « Suivre ce que j'ai entouré » |
| Ajouter un flou fixe | « Ajouter un flou », tracez un rectangle, « Flou fixe ». Placez la tête où il doit commencer puis « Début = cette image », idem pour la fin |
| Retirer un faux flou (reflet, panneau) | sélectionnez le flou, « Ne pas flouter ». « Rétablir le flou » annule |
| Faire durer un flou plus longtemps | sélectionnez le flou, boutons + de « Avant » ou « Après » |

### Compteur, téléphone et autres objets

Flouto ne détecte seul que les visages et les plaques. Tout autre objet se désigne à la main :
onglet « Flous », « Suivre un objet… », tracez un rectangle autour de l'objet, donnez-lui un nom,
puis choisissez « Suivre l'objet » (il bouge dans l'image) ou « Flou fixe » (caméra fixée à la
moto). À chaque changement de plan, ou quand l'objet est perdu, le suivi s'arrête et la
vérification le signale : remontrez l'objet avec « Montrer « compteur » ici ».

« Contour précis », sur un objet suivi, fait épouser au flou la silhouette exacte de l'objet.
Au premier usage, un modèle de 155 Mo est téléchargé, et le calcul prend du temps. Un contour
serré protège moins qu'un rectangle large : vérifiez le résultat.

### Réglages

Onglet « Réglages ». La partie « Flou » s'applique sans rien réanalyser. La partie
« Détection » refait toute l'analyse ; le plus simple est d'y choisir un préréglage (« Normal »,
« Conditions difficiles », « Rapide »).

| Réglage | Au départ | Effet |
|---|---|---|
| Marge autour des flous | 20 % | le flou dépasse de l'objet de chaque côté. Augmentez si un bord de plaque dépasse |
| Garder le flou avant et après | 0,3 s | durée de flou ajoutée avant l'apparition et après la disparition d'un objet |
| Type de flou | mosaïque | mosaïque lissée, ou aplat de couleur (le plus sûr) |
| Contre-vérifier les flous douteux | coché | un objet douteux est remontré au détecteur en plus grand ; s'il n'est pas retrouvé, il n'est pas flouté et reste dans « Non floutés à regarder ». Décochez si un vrai visage manque |
| Rechercher l'objet tout seul après une coupure | décoché | coché, Flouto cherche seul un objet suivi après un changement de plan, au risque de se tromper d'objet |
| Score minimal des visages, des plaques | 0,40 et 0,25 | plus haut : moins de faux flous, mais un vrai visage peu net peut être manqué. S'applique tout de suite |
| Images sûres exigées | 3 | une détection doit atteindre le score minimal sur ce nombre d'images (ou une seule fois avec un score très net) |

## 5. Lecture et réglages de lecture

| Action | Souris | Clavier |
|---|---|---|
| Lecture / pause | bouton de lecture | Espace |
| Image précédente / suivante | | ← et → |
| Reculer / avancer d'une seconde | | Maj + ← et Maj + → |
| Aller au début / à la fin du montage | | Début et Fin |
| Voir le flou / voir les contours | | V |
| Annuler / rétablir | flèches en haut | Ctrl+Z / Ctrl+Y (Cmd+Z / Maj+Cmd+Z sur Mac) |
| Zoomer sur la vidéo | molette sur la vidéo | + et −, 0 pour revenir |
| Fermer une fenêtre, annuler un tracé | croix de la fenêtre | Échap |
| Voir tous les raccourcis | bouton « ? » | ? |

Ces touches marchent tant que le curseur n'est pas dans un champ de saisie ; l'image de la
vidéo se rejoint aussi avec la touche Tab. Dans la fenêtre de choix des fichiers, les flèches
parcourent la liste, Entrée ouvre le dossier ou choisit le fichier, Retour arrière remonte
d'un dossier.

Les **réglages de lecture** (roue dentée en bas à droite de la vidéo en mode simple, barre
« Lecture » sous la vidéo en mode avancé) changent seulement ce que vous voyez, jamais la vidéo
enregistrée :

- **Qualité de l'image.** « Rapide » : aperçu allégé, fluide sur tous les ordinateurs (l'image
  peut paraître moins nette). « Nette » : plus de détails ; cet aperçu se prépare une fois par
  vidéo. « Image exacte » : à l'arrêt, l'image en pleine qualité, telle qu'elle sera enregistrée.
  **La vidéo enregistrée garde toujours la qualité d'origine.**
- **Affichage.** « Flou » montre le flou tel qu'il sera ; « Contours » entoure chaque flou en
  laissant l'image nette dessous ; « Rien » masque flous et contours.
- **Son.** Couper le son ou régler le volume de l'écoute.

Ces choix sont gardés d'un lancement à l'autre et valent pour les deux modes.

## 6. L'aide et « À propos »

Le bouton rond marqué « i », en haut de la fenêtre (dans les deux modes), ouvre l'aide :

- **Signaler un problème.** « Copier le diagnostic » copie un texte qui décrit Flouto et votre
  ordinateur (versions, accélération, modèles présents, fin du journal). Il ne contient rien de
  vos vidéos, et votre nom d'utilisateur y est remplacé par « ~ ». Collez-le dans votre message.
  « Ouvrir le dossier du journal » montre où Flouto note ce qu'il fait.
- **Utilisation hors ligne.** Voir la partie 8.
- **À propos.** Le numéro de version, la licence de Flouto (AGPL-3.0), l'adresse de son code
  source et les licences des logiciels qu'il contient. Ces textes sont dans l'application :
  ils se lisent aussi sans Internet.

## 7. Où sont rangées vos données

**À côté de chaque vidéo** que vous ouvrez (votre vidéo, elle, n'est jamais modifiée) :

| Fichier | Contenu | Peut-on l'effacer ? |
|---|---|---|
| `nom.flouto.json` | le projet : montage, analyse, toutes vos corrections | oui, mais vos corrections sont perdues |
| `nom.flouto.json.bak` | copie de secours du projet, utilisée s'il devient illisible | oui |
| `nom.flouto.proxies` (dossier) | les aperçus pour la lecture | oui : ils se refabriquent (« Libérer de la place » le fait pour vous) |
| `nom_floute.mp4` | la vidéo floutée que vous avez enregistrée | c'est votre résultat |
| `nom_floute_flouto.txt` | le compte rendu de cet enregistrement | oui |

Si le dossier de la vidéo est protégé en écriture (carte mémoire verrouillée, partage réseau),
le projet et ses aperçus sont rangés dans le dossier de Flouto, sous `projets`.

**Dans le dossier de Flouto**, `.flouto` dans votre dossier personnel
(`C:\Users\<vous>\.flouto` sous Windows, `/Users/<vous>/.flouto` sur Mac ; c'est un dossier
caché) :

| Dans `.flouto` | Contenu |
|---|---|
| `models` | les modèles de détection téléchargés (de 100 Mo à environ 400 Mo) |
| `journal` | le journal de l'application et du moteur, utile pour signaler un problème |
| `projets` | les projets des vidéos rangées dans un dossier protégé en écriture |
| `recents.json`, `profil.json`, `preferences.json` | vos projets récents, vos réglages habituels, vos choix d'affichage |
| `mise-a-jour-ignoree.txt` | la version que vous avez choisi d'ignorer |

L'application garde aussi les données de sa fenêtre dans un dossier du système nommé
`be.motoblur.app` (sous Windows dans `%LOCALAPPDATA%`, sur Mac dans `~/Library/WebKit` et
`~/Library/Caches`) : à vérifier sur votre machine.

## 8. Sans Internet

Une fois les modèles téléchargés, Flouto fonctionne entièrement sans Internet. Pour tout
télécharger d'un coup avant de partir (en voyage, sur un ordinateur souvent hors ligne) : aide,
partie « Utilisation hors ligne », « Préparer l'utilisation hors ligne ». La place nécessaire
est annoncée avant ; quand tout est prêt, l'aide le dit.

Sans cette préparation, il manque à Flouto, hors ligne, les modèles des fonctions jamais
utilisées (contour précis, modèles « Rapide » ou « Conditions difficiles »…) : il le dit au
moment où il en a besoin.

## 9. Mises à jour

Au démarrage, Flouto demande à sa page des versions s'il en existe une plus récente. C'est la
seule chose qu'il envoie sur Internet en dehors du téléchargement des modèles, et rien de vos
vidéos n'y figure. Si une version plus récente existe, il propose « Télécharger », « Ignorer
cette version » ou « Plus tard » ; rien n'est téléchargé sans votre accord. Vous pouvez
continuer à travailler pendant le téléchargement. Le paquet est vérifié par sa signature, puis
Flouto attend la fin d'un traitement en cours et vous demande l'accord avant de redémarrer pour
l'installer. Vos projets sont conservés.

Une nouvelle version n'est proposée qu'après avoir été essayée sur un PC Windows et sur un
Mac : entre-temps, elle n'apparaît que comme « pré-version » sur la page des versions, et
Flouto ne la propose pas.

Pour ne jamais vérifier les mises à jour, lancez Flouto avec la variable d'environnement
`FLOUTO_NO_UPDATE=1`.

## 10. Désinstaller

<!-- À RELIRE : désinstallation non essayée sur une vraie machine ; vérifier le chemin des
réglages Windows, la case de l'assistant de désinstallation et les dossiers du système. -->
**Windows.** Paramètres, Applications, Applications installées : Flouto, « Désinstaller ».
L'assistant de désinstallation peut proposer de supprimer aussi les données de l'application
(dossier de la fenêtre) : à vérifier sur votre machine.

**Mac.** Quittez Flouto, puis faites glisser Flouto du dossier Applications vers la Corbeille.

Dans les deux cas, **ce que Flouto a écrit ailleurs reste en place**, pour ne rien effacer
sans vous. Pour tout retirer :

1. Le dossier `.flouto` de votre dossier personnel (modèles, journal, projets rangés à part,
   réglages). Sous Windows, tapez `%USERPROFILE%\.flouto` dans la barre d'adresse de
   l'Explorateur. Sur Mac, dans le Finder : menu Aller, « Aller au dossier… », tapez
   `~/.flouto`.
2. Les données de la fenêtre : `%LOCALAPPDATA%\be.motoblur.app` sous Windows ;
   `~/Library/WebKit/be.motoblur.app` et `~/Library/Caches/be.motoblur.app` sur Mac (à
   vérifier sur votre machine).
3. À côté de vos vidéos : les fichiers `.flouto.json`, `.flouto.json.bak` et les dossiers
   `.flouto.proxies` (voir la partie 7). Les dossiers d'aperçus sont les plus gros ; « Libérer
   de la place » les supprime avant la désinstallation. Gardez les vidéos floutées et leurs
   comptes rendus.

## 11. En cas de problème

### « Flouto ne répond plus »

Ce message apparaît quand la fenêtre n'arrive plus à joindre le moteur, la partie qui fait les
calculs. **Vos corrections sont enregistrées au fur et à mesure : elles ne sont pas perdues.**

1. Cliquez « Réessayer maintenant ». Le moteur était peut-être seulement très occupé.
2. Si l'application affiche que le moteur s'est arrêté, cliquez « Relancer le moteur ».
3. Sinon, fermez Flouto et rouvrez-le, puis rouvrez votre vidéo : vous reprenez où vous en
   étiez. Un traitement en cours (analyse, enregistrement) a pu être interrompu : relancez-le ;
   une analyse reprend là où elle s'était arrêtée.
4. Si cela recommence, ouvrez l'aide, « Copier le diagnostic », et envoyez-le avec votre
   description (voir [SECURITY.md](SECURITY.md) pour savoir où écrire).

### Flouto ne démarre pas

- Le message « Le démarrage du moteur prend plus de temps que d'habitude » est fréquent au
  premier lancement, pendant que le système ou l'antivirus examine les fichiers : patientez.
- « Le moteur de Flouto est introuvable » ou « n'a pas pu être lancé » : l'antivirus l'a
  probablement mis en quarantaine ou bloqué. Rétablissez-le dans l'antivirus, ou réinstallez
  Flouto.
- La fenêtre d'attente propose « Réessayer » et « Ouvrir le dossier du journal » : le journal
  dit ce qui s'est passé.

### Autres situations

| Ce que vous voyez | Que faire |
|---|---|
| « Projet illisible » à l'ouverture d'une vidéo | choisissez de reprendre la copie de secours (vos corrections jusqu'au dernier enregistrement réussi), ou de repartir de zéro ; l'ancien fichier n'est jamais effacé, il est mis de côté |
| « Projet d'une version plus récente » | mettez Flouto à jour, puis rouvrez la vidéo : vos corrections sont intactes |
| « La vidéo est introuvable » | « Retrouver la vidéo… » et désignez-la à son nouvel endroit |
| L'analyse est très lente | essayez le préréglage « Rapide » ; l'aide (« Copier le diagnostic ») dit si la carte graphique est utilisée |
| Trop de faux flous | réglages : montez « Score minimal des visages » ou « Images sûres exigées » (au prix d'un risque plus élevé) ; ou retirez-les pendant la relecture |
| Les couleurs de l'aperçu sont ternes (vidéo HDR) | seul l'aperçu est concerné ; la vidéo enregistrée garde les couleurs d'origine |
| Disque plein | Flouto vérifie la place avant d'analyser ou d'enregistrer et le dit ; libérez de la place (« Libérer de la place » supprime les aperçus) |
| « impossible de télécharger le modèle… : pas de connexion à Internet » | vérifiez la connexion et recommencez : le téléchargement reprend là où il s'était arrêté |
| « … la connexion sécurisée avec le site n'a pas pu être vérifiée (certificat refusé) » | vérifiez la date et l'heure de l'ordinateur ; si un antivirus ou le réseau d'une entreprise surveille les connexions, essayez avec une autre connexion (partage de connexion d'un téléphone, par exemple) |
| « impossible d'enregistrer le modèle… » | le disque est plein, ou le dossier des modèles (partie 7) est interdit en écriture : le message dit lequel |
