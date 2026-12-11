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

MODELES_DISPONIBLES = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]

if not SUPABASE_KEY or not GEMINI_API_KEY:
    raise ValueError("Les variables d'environnement SUPABASE_KEY et GEMINI_API_KEY sont obligatoires.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
client = genai.Client(api_key=GEMINI_API_KEY)


# ==============================================================================
# 2. SCHÉMAS PYDANTIC ALIGNÉS SUR VOS TABLES SUPABASE
# ==============================================================================
class ArtisanItem(BaseModel):
    nom_atelier: str = Field(description="Nom de l'artisan, de l'entreprise ou titre de l'offre")
    metier: str = Field(description="Catégorie principale : Plomberie, Électricité, Maçonnerie, Peinture, Climatisation, Menuiserie, etc.")
    wilaya: str = Field(description="Wilaya en Algérie (ex: Alger, Oran, Constantine, Blida, Sétif...)")
    quartier: Optional[str] = Field(default=None, description="Quartier, commune ou secteur si précisé")
    telephone: Optional[str] = Field(default=None, description="Numéro de téléphone algérien (05, 06, 07, 02, 03, 04...) si visible")
    description_service: str = Field(description="Résumé des services proposés, spécialités et expérience")
    lien_source: Optional[str] = Field(default=None, description="URL de l'annonce ou fiche source")


class DemandeServiceItem(BaseModel):
    nom_client: str = Field(description="Nom ou organisme du demandeur (ou 'Client Ruche' si anonyme)")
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
# 4. COLLECTE MULTI-SOURCES (EL-ANNUAIRE + FLUX CIBLÉS PAR WILAYA & CONTACT)
# ==============================================================================
def nettoyer_html(texte: str) -> str:
    if not texte:
        return ""
    texte = re.sub(r"<script[^>]*>.*?</script>", " ", texte, flags=re.DOTALL | re.IGNORECASE)
    texte = re.sub(r"<style[^>]*>.*?</style>", " ", texte, flags=re.DOTALL | re.IGNORECASE)
    texte = re.sub(r"<[^>]+>", " ", texte)
    return re.sub(r"\s+", " ", texte).strip()


def collecter_donnees_ouvertes(mots_cles: List[str]) -> List[dict]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "fr-FR,fr;q=0.9",
    }
    donnees_brutes = []
    urls_vues = set()

    for mot in mots_cles:
        # 1. Annuaire algérien fonctionnel (El-Annuaire)
        url_ann = f"https://www.el-annuaire.com/recherche?q={quote_plus(mot)}"
        try:
            resp = requests.get(url_ann, headers=headers, timeout=12)
            if resp.status_code == 200 and len(resp.text) > 1000:
                texte_propre = nettoyer_html(resp.text)
                compteur_ann = 0
                for match in re.finditer(re.escape(mot), texte_propre, re.IGNORECASE):
                    debut = max(0, match.start() - 120)
                    fin = min(len(texte_propre), match.end() + 380)
                    extrait = texte_propre[debut:fin]
                    if len(extrait) > 60:
                        donnees_brutes.append({
                            "source": url_ann,
                            "mot_cle": mot,
                            "extrait": extrait,
                        })
                        compteur_ann += 1
                        if compteur_ann >= 12:
                            break
        except Exception as e:
            print(f"[INFO ANNUAIRE] {url_ann} : {e}")

        # 2. Flux RSS ciblant les offres d'artisans, numéros DZ et appels d'offres travaux
        requetes_rss = [
            f"https://news.google.com/rss/search?q={quote_plus(mot + ' Algérie (Alger OR Oran OR Blida OR Constantine OR Sétif) (service OR dépannage OR installation OR téléphone)')}&hl=fr&gl=DZ&ceid=DZ:fr",
            f"https://news.google.com/rss/search?q={quote_plus(mot + ' Algérie (appel d offres OR chantier OR travaux OR rénovation OR devis)')}&hl=fr&gl=DZ&ceid=DZ:fr",
            f"https://www.bing.com/news/search?q={quote_plus(mot + ' Algérie (05 OR 06 OR 07 OR service OR entreprise)')}&format=rss",
        ]
        for rss_url in requetes_rss:
            try:
                resp = requests.get(rss_url, headers=headers, timeout=12)
                if resp.status_code == 200 and resp.text.strip():
                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:8]:
                        titre = nettoyer_html(item.findtext("title") or "")
                        lien = (item.findtext("link") or "").strip()
                        desc = nettoyer_html(item.findtext("description") or "")
                        if lien and lien not in urls_vues:
                            urls_vues.add(lien)
                            donnees_brutes.append({
                                "source": lien,
                                "mot_cle": mot,
                                "extrait": f"{titre} - {desc[:350]}",
                            })
            except Exception:
                pass

        time.sleep(1)

    print(f"[INFO] {len(donnees_brutes)} extraits bruts collectés.")
    return donnees_brutes


