//! Mises à jour.
//!
//! Au démarrage seulement, l'application demande à la page des versions de Flouto s'il en
//! existe une plus récente. Si oui, elle le dit et propose de la télécharger ; rien n'est
//! téléchargé sans accord, et « Ignorer cette version » ne la propose plus (choix rangé dans
//! le dossier de l'application). Le téléchargement se fait pendant que l'on continue à
//! travailler, avec sa progression dans le titre de la fenêtre. Le paquet est vérifié par sa
//! signature ; Flouto attend la fin d'un traitement en cours, puis demande l'accord avant
//! d'arrêter le moteur et d'installer. Si quelque chose échoue, l'application reste ouverte
//! et le moteur repart. Hors ligne ou en cas d'erreur de vérification, rien ne s'affiche.
//! Aucun autre appel réseau : le traitement des vidéos reste entièrement local.
//! `FLOUTO_NO_UPDATE=1` désactive la vérification.

use std::path::PathBuf;
use std::time::Duration;

use tauri::AppHandle;
use tauri::Manager;
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult};
use tauri_plugin_updater::{Update, UpdaterExt};

use crate::journal::{self, env_var};

const TITRE_DIALOGUE: &str = "Mise à jour de Flouto";
const OUI: &str = "Télécharger";
const IGNORER: &str = "Ignorer cette version";
const PLUS_TARD: &str = "Plus tard";

enum Choix {
    Telecharger,
    Ignorer,
    PlusTard,
}

/// Fichier qui retient la version que l'utilisateur a choisi d'ignorer.
fn fichier_ignoree() -> Option<PathBuf> {
    journal::dossier_app().map(|d| d.join("mise-a-jour-ignoree.txt"))
}

fn version_ignoree() -> Option<String> {
    let texte = std::fs::read_to_string(fichier_ignoree()?).ok()?;
    Some(texte.trim().to_string()).filter(|v| !v.is_empty())
}

fn titre(handle: &AppHandle, texte: Option<&str>) {
    if let Some(fenetre) = handle.get_webview_window("main") {
        let titre = match texte {
            Some(texte) => format!("{} — {texte}", crate::TITRE),
            None => crate::TITRE.to_string(),
        };
        let _ = fenetre.set_title(&titre);
    }
}

fn informer(handle: &AppHandle, texte: &str, kind: MessageDialogKind) {
    handle.dialog().message(texte).title(TITRE_DIALOGUE).kind(kind).blocking_show();
}

/// Lance la vérification hors du fil principal.
pub fn verifier(handle: AppHandle) {
    if env_var("NO_UPDATE").is_some() {
        return;
    }
    std::thread::spawn(move || {
        let Ok(updater) = handle.updater() else { return };
        let update = match tauri::async_runtime::block_on(updater.check()) {
            Ok(Some(update)) => update,
            Ok(None) => return,
            Err(e) => return journal::ecrire(format!("Vérification des mises à jour impossible : {e}")),
        };
        journal::ecrire(format!("Mise à jour disponible : {} (installée : {}).", update.version, update.current_version));
        if version_ignoree().as_deref() == Some(update.version.as_str()) {
            journal::ecrire("Cette version a été ignorée par l'utilisateur.");
            return;
        }
        match demander(&handle, &update) {
            Choix::Telecharger => installer(&handle, &update),
            Choix::Ignorer => {
                if let Some(fichier) = fichier_ignoree() {
                    let _ = std::fs::write(fichier, format!("{}\n", update.version));
                }
                journal::ecrire(format!("Version {} ignorée.", update.version));
            }
            Choix::PlusTard => {}
        }
    });
}

fn demander(handle: &AppHandle, update: &Update) -> Choix {
    let reponse = handle
        .dialog()
        .message(format!(
            "La version {} de Flouto est disponible (vous avez la {}).\n\n\
             La télécharger maintenant ? Vous pourrez continuer à travailler pendant le \
             téléchargement ; Flouto vous demandera votre accord avant de redémarrer pour l'installer.",
            update.version, update.current_version
        ))
        .title(TITRE_DIALOGUE)
        .buttons(MessageDialogButtons::YesNoCancelCustom(OUI.into(), IGNORER.into(), PLUS_TARD.into()))
        .blocking_show_with_result();
    match reponse {
        MessageDialogResult::Yes => Choix::Telecharger,
        MessageDialogResult::No => Choix::Ignorer,
        MessageDialogResult::Custom(texte) if texte == OUI => Choix::Telecharger,
        MessageDialogResult::Custom(texte) if texte == IGNORER => Choix::Ignorer,
        _ => Choix::PlusTard,
    }
}

