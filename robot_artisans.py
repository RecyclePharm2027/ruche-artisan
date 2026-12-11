import os
import re
import json
import time
import unicodedata
import requests
import xml.etree.ElementTree as ET
from urllib.parse import urlparse, parse_qs, quote_plus
from typing import List, Optional, Literal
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
# 2. LISTE FERMÉE DES 12 ONGLETS OFFICIELS (`index.html`) & NORMALISATION
# ==============================================================================
MetierOfficiel = Literal[
    "Maçonnerie",
    "Électricité",
    "Plomberie",
    "Peinture & Déco",
    "Climatisation & Froid",
    "Menuiserie Bois/Alu",
    "Ferronnerie & Soudure",
    "Carrelage & Faïence",
    "Étanchéité & Toiture",
    "Nettoyage",
    "Entretien des espaces verts",
    "Dépannage & Multiservices",
]

METIERS_OFFICIELS = {
    "Maçonnerie",
    "Électricité",
    "Plomberie",
    "Peinture & Déco",
    "Climatisation & Froid",
    "Menuiserie Bois/Alu",
    "Ferronnerie & Soudure",
    "Carrelage & Faïence",
    "Étanchéité & Toiture",
    "Nettoyage",
    "Entretien des espaces verts",
    "Dépannage & Multiservices",
}

SYNONYMES_METIERS = {
    "macon": "Maçonnerie",
    "maconnerie": "Maçonnerie",
    "gros oeuvre": "Maçonnerie",
    "beton": "Maçonnerie",
    "electricien": "Électricité",
    "electricite": "Électricité",
    "tableau electrique": "Électricité",
    "plombier": "Plomberie",
    "plomberie": "Plomberie",
    "chauffagiste": "Plomberie",
    "sanitaire": "Plomberie",
    "fuite": "Plomberie",
    "peintre": "Peinture & Déco",
    "peinture": "Peinture & Déco",
    "placo": "Peinture & Déco",
    "placoplatre": "Peinture & Déco",
    "deco": "Peinture & Déco",
    "climatisation": "Climatisation & Froid",
    "froid": "Climatisation & Froid",
    "clim": "Climatisation & Froid",
    "frigoriste": "Climatisation & Froid",
    "menuisier": "Menuiserie Bois/Alu",
    "menuiserie": "Menuiserie Bois/Alu",
    "aluminium": "Menuiserie Bois/Alu",
    "pvc": "Menuiserie Bois/Alu",
    "boiserie": "Menuiserie Bois/Alu",
    "ferronnier": "Ferronnerie & Soudure",
    "ferronnerie": "Ferronnerie & Soudure",
    "soudure": "Ferronnerie & Soudure",
    "soudeur": "Ferronnerie & Soudure",
    "metallerie": "Ferronnerie & Soudure",
    "carreleur": "Carrelage & Faïence",
    "carrelage": "Carrelage & Faïence",
    "faience": "Carrelage & Faïence",
    "dalle de sol": "Carrelage & Faïence",
    "etancheite": "Étanchéité & Toiture",
    "toiture": "Étanchéité & Toiture",
    "isolation": "Étanchéité & Toiture",
    "nettoyage": "Nettoyage",
    "desinfection": "Nettoyage",
    "deratisation": "Nettoyage",
    "desinsectisation": "Nettoyage",
    "hygiene": "Nettoyage",
    "menage": "Nettoyage",
    "jardinage": "Entretien des espaces verts",
    "jardinier": "Entretien des espaces verts",
    "espaces verts": "Entretien des espaces verts",
    "elagage": "Entretien des espaces verts",
    "abattage": "Entretien des espaces verts",
    "paysagiste": "Entretien des espaces verts",
}


def sans_accents(texte: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texte.lower())
        if unicodedata.category(c) != "Mn"
    )


def normaliser_metier(valeur: Optional[str]) -> str:
    if not valeur:
        return "Dépannage & Multiservices"
    if valeur in METIERS_OFFICIELS:
        return valeur

    texte_propre = sans_accents(valeur)
    for cle, officiel in SYNONYMES_METIERS.items():
        if cle in texte_propre:
            return officiel

    return "Dépannage & Multiservices"


