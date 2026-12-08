//! Coque de bureau de Flouto.
//!
//! Elle ne contient aucune logique métier : elle démarre le moteur (le même programme que
//! `flouto ui`, embarqué dans l'application), attend qu'il annonce l'adresse locale de son
//! interface, puis l'affiche dans la fenêtre. Elle surveille le moteur (arrêt inattendu,
//! traitement terminé), demande confirmation avant de quitter pendant un traitement et
//! arrête le moteur à la fermeture.
//!
//! La page n'a aucun droit sur l'application (voir `capabilities/`) : tout ce qui suit est
//! décidé ici, en Rust. La page d'attente ne fait que naviguer vers `?reessayer` ou
//! `?journal`, navigations interceptées ci-dessous.

mod journal;
mod mise_a_jour;
mod sante;

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, DragDropEvent, Manager, RunEvent, Url, UserAttentionType, WebviewWindow, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

use journal::env_var;

/// Ligne imprimée par le moteur quand son serveur local est prêt (voir `server.py`).
const READY_PREFIX: &str = "FLOUTO_UI ";
/// Au-delà, la page d'attente explique que le démarrage est plus long que d'habitude.
const ATTENTE_LONGUE: Duration = Duration::from_secs(25);
/// Au-delà, le démarrage est abandonné et « Réessayer » est proposé.
const ATTENTE_MAX: Duration = Duration::from_secs(120);
/// Un traitement plus long que cela, fini pendant que la fenêtre est en arrière-plan, la signale.
const TRAITEMENT_LONG: Duration = Duration::from_secs(20);
const FENETRE: &str = "main";
pub(crate) const TITRE: &str = "Flouto";

const MESSAGE_DEMARRAGE: &str = "Démarrage du moteur…";
const MESSAGE_LONG: &str = "Le démarrage du moteur prend plus de temps que d'habitude.\n\
     C'est fréquent au premier lancement, pendant que le système ou l'antivirus examine ses \
     fichiers. Merci de patienter…";
const MESSAGE_DELAI: &str = "Le moteur de Flouto ne s'est pas lancé dans le délai prévu (2 minutes).\n\
     Fermer d'autres programmes ou redémarrer l'ordinateur peut aider.";
const MESSAGE_ABSENT: &str = "Le moteur de Flouto est introuvable dans le dossier de l'application.\n\
     Votre antivirus l'a peut-être mis en quarantaine : rétablissez-le, ou réinstallez Flouto.";
const MESSAGE_LANCEMENT: &str = "Le moteur de Flouto n'a pas pu être lancé.\n\
     Votre antivirus l'a peut-être bloqué : autorisez Flouto, ou réinstallez-le.";
const MESSAGE_ARRET_DEMARRAGE: &str = "Le moteur de Flouto s'est arrêté pendant son démarrage.";
const MESSAGE_ARRET: &str = "Le moteur de Flouto s'est arrêté de façon inattendue.\n\
     Vos projets enregistrés sont conservés ; un traitement en cours a pu être interrompu.";
const BOUTON_REESSAYER: &str = "Réessayer";
const BOUTON_RELANCER: &str = "Relancer le moteur";

/// Où en est le moteur.
#[derive(Clone)]
enum Phase {
    /// Il démarre (ou va être remplacé) ; texte montré sur la page d'attente.
    Demarrage(String),
    /// Il est prêt : adresse de son interface.
    Pret(Url),
    /// Il ne tourne pas : texte de l'erreur et libellé du bouton qui le relance.
    Echec(String, &'static str),
}

struct Etat {
    enfant: Option<Child>,
    /// Change à chaque lancement et à chaque arrêt voulu : un fil qui surveille un ancien
    /// moteur le voit et ne touche plus à rien.
    generation: u64,
    phase: Phase,
    /// Un lancement est en cours (évite deux moteurs sur un double clic « Réessayer »).
    demarrage: bool,
    /// Adresse de la page d'attente, relevée à son premier chargement.
    attente: Option<Url>,
}

struct Moteur(Mutex<Etat>);

/// L'utilisateur a choisi de quitter : la fermeture ne redemande plus rien.
pub(crate) static QUITTER: AtomicBool = AtomicBool::new(false);
/// Une question « Quitter ? » est déjà affichée.
static QUESTION_FERMETURE: AtomicBool = AtomicBool::new(false);

fn etat(handle: &AppHandle) -> MutexGuard<'_, Etat> {
    handle.state::<Moteur>().inner().0.lock().unwrap_or_else(|e| e.into_inner())
}

