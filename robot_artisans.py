import os
import json
import time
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

# Modèle valide sur votre compte (rapide et supporte le Search Grounding)
MODEL_ID = "gemini-3.8-flash"

if not SUPABASE_KEY or not GEMINI_API_KEY:
    raise ValueError("Les variables d'environnement SUPABASE_KEY et GEMINI_API_KEY sont obligatoires.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
client = genai.Client(api_key=GEMINI_API_KEY)


# ==============================================================================
# 2. SCHÉMAS PYDANTIC POUR LA STRUCTURATION JSON STRICTE
# ==============================================================================
class ArtisanItem(BaseModel):
    nom: str = Field(description="Nom de l'artisan, de l'entreprise ou titre de l'offre")
    metier: str = Field(description="Catégorie principale : Plomberie, Électricité, Maçonnerie, Peinture, Climatisation, Menuiserie, etc.")
    wilaya: str = Field(description="Wilaya en Algérie (ex: Alger, Oran, Constantine, Blida, Sétif, Tizi Ouzou...)")
    commune: Optional[str] = Field(default=None, description="Commune ou quartier si précisé")
    telephone: Optional[str] = Field(default=None, description="Numéro de téléphone algérien (05, 06, 07, 02...) si visible")
    description: str = Field(description="Résumé des services proposés et expérience")
    source_url: Optional[str] = Field(default=None, description="URL de l'annonce source (Ouedkniss, Facebook, annuaire)")
    source_nom: str = Field(description="Nom de la plateforme : Ouedkniss, Facebook, Annuaire, etc.")


class DemandeServiceItem(BaseModel):
    titre: str = Field(description="Titre court du besoin (ex: Recherche plombier urgence fuite)")
    categorie: str = Field(description="Catégorie de travaux : Plomberie, Électricité, Rénovation, Climatisation, etc.")
    wilaya: str = Field(description="Wilaya en Algérie où se situent les travaux")
    commune: Optional[str] = Field(default=None, description="Commune ou quartier")
    description: str = Field(description="Détails de la demande de travaux")
    contact_telephone: Optional[str] = Field(default=None, description="Numéro de téléphone du demandeur si visible")
    budget_estime: Optional[str] = Field(default=None, description="Budget mentionné en DZD si disponible")
    source_url: Optional[str] = Field(default=None, description="URL de la publication")
    source_nom: str = Field(description="Origine : Ouedkniss, Facebook, Forum, etc.")


class ExtractionResult(BaseModel):
    artisans: List[ArtisanItem] = Field(default_factory=list)
    demandes: List[DemandeServiceItem] = Field(default_factory=list)


# ==============================================================================
# 3. RECHERCHE EN TEMPS RÉEL VIA GEMINI + GOOGLE SEARCH GROUNDING
# ==============================================================================
def rechercher_et_extraire(requete_cible: str) -> ExtractionResult:
    """
    Interroge Google Search via Gemini Grounding et extrait des données structurées.
    """
    prompt = f"""
    Tu es un robot d'extraction de données spécialisé dans le secteur du bâtiment, de la rénovation et du dépannage en Algérie pour la plateforme "Ruche Artisan".
    
    Effectue une recherche web approfondie pour trouver des annonces publiques RÉCENTES correspondant à :
    "{requete_cible}"
    
    Cible prioritairement les résultats publics provenant de :
    - Ouedkniss (rubrique Services / Travaux / Maintenance)
    - Publications publiques Facebook (groupes d'entraide, travaux, artisans en Algérie)
    - Annuaires professionnels algériens et sites de petites annonces
    
    Consignes strictes :
    1. Sépare clairement les OFFRES DE SERVICES (Artisans qui proposent leurs prestations) des DEMANDES DE TRAVAUX (Particuliers ou entreprises qui cherchent un artisan).
    2. Normalise le nom de la Wilaya (ex: "Alger", "Oran", "Blida", "Constantine", "Sétif", "Béjaïa", "Annaba"). Si la wilaya n'est pas claire, indique "Non précisée".
    3. Extrais les numéros de téléphone algériens uniquement s'ils apparaissent explicitement dans l'annonce publique (format 05XX..., 06XX..., 07XX...). Ne les invente jamais.
    4. Inclus l'URL source lorsque disponible dans les résultats de recherche.
    """

    try:
        response = client.models.generate_content(
            model=MODEL_ID,
            contents=prompt,
            config=types.GenerateContentConfig(
                # Activation du Google Search Grounding en temps réel
                tools=[types.Tool(google_search=types.GoogleSearch())],
                # Forçage de la sortie JSON stricte selon le schéma Pydantic
                response_mime_type="application/json",
                response_schema=ExtractionResult,
                temperature=0.1,
            ),
        )

        if response.text:
            data_dict = json.loads(response.text)
            return ExtractionResult(**data_dict)
            
    except Exception as e:
        print(f"[ERREUR GEMINI] Échec sur la requête '{requete_cible}' : {e}")
        
    return ExtractionResult()


# ==============================================================================
# 4. ENREGISTREMENT DANS SUPABASE (AVEC DÉDUPLICATION SIMPLE)
# ==============================================================================
def sauvegarder_dans_supabase(resultat: ExtractionResult):
    artisans_ajoutes = 0
    demandes_ajoutees = 0

    # --- Insertion des Artisans ---
    for art in resultat.artisans:
        payload = {
            "nom": art.nom[:150],
            "metier": art.metier[:100],
            "wilaya": art.wilaya[:50],
            "commune": art.commune[:100] if art.commune else None,
            "telephone": art.telephone[:30] if art.telephone else None,
            "description": art.description,
            "source_url": art.source_url,
            "source_nom": art.source_nom[:50],
        }
        try:
            # Vérification simple pour éviter les doublons exacts (même téléphone ou même URL)
            existe = False
            if art.telephone:
                check = supabase.table("artisans").select("id").eq("telephone", art.telephone).execute()
                if check.data:
                    existe = True
            elif art.source_url:
                check = supabase.table("artisans").select("id").eq("source_url", art.source_url).execute()
                if check.data:
                    existe = True

            if not existe:
                supabase.table("artisans").insert(payload).execute()
                artisans_ajoutes += 1
        except Exception as e:
            print(f"[ERREUR SUPABASE - ARTISAN] {art.nom} : {e}")

    # --- Insertion des Demandes de services ---
    for dem in resultat.demandes:
        payload = {
            "titre": dem.titre[:150],
            "categorie": dem.categorie[:100],
            "wilaya": dem.wilaya[:50],
            "commune": dem.commune[:100] if dem.commune else None,
            "description": dem.description,
            "contact_telephone": dem.contact_telephone[:30] if dem.contact_telephone else None,
            "budget_estime": dem.budget_estime[:50] if dem.budget_estime else None,
            "source_url": dem.source_url,
            "source_nom": dem.source_nom[:50],
        }
        try:
            existe = False
            if dem.source_url:
                check = supabase.table("demandes_services").select("id").eq("source_url", dem.source_url).execute()
                if check.data:
                    existe = True

            if not existe:
                supabase.table("demandes_services").insert(payload).execute()
                demandes_ajoutees += 1
        except Exception as e:
            print(f"[ERREUR SUPABASE - DEMANDE] {dem.titre} : {e}")

    return artisans_ajoutes, demandes_ajoutees


# ==============================================================================
# 5. EXÉCUTION PRINCIPALE (BATCH DE REQUÊTES CIBLÉES)
# ==============================================================================
def main():
    print("=== Démarrage du robot Ruche Artisan (Gemini Search Grounding) ===")
    
    # Liste de requêtes rotatives couvrant les métiers clés et grandes wilayas
    requetes = [
        "site:ouedkniss.com/services plombier chauffagiste Alger Blida",
        "site:ouedkniss.com/services electricien batiment climatisation Oran",
        "site:ouedkniss.com/services maconnerie peinture renovation Constantine Setif",
        "recherche plombier OR electricien OR macon urgent Algerie Facebook",
        "artisan menuisier aluminium PVC ferronnerie Algerie numero telephone",
        "demande devis travaux renovation appartement villa Alger Oran",
    ]

    total_artisans = 0
    total_demandes = 0

    for idx, req in enumerate(requetes, start=1):
        print(f"\n[{idx}/{len(requetes)}] Recherche en cours : {req}")
        resultat = rechercher_et_extraire(req)
        print(f"   -> Trouvés : {len(resultat.artisans)} artisans, {len(resultat.demandes)} demandes.")
        
        if resultat.artisans or resultat.demandes:
            n_art, n_dem = sauvegarder_dans_supabase(resultat)
            total_artisans += n_art
            total_demandes += n_dem
            print(f"   -> Enregistrés (nouveaux) : +{n_art} artisans, +{n_dem} demandes.")
        
        # Pause courte entre les requêtes pour respecter les limites de taux (RPM)
        time.sleep(3)

    print(f"\n=== Terminé ! Bilan : +{total_artisans} artisans | +{total_demandes} demandes ajoutés ===")


if __name__ == "__main__":
    main()
