import os
import json
import time
import requests
from supabase import create_client
from google import genai

ID_PROJET_SUPABASE = "zbujqmalfrncbkcqtfhy"
SUPABASE_URL = f"https://{ID_PROJET_SUPABASE}.supabase.co"
SUPABASE_KEY = (os.environ.get("SUPABASE_KEY") or "").strip()
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
client_ia = genai.Client(api_key=GEMINI_API_KEY)

METIERS_VALIDES = [
    "Maçonnerie", "Électricité", "Plomberie", "Peinture & Déco",
    "Climatisation & Froid", "Menuiserie Bois/Alu", "Ferronnerie & Soudure",
    "Carrelage & Faïence", "Étanchéité & Toiture", "Dépannage & Multiservices"
]

def interroger_api_ouedkniss(mot_cle):
    url_api = "https://ouedkniss.com"
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Origin": "https://ouedkniss.com",
        "Referer": "https://ouedkniss.com"
    }
    requete_gql = {
        "query": """
        query SearchQuery($q: String, $page: Int) {
          search(filter: { q: $q, categorySlug: "services", page: $page, count: 15 }) {
            announcements {
              data {
                id
                title
                slug
                description
                pricePreview
                cities { name wilaya { name code } }
                contact { phones }
              }
            }
          }
        }
        """,
        "variables": {"q": mot_cle, "page": 1}
    }
    try:
        rep = requests.post(url_api, json=requete_gql, headers=headers, timeout=20)
        if rep.status_code == 200:
            data = rep.json()
            annonces = data.get("data", {}).get("search", {}).get("announcements", {}).get("data", [])
            lignes = []
            for a in annonces:
                titre = a.get("title", "")
                desc = a.get("description", "")
                villes = a.get("cities") or []
                wilaya_txt = ""
                commune_txt = ""
                if villes:
                    commune_txt = villes[0].get("name", "")
                    w = villes[0].get("wilaya") or {}
                    if w.get("code") and w.get("name"):
                        wilaya_txt = f"{str(w.get('code')).zfill(2)} - {w.get('name')}"
                tels = (a.get("contact") or {}).get("phones") or []
                tel_txt = tels[0] if tels else ""
                lien = f"https://ouedkniss.com{a.get('slug', '')}-{a.get('id', '')}"
                lignes.append(
                    f"TITRE: {titre}\nDESCRIPTION: {desc[:300]}\nWILAYA: {wilaya_txt} | COMMUNE: {commune_txt}\nTEL: {tel_txt}\nLIEN: {lien}\n---"
                )
            return "\n".join(lignes)
    except Exception as e:
        print(f"⚠️ Erreur API directe Ouedkniss ({mot_cle}) : {e}")
    return ""

def analyser_annonces_avec_ia(texte_page, nom_source, wilaya_defaut, quartier_defaut, url_secours):
    prompt = f"""
    Tu es un extracteur expert pour 'Ruche Artisan', une plateforme de mise en relation entre demandeurs de services et artisans en Algérie.
    Analyse les annonces ci-dessous provenant de '{nom_source}' (Wilaya par défaut: {wilaya_defaut}, Quartier: {quartier_defaut}).

    Extrais UNIQUEMENT les vraies annonces liées aux travaux, dépannages, bâtiment ou artisanat en Algérie.
    Classe chaque annonce dans :
    - "DEMANDE" : un particulier ou client cherche un artisan ou une intervention.
    - "OFFRE" : un artisan ou technicien propose ses services.

    Réponds STRICTEMENT en JSON valide (une liste d'objets) avec les champs suivants :
    [
      {{
        "type": "DEMANDE" ou "OFFRE",
        "nom_contact": "Nom du client ou de l'atelier/artisan (ou 'Particulier' / 'Artisan qualifié')",
        "metier": "Choisir parmi : {', '.join(METIERS_VALIDES)}",
        "titre": "Titre court et clair du besoin ou du service",
        "description": "Résumé utile (détails, expérience, disponibilité)",
        "wilaya": "Format 'XX - NomWilaya' (ex: '31 - Oran', '16 - Alger') ou '{wilaya_defaut}' si vide",
        "quartier": "Commune ou quartier précis ou '{quartier_defaut}'",
        "telephone": "Numéro algérien détecté (05..., 06..., 07...) ou chaîne vide ''",
        "urgence": "Urgent" si le texte mentionne urgence/fuite/panne immédiate, sinon "Normal",
        "budget_ou_tarif": "Prix ou 'Sur devis'",
        "lien_annonce": "URL exacte trouvée dans LIEN, sinon '{url_secours}'"
      }}
    ]

    Contenu à analyser :
    {texte_page[:14000]}
    """
    modeles = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash"]
    for modele in modeles:
        try:
            rep = client_ia.models.generate_content(model=modele, contents=prompt)
            brut = rep.text.strip()
            if "```json" in brut:
                brut = brut.split("```json")[1].split("```")[0].strip()
            elif "```" in brut:
                brut = brut.split("```")[1].split("```")[0].strip()
            return json.loads(brut)
        except Exception as e:
            print(f"⚠️ Modèle {modele} indisponible ({e}), essai suivant...")
            time.sleep(2)
    return []