// ---------------------------------------------------------------------------------------
// Lancement et arrêt du moteur
// ---------------------------------------------------------------------------------------

/// Repli de développement : `uv run flouto` depuis le dépôt. Absent d'une version publiée,
/// où il ne mènerait qu'à une erreur incompréhensible.
#[cfg(debug_assertions)]
fn repli_developpement() -> Option<Command> {
    let mut command = Command::new("uv");
    command.args(["run", "--project", concat!(env!("CARGO_MANIFEST_DIR"), "/../.."), "flouto"]);
    Some(command)
}

#[cfg(not(debug_assertions))]
fn repli_developpement() -> Option<Command> {
    None
}

/// Commande de lancement du moteur.
///
/// 1. Version installée : l'exécutable embarqué dans les ressources de l'application.
/// 2. `FLOUTO_ENGINE` s'il est défini.
/// 3. Développement seulement : `uv run flouto` depuis le dépôt.
fn engine_command(handle: &AppHandle) -> Result<Command, &'static str> {
    let name = if cfg!(windows) { "flouto-engine.exe" } else { "flouto-engine" };
    if let Ok(resources) = handle.path().resource_dir() {
        let bundled: PathBuf = resources.join("engine").join(name);
        if bundled.exists() {
            return Ok(Command::new(bundled));
        }
        journal::ecrire(format!("Moteur absent : {}", bundled.display()));
    }
    if let Some(custom) = env_var("ENGINE") {
        return Ok(Command::new(custom));
    }
    repli_developpement().ok_or(MESSAGE_ABSENT)
}

/// Démarre (ou redémarre) le moteur hors du fil principal ; `message` s'affiche sur la page
/// d'attente. Ne fait rien si un démarrage est déjà en cours.
pub(crate) fn lancer_moteur(handle: &AppHandle, message: &str) {
    let (generation, ancien) = {
        let mut etat = etat(handle);
        if etat.demarrage {
            return;
        }
        etat.demarrage = true;
        etat.generation += 1;
        etat.phase = Phase::Demarrage(message.to_string());
        (etat.generation, etat.enfant.take())
    };
    arreter_processus(ancien);
    actualiser_fenetre(handle);
    let handle = handle.clone();
    std::thread::spawn(move || {
        demarrer(&handle, generation);
        etat(&handle).demarrage = false;
        actualiser_fenetre(&handle);
    });
}

/// Relance le moteur depuis la page d'attente, seulement s'il est arrêté ; sinon la page
/// reprend simplement l'état actuel.
fn relancer_si_arrete(handle: &AppHandle) {
    let arrete = matches!(etat(handle).phase, Phase::Echec(..));
    if arrete {
        journal::ecrire("Relance du moteur demandée.");
        lancer_moteur(handle, MESSAGE_DEMARRAGE);
    } else {
        actualiser_fenetre(handle);
    }
}

/// Arrête le moteur volontairement (fermeture, installation d'une mise à jour). `message`,
/// s'il est donné, s'affiche sur la page d'attente.
pub(crate) fn arreter_moteur(handle: &AppHandle, message: Option<&str>) {
    let enfant = {
        let mut etat = etat(handle);
        etat.generation += 1;
        if let Some(message) = message {
            etat.phase = Phase::Demarrage(message.to_string());
        }
        etat.enfant.take()
    };
    if enfant.is_some() {
        journal::ecrire("Arrêt du moteur.");
    }
    arreter_processus(enfant);
    if message.is_some() {
        actualiser_fenetre(handle);
    }
}

