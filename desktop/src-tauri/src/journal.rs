//! Journaux de l'application, rangés sur la machine de l'utilisateur et jamais envoyés.
//!
//! Tout est dans `<dossier de l'application>/journal/` :
//! - `application.log` : ce que fait la coque (démarrage, version, lancement et arrêts du
//!   moteur, mises à jour) ;
//! - `moteur-sortie.log` : tout ce que le moteur écrit sur ses sorties (erreurs comprises).
//!   Le moteur n'est jamais lancé sans sortie d'erreur : sous Windows, une application sans
//!   console n'en a pas, et Python échouait dès la première ligne de progression ;
//! - `moteur.log` : journal tenu par le moteur lui-même (même dossier, autre fichier).
//!
//! Au démarrage, un fichier de plus d'environ 1 Mo est renommé en `.1` (un seul ancien gardé).

use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

/// Au-delà, le fichier est mis de côté au lancement suivant.
const TAILLE_MAX: u64 = 1024 * 1024;
pub const APPLICATION: &str = "application.log";
pub const SORTIE_MOTEUR: &str = "moteur-sortie.log";

static DOSSIER: OnceLock<PathBuf> = OnceLock::new();
static ECRITURE: Mutex<()> = Mutex::new(());

/// Variable d'environnement `FLOUTO_<name>`, ou à défaut l'ancienne `MOTO_BLUR_<name>`
/// (une valeur vide compte comme absente, comme dans le moteur).
pub fn env_var(name: &str) -> Option<String> {
    let lire = |var: String| std::env::var(var).ok().filter(|v| !v.is_empty());
    lire(format!("FLOUTO_{name}")).or_else(|| lire(format!("MOTO_BLUR_{name}")))
}

/// Dossier de l'application, choisi exactement comme le moteur (`names.home()`) :
/// `FLOUTO_HOME` (ou `MOTO_BLUR_HOME`), sinon `~/.flouto`. L'ancien `~/.moto-blur` est
/// renommé s'il est seul ; s'il ne peut pas l'être, il reste utilisé. Le faire ici, avant
/// le moteur, évite que la création du dossier des journaux n'empêche ce renommage.
pub fn dossier_application(personnel: Option<PathBuf>) -> Option<PathBuf> {
    if let Some(choisi) = env_var("HOME") {
        return Some(PathBuf::from(choisi));
    }
    let personnel = personnel?;
    let dossier = personnel.join(".flouto");
    let ancien = personnel.join(".moto-blur");
    if !dossier.exists() && ancien.is_dir() && fs::rename(&ancien, &dossier).is_err() {
        return Some(ancien);
    }
    Some(dossier)
}

/// Fixe le dossier de l'application, crée le dossier des journaux et met de côté un
/// `application.log` devenu trop gros.
pub fn initialiser(dossier_app: PathBuf) {
    let _ = DOSSIER.set(dossier_app);
    if let Some(journal) = dossier_journal() {
        let _ = fs::create_dir_all(&journal);
        tourner(&journal.join(APPLICATION));
    }
}

pub fn dossier_app() -> Option<&'static Path> {
    DOSSIER.get().map(PathBuf::as_path)
}

pub fn dossier_journal() -> Option<PathBuf> {
    dossier_app().map(|d| d.join("journal"))
}

/// Ajoute une ligne datée à `application.log`. Une écriture impossible est ignorée :
/// le journal ne doit jamais empêcher l'application de fonctionner.
pub fn ecrire(message: impl AsRef<str>) {
    let Some(journal) = dossier_journal() else { return };
    let _verrou = ECRITURE.lock().unwrap_or_else(|e| e.into_inner());
    let _ = fs::create_dir_all(&journal);
    if let Ok(mut fichier) = OpenOptions::new().create(true).append(true).open(journal.join(APPLICATION)) {
        let _ = writeln!(fichier, "{} {}", horodatage(), message.as_ref());
    }
}

