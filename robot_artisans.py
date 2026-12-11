import os
import re
import json
import time
from urllib.parse import urlparse, parse_qs
from typing import List, Optional
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from supabase import create_client, Client

# ==============================================================================
# 1. CONFIGURATION & INITIALISATION
# ==============================================================================
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://zbujqmalfrncbkcqtfhy.supabase.co")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

MODELES_DISPONIBLES = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]

if not SUPABASE_KEY or not GEMINI_API_KEY:
    raise ValueError("Les variables d'environnement SUPABASE_KEY et GEMINI_API_KEY sont obligatoires.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
client = genai.Client(api_key=GEMINI_API_KEY)


# ==============================================================================
# 2. SCHÉMAS PYDANTIC POUR VALIDER LE JSON EXTRAIT
# ==============================================================================
class ArtisanItem(BaseModel):
    nom_atelier: str = "Artisan Indépendant"
    metier: str = "Multiservices"
    wilaya: str = "Non précisée"
    quartier: Optional[str] = None
    telephone: Optional[str] = None
    description_service: str = ""
    lien_source: Optional[str] = None


class DemandeServiceItem(BaseModel):
    nom_client: str = "Client Ruche"
    metier: str = "Multiservices"
    titre_besoin: str = "Demande de travaux"
    wilaya: str = "Non précisée"
    quartier: Optional[str] = None
    telephone: Optional[str] = None
    description: Optional[str] = None
    niveau_urgence: Optional[str] = "Normal"
    budget_estime: Optional[str] = None
    lien_source: Optional[str] = None


class ExtractionResult(BaseModel):
    artisans: List[ArtisanItem] = Field(default_factory=list)
    demandes: List[DemandeServiceItem] = Field(default_factory=list)


# ==============================================================================
# 3. CHARGEMENT ET REGROUPEMENT DES MOTS-CLÉS DEPUIS `sources_services`
# ==============================================================================
def charger_mots_cles_depuis_supabase() -> List[str]:
    mots_cles = []
    try:
        response = supabase.table("sources_services").select("*").execute()
        lignes = response.data or []
        for row in lignes:
            if row.get("actif") is False or row.get("active") is False:
                continue

            url_cible = row.get("url") or row.get("lien") or ""
            if url_cible:
                params = parse_qs(urlparse(url_cible).query)
                kw = params.get("keywords", []) + params.get("q", [])
                mots_cles.extend(kw)

            for col in ("metier", "categorie", "mot_cle", "mots_cles", "requete"):
                if row.get(col):
                    mots_cles.append(str(row[col]))
    except Exception as e:
        print(f"[AVERTISSEMENT] Lecture `sources_services` : {e}")

    # Nettoyage et déduplication
    uniques = list(dict.fromkeys([m.strip() for m in mots_cles if m and m.strip()]))
    if not uniques:
        uniques = ["plombier", "electricien", "macon", "climatisation"]

    print(f"[INFO] Mots-clés actifs chargés : {uniques}")
    return uniques


# ==============================================================================
# 4. EXTRACTION DU JSON DEPUIS LA RÉPONSE TEXTE DE GEMINI
# ==============================================================================
def extraire_json_propre(texte_reponse: str) -> ExtractionResult:
    """
    Extrait le bloc JSON même si Gemini ajoute du texte ou des balises ```json.
    """
    if not texte_reponse:
        return ExtractionResult()

    match = re.search(r"\{.*\}", texte_reponse, re.DOTALL)
    if not match:
        print("[AVERTISSEMENT] Aucun objet JSON trouvé dans la réponse Gemini.")
        return ExtractionResult()

    try:
        data_dict = json.loads(match.group(0))
        return ExtractionResult(**data_dict)
    except Exception as e:
        print(f"[ERREUR PARSING JSON] {e}")
        return ExtractionResult()


# ==============================================================================
# 5. RECHERCHE EN TEMPS RÉEL VIA GOOGLE SEARCH GROUNDING (MODE COMPATIBLE FREE TIER)
# ==============================================================================
def rechercher_et_extraire(mots_cles: List[str]) -> ExtractionResult:
    liste_metiers = ", ".join(mots_cles)

    prompt = f"""
    Utilise Google Search pour trouver des annonces publiques RÉCENTES en Algérie (sur Ouedkniss, pages/groupes publics Facebook, annuaires algériens) concernant les métiers suivants : {liste_metiers}.

    Cherche à la fois :
    1. Des OFFRES DE SERVICES d'artisans (plombier, électricien, maçon, climatisation, etc. en Algérie avec numéro de téléphone si visible).
    2. Des DEMANDES DE TRAVAUX publiées par des particuliers ou entreprises en Algérie.

    Réponds UNIQUEMENT avec un objet JSON valide (sans texte avant ni après) respectant exactement cette structure :
    {{
      "artisans": [
        {{
          "nom_atelier": "Nom de l'artisan ou titre de l'annonce",
          "metier": "Plomberie | Électricité | Maçonnerie | Climatisation | etc.",
          "wilaya": "Alger | Oran | Blida | Constantine | Sétif | etc. (ou 'Non précisée')",
          "quartier": "Commune ou quartier ou null",
          "telephone": "Numéro algérien 05/06/07/02 si présent dans l'annonce, sinon null",
          "description_service": "Détail des prestations",
          "lien_source": "URL de l'annonce trouvée ou null"
        }}
      ],
      "demandes": [
        {{
          "nom_client": "Nom du demandeur ou 'Client Ruche'",
          "metier": "Métier recherché",
          "titre_besoin": "Titre court du besoin",
          "wilaya": "Wilaya en Algérie ou 'Non précisée'",
          "quartier": "Commune ou quartier ou null",
          "telephone": "Numéro si présent dans l'annonce, sinon null",
          "description": "Détails de la demande",
          "niveau_urgence": "Urgent | Moyen | Normal",
          "budget_estime": "Budget en DZD si mentionné, sinon null",
          "lien_source": "URL de la publication ou null"
        }}
      ]
    }}
    """

    for modele in MODELES_DISPONIBLES:
        try:
            print(f"[INFO] Appel Google Search Grounding avec {modele}...")
            # IMPORTANT : Pas de response_schema ni response_mime_type avec GoogleSearch
            # pour éviter le blocage quota 429 sur le palier gratuit.
            response = client.models.generate_content(
                model=modele,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.1,
                ),
            )

            if response.text:
                return extraire_json_propre(response.text)

        except Exception as e:
            print(f"[ERREUR GEMINI - {modele}] : {e}")
            time.sleep(5)

    return ExtractionResult()