fn arreter_processus(enfant: Option<Child>) {
    if let Some(mut enfant) = enfant {
        let _ = enfant.kill();
        let _ = enfant.wait();
    }
}

/// Passe en échec si `generation` est toujours le lancement en cours.
fn echouer(handle: &AppHandle, generation: u64, message: &str, detail: &str) {
    journal::ecrire(detail);
    let mut etat = etat(handle);
    if etat.generation == generation {
        etat.phase = Phase::Echec(message.to_string(), BOUTON_REESSAYER);
    }
}

/// Lance le moteur et attend qu'il soit prêt, au plus `ATTENTE_MAX`.
fn demarrer(handle: &AppHandle, generation: u64) {
    let mut command = match engine_command(handle) {
        Ok(command) => command,
        Err(message) => return echouer(handle, generation, message, "Moteur introuvable."),
    };
    // Le moteur a toujours une vraie sortie d'erreur : le fichier journal, sinon le néant.
    let sortie = journal::ouvrir_sortie_moteur();
    let erreurs = match sortie.as_ref().and_then(|f| f.try_clone().ok()) {
        Some(fichier) => Stdio::from(fichier),
        None => Stdio::null(),
    };
    command
        .args(["ui", "--no-browser", "--exit-with-parent"])
        .stdin(Stdio::piped()) // le moteur s'arrête quand ce tube se ferme (application quittée)
        .stdout(Stdio::piped())
        .stderr(erreurs);
    if let Ok(home) = handle.path().home_dir() {
        command.current_dir(home);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW : pas de console pour le moteur
    }
    journal::ecrire(format!("Lancement du moteur : {:?}", command.get_program()));
    let mut enfant = match command.spawn() {
        Ok(enfant) => enfant,
        Err(e) => {
            return echouer(handle, generation, MESSAGE_LANCEMENT, &format!("Échec du lancement du moteur : {e}"));
        }
    };
    let stdout = enfant.stdout.take();
    {
        let mut etat = etat(handle);
        if etat.generation != generation {
            drop(etat);
            return arreter_processus(Some(enfant));
        }
        etat.enfant = Some(enfant);
    }
    let (pret, signal) = mpsc::channel();
    let surveillant = handle.clone();
    std::thread::spawn(move || lire_sortie(&surveillant, generation, stdout, sortie, pret));

    let debut = Instant::now();
    let mut prevenu = false;
    loop {
        match signal.recv_timeout(Duration::from_secs(1)) {
            // Prêt, ou arrêté avant de l'être : `lire_sortie` a déjà mis l'état à jour.
            Ok(()) | Err(RecvTimeoutError::Disconnected) => return,
            Err(RecvTimeoutError::Timeout) => {}
        }
        let ecoule = debut.elapsed();
        if ecoule >= ATTENTE_MAX {
            let enfant = {
                let mut etat = etat(handle);
                if etat.generation != generation || !matches!(etat.phase, Phase::Demarrage(_)) {
                    return;
                }
                etat.phase = Phase::Echec(MESSAGE_DELAI.to_string(), BOUTON_REESSAYER);
                etat.enfant.take()
            };
            journal::ecrire("Le moteur n'a pas annoncé son adresse dans le délai : arrêt.");
            return arreter_processus(enfant);
        }
        if !prevenu && ecoule >= ATTENTE_LONGUE {
            prevenu = true;
            journal::ecrire("Démarrage du moteur plus long que d'habitude.");
            {
                let mut etat = etat(handle);
                if etat.generation == generation && matches!(etat.phase, Phase::Demarrage(_)) {
                    etat.phase = Phase::Demarrage(MESSAGE_LONG.to_string());
                }
            }
            actualiser_fenetre(handle);
        }
    }
}

