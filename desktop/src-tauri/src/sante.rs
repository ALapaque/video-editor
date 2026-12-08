//! État du moteur vu par la coque : `GET /api/health` sur son adresse locale.
//!
//! Réponse attendue : `{"ok": true, "version": "…", "job": null}` ou
//! `"job": {"kind": "…", "state": "running|done|error|cancelled", "label": "…"}`.
//! Délais courts, jamais appelée depuis le fil principal. Un moteur qui ne répond pas, ou un
//! ancien moteur sans cette route (404), est traité comme « aucun traitement en cours » par
//! les appelants : rien ne doit rester bloqué à cause d'elle.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

use serde_json::Value;
use tauri::Url;

/// Traitement en cours ou dernier traitement connu du moteur.
#[derive(Debug, PartialEq)]
pub struct Travail {
    pub etat: String,
    pub libelle: String,
}

impl Travail {
    pub fn en_cours(&self) -> bool {
        self.etat == "running"
    }

    /// Nom à montrer à l'utilisateur.
    pub fn nom(&self) -> &str {
        if self.libelle.trim().is_empty() {
            "un traitement"
        } else {
            self.libelle.trim()
        }
    }
}

/// `None` : pas de réponse exploitable. `Some(None)` : le moteur répond, aucun traitement.
pub fn interroger(adresse: &Url) -> Option<Option<Travail>> {
    let port = adresse.port_or_known_default()?;
    let cible = SocketAddr::from(([127, 0, 0, 1], port));
    let mut flux = TcpStream::connect_timeout(&cible, Duration::from_millis(500)).ok()?;
    flux.set_read_timeout(Some(Duration::from_millis(1500))).ok()?;
    flux.set_write_timeout(Some(Duration::from_millis(500))).ok()?;
    // Le moteur refuse tout en-tête `Host` autre que l'adresse locale.
    let requete = format!(
        "GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    flux.write_all(requete.as_bytes()).ok()?;
    let mut reponse = Vec::new();
    flux.take(256 * 1024).read_to_end(&mut reponse).ok()?;
    analyser(&reponse)
}

fn analyser(reponse: &[u8]) -> Option<Option<Travail>> {
    let texte = String::from_utf8_lossy(reponse);
    let (entete, corps) = texte.split_once("\r\n\r\n")?;
    let statut = entete.lines().next()?.split_whitespace().nth(1)?;
    if statut != "200" {
        return None;
    }
    let valeur: Value = serde_json::from_str(corps.trim()).ok()?;
    let texte_de = |job: &Value, cle: &str| job.get(cle).and_then(Value::as_str).unwrap_or("").to_string();
    match valeur.get("job") {
        None | Some(Value::Null) => Some(None),
        Some(job) => Some(Some(Travail { etat: texte_de(job, "state"), libelle: texte_de(job, "label") })),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reponses() {
        let repos = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\": true, \"version\": \"0.1.0\", \"job\": null}";
        assert_eq!(analyser(repos), Some(None));
        let actif = "HTTP/1.1 200 OK\r\n\r\n{\"ok\": true, \"job\": {\"kind\": \"export\", \"state\": \"running\", \"label\": \"Export de la vidéo\"}}";
        let travail = analyser(actif.as_bytes()).unwrap().unwrap();
        assert!(travail.en_cours());
        assert_eq!(travail.nom(), "Export de la vidéo");
        let fini = b"HTTP/1.1 200 OK\r\n\r\n{\"job\": {\"state\": \"done\"}}";
        let travail = analyser(fini).unwrap().unwrap();
        assert!(!travail.en_cours());
        assert_eq!(travail.nom(), "un traitement");
        assert_eq!(analyser(b"HTTP/1.0 404 Not Found\r\n\r\n{}"), None);
        assert_eq!(analyser(b"HTTP/1.0 200 OK\r\n\r\npas du json"), None);
        assert_eq!(analyser(b""), None);
    }

    #[test]
    fn moteur_absent() {
        // Port fermé : réponse rapide, aucune attente.
        let ecoute = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = ecoute.local_addr().unwrap().port();
        drop(ecoute);
        let adresse = Url::parse(&format!("http://127.0.0.1:{port}/")).unwrap();
        assert_eq!(interroger(&adresse), None);
    }
}