# ==============================================================================
# 5. ANALYSE PAR LOTS ET STRUCTURATION JSON VIA GEMINI
# ==============================================================================
def analyser_lot_avec_gemini(lot: List[dict]) -> ExtractionResult:
    lot_json = json.dumps(lot, ensure_ascii=False)
    metiers_lot = list({d["mot_cle"] for d in lot})

    prompt = f"""
    Tu es l'extracteur de données de la plateforme algérienne "Ruche Artisan" (mise en relation entre artisans/entreprises de travaux et clients en Algérie).

    Analyse les extraits web ci-dessous et extrais :
    1. Dans `artisans` : tout artisan, technicien, atelier ou entreprise algérienne proposant des services de {metiers_lot} ou travaux/maintenance/installation en Algérie.
    2. Dans `demandes` : toute recherche de prestataire, besoin de travaux, chantier ou avis d'appel d'offres de travaux en Algérie.

    EXTRAITS COLLECTÉS :
    {lot_json}

    Consignes strictes :
    - Ne retiens que les entrées situées en Algérie (ou dont le contexte est clairement algérien).
    - Normalise la Wilaya (ex: "Alger", "Oran", "Blida", "Constantine", "Sétif", "Béjaïa", "Annaba", "Tizi Ouzou"). Si non précisée, mets "Non précisée".
    - Extrais les numéros de téléphone algériens (05XX..., 06XX..., 07XX..., 021..., 031..., 041..., +213...) uniquement s'ils figurent dans le texte. Ne les invente jamais.
    - Utilise `source` comme `lien_source`.
    """

    for modele in MODELES_DISPONIBLES:
        try:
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


def analyser_avec_gemini(donnees_brutes: List[dict]) -> ExtractionResult:
    resultat_global = ExtractionResult()
    if not donnees_brutes:
        return resultat_global

    taille_lot = 25
    for i in range(0, len(donnees_brutes), taille_lot):
        lot = donnees_brutes[i : i + taille_lot]
        print(f"[INFO] Analyse Gemini du lot {i // taille_lot + 1} ({len(lot)} extraits)...")
        res_lot = analyser_lot_avec_gemini(lot)
        resultat_global.artisans.extend(res_lot.artisans)
        resultat_global.demandes.extend(res_lot.demandes)
        time.sleep(3)

    return resultat_global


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
            else:
                check = supabase.table("artisans").select("id").eq("nom_atelier", payload["nom_atelier"]).eq("wilaya", payload["wilaya"]).execute()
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
            check = supabase.table("demandes_services").select("id").eq("titre_besoin", payload["titre_besoin"]).eq("wilaya", payload["wilaya"]).execute()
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
    print("=== Démarrage du robot Ruche Artisan (Annuaires DZ + Flux Ouverts + Gemini) ===")
    
    mots_cles = charger_mots_cles_depuis_supabase()
    donnees = collecter_donnees_ouvertes(mots_cles)
    resultat = analyser_avec_gemini(donnees)
    
    print(f"   -> Extraits pertinents : {len(resultat.artisans)} artisans, {len(resultat.demandes)} demandes.")
    
    if resultat.artisans or resultat.demandes:
        n_art, n_dem = sauvegarder_dans_supabase(resultat)
        print(f"=== Terminé ! Bilan : +{n_art} artisans | +{n_dem} demandes ajoutés ===")
    else:
        print("=== Terminé ! Aucune nouvelle annonce enregistrée ===")


if __name__ == "__main__":
    main()
