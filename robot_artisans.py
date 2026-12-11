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

MODEL_ID = "gemini-3.8-flash"

if not SUPABASE_KEY or not GEMINI_API_KEY:
    raise ValueError("Les variables d'environnement SUPABASE_KEY et GEMINI_API_KEY sont obligatoires.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
client = genai.Client(api_key=GEMINI_API_KEY)


# ==============================================================================
# 2. SCHÉMAS PYDANTIC ALIGNÉS SUR VOS TABLES SUPABASE
# ==============================================================================
class ArtisanItem(BaseModel):
    nom_atelier: str = Field(description="Nom de l'artisan, de l'atelier ou titre de l'offre")
    metier: str = Field(description="Catégorie principale : Plomberie, Électricité, Maçonnerie, Peinture, Climatisation, Menuiserie, etc.")
    wilaya: str = Field(description="Wilaya en Algérie (ex: Alger, Oran, Constantine, Blida, Sétif...)")
    quartier: Optional[str] = Field(default=None, description="Quartier, commune ou secteur si précisé")
    telephone: Optional[str] = Field(default=None, description="Numéro de téléphone algérien (05, 06, 07, 02...) si visible")
    description_service: str = Field(description="Résumé des services proposés, spécialités et expérience")
    lien_source: Optional[str] = Field(default=None, description="URL de l'annonce source (Ouedkniss, Facebook, annuaire)")


class DemandeServiceItem(BaseModel):
    nom_client: str = Field(description="Nom ou pseudo du demandeur (ou 'Client Ruche' si anonyme)")
    metier: str = Field(description="Métier recherché : Plomberie, Électricité, Maçonnerie, Climatisation, etc.")
    titre_besoin: str = Field(description="Titre court du besoin (ex: Recherche plombier urgence fuite)")
    wilaya: str = Field(description="Wilaya en Algérie où se situent les travaux")
    quartier: Optional[str] = Field(default=None, description="Quartier ou commune")
    telephone: Optional[str] = Field(default=None, description="Numéro de téléphone du demandeur si visible")
    description: Optional[str] = Field(default=None, description="Détails complets de la demande de travaux")
    niveau_urgence: Optional[str] = Field(default="Normal", description="Urgent, Moyen ou Normal selon le texte")
    budget_estime: Optional[str] = Field(default=None, description="Budget mentionné en DZD si disponible")
    lien_source: Optional[str] = Field(default=None, description="URL de la publication")


class ExtractionResult(BaseModel):
    artisans: List[ArtisanItem] = Field(default_factory=list)
    demandes: List[DemandeServiceItem] = Field(default_factory=list)


# ==============================================================================
# 3. CHARGEMENT DYNAMIQUE DES REQUÊTES DEPUIS `sources_services`
# ==============================================================================
REQUETES_SECOURS = [
    "site:ouedkniss.com/services plombier chauffagiste Alger Blida",
    "site:ouedkniss.com/services electricien batiment climatisation Oran",
    "site:ouedkniss.com/services maconnerie peinture renovation Constantine Setif",
    "recherche plombier OR electricien OR macon urgent Algerie Facebook",
    "artisan menuisier aluminium PVC ferronnerie Algerie numero telephone",
    "demande devis travaux renovation appartement villa Alger Oran",
]


def charger_requetes_depuis_supabase() -> List[str]:
    """
    Lit les URLs, mots-clés ou requêtes configurés dans la table `sources_services`.
    S'adapte automatiquement aux noms de colonnes courants et ignore les lignes inactives.
    """
    try:
        response = supabase.table("sources_services").select("*").execute()
        lignes = response.data or []
    except Exception as e:
        print(f"[AVERTISSEMENT] Impossible de lire `sources_services` ({e}). Utilisation des requêtes de secours.")
        return REQUETES_SECOURS

    requetes_dynamiques = []

    for row in lignes:
        # 1. Ignorer la source si un indicateur booléen d'activation est explicitement False
        est_actif = True
        for cle_etat in ("actif", "active", "est_actif", "enabled"):
            if cle_etat in row and row[cle_etat] is False:
                est_actif = False
                break
        if not est_actif:
            continue

        # 2. Extraire la requête explicite, les mots-clés ou l'URL cible
        requete_directe = (
            row.get("requete")
            or row.get("query")
            or row.get("mots_cles")
            or row.get("mot_cle")
            or row.get("keywords")
        )
        url_cible = (
            row.get("url")
            or row.get("lien")
            or row.get("lien_source")
            or row.get("url_source")
        )
        metier_cible = row.get("metier") or row.get("categorie") or ""
        wilaya_cible = row.get("wilaya") or ""

        # Construction intelligente de la chaîne de recherche Google Grounding
        if requete_directe and url_cible:
            domaine = url_cible.replace("https://", "").replace("http://", "").rstrip("/")
            requetes_dynamiques.append(f"site:{domaine} {requete_directe} {metier_cible} {wilaya_cible}".strip())
        elif requete_directe:
            requetes_dynamiques.append(f"{requete_directe} {metier_cible} {wilaya_cible} Algerie".strip())
        elif url_cible:
            domaine = url_cible.replace("https://", "").replace("http://", "").rstrip("/")
            contexte = f"{metier_cible} {wilaya_cible}".strip() or "artisan travaux depannage services Algerie"
            requetes_dynamiques.append(f"site:{domaine} {contexte}".strip())
        elif metier_cible or wilaya_cible:
            requetes_dynamiques.append(f"artisan {metier_cible} {wilaya_cible} Algerie telephone".strip())

    if not requetes_dynamiques:
        print("[INFO] Aucune source active trouvée dans `sources_services`. Utilisation des requêtes de secours.")
        return REQUETES_SECOURS

    print(f"[INFO] {len(requetes_dynamiques)} requête(s) chargée(s) dynamiquement depuis `sources_services`.")
    return requetes_dynamiques


# ==============================================================================
# 4. RECHERCHE EN TEMPS RÉEL VIA GEMINI + GOOGLE SEARCH GROUNDING
# ==============================================================================
def rechercher_et_extraire(requete_cible: str) -> ExtractionResult:
    prompt = f"""
    Tu es un robot d'extraction de données spécialisé dans le secteur du bâtiment, de la rénovation et du dépannage en Algérie pour la plateforme "Ruche Artisan".
    
    Effectue une recherche web approfondie pour trouver des annonces publiques RÉCENTES correspondant à :
    "{requete_cible}"
    
    Cible prioritairement les résultats publics provenant de :
    - Ouedkniss (rubrique Services / Travaux / Maintenance)
    - Publications publiques Facebook (groupes d'entraide, travaux, artisans en Algérie)
    - Annuaires professionnels algériens et sites de petites annonces
    
    Consignes strictes :
    1. Sépare clairement les OFFRES DE SERVICES (artisans) des DEMANDES DE TRAVAUX (demandes).
    2. Normalise le nom de la Wilaya (ex: "Alger", "Oran", "Blida", "Constantine", "Sétif", "Béjaïa", "Annaba"). Si non précisée, mets "Non précisée".
    3. Pour une demande, si le nom du demandeur n'apparaît pas, mets "Client Ruche" dans `nom_client`.
    4. Extrais les numéros de téléphone algériens uniquement s'ils apparaissent explicitement dans l'annonce publique (05XX..., 06XX..., 07XX...). Ne les invente jamais.
    5. Inclus l'URL source (`lien_source`) lorsque disponible dans les résultats.
    """

    try:
        response = client.models.generate_content(
            model=MODEL_ID,
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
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
# 5. ENREGISTREMENT DANS SUPABASE (COLONNES EXACTES)
# ==============================================================================
def sauvegarder_dans_supabase(resultat: ExtractionResult):
    artisans_ajoutes = 0
    demandes_ajoutees = 0

    # --- Insertion dans la table `artisans` ---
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

    # --- Insertion dans la table `demandes_services` ---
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
# 6. EXÉCUTION PRINCIPALE
# ==============================================================================
def main():
    print("=== Démarrage du robot Ruche Artisan (Gemini Search Grounding) ===")
    
    requetes = charger_requetes_depuis_supabase()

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
        
        time.sleep(3)

    print(f"\n=== Terminé ! Bilan : +{total_artisans} artisans | +{total_demandes} demandes ajoutés ===")


if __name__ == "__main__":
    main()