/// Lit la sortie standard du moteur jusqu'à sa fin : repère l'adresse annoncée, en garde une
/// copie dans le journal (le moteur ne se bloque jamais sur un tube plein), puis signale
/// l'arrêt du moteur.
fn lire_sortie(
    handle: &AppHandle,
    generation: u64,
    stdout: Option<ChildStdout>,
    mut copie: Option<std::fs::File>,
    pret: Sender<()>,
) {
    let mut pret = Some(pret);
    if let Some(stdout) = stdout {
        let mut lecteur = BufReader::new(stdout);
        let mut ligne = Vec::new();
        // Octets et non texte : une ligne mal encodée ne doit pas passer pour un arrêt.
        while matches!(lecteur.read_until(b'\n', &mut ligne), Ok(n) if n > 0) {
            if let Some(fichier) = copie.as_mut() {
                let _ = fichier.write_all(&ligne);
            }
            if pret.is_some() {
                let texte = String::from_utf8_lossy(&ligne);
                if let Some(Ok(adresse)) = texte.trim().strip_prefix(READY_PREFIX).map(Url::parse) {
                    {
                        let mut etat = etat(handle);
                        if etat.generation == generation && matches!(etat.phase, Phase::Demarrage(_)) {
                            etat.phase = Phase::Pret(adresse.clone());
                        }
                    }
                    journal::ecrire(format!("Moteur prêt : {adresse}"));
                    actualiser_fenetre(handle);
                    if let Some(signal) = pret.take() {
                        let _ = signal.send(());
                    }
                }
            }
            ligne.clear();
        }
    }
    drop(pret);
    moteur_arrete(handle, generation);
}

/// Le moteur a fermé sa sortie : s'il n'a pas été arrêté volontairement, c'est une panne.
fn moteur_arrete(handle: &AppHandle, generation: u64) {
    let (enfant, pendant_usage) = {
        let mut etat = etat(handle);
        if etat.generation != generation {
            return; // arrêt voulu, ou moteur déjà remplacé
        }
        let pendant_usage = match etat.phase {
            Phase::Pret(_) => true,
            Phase::Demarrage(_) => false,
            Phase::Echec(..) => return,
        };
        etat.phase = if pendant_usage {
            Phase::Echec(MESSAGE_ARRET.to_string(), BOUTON_RELANCER)
        } else {
            Phase::Echec(MESSAGE_ARRET_DEMARRAGE.to_string(), BOUTON_REESSAYER)
        };
        (etat.enfant.take(), pendant_usage)
    };
    let code = enfant.map(code_de_fin).unwrap_or_else(|| "inconnu".into());
    journal::ecrire(if pendant_usage {
        format!("Arrêt inattendu du moteur (code de fin : {code}).")
    } else {
        format!("Le moteur s'est arrêté avant d'être prêt (code de fin : {code}).")
    });
    actualiser_fenetre(handle);
    if pendant_usage {
        attirer_attention(handle);
    }
}