/// Ouvre `moteur-sortie.log` en ajout (après l'avoir mis de côté s'il est trop gros), pour
/// servir de sortie d'erreur au moteur et recevoir la copie de sa sortie standard.
pub fn ouvrir_sortie_moteur() -> Option<File> {
    let journal = dossier_journal()?;
    fs::create_dir_all(&journal).ok()?;
    let chemin = journal.join(SORTIE_MOTEUR);
    tourner(&chemin);
    let mut fichier = OpenOptions::new().create(true).append(true).open(chemin).ok()?;
    let _ = writeln!(fichier, "===== {} lancement du moteur =====", horodatage());
    Some(fichier)
}

/// Met de côté `chemin` en `chemin.1` s'il dépasse la taille maximale (un seul ancien gardé).
pub fn tourner(chemin: &Path) {
    tourner_au_dela(chemin, TAILLE_MAX);
}

fn tourner_au_dela(chemin: &Path, taille_max: u64) {
    let Ok(infos) = fs::metadata(chemin) else { return };
    if infos.len() <= taille_max {
        return;
    }
    let mut ancien = OsString::from(chemin.as_os_str());
    ancien.push(".1");
    let ancien = PathBuf::from(ancien);
    // Sous Windows, renommer vers un fichier existant échoue : on retire d'abord l'ancien.
    let _ = fs::remove_file(&ancien);
    let _ = fs::rename(chemin, &ancien);
}

/// Date et heure (temps universel), par exemple `2026-12-08 14:03:22 UTC`.
pub fn horodatage() -> String {
    let secondes = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    formater(secondes)
}

fn formater(secondes: u64) -> String {
    let jours = (secondes / 86_400) as i64;
    let reste = secondes % 86_400;
    let (annee, mois, jour) = date_civile(jours);
    format!(
        "{annee:04}-{mois:02}-{jour:02} {:02}:{:02}:{:02} UTC",
        reste / 3600,
        reste % 3600 / 60,
        reste % 60
    )
}

/// Jours depuis le 1er janvier 1970 → (année, mois, jour), calendrier grégorien.
fn date_civile(jours: i64) -> (i64, u32, u32) {
    let z = jours + 719_468;
    let ere = z.div_euclid(146_097);
    let jour_ere = z.rem_euclid(146_097);
    let annee_ere = (jour_ere - jour_ere / 1460 + jour_ere / 36_524 - jour_ere / 146_096) / 365;
    let jour_annee = jour_ere - (365 * annee_ere + annee_ere / 4 - annee_ere / 100);
    let m = (5 * jour_annee + 2) / 153;
    let jour = (jour_annee - (153 * m + 2) / 5 + 1) as u32;
    let mois = if m < 10 { m + 3 } else { m - 9 } as u32;
    let annee = annee_ere + ere * 400 + i64::from(mois <= 2);
    (annee, mois, jour)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates() {
        assert_eq!(formater(0), "1970-01-01 00:00:00 UTC");
        assert_eq!(formater(951_782_400), "2000-02-29 00:00:00 UTC");
        assert_eq!(formater(1_796_738_645), "2026-12-08 14:04:05 UTC");
    }

    #[test]
    fn rotation() {
        let dossier = std::env::temp_dir().join(format!("flouto-journal-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dossier);
        fs::create_dir_all(&dossier).unwrap();
        let chemin = dossier.join(SORTIE_MOTEUR);
        let ancien = dossier.join(format!("{SORTIE_MOTEUR}.1"));
        fs::write(&chemin, b"petit").unwrap();
        tourner_au_dela(&chemin, 10);
        assert!(chemin.exists() && !ancien.exists(), "un petit fichier reste en place");
        fs::write(&ancien, b"tres ancien").unwrap();
        fs::write(&chemin, b"bien plus de dix octets").unwrap();
        tourner_au_dela(&chemin, 10);
        assert!(!chemin.exists());
        assert_eq!(fs::read(&ancien).unwrap(), b"bien plus de dix octets");
        let _ = fs::remove_dir_all(&dossier);
    }
}