# ==============================================================================
# 6. ENREGISTREMENT DANS SUPABASE (COLONNES EXACTES)
# ==============================================================================
def sauvegarder_dans_supabase(resultat: ExtractionResult):
    artisans_ajoutes = 0
    demandes_ajoutees = 0

    for art in resultat.artisans:
        payload = {
            "nom_atelier": (art.nom_atelier or "Artisan Indépendant")[:150],
            "metier": (art.metier or "Multiservices")[:100],
            "wilaya": (art.wilaya or "Non précisée")[:50],
            "quartier": art.quartier[:100] if art.quartier else None,
            "telephone": art.telephone[:30] if art.telephone else None,
            "description_service": art.description_service,
            "lien_source": art.lien_source,
            "verifie": False,
            "note_moyenne": 0.0,
            "total_avis": 0,
        }
        try:
            existe = False
            if art.telephone:
                check = supabase.table("artisans").select("id").eq("telephone", art.telephone).execute()
                if check.data:
                    existe = True
            elif art.lien_source:
                check = supabase.table("artisans").select("id").eq("lien_source", art.lien_source).execute()
                if check.data:
                    existe = True

            if not existe:
                supabase.table("artisans").insert(payload).execute()
                artisans_ajoutes += 1
        except Exception as e:
            print(f"[ERREUR SUPABASE - ARTISAN] {art.nom_atelier} : {e}")

    for dem in resultat.demandes:
        payload = {
            "nom_client": (dem.nom_client or "Client Ruche")[:150],
            "telephone": dem.telephone[:30] if dem.telephone else None,
            "wilaya": (dem.wilaya or "Non précisée")[:50],
            "quartier": dem.quartier[:100] if dem.quartier else None,
            "metier": (dem.metier or "Multiservices")[:100],
            "titre_besoin": (dem.titre_besoin or "Demande de travaux")[:150],
            "description": dem.description,
            "niveau_urgence": (dem.niveau_urgence or "Normal")[:50],
            "budget_estime": dem.budget_estime[:50] if dem.budget_estime else None,
            "lien_source": dem.lien_source,
            "statut": "ouverte",
        }
        try:
            existe = False
            if dem.lien_source:
                check = supabase.table("demandes_services").select("id").eq("lien_source", dem.lien_source).execute()
                if check.data:
                    existe = True

            if not existe:
                supabase.table("demandes_services").insert(payload).execute()
                demandes_ajoutees += 1
        except Exception as e:
            print(f"[ERREUR SUPABASE - DEMANDE] {dem.titre_besoin} : {e}")

    return artisans_ajoutes, demandes_ajoutees


# ==============================================================================
# 7. EXÉCUTION PRINCIPALE
# ==============================================================================
def main():
    print("=== Démarrage du robot Ruche Artisan (Google Search Grounding) ===")
    
    mots_cles = charger_mots_cles_depuis_supabase()
    resultat = rechercher_et_extraire(mots_cles)
    
    print(f"   -> Trouvés : {len(resultat.artisans)} artisans, {len(resultat.demandes)} demandes.")
    
    if resultat.artisans or resultat.demandes:
        n_art, n_dem = sauvegarder_dans_supabase(resultat)
        print(f"=== Terminé ! Bilan : +{n_art} artisans | +{n_dem} demandes ajoutés ===")
    else:
        print("=== Terminé ! Aucune nouvelle annonce enregistrée ===")


if __name__ == "__main__":
    main()
