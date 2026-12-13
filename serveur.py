import os
import unicodedata
import json
import math
import time
import base64
from http.server import HTTPServer, SimpleHTTPRequestHandler
from supabase import create_client
from google import genai

ID_PROJET_SUPABASE = "zbujqmalfrncbkcqtfhy"
SUPABASE_URL = f"https://{ID_PROJET_SUPABASE}.supabase.co"
SUPABASE_KEY = (os.environ.get("SUPABASE_KEY") or "").strip()
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()

print(f"DEBUG CONFIG -> URL: {SUPABASE_URL} | KEY debut: {SUPABASE_KEY[:12]}... | GEMINI: {bool(GEMINI_API_KEY)}", flush=True)

supabase = create_client(SUPABASE_URL, SUPABASE_KEY) if SUPABASE_KEY else None
client_ia = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

def calculer_distance_km(lat1, lon1, lat2, lon2):
    try:
        R = 6371.0
        phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
        dphi = math.radians(float(lat2) - float(lat1))
        dlambda = math.radians(float(lon2) - float(lon1))
        a = math.sin(dphi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2)**2
        return round(2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)
    except Exception:
        return 0.0

def verifier_moderation_ia(texte, image_base64=""):
    if not client_ia:
        return True, ""
    try:
        prompt = (
            "Tu es le modérateur de 'Ruche Artisan' en Algérie (mise en relation travaux, bâtiment, dépannage). "
            "Vérifie si ce contenu est légitime et respectueux (pas d'insultes, pas de contenu illégal, sexuel, politique ou spam). "
            f"Texte : '{texte}'. Réponds UNIQUEMENT par 'OK' ou 'REFUS: motif court'."
        )
        rep = client_ia.models.generate_content(model="gemini-3.5-flash-lite", contents=prompt)
        decision = rep.text.strip()
        if decision.upper().startswith("REFUS"):
            return False, decision.replace("REFUS:", "").strip()
        return True, ""
    except Exception:
        return True, ""
def normaliser_metier_filtre(val):
    if not val:
        return ""
    texte = "".join(
        c for c in unicodedata.normalize("NFD", str(val).lower())
        if unicodedata.category(c) != "Mn"
    )
    texte = texte.replace("&", " et ")
    return " ".join(texte.split()).strip()
    