# ==============================================================================
# 3. SCHÉMAS PYDANTIC ALIGNÉS SUR SUPABASE & L'INTERFACE WEB
# ==============================================================================
class ArtisanItem(BaseModel):
    nom_atelier: str = Field(
        description="Nom réel de l'entreprise, de l'atelier ou de l'artisan (NE PAS mettre uniquement le nom du métier ; ex: 'SARL Climat Froid Alger' ou 'Atelier Plomberie Benali')"
    )
    metier: MetierOfficiel = Field(
        description="Catégorie officielle exacte parmi les 12 onglets du site"
    )
    wilaya: str = Field(
        description="Wilaya en Algérie (ex: Alger, Oran, Constantine, Blida, Sétif...)"
    )
    quartier: Optional[str] = Field(default=None, description="Quartier ou commune si précisé")
    telephone: Optional[str] = Field(default=None, description="Numéro algérien (05, 06, 07, 02, 03, 04...) si visible")
    description_service: str = Field(description="Résumé clair des prestations proposées et spécialités")
    lien_source: Optional[str] = Field(default=None, description="URL de la source")


class DemandeServiceItem(BaseModel):
    nom_client: str = Field(description="Nom ou organisme du demandeur (ou 'Client Ruche' si anonyme)")
    metier: MetierOfficiel = Field(
        description="Catégorie officielle exacte recherchée parmi les 12 onglets du site"
    )
    titre_besoin: str = Field(description="Titre court et précis du besoin de travaux")
    wilaya: str = Field(description="Wilaya en Algérie où se situent les travaux")
    quartier: Optional[str] = Field(default=None, description="Quartier ou commune")
    telephone: Optional[str] = Field(default=None, description="Numéro de téléphone du demandeur si visible")
    description: Optional[str] = Field(default=None, description="Détails de la demande de travaux")
    niveau_urgence: Optional[str] = Field(default="Normal", description="Urgent, Moyen ou Normal")
    budget_estime: Optional[str] = Field(default=None, description="Budget en DZD si mentionné")
    lien_source: Optional[str] = Field(default=None, description="URL de la publication")


class ExtractionResult(BaseModel):
    artisans: List[ArtisanItem] = Field(default_factory=list)
    demandes: List[DemandeServiceItem] = Field(default_factory=list)


# ==============================================================================
# 4. CHARGEMENT DYNAMIQUE DEPUIS `sources_services` (COLONNES EXACTES)
# ==============================================================================
def charger_sources_depuis_supabase() -> List[dict]:
    """
    Lit les colonnes exactes : nom_source, url_source, wilaya_default, quartier_defaut, actif.
    """
    sources_actives = []
    try:
        response = supabase.table("sources_services").select("*").eq("actif", True).execute()
        lignes = response.data or []

        for row in lignes:
            url_cible = (row.get("url_source") or "").strip()
            nom_source = (row.get("nom_source") or "").strip()
            wilaya_def = (row.get("wilaya_defaut") or "").strip()

            mots = []
            if url_cible:
                params = parse_qs(urlparse(url_cible).query)
                kw = params.get("keywords", []) + params.get("q", [])
                for k in kw:
                    mots.extend(k.split())

            if not mots and nom_source:
                # Nettoyer les parenthèses éventuelles du nom_source pour extraire les mots-clés
                propre = re.sub(r"[()/]", " ", nom_source)
                mots = [m for m in propre.split() if len(m) > 3]

            requete_recherche = " ".join(dict.fromkeys(mots)) if mots else nom_source
            if requete_recherche:
                sources_actives.append({
                    "mot_cle": requete_recherche,
                    "wilaya_default": wilaya_def or "Non précisée",
                })
    except Exception as e:
        print(f"[AVERTISSEMENT] Lecture `sources_services` : {e}")

    if not sources_actives:
        sources_actives = [
            {"mot_cle": "plombier", "wilaya_default": "Alger"},
            {"mot_cle": "electricien", "wilaya_default": "Alger"},
            {"mot_cle": "macon", "wilaya_default": "Alger"},
            {"mot_cle": "climatisation", "wilaya_default": "Alger"},
        ]

    print(f"[INFO] {len(sources_actives)} source(s) active(s) chargée(s) depuis `sources_services`.")
    return sources_actives


# ==============================================================================
# 5. COLLECTE MULTI-SOURCES (EL-ANNUAIRE + FLUX OUVERTS CIBLÉS)
# ==============================================================================
def nettoyer_html(texte: str) -> str:
    if not texte:
        return ""
    texte = re.sub(r"<script[^>]*>.*?</script>", " ", texte, flags=re.DOTALL | re.IGNORECASE)
    texte = re.sub(r"<style[^>]*>.*?</style>", " ", texte, flags=re.DOTALL | re.IGNORECASE)
    texte = re.sub(r"<[^>]+>", " ", texte)
    return re.sub(r"\s+", " ", texte).strip()