fn installer(handle: &AppHandle, update: &Update) {
    // 1. Téléchargement, moteur en marche, progression dans le titre de la fenêtre.
    journal::ecrire(format!("Téléchargement de la version {}.", update.version));
    let mut recu: u64 = 0;
    let mut affiche = None;
    let telechargement = update.download(
        |morceau, total| {
            recu += morceau as u64;
            let texte = match total {
                Some(total) if total > 0 => format!("téléchargement de la mise à jour : {} %", recu * 100 / total),
                _ => format!("téléchargement de la mise à jour : {} Mo", recu / 1_000_000),
            };
            if affiche.as_ref() != Some(&texte) {
                titre(handle, Some(&texte));
                affiche = Some(texte);
            }
        },
        || {},
    );
    let octets = match tauri::async_runtime::block_on(telechargement) {
        Ok(octets) => octets,
        Err(e) => {
            titre(handle, None);
            journal::ecrire(format!("Échec du téléchargement de la mise à jour : {e}"));
            return informer(
                handle,
                "Le téléchargement de la mise à jour n'a pas abouti (connexion interrompue ?).\n\n\
                 Flouto continue avec la version actuelle ; la mise à jour sera proposée au prochain lancement.",
                MessageDialogKind::Warning,
            );
        }
    };
    // 2. Signature vérifiée avant de toucher au moteur.
    if let Err(e) = update.verify(&octets) {
        titre(handle, None);
        journal::ecrire(format!("Mise à jour refusée, signature invalide : {e}"));
        return informer(
            handle,
            "La mise à jour téléchargée n'a pas pu être vérifiée : elle n'a pas été installée.\n\n\
             Flouto continue avec la version actuelle.",
            MessageDialogKind::Warning,
        );
    }
    // 3. Jamais pendant un traitement : on attend qu'il finisse, puis on demande.
    loop {
        if crate::travail_en_cours(handle).is_some() {
            titre(handle, Some("mise à jour prête, proposée à la fin du traitement en cours"));
            std::thread::sleep(Duration::from_secs(3));
            continue;
        }
        titre(handle, Some("mise à jour prête"));
        let accord = handle
            .dialog()
            .message(format!(
                "La version {} est téléchargée et vérifiée.\n\n\
                 L'installer maintenant ? Flouto va se fermer puis redémarrer ; vos projets \
                 enregistrés sont conservés.",
                update.version
            ))
            .title(TITRE_DIALOGUE)
            .buttons(MessageDialogButtons::OkCancelCustom("Installer et redémarrer".into(), PLUS_TARD.into()))
            .blocking_show();
        if !accord {
            titre(handle, None);
            journal::ecrire("Installation de la mise à jour remise à plus tard.");
            return;
        }
        // Un traitement a pu démarrer pendant la question : on attend de nouveau.
        if crate::travail_en_cours(handle).is_none() {
            break;
        }
    }
    // 4. Installation : seulement maintenant, le moteur est arrêté (l'installeur remplace ses fichiers).
    journal::ecrire(format!("Installation de la version {}.", update.version));
    crate::arreter_moteur(handle, Some("Installation de la mise à jour…"));
    match update.install(&octets) {
        // Sous Windows, l'installeur a pris le relais et l'application s'est déjà fermée.
        Ok(()) => {
            journal::ecrire("Mise à jour installée : redémarrage.");
            crate::QUITTER.store(true, std::sync::atomic::Ordering::SeqCst);
            handle.restart();
        }
        Err(e) => {
            titre(handle, None);
            journal::ecrire(format!("Échec de l'installation de la mise à jour : {e}"));
            crate::lancer_moteur(handle, "Redémarrage du moteur…");
            informer(
                handle,
                "La mise à jour n'a pas pu être installée.\n\n\
                 Flouto continue avec la version actuelle : le moteur redémarre. Vous pouvez aussi \
                 télécharger la nouvelle version sur la page des versions.",
                MessageDialogKind::Error,
            );
        }
    }
}
