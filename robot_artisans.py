import os
import json
import time
import asyncio
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright
from supabase import create_client
from google import genai

ID_PROJET_SUPABASE = "zbujqmalfrncbkcqtfhy"
SUPABASE_URL = f"https://{ID_PROJET_SUPABASE}.supabase.co"
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
client_ia = genai.Client(api_key=GEMINI_API_KEY)

METIERS_VALIDES = [
    "Maçonnerie", "Électricité", "Plomberie", "Peinture & Déco",
    "Climatisation & Froid", "Menuiserie Bois/Alu", "Ferronnerie & Soudure",
    "Carrelage & Faïence", "Étanchéité & Toiture", "Dépannage & Multiservices"
]

def analyser_annonces_avec_ia(texte_page, nom_source, wilaya_defaut, quartier_defaut):
    prompt = f"""
    Tu es un extracteur expert pour 'Ruche Artisan', une plateforme de mise en relation entre demandeurs de services et artisans en Algérie.
    Analyse le texte brut extrait de la source '{nom_source}' (Wilaya par défaut: {wilaya_defaut}, Quartier: {quartier_defaut}).

    Extrais UNIQUEMENT les vraies annonces liées aux travaux, dépannages, bâtiment ou artisanat. Ignore les publicités génériques, menus et spams.
    Pour chaque annonce trouvée, classe-la dans l'une des deux catégories :
    - "DEMANDE" : un particulier ou client cherche un artisan ou une intervention.
    - "OFFRE" : un artisan ou technicien propose ses services.

    Réponds STRICTEMENT en JSON valide (une liste d'objets) avec les champs suivants :
    [
      {{
        "type": "DEMANDE" ou "OFFRE",
        "nom_contact": "Nom du client ou de l'atelier/artisan (ou 'Particulier' / 'Artisan local')",
        "metier": "Choisir parmi : {', '.join(METIERS_VALIDES)}",
        "titre": "Titre court et clair du besoin ou du service",
        "description": "Résumé utile (détails, expérience, disponibilité)",
        "wilaya": "Format 'XX - NomWilaya' (ex: '31 - Oran', '16 - Alger') ou '{wilaya_defaut}' si non précisé",
        "quartier": "Commune ou quartier précis ou '{quartier_defaut}'",
        "telephone": "Numéro algérien détecté (ex: 0550123456) ou chaîne vide ''",
        "urgence": "Urgent" si le texte mentionne urgence/fuite/panne immédiate, sinon "Normal",
        "budget_ou_tarif": "Prix ou mention 'Sur devis' si indiqué, sinon ''"
      }}
    ]

    Texte à analyser :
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

async def aspirer_page(url):
    async with async_playwright() as p:
        navigateur = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"]
        )
        contexte = await navigateur.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            viewport={"width": 1366, "height": 768},
            locale="fr-FR"
        )
        await contexte.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page = await contexte.new_page()
        try:
            print(f"🌐 Navigation vers : {url}")
            await page.goto(url, timeout=60000, wait_until="networkidle")
            await page.wait_for_timeout(6000)
            for _ in range(3):
                await page.mouse.wheel(0, 1500)
                await page.wait_for_timeout(1500)
            html = await page.content()
            soupe = BeautifulSoup(html, "html.parser")
            for tag in soupe(["script", "style", "noscript"]):
                tag.decompose()
            texte = "\n".join([ligne.strip() for ligne in soupe.get_text("\n").splitlines() if len(ligne.strip()) > 3])
            print(f"📄 Longueur texte extrait : {len(texte)} caractères")
            return texte
        except Exception as e:
            print(f"❌ Erreur navigation sur {url} : {e}")
            return ""
        finally:
            await navigateur.close()

async def executer_robot():
    print("🐝 Démarrage du robot d'extraction Ruche Artisan...")
    rep_sources = supabase.table("sources_services").select("*").eq("actif", True).execute()
    sources = rep_sources.data or []

    if not sources:
        print("ℹ️ Aucune source active dans 'sources_services'. Ajoutez des URLs Ouedkniss ou Facebook dans Supabase.")
        return

    for src in sources:
        url = src["url_source"]
        nom = src["nom_source"]
        wilaya_def = src.get("wilaya_defaut", "31 - Oran")
        quartier_def = src.get("quartier_defaut", "Oran")
        lat = src.get("latitude", 35.6971)
        lon = src.get("longitude", -0.6308)

        texte_brut = await aspirer_page(url)
        if len(texte_brut) < 80:
            print(f"⚠️ Contenu trop court ou bloqué pour {nom}.")
            continue

        annonces = analyser_annonces_avec_ia(texte_brut, nom, wilaya_def, quartier_def)
        print(f"🔍 {len(annonces)} annonce(s) pertinente(s) détectée(s) sur {nom}.")

        for item in annonces:
            type_ann = item.get("type", "").upper()
            titre = item.get("titre", "").strip()
            if not titre:
                continue

            identifiant_source = f"{url}#{titre[:40].lower().replace(' ', '_')}"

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
                    print(f"  ✅ [DEMANDE] {titre}")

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
                    print(f"  🛠️ [OFFRE ARTISAN] {item.get('nom_contact')} ({item.get('metier')})")
            except Exception as e:
                print(f"  ⚠️ Doublon ou erreur insertion : {e}")

if __name__ == "__main__":
    asyncio.run(executer_robot())