def collecter_donnees_ouvertes(sources: List[dict]) -> List[dict]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "fr-FR,fr;q=0.9",
    }
    donnees_brutes = []
    urls_vues = set()

    for src in sources:
        mot = src["mot_cle"]
        wilaya_def = src["wilaya_default"]
        premier_mot = mot.split()[0]

        # 1. Annuaire algérien actif (El-Annuaire)
        url_ann = f"https://www.el-annuaire.com/recherche?q={quote_plus(premier_mot)}"
        try:
            resp = requests.get(url_ann, headers=headers, timeout=12)
            if resp.status_code == 200 and len(resp.text) > 1000:
                texte_propre = nettoyer_html(resp.text)
                compteur_ann = 0
                for match in re.finditer(re.escape(premier_mot), texte_propre, re.IGNORECASE):
                    debut = max(0, match.start() - 120)
                    fin = min(len(texte_propre), match.end() + 380)
                    extrait = texte_propre[debut:fin]
                    if len(extrait) > 60:
                        donnees_brutes.append({
                            "source": url_ann,
                            "mot_cle": mot,
                            "wilaya_default": wilaya_def,
                            "extrait": extrait,
                        })
                        compteur_ann += 1
                        if compteur_ann >= 10:
                            break
        except Exception as e:
            print(f"[INFO ANNUAIRE] {url_ann} : {e}")

        requete_demandes = f'("cherche {premier_mot}" OR "besoin d un {premier_mot}" OR "recherche {premier_mot}" OR "devis {premier_mot}") Algérie'

        # 2. Flux RSS ouverts ciblant prestations, sociétés, contacts et demandes clients en Algérie
        requetes_rss = [
            f"https://news.google.com/rss/search?q={quote_plus(mot + ' Algérie (entreprise OR société OR service OR dépannage OR installation)')}&hl=fr&gl=DZ&ceid=DZ:fr",
            f"https://news.google.com/rss/search?q={quote_plus(mot + ' Algérie (appel d offres OR chantier OR travaux OR rénovation)')}&hl=fr&gl=DZ&ceid=DZ:fr",
            f"https://news.google.com/rss/search?q={quote_plus(requete_demandes)}&hl=fr&gl=DZ&ceid=DZ:fr",
            f"https://www.bing.com/news/search?q={quote_plus(mot + ' Algérie (05 OR 06 OR 07 OR service OR entreprise)')}&format=rss",
        ]

        for rss_url in requetes_rss:
            try:                
                resp = requests.get(rss_url, headers=headers, timeout=12)
                if resp.status_code == 200 and resp.text.strip():
                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:7]:
                        titre = nettoyer_html(item.findtext("title") or "")
                        lien = (item.findtext("link") or "").strip()
                        desc = nettoyer_html(item.findtext("description") or "")
                        if lien and lien not in urls_vues:
                            urls_vues.add(lien)
                            donnees_brutes.append({
                                "source": lien,
                                "mot_cle": mot,
                                "wilaya_default": wilaya_def,
                                "extrait": f"{titre} - {desc[:350]}",
                            })
            except Exception:
                pass

        time.sleep(0.8)

    print(f"[INFO] {len(donnees_brutes)} extraits bruts collectés.")
    return donnees_brutes