/// Code de fin d'un moteur qui a fermé sa sortie ; s'il tarde à se terminer, il est arrêté.
fn code_de_fin(mut enfant: Child) -> String {
    for _ in 0..20 {
        if let Ok(Some(statut)) = enfant.try_wait() {
            return statut.to_string();
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    let _ = enfant.kill();
    enfant.wait().map(|s| format!("{s}, arrêté par l'application")).unwrap_or_else(|_| "inconnu".into())
}

// ---------------------------------------------------------------------------------------
// Fenêtre : page d'attente et interface
// ---------------------------------------------------------------------------------------

/// Texte JavaScript sûr pour une chaîne (le JSON est du JavaScript valide).
fn js(texte: &str) -> String {
    serde_json::to_string(texte).unwrap_or_else(|_| "\"\"".into())
}

/// La page d'attente est servie par l'application (`tauri://localhost` sous macOS,
/// `http://tauri.localhost` sous Windows) ; l'interface, par le moteur sur 127.0.0.1.
fn est_page_attente(url: &Url) -> bool {
    url.scheme() == "tauri" || url.host_str() == Some("tauri.localhost")
}

fn meme_origine(a: &Url, b: &Url) -> bool {
    a.scheme() == b.scheme() && a.host_str() == b.host_str() && a.port_or_known_default() == b.port_or_known_default()
}

fn adresse_attente(handle: &AppHandle) -> Option<Url> {
    let relevee = etat(handle).attente.clone();
    relevee.or_else(|| {
        Url::parse(if cfg!(windows) { "http://tauri.localhost/" } else { "tauri://localhost/" }).ok()
    })
}

fn actualiser_fenetre(handle: &AppHandle) {
    let Some(fenetre) = handle.get_webview_window(FENETRE) else { return };
    if let Ok(actuelle) = fenetre.url() {
        accorder_fenetre(handle, &fenetre, &actuelle);
    }
}

/// Met la fenêtre en accord avec l'état du moteur.
///
/// - Moteur prêt : l'interface, en *remplaçant* la page affichée (`location.replace`) pour
///   que « Retour » ne ramène jamais sur la page d'attente. Si la page d'attente est
///   rechargée ou revient malgré tout, elle repart aussitôt vers l'interface.
/// - Sinon : la page d'attente, avec le message et, en cas d'échec, « Réessayer ».
fn accorder_fenetre(handle: &AppHandle, fenetre: &WebviewWindow, actuelle: &Url) {
    let phase = etat(handle).phase.clone();
    let (message, bouton) = match phase {
        Phase::Pret(adresse) => {
            if !meme_origine(actuelle, &adresse) {
                let _ = fenetre.eval(format!("location.replace({})", js(adresse.as_str())));
            }
            return;
        }
        Phase::Demarrage(message) => (message, None),
        Phase::Echec(message, bouton) => (message, Some(bouton)),
    };
    if est_page_attente(actuelle) {
        let journal = match (bouton, journal::dossier_journal()) {
            (Some(_), Some(dossier)) => js(&dossier.display().to_string()),
            _ => "null".into(),
        };
        let bouton = bouton.map(js).unwrap_or_else(|| "null".into());
        let _ = fenetre.eval(format!("window.floutoEtat && window.floutoEtat({}, {bouton}, {journal})", js(&message)));
    } else if let Some(attente) = adresse_attente(handle) {
        // Retour à la page d'attente sans empiler l'interface morte dans l'historique ; si la
        // page affichée n'exécute pas de script (page d'erreur), navigation ordinaire.
        let _ = fenetre.eval(format!("location.replace({})", js(attente.as_str())));
        let fenetre = fenetre.clone();
        let handle = handle.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(1500));
            let pret = matches!(etat(&handle).phase, Phase::Pret(_));
            if !pret && fenetre.url().is_ok_and(|url| !est_page_attente(&url)) {
                let _ = fenetre.navigate(attente);
            }
        });
    }
}

/// Page chargée dans la fenêtre : on note l'adresse de la page d'attente et on remet la
/// fenêtre en accord avec le moteur (page d'attente rechargée, « Retour », etc.).
fn page_chargee(handle: &AppHandle, url: &Url) {
    if est_page_attente(url) {
        let mut attente = url.clone();
        attente.set_query(None);
        attente.set_fragment(None);
        etat(handle).attente = Some(attente);
        // Filet : si la navigation de « Réessayer » n'a pas pu être interceptée, la page
        // rechargée avec `?reessayer` relance quand même le moteur.
        if url.query().unwrap_or("").starts_with("reessayer") {
            return relancer_si_arrete(handle);
        }
    }
    if let Some(fenetre) = handle.get_webview_window(FENETRE) {
        accorder_fenetre(handle, &fenetre, url);
    }
}