def executer_robot():
    print("🐝 Démarrage du robot d'extraction Ruche Artisan (Mode API Rapide)...")
    rep_sources = supabase.table("sources_services").select("*").eq("actif", True).execute()
    sources = rep_sources.data or []

    if not sources:
        print("ℹ️ Aucune source active dans 'sources_services'.")
        return

    for src in sources:
        url = src["url_source"]
        nom = src["nom_source"]
        wilaya_def = src.get("wilaya_defaut", "31 - Oran")
        quartier_def = src.get("quartier_defaut", "Algérie")
        lat = src.get("latitude", 35.6971)
        lon = src.get("longitude", -0.6308)

        mot_cle = nom.split("-")[-1].strip() if "-" in nom else nom
        print(f"🔎 Extraction API pour : {nom} (mot-clé: {mot_cle})...")
        texte_brut = interroger_api_ouedkniss(mot_cle)
        print(f"📄 Contenu récupéré : {len(texte_brut)} caractères")

        if len(texte_brut) < 50:
            continue

        annonces = analyser_annonces_avec_ia(texte_brut, nom, wilaya_def, quartier_def, url)
        print(f"✅ {len(annonces)} annonce(s) pertinente(s) classée(s) par l'IA.")

        for item in annonces:
            type_ann = item.get("type", "").upper()
            titre = item.get("titre", "").strip()
            if not titre:
                continue

            lien_reel = item.get("lien_annonce", url).strip() or url
            identifiant_source = f"{lien_reel}#{titre[:30].lower().replace(' ', '_')}"

            try:
                if type_ann == "DEMANDE":
                    supabase.table("demandes_services").upsert({
                        "nom_client": item.get("nom_contact", "Particulier"),
                        "telephone": item.get("telephone", ""),
                        "wilaya": item.get("wilaya", wilaya_def),
                        "quartier": item.get("quartier", quartier_def),
                        "latitude": lat,
                        "longitude": lon,
                        "metier": item.get("metier", "Dépannage & Multiservices"),
                        "titre_besoin": titre,
                        "description": item.get("description", ""),
                        "niveau_urgence": item.get("urgence", "Normal"),
                        "budget_estime": item.get("budget_ou_tarif", ""),
                        "lien_source": identifiant_source,
                        "statut": "Ouverte"
                    }, on_conflict="lien_source").execute()
                    print(f"  📋 [DEMANDE] {titre}")

                elif type_ann == "OFFRE":
                    supabase.table("artisans").upsert({
                        "nom_atelier": item.get("nom_contact", "Artisan Qualifié"),
                        "metier": item.get("metier", "Dépannage & Multiservices"),
                        "wilaya": item.get("wilaya", wilaya_def),
                        "quartier": item.get("quartier", quartier_def),
                        "telephone": item.get("telephone", ""),
                        "latitude": lat,
                        "longitude": lon,
                        "description_service": f"{titre} — {item.get('description', '')}".strip(" —"),
                        "lien_source": identifiant_source,
                        "verifie": False
                    }, on_conflict="lien_source").execute()
                    print(f"  👷 [OFFRE ARTISAN] {item.get('nom_contact')} ({item.get('metier')})")
            except Exception as e:
                print(f"  ⚠️ Erreur insertion : {e}")

if __name__ == "__main__":
    executer_robot()