class ServeurRucheArtisan(SimpleHTTPRequestHandler):
    def envoyer_json(self, code, donnees):
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        self.wfile.write(json.dumps(donnees, ensure_ascii=False).encode('utf-8'))

    def do_POST(self):
        longueur = int(self.headers.get('Content-Length', 0))
        corps = self.rfile.read(longueur).decode('utf-8') if longueur > 0 else "{}"
        donnees = json.loads(corps)

        if self.path == '/api/recherche':
            try:
                mode = donnees.get('mode', 'demandes')
                lat_u = float(donnees.get('lat', 35.6971))
                lon_u = float(donnees.get('lon', -0.6308))
                rayon = float(donnees.get('rayon', 5000))
                mot_cle = donnees.get('mot_cle', '').lower().strip()
                wilayas = donnees.get('wilayas', [])
                metier_filtre = donnees.get('metier', '').strip()
                metier_norm = normaliser_metier_filtre(metier_filtre)

                table_cible = "demandes_services" if mode == 'demandes' else "artisans"
                requete = supabase.table(table_cible).select("*").order("created_at", desc=True)
                if mode == 'demandes':
                    requete = requete.eq("statut", "Ouverte")

                rep = requete.execute()
                resultats = []

                for item in (rep.data or []):
                    w_item = item.get("wilaya", "")
                    if wilayas and w_item not in wilayas:
                        continue

                    if metier_norm and metier_norm != "tous":
                        m_item_norm = normaliser_metier_filtre(item.get("metier", ""))
                        if metier_norm not in m_item_norm and m_item_norm not in metier_norm:
                            continue

                    dist = calculer_distance_km(lat_u, lon_u, item.get("latitude", lat_u), item.get("longitude", lon_u))
                    if not wilayas and rayon < 4000 and dist > rayon:
                        continue

                    texte_global = " ".join([
                        str(item.get("titre_besoin", "")),
                        str(item.get("nom_atelier", "")),
                        str(item.get("description", "")),
                        str(item.get("description_service", "")),
                        str(item.get("metier", "")),
                        str(item.get("quartier", ""))
                    ]).lower()

                    if mot_cle and mot_cle not in texte_global:
                        continue

                    item["distance_km"] = dist
                    resultats.append(item)

                self.envoyer_json(200, resultats)           
                except Exception as e:
                print("ERREUR RECHERCHE:", e, flush=True)
                self.envoyer_json(400, {"erreur": str(e)})
            return

        if self.path == '/api/publier-demande':
            try:
                nom_client = donnees.get('nom_client', '').strip()
                titre = donnees.get('titre_besoin', '').strip()
                code_pin = str(donnees.get('code_pin', '')).strip()
                if len(code_pin) < 4:
                    self.envoyer_json(400, {"succes": False, "erreur": "Choisissez un code PIN de 4 chiffres minimum."})
                    return

                ok, motif = verifier_moderation_ia(f"{titre} - {donnees.get('description', '')}")
                if not ok:
                    self.envoyer_json(403, {"succes": False, "erreur": motif})
                    return

                url_photo = ""
                img_b64 = donnees.get('image_base64', '')
                if img_b64 and "," in img_b64:
                    entete, contenu = img_b64.split(",", 1)
                    ext = "png" if "png" in entete else "jpg"
                    nom_f = f"demande_{int(time.time())}.{ext}"
                    supabase.storage.from_("photos_chantiers").upload(
                        path=nom_f, file=base64.b64decode(contenu),
                        file_options={"content-type": f"image/{ext}"}
                    )
                    url_photo = supabase.storage.from_("photos_chantiers").get_public_url(nom_f)

                supabase.table("demandes_services").insert({
                    "nom_client": nom_client,
                    "telephone": donnees.get('telephone', '').strip(),
                    "wilaya": donnees.get('wilaya', '31 - Oran'),
                    "quartier": donnees.get('quartier', '').strip(),
                    "latitude": float(str(donnees.get('latitude', 35.6971)).replace(',', '.')),
                    "longitude": float(str(donnees.get('longitude', -0.6308)).replace(',', '.')),
                    "metier": donnees.get('metier', 'Dépannage & Multiservices'),
                    "titre_besoin": titre,
                    "description": donnees.get('description', '').strip(),
                    "niveau_urgence": donnees.get('niveau_urgence', 'Normal'),
                    "budget_estime": donnees.get('budget_estime', '').strip(),
                    "url_photo": url_photo,
                    "lien_source": f"direct_demande_{int(time.time())}",
                    "code_pin": code_pin,
                    "statut": "Ouverte"
                }).execute()
                self.envoyer_json(200, {"succes": True})
            except Exception as e:
                self.envoyer_json(400, {"succes": False, "erreur": str(e)})
            return

        if self.path == '/api/publier-artisan':
            try:
                nom_atelier = donnees.get('nom_atelier', '').strip()
                code_pin = str(donnees.get('code_pin', '')).strip()
                if len(code_pin) < 4:
                    self.envoyer_json(400, {"succes": False, "erreur": "Choisissez un code PIN de 4 chiffres minimum."})
                    return

                ok, motif = verifier_moderation_ia(f"{nom_atelier} - {donnees.get('description_service', '')}")
                if not ok:
                    self.envoyer_json(403, {"succes": False, "erreur": motif})
                    return

                url_photo = ""
                img_b64 = donnees.get('image_base64', '')
                if img_b64 and "," in img_b64:
                    entete, contenu = img_b64.split(",", 1)
                    ext = "png" if "png" in entete else "jpg"
                    nom_f = f"artisan_{int(time.time())}.{ext}"
                    supabase.storage.from_("photos_chantiers").upload(
                        path=nom_f, file=base64.b64decode(contenu),
                        file_options={"content-type": f"image/{ext}"}
                    )
                    url_photo = supabase.storage.from_("photos_chantiers").get_public_url(nom_f)

                supabase.table("artisans").insert({
                    "nom_atelier": nom_atelier,
                    "metier": donnees.get('metier', 'Dépannage & Multiservices'),
                    "wilaya": donnees.get('wilaya', '31 - Oran'),
                    "quartier": donnees.get('quartier', '').strip(),
                    "telephone": donnees.get('telephone', '').strip(),
                    "latitude": float(str(donnees.get('latitude', 35.6971)).replace(',', '.')),
                    "longitude": float(str(donnees.get('longitude', -0.6308)).replace(',', '.')),
                    "description_service": donnees.get('description_service', '').strip(),
                    "url_photo": url_photo,
                    "lien_source": f"direct_artisan_{int(time.time())}",
                    "code_pin": code_pin,
                    "verifie": True
                }).execute()
                self.envoyer_json(200, {"succes": True})
            except Exception as e:
                self.envoyer_json(400, {"succes": False, "erreur": str(e)})
            return

        if self.path == '/api/cloturer-annonce':
            try:
                type_cible = donnees.get('type_cible', 'demande')
                annonce_id = donnees.get('id')
                code_pin = str(donnees.get('code_pin', '')).strip()
                table = "demandes_services" if type_cible == 'demande' else "artisans"
                rep = supabase.table(table).select("code_pin").eq("id", annonce_id).execute()
                if not rep.data or rep.data[0].get("code_pin") != code_pin:
                    self.envoyer_json(403, {"succes": False, "erreur": "Code PIN incorrect."})
                    return
                supabase.table(table).delete().eq("id", annonce_id).execute()
                self.envoyer_json(200, {"succes": True})
            except Exception as e:
                self.envoyer_json(400, {"succes": False, "erreur": str(e)})
            return

        if self.path == '/api/noter-artisan':
            try:
                artisan_id = donnees.get('artisan_id')
                note = int(donnees.get('note', 5))
                commentaire = donnees.get('commentaire', '').strip()
                empreinte = donnees.get('empreinte_client', '')

                ok, motif = verifier_moderation_ia(commentaire)
                if not ok:
                    self.envoyer_json(403, {"succes": False, "erreur": motif})
                    return

                deja = supabase.table("avis_artisans").select("id").eq("artisan_id", artisan_id).eq("empreinte_client", empreinte).execute()
                if deja.data:
                    self.envoyer_json(400, {"succes": False, "erreur": "Vous avez déjà évalué cet artisan."})
                    return

                supabase.table("avis_artisans").insert({
                    "artisan_id": artisan_id,
                    "note": note,
                    "commentaire": commentaire,
                    "empreinte_client": empreinte
                }).execute()

                tous = supabase.table("avis_artisans").select("note").eq("artisan_id", artisan_id).execute().data or []
                moy = round(sum(a["note"] for a in tous) / len(tous), 1)
                supabase.table("artisans").update({"note_moyenne": moy, "total_avis": len(tous)}).eq("id", artisan_id).execute()
                self.envoyer_json(200, {"succes": True})
            except Exception as e:
                self.envoyer_json(400, {"succes": False, "erreur": str(e)})
            return

        if self.path == '/api/avis-artisan':
            try:
                rep = supabase.table("avis_artisans").select("*").eq("artisan_id", donnees.get('artisan_id')).order("created_at", desc=True).execute()
                self.envoyer_json(200, rep.data or [])
            except Exception:
                self.envoyer_json(200, [])
            return

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 10000))
    print(f"🐝 Serveur Ruche Artisan démarré sur le port {port}")
    HTTPServer(('0.0.0.0', port), ServeurRucheArtisan).serve_forever()