/// Boutons de la page d'attente : elle navigue vers `?reessayer` ou `?journal` ; la
/// navigation est annulée et l'action faite ici.
fn navigation(handle: &AppHandle, url: &Url) -> bool {
    if !est_page_attente(url) {
        return true;
    }
    let action = url.query().unwrap_or("");
    let handle = handle.clone();
    if action.starts_with("reessayer") {
        std::thread::spawn(move || relancer_si_arrete(&handle));
        false
    } else if action.starts_with("journal") {
        std::thread::spawn(ouvrir_dossier_journal);
        false
    } else {
        true
    }
}

fn ouvrir_dossier_journal() {
    let Some(dossier) = journal::dossier_journal() else { return };
    let programme = if cfg!(windows) {
        "explorer"
    } else if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    };
    if let Ok(mut enfant) = Command::new(programme).arg(dossier).spawn() {
        let _ = enfant.wait();
    }
}

/// Fait clignoter (Windows) ou rebondir (macOS) l'icône si la fenêtre n'est pas au premier plan.
pub(crate) fn attirer_attention(handle: &AppHandle) {
    let Some(fenetre) = handle.get_webview_window(FENETRE) else { return };
    let devant = fenetre.is_focused().unwrap_or(true) && !fenetre.is_minimized().unwrap_or(false);
    if !devant {
        let _ = fenetre.request_user_attention(Some(UserAttentionType::Critical));
    }
}

/// Fichiers déposés sur la fenêtre : leurs chemins sont remis à l'interface, qui ouvre la vidéo
/// ou le projet (`window.motoBlurDrop`, voir `ui/src/extras.ts`). Une page web seule ne connaît
/// pas le chemin d'un fichier déposé ; la coque, si.
fn drop_script(paths: &[PathBuf]) -> String {
    let list: Vec<String> = paths.iter().map(|p| format!("{:?}", p.to_string_lossy())).collect();
    format!("window.motoBlurDrop && window.motoBlurDrop([{}])", list.join(","))
}

// ---------------------------------------------------------------------------------------
// Traitements en cours : fermeture et fin d'un long traitement
// ---------------------------------------------------------------------------------------

/// Nom du traitement en cours, s'il y en a un. Moteur muet ou ancien : aucun.
pub(crate) fn travail_en_cours(handle: &AppHandle) -> Option<String> {
    let Phase::Pret(adresse) = etat(handle).phase.clone() else { return None };
    match sante::interroger(&adresse) {
        Some(Some(travail)) if travail.en_cours() => Some(travail.nom().to_string()),
        _ => None,
    }
}

/// Croix de la fenêtre : si un traitement tourne, on demande avant de quitter.
fn confirmer_fermeture(handle: &AppHandle) {
    if QUESTION_FERMETURE.swap(true, Ordering::SeqCst) {
        return;
    }
    let quitter = match travail_en_cours(handle) {
        None => true,
        Some(nom) => handle
            .dialog()
            .message(format!(
                "Un traitement est en cours : {nom}.\n\n\
                 Si vous quittez maintenant, il sera interrompu et son résultat perdu."
            ))
            .title("Quitter Flouto ?")
            .kind(MessageDialogKind::Warning)
            .buttons(MessageDialogButtons::OkCancelCustom(
                "Quitter quand même".into(),
                "Continuer le traitement".into(),
            ))
            .blocking_show(),
    };
    QUESTION_FERMETURE.store(false, Ordering::SeqCst);
    if quitter {
        QUITTER.store(true, Ordering::SeqCst);
        journal::ecrire("Fermeture demandée par l'utilisateur.");
        handle.exit(0);
    }
}