# ==============================================================================
# 6. ANALYSE PAR LOTS & CLASSIFICATION ANTI-SYNONYMES VIA GEMINI
# ==============================================================================
def analyser_lot_avec_gemini(lot: List[dict]) -> ExtractionResult:
    lot_json = json.dumps(lot, ensure_ascii=False)

    prompt = f"""
    Tu es l'extracteur de données de la plateforme algérienne "Ruche Artisan".
    Analyse les extraits web ci-dessous et extrais :
    1. Dans `artisans` : tout artisan, technicien, atelier ou société algérienne proposant des prestations de travaux, maintenance, hygiène ou aménagement en Algérie.
    2. Dans `demandes` : toute recherche de prestataire, besoin de travaux, chantier ou avis d'appel d'offres de travaux en Algérie.

    EXTRAITS COLLECTÉS :
    {lot_json}

    RÈGLES STRICTES DE CLASSIFICATION ET FORMATAGE :
    1. NOM DE L'ATELIER (`nom_atelier`) : Indique le nom réel de la société, de l'atelier ou de l'artisan trouvé dans le texte (ex: "EURL Hygiène Plus", "Entreprise Électricité & Climatisation", "Artisan Maçonnerie Moderne"). Ne mets jamais uniquement le mot-clé générique tout seul.
    2. CATÉGORIE MÉTIER (`metier`) — Choisis OBLIGATOIREMENT l'une des 12 valeurs exactes suivantes (sans synonyme) :
       - "Maçonnerie"
       - "Électricité"
       - "Plomberie"
       - "Peinture & Déco"
       - "Climatisation & Froid"
       - "Menuiserie Bois/Alu"
       - "Ferronnerie & Soudure"
       - "Carrelage & Faïence"
       - "Étanchéité & Toiture"
       - "Nettoyage" (regroupe obligatoirement : nettoyage, désinfection, dératisation, désinsectisation, hygiène 3D)
       - "Entretien des espaces verts" (regroupe obligatoirement : jardinage, entretien des espaces verts, élagage, abattage d'arbres, aménagement paysager)
       - "Dépannage & Multiservices" (uniquement si aucun des 11 métiers précédents ne correspond)
    3. WILAYA (`wilaya`) : Normalise le nom de la wilaya algérienne (ex: "Alger", "Oran", "Blida", "Constantine", "Sétif"...). Si non précisée dans le texte, utilise `wilaya_default` ou "Non précisée".
    4. TÉLÉPHONE (`telephone`) : Extrais les numéros algériens (05XX..., 06XX..., 07XX..., 021..., 031..., 041..., +213...) uniquement s'ils figurent explicitement dans le texte. Ne les invente jamais.
    5. LIEN SOURCE (`lien_source`) : Copie la valeur `source` de l'extrait.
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
# 7. ENREGISTREMENT DANS SUPABASE AVEC DOUBLE VÉRIFICATION DU MÉTIER
# ==============================================================================
def sauvegarder_dans_supabase(resultat: ExtractionResult):
    artisans_ajoutes = 0
    demandes_ajoutees = 0

    for art in resultat.artisans:
        metier_valide = normaliser_metier(art.metier)
        nom_propre = (art.nom_atelier or f"Atelier {metier_valide}").strip()[:150]
        if nom_propre.lower() == metier_valide.lower():
            nom_propre = f"Prestataire {metier_valide} ({art.wilaya})"[:150]

        payload = {
            "nom_atelier": nom_propre,
            "metier": metier_valide,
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
                check = (
                    supabase.table("artisans")
                    .select("id")
                    .eq("nom_atelier", payload["nom_atelier"])
                    .eq("wilaya", payload["wilaya"])
                    .execute()
                )
                if check.data:
                    existe = True

            if not existe:
                supabase.table("artisans").insert(payload).execute()
                artisans_ajoutes += 1
        except Exception as e:
            print(f"[ERREUR SUPABASE - ARTISAN] {nom_propre} : {e}")

    for dem in resultat.demandes:
        metier_valide = normaliser_metier(dem.metier)
        payload = {
            "nom_client": (dem.nom_client or "Client Ruche")[:150],
            "telephone": dem.telephone[:30] if dem.telephone else None,
            "wilaya": (dem.wilaya or "Non précisée")[:50],
            "quartier": dem.quartier[:100] if dem.quartier else None,
            "metier": metier_valide,
            "titre_besoin": (dem.titre_besoin or "Demande de travaux")[:150],
            "description": dem.description,
            "niveau_urgence": (dem.niveau_urgence or "Normal")[:50],
            "budget_estime": dem.budget_estime[:50] if dem.budget_estime else None,
            "lien_source": dem.lien_source,
            "statut": "ouverte",
        }
        try:
            existe = False
            check = (
                supabase.table("demandes_services")
                .select("id")
                .eq("titre_besoin", payload["titre_besoin"])
                .eq("wilaya", payload["wilaya"])
                .execute()
            )
            if check.data:
                existe = True

            if not existe:
                supabase.table("demandes_services").insert(payload).execute()
                demandes_ajoutees += 1
        except Exception as e:
            print(f"[ERREUR SUPABASE - DEMANDE] {dem.titre_besoin} : {e}")

    return artisans_ajoutes, demandes_ajoutees


# ==============================================================================
# 8. EXÉCUTION PRINCIPALE
# ==============================================================================
def main():
    print("=== Démarrage du robot Ruche Artisan (Classification Anti-Synonymes + Gemini) ===")
    
    sources = charger_sources_depuis_supabase()
    donnees = collecter_donnees_ouvertes(sources)
    resultat = analyser_avec_gemini(donnees)
    
    print(f"   -> Extraits pertinents : {len(resultat.artisans)} artisans, {len(resultat.demandes)} demandes.")
    
    if resultat.artisans or resultat.demandes:
        n_art, n_dem = sauvegarder_dans_supabase(resultat)
        print(f"=== Terminé ! Bilan : +{n_art} artisans | +{n_dem} demandes ajoutés ===")
    else:
        print("=== Terminé ! Aucune nouvelle annonce enregistrée ===")


if __name__ == "__main__":
    main()
