import os
import re
import json
import time
import requests
import xml.etree.ElementTree as ET
from urllib.parse import urlparse, parse_qs, quote_plus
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

# Modèle standard (quota gratuit large, sans outil Google Search Grounding)
MODELES_DISPONIBLES = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]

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
    lien_source: Optional[str] = Field(default=None, description="URL de l'annonce source")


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
# 3. CHARGEMENT DES MOTS-CLÉS DEPUIS `sources_services`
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

    uniques = list(dict.fromkeys([m.strip() for m in mots_cles if m and m.strip()]))
    if not uniques:
        uniques = ["plombier", "electricien", "macon", "climatisation"]

    print(f"[INFO] Mots-clés actifs chargés : {uniques}")
    return uniques


# ==============================================================================
# 4. COLLECTE WEB VIA FLUX RSS OUVERTS (GOOGLE NEWS DZ & BING)
# ==============================================================================
def nettoyer_html(texte: str) -> str:
    if not texte:
        return ""
    return re.sub(r"<[^>]+>", " ", texte).strip()


def collecter_flux_rss(mots_cles: List[str]) -> List[dict]:
    """
    Interroge des flux RSS publics (jamais bloqués par pare-feu sur GitHub Actions)
    pour récupérer des annonces, offres de services et demandes en Algérie.
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; RucheArtisanBot/1.0; +https://ruche-artisan.onrender.com)"
    }
    articles_bruts = []
    urls_vues = set()

    for mot in mots_cles:
        requetes_rss = [
            f"https://news.google.com/rss/search?q={quote_plus(mot + ' Algérie service OR travaux OR dépannage')}&hl=fr&gl=DZ&ceid=DZ:fr",
            f"https://www.bing.com/news/search?q={quote_plus(mot + ' Algérie artisan OR travaux')}&format=rss",
        ]

        for rss_url in requetes_rss:
            try:
                resp = requests.get(rss_url, headers=headers, timeout=15)
                if resp.status_code != 200 or not resp.text.strip():
                    continue

                root = ET.fromstring(resp.text)
                for item in root.findall(".//item")[:10]:
                    titre = nettoyer_html(item.findtext("title") or "")
                    lien = (item.findtext("link") or "").strip()
                    desc = nettoyer_html(item.findtext("description") or "")

                    if lien and lien not in urls_vues:
                        urls_vues.add(lien)
                        articles_bruts.append({
                            "mot_cle": mot,
                            "titre": titre,
                            "extrait": desc[:400],
                            "url": lien,
                        })
            except Exception as e:
                print(f"[AVERTISSEMENT RSS] Erreur sur '{mot}' : {e}")

        time.sleep(1)

    print(f"[INFO] {len(articles_bruts)} entrées brutes collectées depuis les flux ouverts.")
    return articles_bruts


# ==============================================================================
# 5. ANALYSE ET STRUCTURATION JSON VIA GEMINI (QUOTA GRATUIT STANDARD)
# ==============================================================================
def analyser_avec_gemini(articles_bruts: List[dict]) -> ExtractionResult:
    if not articles_bruts:
        return ExtractionResult()

    # On limite à 35 entrées maximum par lot pour rester largement sous la limite de tokens
    lot_json = json.dumps(articles_bruts[:35], ensure_ascii=False)

    prompt = f"""
    Tu es l'assistant d'extraction de données de la plateforme algérienne "Ruche Artisan" (mise en relation entre artisans du bâtiment/dépannage et clients en Algérie).

    Analyse la liste d'éléments web ci-dessous et extrais UNIQUEMENT les véritables offres de services d'artisans (plomberie, électricité, maçonnerie, climatisation, rénovation, dépannage) ou demandes de travaux en Algérie.
    Ignore les articles d'actualité générale qui ne proposent pas de prestation ni de demande de travaux.

    DONNÉES COLLECTÉES :
    {lot_json}

    Consignes strictes :
    1. Classe les prestataires dans `artisans` et les recherches de prestataires dans `demandes`.
    2. Normalise le nom de la Wilaya algérienne (ex: "Alger", "Oran", "Blida", "Constantine", "Sétif", "Béjaïa", "Annaba"). Si non mentionnée, indique "Non précisée".
    3. Pour une demande sans nom visible, mets "Client Ruche" dans `nom_client`.
    4. Extrais les numéros de téléphone algériens (05XX..., 06XX..., 07XX..., 02XX...) uniquement s'ils apparaissent explicitement dans le texte. Ne les invente jamais.
    5. Conserve l'URL exacte dans `lien_source`.
    """

    for modele in MODELES_DISPONIBLES:
        try:
            print(f"[INFO] Structuration JSON avec {modele} (mode standard)...")
            response = client.models.generate_content(
                model=modele,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ExtractionResult,
                    temperature=0.1,
                ),
            )

            if response.text:
                data_dict = json.loads(response.text)
                return ExtractionResult(**data_dict)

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
    print("=== Démarrage du robot Ruche Artisan (Flux RSS Ouverts + Gemini JSON) ===")
    
    mots_cles = charger_mots_cles_depuis_supabase()
    articles = collecter_flux_rss(mots_cles)
    resultat = analyser_avec_gemini(articles)
    
    print(f"   -> Extraits pertinents : {len(resultat.artisans)} artisans, {len(resultat.demandes)} demandes.")
    
    if resultat.artisans or resultat.demandes:
        n_art, n_dem = sauvegarder_dans_supabase(resultat)
        print(f"=== Terminé ! Bilan : +{n_art} artisans | +{n_dem} demandes ajoutés ===")
    else:
        print("=== Terminé ! Aucune nouvelle annonce enregistrée ===")


if __name__ == "__main__":
    main()