/// Surveille les traitements du moteur toutes les deux secondes. Quand un long traitement se
/// termine (fini ou en erreur) alors que la fenêtre est en arrière-plan, on le signale.
fn surveiller_traitements(handle: AppHandle) {
    std::thread::spawn(move || {
        let mut debut: Option<Instant> = None;
        let mut suivi = 0;
        loop {
            std::thread::sleep(Duration::from_secs(2));
            let (generation, phase) = {
                let etat = etat(&handle);
                (etat.generation, etat.phase.clone())
            };
            let Phase::Pret(adresse) = phase else {
                debut = None;
                continue;
            };
            if generation != suivi {
                suivi = generation;
                debut = None;
            }
            let Some(travail) = sante::interroger(&adresse) else { continue };
            match travail {
                Some(travail) if travail.en_cours() => {
                    debut.get_or_insert_with(Instant::now);
                }
                fin => {
                    let Some(depuis) = debut.take() else { continue };
                    let annule = fin.as_ref().is_some_and(|t| t.etat == "cancelled");
                    if !annule && depuis.elapsed() >= TRAITEMENT_LONG {
                        attirer_attention(&handle);
                    }
                }
            }
        }
    });
}

// ---------------------------------------------------------------------------------------
// Application
// ---------------------------------------------------------------------------------------

/// Greffon interne, sans aucune commande accessible à la page : il observe les chargements et
/// les navigations de la fenêtre.
fn greffon_fenetre() -> tauri::plugin::TauriPlugin<tauri::Wry> {
    tauri::plugin::Builder::new("flouto-fenetre")
        .on_page_load(|webview, payload| {
            if webview.label() == FENETRE && payload.event() == PageLoadEvent::Finished {
                let handle = webview.app_handle().clone();
                let url = payload.url().clone();
                // Hors du fil de la vue web : rien ne doit la bloquer ni la rappeler pendant son événement.
                std::thread::spawn(move || page_chargee(&handle, &url));
            }
        })
        .on_navigation(|webview, url| webview.label() != FENETRE || navigation(webview.app_handle(), url))
        .build()
}

pub fn run() {
    let app = tauri::Builder::default()
        // Instance unique : un second lancement ramène la fenêtre existante au premier plan.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            journal::ecrire("Second lancement : la fenêtre existante est ramenée au premier plan.");
            if let Some(fenetre) = app.get_webview_window(FENETRE) {
                let _ = fenetre.unminimize();
                let _ = fenetre.show();
                let _ = fenetre.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(greffon_fenetre())
        .manage(Moteur(Mutex::new(Etat {
            enfant: None,
            generation: 0,
            phase: Phase::Demarrage(MESSAGE_DEMARRAGE.to_string()),
            demarrage: false,
            attente: None,
        })))
        .on_window_event(|window, event| match event {
            WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) => {
                if let Some(webview) = window.app_handle().get_webview_window(window.label()) {
                    let _ = webview.eval(drop_script(paths));
                }
            }
            WindowEvent::CloseRequested { api, .. } if !QUITTER.load(Ordering::SeqCst) => {
                api.prevent_close();
                let handle = window.app_handle().clone();
                std::thread::spawn(move || confirmer_fermeture(&handle));
            }
            _ => {}
        })
        .setup(|app| {
            let handle = app.handle().clone();
            if let Some(dossier) = journal::dossier_application(handle.path().home_dir().ok()) {
                journal::initialiser(dossier);
            }
            journal::ecrire(format!(
                "Démarrage de Flouto {} ({} {}).",
                handle.package_info().version,
                std::env::consts::OS,
                std::env::consts::ARCH
            ));
            surveiller_traitements(handle.clone());
            mise_a_jour::verifier(handle.clone());
            // Démarrage hors du fil principal : la fenêtre d'attente s'affiche tout de suite.
            lancer_moteur(&handle, MESSAGE_DEMARRAGE);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("erreur au démarrage de Flouto");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            arreter_moteur(handle, None);
            journal::ecrire("Arrêt de Flouto.");
        }
    });
}
