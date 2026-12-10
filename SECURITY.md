# Sécurité

## Signaler un problème

Si vous pensez avoir trouvé une faille (un moyen de faire sortir une vidéo de l'ordinateur, de
faire exécuter quelque chose à Flouto, de lui faire installer une fausse mise à jour…), ne la
décrivez pas en public. Ouvrez un ticket sur <https://github.com/ALapaque/video-editor/issues>
en disant seulement que vous avez un problème de sécurité à signaler, sans le décrire : vous
recevrez une réponse pour convenir d'un moyen privé de l'expliquer. Indiquez la version de
Flouto (aide de l'application, « À propos »).

<!-- À RELIRE : le signalement privé des failles de GitHub est désactivé sur ce dépôt (vérifié
le 9 décembre 2026). Une fois activé (Settings, Code security, Private vulnerability
reporting), remplacer le paragraphe ci-dessus par : onglet Security du dépôt, « Report a
vulnerability ». -->

Pour un problème qui n'est pas une faille (un flou manqué, une panne), un ticket ordinaire
suffit ; joignez-y le diagnostic (aide de l'application, « Copier le diagnostic » : il ne
contient rien de vos vidéos). Ne joignez jamais une vidéo non floutée à un message public.

Seule la dernière version diffusée reçoit des corrections.

## Ce qui reste sur votre ordinateur

Tout le traitement : ouverture des vidéos, analyse, relecture, enregistrement, contrôle de la
vidéo enregistrée. Aucune image, aucun son, aucun nom de fichier n'est envoyé. Il n'y a ni
compte, ni mesure d'audience, ni rapport de panne automatique.

L'interface et le moteur se parlent par un petit serveur qui n'écoute que l'ordinateur
lui-même (`127.0.0.1`, sur un port choisi au hasard). Il refuse les demandes venues d'un site
web ou d'une autre adresse.

## Ce qui passe par le réseau

1. **Les modèles de détection**, la première fois que chacun sert, depuis des adresses figées
   (Hugging Face et GitHub). La connexion est chiffrée et le certificat du site est toujours
   vérifié : avec les autorités reconnues par votre système, puis, si elles ne suffisent pas,
   avec la liste livrée dans Flouto. L'empreinte du fichier reçu est vérifiée avant usage.
   Liste et adresses : [MODELS.md](MODELS.md). Flouto n'envoie rien à ces serveurs, sinon la
   demande du fichier (comme tout téléchargement, elle leur fait connaître votre adresse IP).
2. **La question des mises à jour**, au démarrage de l'application de bureau : elle lit le
   fichier `latest.json` de la page des versions sur GitHub. Une mise à jour n'est téléchargée
   qu'avec votre accord et n'est installée que si sa signature est valide. Pour couper cette
   question : variable d'environnement `FLOUTO_NO_UPDATE=1`.
3. **La commande `flouto train`** (code source seulement) télécharge l'outil d'entraînement
   Ultralytics et ses dépendances.
4. **L'installeur Windows**, si le composant WebView2 de Microsoft manque (il est présent
   d'origine sur Windows 11 et sur la plupart des Windows 10 à jour), le télécharge chez
   Microsoft : c'est le comportement par défaut des installeurs faits avec Tauri, à vérifier
   sur une machine sans WebView2.

Rien d'autre : aucun appel réseau pendant une analyse ou un enregistrement, en dehors du
téléchargement d'un modèle qui manquerait.
