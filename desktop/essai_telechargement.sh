#!/usr/bin/env bash
# Essai du téléchargement des modèles par le moteur empaqueté, comme sur un ordinateur ordinaire.
#
#   bash desktop/essai_telechargement.sh <moteur> [modèle…]
#
# Défaut de la 0.0.8 sous macOS : sur la machine de fabrication, le Python embarqué retrouve le
# fichier d'autorités de certification du Python qui a servi à le fabriquer ; chez l'utilisateur
# ce fichier n'existe pas, et aucun modèle ne se téléchargeait (« pas de connexion à Internet »),
# alors que tous les essais réussissaient sur la machine de fabrication.
#
# On cache donc ce fichier (SSL_CERT_FILE et SSL_CERT_DIR vers rien), puis on télécharge les
# modèles dans un dossier neuf, une fois avec chacune des deux listes d'autorités du moteur :
# celles du système (« system ») et celle livrée avec Flouto (« bundled »), choisies par la
# variable FLOUTO_TRUST. Sans nom de modèle : tous les modèles (vérifie aussi que chacun se
# télécharge encore, avec la bonne empreinte).
#
# Code de sortie 0 seulement si les deux listes réussissent. Appelé par les flux
# .github/workflows/tests.yml (deux petits modèles, un par site) et installeurs.yml (tous).
set -u

ENGINE="$1"
shift
WORK="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/null}"
JOURNAL="${FLOUTO_HOME:-$HOME/.flouto}/journal/moteur.log"

export SSL_CERT_FILE="$WORK/aucun-certificat.pem"
export SSL_CERT_DIR="$WORK/aucun-dossier-de-certificats"

VERDICT="réussi"
RESULTS="$WORK/essai_telechargement.txt"
: > "$RESULTS"
for TRUST in system bundled; do
  export FLOUTO_TRUST="$TRUST" FLOUTO_MODELS="$WORK/modeles-autorites-$TRUST"
  rm -rf "$FLOUTO_MODELS"
  OUTPUT="$WORK/essai_telechargement_$TRUST.txt"
  "$ENGINE" models "$@" > "$OUTPUT" 2>&1
  CODE=$?
  # Sans les lignes d'avancement : restent le dossier, chaque modèle reçu, les erreurs.
  grep -vE "^Téléchargement du modèle .* : [0-9]+/[0-9]+ " "$OUTPUT" | tail -30
  if [ "$CODE" -eq 0 ]; then
    echo "Autorités « $TRUST » : réussi" | tee -a "$RESULTS"
  else
    echo "Autorités « $TRUST » : ÉCHEC (code $CODE)" | tee -a "$RESULTS"
    grep -E "^Erreur" "$OUTPUT" | head -5 >> "$RESULTS"
    VERDICT="ÉCHEC"
  fi
done

# Pour information : ce que le journal du moteur a noté sur les autorités (refus, liste inutilisable).
grep -E "autorités" "$JOURNAL" 2>/dev/null | tail -10

{
  echo "### Essai du téléchargement des modèles sur un ordinateur ordinaire (${RUNNER_OS:-$(uname -s)}) : $VERDICT"
  echo
  echo "Sans le fichier d'autorités de certification de la machine de fabrication, comme chez"
  echo "l'utilisateur. Modèles : ${*:-tous}. Bloquant."
  echo
  echo '```'
  cat "$RESULTS"
  echo '```'
} >> "$SUMMARY"

echo "Verdict : $VERDICT"
[ "$VERDICT" = "réussi" ]
