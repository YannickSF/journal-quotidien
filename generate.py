#!/usr/bin/env python3
"""Journal quotidien : agrège agenda, météo et flux RSS, plus mot du jour et
quiz, puis génère un journal au style grand quotidien (une en cartes et
encarts, chaque thématique sur sa propre page en 2 à 3 pages max) en HTML + PDF +
EPUB, avec une édition e-ink à fort contraste.

À déposer à la racine d'un dépôt GitHub (ex. journal-quotidien) et à lancer
chaque matin via GitHub Actions. Les fichiers sont publiés dans docs/ et servis
par GitHub Pages.

Dépendances (requirements.txt) :
    feedparser==6.0.11
    requests==2.32.3
    weasyprint==63.1
    ebooklib==0.19
    google-api-python-client==2.149.0
    google-auth==2.35.0
    mistralai==1.4.0   # optionnel, pour les résumés IA

Secrets/actions attendus :
    GOOGLE_CREDENTIALS : JSON du compte de service (Calendar en lecture)
    MISTRAL_API_KEY    : optionnel, active les quiz et résumés IA
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import feedparser
import requests

TZ = timezone(timedelta(hours=-4))  # America/Guadeloupe (pas d'heure d'été)
TODAY = datetime.now(TZ).date()

# ----------------------------------------------------------------- config ---

CONFIG = {
    "titre": "The Daily Vision",
    # Numéro d'édition affiché dans la manchette (fixe)
    "numero": 111,
    "sous_titre": f"Édition du {TODAY.strftime('%A %d %B %Y')}",
    "ville": "Vieux-Fort, Guadeloupe",
    "lat": 15.996, "lon": -61.72,
    # Ton adresse Gmail : le calendrier à lire (le compte de service doit y
    # avoir été ajouté en "Voir tous les détails"). PAS "primary", qui
    # désignerait le calendrier (vide) du compte de service.
    "calendrier_id": "yannick.feler@gmail.com",
    # Densité : "compact" (~10 min), "standard" (~20 min), "extended" (~30 min)
    "densite": "standard",
    # Flux (URL) où le filtre « article en français » ne s'applique pas
    "flux_sans_filtre_langue": ["hnrss.org", "esa.int"],
    # Inclure les images des articles (photo RSS ou og:image du site)
    "images": True,
    # Récupérer le texte complet des articles depuis le site source
    "recuperer_texte": True,
    "longueur_article": 3500,   # caractères max par article dans les pages
    "flux_rss": {
        "Guadeloupe / Antilles": [
            "https://la1ere.francetvinfo.fr/guadeloupe/rss",
            "https://la1ere.francetvinfo.fr/martinique/rss",
            "https://www.rciguadeloupe.fr/rss.xml",
            "https://www.guadeloupe.gouv.fr/syndication/flux/rss_feed_72",
        ],
        "Tech & IA": [
            "https://www.lemondeinformatique.fr/rss/rss.xml",
            "https://www.numerama.com/feed/",
            "https://nextinpact.com/rss",
            # Hacker News : les articles à 100+ points, anglophones
            "https://hnrss.org/frontpage?points=100",
        ],
        "Sciences": [
            "https://www.science-et-vie.com/feed",
            "https://www.futura-sciences.com/rss/actualites.xml",
            "https://lejournal.cnrs.fr/rss",
        ],
        "Biologie & santé": [
            "https://www.inserm.fr/actualite/feed/",
            "https://presse.inserm.fr/feed/",
        ],
        "Espace": [
            "https://www.air-cosmos.com/rss",
            # ESA : actualités spatiales, en anglais (filtre désactivé)
            "https://www.esa.int/rssfeed/Our_Activities/Space_News",
        ],
    },
}

# Densité : nombre d'articles par page thématique et longueur des résumés
DENSITES = {
    "compact":   {"articles": 4, "resume": 150},
    "standard":  {"articles": 4, "resume": 300},
    "extended":  {"articles": 6, "resume": 450},
}

# Devises du jour : une phrase de motivation différente chaque jour
DEVISES = [
    "Un café, une page, et la journée peut commencer.",
    "Bien lire, c'est déjà bien agir.",
    "Chaque matin est une page blanche.",
    "L'information calme vaut mieux que le bruit du monde.",
    "Un bon journal rend la journée plus claire.",
    "Lire, c'est voyager sans bouger de chez soi.",
    "La curiosité d'aujourd'hui fait la sagesse de demain.",
    "Peu de bruit, beaucoup de sens.",
    "Un esprit nourri rend la journée plus légère.",
    "Commencez par ce qui compte vraiment.",
    "La connaissance s'allume une page à la fois.",
    "Aujourd'hui, choisissez d'être informé.",
]

# Banque de mots du jour : un mot différent chaque jour, en cyclant sur la liste
MOTS_DU_JOUR = [
    ("sérendipité", "Heureuse découverte faite par hasard, au détour d'une recherche."),
    ("iatrogénie", "Effet indésirable causé par un soin ou un médicament lui-même."),
    ("latence", "Retard entre une action et son effet visible dans un système."),
    ("obsolescence", "État de ce qui devient périmé, dépassé ou hors d'usage."),
    ("rhizome", "Tige souterraine qui se propage en réseau, sans centre défini."),
    ("quintessence", "Ce qu'il y a de plus pur et de plus essentiel dans une chose."),
    ("palimpseste", "Manuscrit dont on a effacé l'écriture pour écrire par-dessus."),
    ("empirique", "Qui provient de l'observation et de l'expérience, non de la théorie."),
    ("ubiquité", "Faculté d'être partout à la fois, réelle ou ressentie."),
    ("heuristique", "Méthode pratique, approximative mais rapide, pour trouver une solution."),
    ("vestige", "Trace, reste matériel d'un passé disparu."),
    ("éphémère", "Qui ne dure qu'un temps très court."),
]

# ------------------------------------------------------------ services API ---

def meteo() -> dict:
    """Météo du jour via Open-Meteo, sans clé API."""
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={CONFIG['lat']}&longitude={CONFIG['lon']}"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,"
           "weathercode&timezone=America%2FGuadeloupe&forecast_days=1")
    d = requests.get(url, timeout=30).json()["daily"]
    return {"tmax": d["temperature_2m_max"][0], "tmin": d["temperature_2m_min"][0],
            "pluie": d["precipitation_sum"][0], "code": d["weathercode"][0]}


def google_service(scope: str):
    """Client Google authentifié depuis le secret GOOGLE_CREDENTIALS."""
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        json.loads(base64.b64decode(os.environ["GOOGLE_CREDENTIALS"]).decode())
        if not os.environ["GOOGLE_CREDENTIALS"].strip().startswith("{")
        else json.loads(os.environ["GOOGLE_CREDENTIALS"]),
        scopes=[scope])
    return creds


def agenda() -> list[dict]:
    """Événements du jour au calendrier Google."""
    try:
        from googleapiclient.discovery import build
        svc = build("calendar", "v3", credentials=google_service(
            "https://www.googleapis.com/auth/calendar.readonly"))
        debut = datetime.now(TZ).replace(hour=0, minute=0, second=0)
        res = svc.events().list(
            calendarId=CONFIG["calendrier_id"], timeMin=debut.isoformat(),
            timeMax=(debut + timedelta(days=1)).isoformat(),
            singleEvents=True, orderBy="startTime").execute()
        events = []
        for e in res.get("items", []):
            heure = e["start"].get("dateTime", e["start"].get("date"))
            heure = heure[11:16] if "T" in heure else "journée"
            events.append({"heure": heure, "titre": e.get("summary", "(sans titre)")})
        print(f"[info] agenda : {len(events)} événement(s) aujourd'hui "
              f"(calendrier {CONFIG['calendrier_id']})", file=sys.stderr)
        return events
    except Exception as exc:
        print(f"[warn] agenda indisponible : {exc}", file=sys.stderr)
        return []


def devise_du_jour() -> str:
    """Une phrase de motivation, changée chaque jour de façon déterministe."""
    return DEVISES[TODAY.timetuple().tm_yday % len(DEVISES)]


def mot_du_jour() -> dict | None:
    """Un mot et sa définition, choisis de façon déterministe selon la date."""
    if not MOTS_DU_JOUR:
        return None
    mot, definition = MOTS_DU_JOUR[TODAY.timetuple().tm_yday % len(MOTS_DU_JOUR)]
    return {"mot": mot, "definition": definition}


def quiz_du_matin() -> dict | None:
    """Question de quiz générée par Mistral (requiert MISTRAL_API_KEY)."""
    if not os.environ.get("MISTRAL_API_KEY"):
        return None
    try:
        from mistralai import Mistral
        rep = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        out = rep.chat.complete(
            model="mistral-small-latest",
            messages=[{"role": "user", "content":
                       "Pose une seule question de culture générale (tech, sciences ou "
                       "géographie des Antilles) avec 4 choix A/B/C/D, puis donne la "
                       "bonne réponse. Format strict sur deux lignes :\n"
                       "QUESTION ?\\nA) ... B) ... C) ... D) ...\\nREPONSE : X) ..."}])
        txt = out.choices[0].message.content.strip()
        question, reponse = txt, txt
        if "REPONSE" in txt:
            morceaux = txt.split("REPONSE")
            question, reponse = morceaux[0].strip(), ("REPONSE" + morceaux[1]).strip()
        return {"question": question, "reponse": reponse}
    except Exception as exc:
        print(f"[warn] quiz indisponible : {exc}", file=sys.stderr)
        return None

# ---------------------------------------------------------------- articles ---

# Mots-outils typiques pour détecter la langue d'un article
_MOTS_FR = (" le ", " la ", " les ", " des ", " une ", " et ", " est ", " dans ",
            " pour ", " avec ", " sur ", " qui ", " que ", " pas ", " plus ",
            " nous ", " vous ", " ont ", " été ", " leur ", " cette ")
_MOTS_EN = (" the ", " and ", " of ", " to ", " in ", " is ", " that ", " for ",
            " with ", " this ", " are ", " from ", " has ", " have ", " was ", " will ")
# Boilerplate à éliminer des textes récupérés
_BOILERPLATE = [
    r"lire la suite.{0,20}", r"continue reading.{0,20}", r"read more.{0,20}",
    r"click here.{0,20}", r"en savoir plus.{0,30}",
    r"accepter.{0,20}cookie.{0,40}", r"cookie[s]?.{0,60}consent.{0,60}",
    r"se connecter", r"s?abonnez[- ]vous.{0,60}", r"newsletter.{0,80}",
    r"partager.{0,20}sur", r"suivez[- ]nous.{0,40}", r"tous droits r[ée]serv[ée]s",
    r"publicit[ée]{0,20}", r"mentions l[ée]gales.{0,40}", r"politique de confidentialit[ée]",
    r"your email address", r"sign up", r"subscribe to",
    # bandeaux cookies / consentement (anglais et français), bornés à la phrase
    r"we use cookies[^.]{0,120}", r"this (website|site|page) uses cookies[^.]{0,120}",
    r"cookies? (help us|allow us|enable us|are used)[^.]{0,120}",
    r"accept(ed|ing)? all[^.]{0,60}cookies?", r"agree[^.]{0,60}cookies?",
    r"by (clicking|continuing|browsing|using this|closing this)[^.]{0,60}cookies?",
    r"(manage|customi[sz]e|adjust|configure)[^.]{0,40}cookies?",
    r"cookie (policy|preferences|settings|consent|banner|declaration)",
    r"learn more (about|on) (our|these|the) cookies?",
    r"our partners[^.]{0,100}", r"privacy (policy|notice|choices)",
    r"terms of (use|service|sale)", r"GDPR", r"CCPA", r"RGPD",
    r"tout accepter", r"tout refuser", r"refuser tout", r"j\u2019accepte", r"j'accepte",
    r"en poursuivant[^.]{0,60}cookies?", r"acceptez nos cookies",
    r"g[ée]rez vos cookies", r"param[èe]tres des cookies", r"consentement aux cookies",
]


def _est_francais(texte: str) -> bool:
    """Détection heuristique : un article est retenu si le français domine."""
    t = " " + texte.lower() + " "
    fr = sum(t.count(m) for m in _MOTS_FR)
    en = sum(t.count(m) for m in _MOTS_EN)
    return fr >= en and fr >= 2


def _nettoie(texte: str) -> str:
    """Nettoyage maximal : entités HTML, balises résiduelles, boilerplate,
    espaces multiples. Renvoie un texte brut propre."""
    # entités HTML (deux passes pour les encodages doubles &amp;eacute;)
    for _ in range(2):
        texte = html.unescape(texte)
    # balises et scripts résiduels, commentaires HTML
    texte = re.sub(r"<!--.*?-->", " ", texte, flags=re.S)
    texte = re.sub(r"<(script|style|iframe)[^>]*>.*?</\1>", " ", texte,
                   flags=re.S | re.I)
    texte = re.sub(r"<br\s*/?>", "\n", texte, flags=re.I)
    texte = re.sub(r"<[^>]+>", " ", texte)
    # boilerplate editorial et technique
    bas = "|".join(_BOILERPLATE)
    texte = re.sub(bas, " ", texte, flags=re.I)
    # caractères parasites et espaces
    texte = re.sub(r"[\u200b\u200e\u2028\u2029\xa0]", " ", texte)
    texte = re.sub(r"[ \t]+", " ", texte)
    texte = re.sub(r" ?\n ?", "\n", texte)
    texte = re.sub(r"\n{2,}", "\n", texte)
    return texte.strip()


def _image_rss(e) -> str | None:
    """Image de l'article depuis les métadonnées RSS (media, enclosures)."""
    for source in (getattr(e, "media_thumbnail", None) or [],
                   getattr(e, "media_content", None) or []):
        for m in source:
            url = m.get("url") if isinstance(m, dict) else None
            if url and (".jpg" in url or ".jpeg" in url or ".png" in url or ".webp" in url):
                return url
    for piece in getattr(e, "enclosures", None) or []:
        if str(piece.get("type", "")).startswith("image"):
            return piece.get("href")
    return None


def _texte_complet(url: str, secours: str) -> tuple[str, str | None]:
    """Récupère le texte de l'article (priorité au contenu RSS enrichi, sinon
    télécharge la page) et son image og:image si disponible."""
    if not CONFIG["recuperer_texte"]:
        return secours, None
    try:
        page = requests.get(url, timeout=20,
                            headers={"User-Agent": "Mozilla/5.0 (journal perso)"}).text
        image = None
        m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                      page, re.I)
        if not m:
            m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image',
                          page, re.I)
        if m and m.group(1).startswith("http"):
            image = m.group(1)
        page = re.sub(r"<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>",
                      "", page, flags=re.S | re.I)
        paragraphes = re.findall(r"<p[^>]*>(.*?)</p>", page, flags=re.S | re.I)
        texte = " ".join(_nettoie(p) for p in paragraphes if len(p) > 60)
        texte = re.sub(r"\s+", " ", texte).strip()
        texte = texte[:CONFIG["longueur_article"]] if len(texte) > 200 else secours
        return texte, image
    except Exception:
        return secours, None


def flux_rss() -> dict[str, list[dict]]:
    """Récupère les articles de chaque flux, selon la densité. La sélection
    alterne entre les flux d'une même section (round-robin) pour garantir
    la diversité des sources, puis trie par date."""
    dens = DENSITES.get(CONFIG["densite"], DENSITES["standard"])
    sections = {}
    for section, urls in CONFIG["flux_rss"].items():
        # 1. candidats filtrés, par flux
        par_flux = []
        for url in urls:
            flux = feedparser.parse(url)
            titre_flux = flux.feed.get("title", url)
            exempt = any(m in url for m in CONFIG["flux_sans_filtre_langue"])
            cands = []
            for e in flux.entries[:dens["articles"] * 3]:
                date_pub = None
                if getattr(e, "published", None):
                    try:
                        date_pub = parsedate_to_datetime(e.published)
                    except Exception:
                        pass
                titre = _nettoie(re.sub("<[^>]+>", " ", e.get("title", "")))
                resume = _nettoie(e.get("summary", ""))
                resume = re.sub(r"\s+", " ", resume)[:dens["resume"]].strip()
                contenu = ""
                if getattr(e, "content", None):
                    contenu = re.sub(r"\s+", " ", _nettoie(e.content[0].value)).strip()
                texte = contenu or resume
                # filtre : français uniquement (sauf flux exemptés,
                # ex. Hacker News ou ESA), texte exploitable, propre
                if not titre:
                    continue
                if not exempt and not _est_francais(titre + " " + texte):
                    continue
                if len(_nettoie(texte)) < 120:
                    continue
                cands.append({
                    "titre": titre,
                    "resume": resume,
                    "texte": re.sub(r"\s+", " ", texte).strip(),
                    "lien": e.get("link", ""),
                    "source": titre_flux,
                    "date": date_pub,
                    "image": _image_rss(e) if CONFIG["images"] else None,
                })
            if cands:
                par_flux.append(cands)
        # 2. sélection en alternance : 1 article par flux, tour à tour
        articles = []
        profondeur = max((len(c) for c in par_flux), default=0)
        for i in range(profondeur):
            for cands in par_flux:
                if len(articles) >= dens["articles"]:
                    break
                if i < len(cands):
                    articles.append(cands[i])
            if len(articles) >= dens["articles"]:
                break
        articles.sort(key=lambda a: a["date"] or datetime.min.replace(tzinfo=timezone.utc),
                      reverse=True)
        # 3. enrichit les articles retenus avec le texte complet et l'image
        for a in articles:
            if a["resume"] and len(a["texte"]) < len(a["resume"]) * 2:
                texte, image = _texte_complet(a["lien"], a["resume"])
                a["texte"] = texte
                if CONFIG["images"] and image:
                    a["image"] = a["image"] or image
            a["texte"] = _nettoie(a["texte"])[:CONFIG["longueur_article"]]
        sections[section] = articles
    return sections

# ----------------------------------------------------------------- rendu ----

CSS = """
@page { size: A4; margin: 22mm 19mm 18mm 19mm;
        @top-left { content: "__TITRE__"; font-family: Georgia, 'Times New Roman', serif;
                    font-size: 8.5pt; font-weight: bold; text-transform: uppercase;
                    letter-spacing: 1.5px; }
        @top-right { content: string(section); font-family: Georgia, 'Times New Roman', serif;
                     font-size: 8.5pt; text-transform: uppercase; letter-spacing: 1.5px; }
        @bottom-left { content: "__TITRE__ \u00b7 __VILLE__";
                       font-family: Georgia, 'Times New Roman', serif; font-size: 8pt; }
        @bottom-right { content: counter(page);
                        font-family: Georgia, 'Times New Roman', serif; font-size: 8pt; } }
@page une { @top-left { content: none; } @top-right { content: none; } }
@page section { @top-left { content: none; } @top-right { content: none; } }
body { font-family: Georgia, 'Times New Roman', serif; color: #141414;
       line-height: 1.5; font-size: 10.5pt; margin: 0; }

/* --- feuilles --- */
.sheet { page-break-after: always; }
.sheet:last-child { page-break-after: auto; }
.une-sheet { page: une; }
.section-sheet { page: section; }
.page-content { }
.running-head { display: flex; justify-content: space-between; align-items: baseline;
                font-size: 8.5pt; text-transform: uppercase; letter-spacing: 1.5px;
                border-bottom: 2px solid #141414; padding-bottom: 4px;
                margin-bottom: 12px; }
.running-head strong { font-size: 10.5pt; font-variant: small-caps; letter-spacing: 2px; }

/* --- entêtes de section (surtitre + titre) --- */
.section-header { margin: 0 0 10px; }
.section-eyebrow { display: block; font-size: 8pt; text-transform: uppercase;
                  letter-spacing: 2px; color: #555; font-style: italic; }
.section-header h2 { font-size: 20pt; font-variant: small-caps; margin: 2px 0 0;
                     letter-spacing: 3px; border-bottom: 3px double #141414;
                     padding-bottom: 5px; string-set: section content(); }

/* --- manchette --- */
.manchette { text-align: center; border-bottom: 4px double #141414;
             padding-bottom: 6px; margin-bottom: 8px; }
.manchette-filet { border-top: 6px solid #141414; margin-bottom: 6px; }
.manchette-overline { font-size: 8pt; text-transform: uppercase;
                      letter-spacing: 2px; display: flex;
                      justify-content: space-between; margin-bottom: 4px; }
.wordmark { font-size: 28pt; margin: 0; letter-spacing: 4px; }
.wordmark em { font-style: italic; font-weight: normal; }
.manchette-devise { font-style: italic; font-size: 10.5pt; margin: 4px 0 6px; }
.edition-meta { font-size: 8.5pt; text-transform: uppercase;
                letter-spacing: 2.5px; border-top: 1px solid #141414;
                border-bottom: 1px solid #141414;
                margin-top: 6px; padding: 4px 0; display: flex;
                justify-content: space-between; }

/* --- une : colonne gauche + zone principale --- */
.une { display: flex; gap: 12px; margin-bottom: 12px; }
.col-gauche { width: 50mm; flex: none; border-right: 1px solid #141414;
              padding-right: 12px; }
.col-gauche .encart { margin-bottom: 12px; }
.col-principale { flex: 1; }
.encart { border: 1.5px solid #141414; padding: 8px 10px; break-inside: avoid; }
.encart h3 { font-size: 9pt; text-transform: uppercase; letter-spacing: 1.5px;
             margin: 0 0 5px; border-bottom: 1px solid #141414; }
.encart p, .encart div { font-size: 9.5pt; margin: 3px 0; }
.encart-gris { border: none; background: #ececec; }

.meteo-gros { font-size: 15pt; font-weight: bold; margin: 2px 0; }
.conseil { font-size: 9pt; font-weight: bold; border-top: 1px solid #141414;
           padding-top: 4px; margin-top: 4px; }

.titre-vedette { font-size: 20pt; line-height: 1.12; margin: 3px 0; font-weight: bold; }
.photo-vedette { margin: 6px 0; }
.photo-vedette img { display: block; width: auto; max-width: 100%;
                     max-height: 14mm; height: auto; margin: 0 auto;
                     border: 1px solid #141414; padding: 2px; }
.article-meta { font-size: 7.5pt; color: #555; font-style: italic; letter-spacing: 1px; }
.standfirst { font-size: 11pt; margin: 5px 0; }

.breves { display: flex; border-top: 2px solid #141414; margin-top: 6px;
          padding-top: 4px; break-inside: avoid; }
.breves > article { flex: 1; padding: 0 10px; }
.breves > article:first-child { padding-left: 0; }
.breves > article + article { border-left: 1px solid #999; }
.breves h3 { font-size: 10.5pt; margin: 2px 0; line-height: 1.15; }
.breves p { font-size: 8.5pt; margin: 2px 0; text-align: justify; }

/* --- cartes rubriques : un article par section, deux par rangée --- */
.rubriques { display: flex; flex-wrap: wrap; gap: 8px;
             border-top: 1px solid #141414; margin-top: 6px; padding-top: 5px;
             break-inside: avoid; }
.rubriques > article { flex: 1 1 0; padding: 2px 6px; }
.rubriques > article:nth-child(odd) { padding-left: 0; }
.rubriques > article + article { border-left: 1px solid #999; }
.rubriques h4 { font-size: 9.5pt; margin: 2px 0; line-height: 1.15; }
.rubriques p { font-size: 8pt; margin: 2px 0; text-align: justify; }
.titre-section { font-size: 9pt; text-transform: uppercase; letter-spacing: 1.5px;
                border-bottom: 1px solid #141414; margin: 0 0 5px; padding-bottom: 2px; }
.quiz p { font-size: 9.5pt; }

/* --- pages thématiques --- */
.page { page-break-before: always; }
.page h1.section { text-align: center; font-variant: small-caps; font-size: 20pt;
                  border-bottom: 3px double #141414; padding-bottom: 5px;
                  margin: 0 0 12px; letter-spacing: 3px; }
article.journal { margin: 12px 0; border-top: 1px solid #999; padding-top: 6px;
                  font-size: 9.5pt; }
article.journal:first-of-type { border-top: none; }
article.journal h2 { font-size: 15.5pt; margin: 0 0 3px; line-height: 1.2; }
article.journal .meta { font-size: 9pt; color: #555; font-style: italic;
                       border-bottom: 1px dotted #999; padding-bottom: 4px;
                       margin-bottom: 6px; }
article.journal p { margin: 5px 0; text-align: justify; line-height: 1.45; }
/* texte des articles sur deux colonnes : plus de fond par page */
article.journal .colonnes { column-count: 2; column-gap: 18px;
                            column-rule: 1px solid #ccc; }
.suite { font-size: 9.5pt; font-style: italic; }
a { color: inherit; text-decoration: none; }

/* --- images : compactes, habillées par le texte --- */
.carte-une img { display: block; max-width: 70%; max-height: 55mm; width: auto;
                 height: auto; margin: 5px 0; border: 1px solid #141414; padding: 2px; }
article.journal img { display: block; width: 100%; max-height: 40mm; height: auto;
                      margin: 4px 0 6px; border: 1px solid #141414; padding: 2px;
                      break-inside: avoid; }
.carte img { width: 100%; max-height: 28mm; height: auto; margin: 3px 0 4px; }
img { filter: grayscale(100%) contrast(1.05); }

.evt { border-left: 3px solid #141414; padding-left: 6px; margin: 4px 0;
       font-size: 8.5pt; }
.evt .h { font-weight: bold; }
.meteo-ligne { font-size: 9.5pt; }
.quiz p { font-size: 8.5pt; }
.quiz .reponse { font-size: 7pt; color: #444; transform: rotate(180deg);
                 display: inline-block; margin-top: 4px; }
footer.journal { text-align: center; font-size: 7.5pt; margin-top: 12px;
                border-top: 1px solid #141414; padding-top: 4px; }
"""

# Variante e-ink : noir/blanc pur, fort contraste, aucune couleur ni gris
CSS = CSS.replace("__TITRE__", CONFIG["titre"]).replace("__VILLE__", CONFIG["ville"])

CSS_EINK = CSS + """
body { color: #000; background: #fff; }
.source, article.journal .meta { color: #000; }
.encart-gris { background: #fff; border: 1.5px solid #000; }
"""


JOURS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
MOIS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet",
        "août", "septembre", "octobre", "novembre", "décembre")


def _truncate(valeur: str, limite: int) -> str:
    """Coupe proprement sur un espace, sans mot coupé en deux."""
    valeur = " ".join(str(valeur or "").split())
    if len(valeur) <= limite:
        return valeur
    return valeur[:limite].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def _date_fr(jour) -> str:
    return f"{JOURS[jour.weekday()]} {jour.day} {MOIS[jour.month - 1]} {jour.year}"


def _ligne_source(a: dict, section: str) -> str:
    """Ligne de source : RUBRIQUE / source / heure de publication."""
    bits = [section.upper(), a["source"]]
    if a.get("date"):
        try:
            bits.append(a["date"].astimezone(TZ).strftime("%H:%M"))
        except Exception:
            pass
    return " / ".join(html.escape(b) for b in bits if b)


def _entete_section(titre: str, surtitre: str = "") -> str:
    meta = (f"<span class='section-eyebrow'>{html.escape(surtitre)}</span>"
             if surtitre else "")
    return f"<header class='section-header'>{meta}<h2>{html.escape(titre)}</h2></header>"


def _manchette() -> str:
    """Manchette : filet, overline, wordmark en deux temps, devise, meta."""
    premier, _, second = CONFIG["titre"].partition(" ")
    wordmark = (f"<span>{html.escape(premier)}</span><em>{html.escape(second)}</em>"
                if second else f"<span>{html.escape(premier)}</span>")
    return (f"<header class='manchette'>"
            f"<div class='manchette-filet'></div>"
            f"<div class='manchette-overline'><span>LE QUOTIDIEN PERSONNEL</span>"
            f"<span>{html.escape(CONFIG['ville'])}</span></div>"
            f"<h1 class='wordmark'>{wordmark}</h1>"
            f"<p class='manchette-devise'>{html.escape(devise_du_jour())}</p>"
            f"<div class='edition-meta'>"
            f"<span>N° {CONFIG['numero']:04d}</span>"
            f"<span>{html.escape(_date_fr(TODAY).upper())}</span>"
            f"<span><a href='journal-{TODAY.isoformat()}.pdf' title='Télécharger le PDF du jour'>"
            f"{html.escape(CONFIG['densite'].upper())}</a></span></div>"
            f"</header>")


def _running_head(label: str) -> str:
    """Bandeau d'en-tête des pages intérieures."""
    return (f"<header class='running-head'><strong>{html.escape(CONFIG['titre'])}</strong>"
            f"<span>{html.escape(label.upper())}</span>"
            f"<span>{html.escape(_date_fr(TODAY))}</span></header>")


def _libelle_meteo(code: int) -> str:
    """Libellé court du temps selon le code WMO d'Open-Meteo."""
    if code == 0: return "Ensoleillé"
    if code in (1, 2): return "Éclaircies"
    if code == 3: return "Nuageux"
    if code in (45, 48): return "Brouillard"
    if 51 <= code <= 67: return "Averses"
    if 71 <= code <= 77: return "Neige"
    if 80 <= code <= 82: return "Averses"
    if code >= 95: return "Orages"
    return "Variable"


def _une(journal: dict) -> str:
    """La une façon grand quotidien : colonne étroite (météo, agenda),
    article principal illustré, trois brèves, deux sections côte à côte,
    quiz en encadré en bas."""
    e = html.escape
    toutes = [(s, a) for s, arts in journal["flux"].items() for a in arts]
    if not toutes:
        return "<div class='une'><p>Aucun article aujourd'hui.</p></div>"

    # --- colonne de gauche : météo puis agenda ---
    m = journal["meteo"]
    pluie = m.get("pluie", 0)
    conseil = ("Parapluie conseillé aujourd'hui."
               if pluie >= 1 else "Pas de parapluie nécessaire.")
    gauche = (f"<div class='encart encart-gris'><h3>Météo</h3>"
              f"<div class='meteo-gros'>{e(_libelle_meteo(m['code']))}</div>"
              f"<div class='meteo-ligne'>{e(CONFIG['ville'])}<br>"
              f"MIN {m['tmin']} / MAX {m['tmax']} °C · {m['pluie']} mm</div>"
              f"<div class='conseil'>{e(conseil)}</div></div>")
    if journal["agenda"]:
        evts = "".join(f"<div class='evt'><span class='h'>{e(x['heure'])}</span> "
                       f"{e(_truncate(x['titre'], 60))}</div>" for x in journal["agenda"][:5])
    else:
        evts = "<p>Rien de prévu aujourd'hui.</p>"
    gauche += f"<div class='encart'><h3>Agenda</h3>{evts}</div>"
    if journal.get("mot"):
        gauche += (f"<div class='encart'><h3>Le mot du jour</h3>"
                   f"<p><b>{e(journal['mot']['mot'])}</b> — "
                   f"{e(journal['mot']['definition'])}</p></div>")
    if journal.get("quiz"):
        gauche += (f"<div class='encart quiz'><h3>Question du matin</h3>"
                   f"<p>{e(_truncate(journal['quiz']['question'], 300))}</p>"
                   f"<p class='reponse'>{e(journal['quiz']['reponse'])}</p></div>")

    # --- zone principale : article vedette ---
    # la vedette est le premier article disposant d'une image (sinon le 1er)
    vedette = next(((s, a) for s, a in toutes if a.get("image")), toutes[0])
    une = vedette[1]
    photo = (f"<figure class='photo-vedette'>"
             f"<img src='{e(une['image'])}' alt=''></figure>" if une.get("image") else "")
    principal = (f"<article class='news-lead'>"
                 f"<p class='article-meta'>{_ligne_source(une, vedette[0])} · À la une</p>"
                 f"<h2 class='titre-vedette'>{e(une['titre'])}</h2>{photo}"
                 f"<p class='standfirst'>{e(_truncate(une['resume'], 120))}</p></article>")

    # --- trois brèves sous filets verticaux (hors vedette) ---
    deja_vus = {id(une)}
    brutes = [(s, a) for s, a in toutes if id(a) not in deja_vus]
    breves = ""
    for sec, a in brutes[:3]:
        deja_vus.add(id(a))
        breves += (f"<article class='news-card'><p class='article-meta'>"
                   f"{_ligne_source(a, sec)}</p><h3>{e(_truncate(a['titre'], 70))}</h3>"
                   f"<p>{e(_truncate(a['resume'], 60))}</p></article>")

    # --- 4 cartes rubriques : une par section, hors celle de la vedette ---
    rubriques = ""
    prises = 0
    for sec, arts in journal["flux"].items():
        if prises >= 4 or sec == vedette[0] or not arts:
            continue
        choix = next((a for a in arts if id(a) not in deja_vus), arts[0])
        deja_vus.add(id(choix))
        prises += 1
        rubriques += (f"<article class='rubrique'>"
                      f"<h3 class='titre-section'>{e(sec)}</h3>"
                      f"<h4>{e(_truncate(choix['titre'], 70))}</h4>"
                      f"<p>{e(_truncate(choix['resume'], 60))}</p></article>")

    return (f"<div class='une'><div class='col-gauche'>{gauche}</div>"
            f"<div class='col-principale'>{principal}"
            f"<div class='breves'>{breves}</div>"
            f"<div class='rubriques'>{rubriques}</div></div></div>")


# Budget d'une section : assez de contenu pour tenir en 3 pages maximum
CAP_PAGE = 3200        # caractères de texte par page de section (9.5pt, 2 colonnes)
EQ_IMAGE = 1100        # coût d'une image pleine largeur, en équivalent caractères
ENTETE_SECTION = 600   # running head + titre de section sur la première page
MAX_PAGES_SECTION = 3


def _limite_section(arts: list[dict]) -> list[dict]:
    """Garde tous les articles mais, si la section déborde de
    MAX_PAGES_SECTION pages, répartit le budget entre eux (textes tronqués)."""
    budget = MAX_PAGES_SECTION * CAP_PAGE - ENTETE_SECTION
    total = sum(len(a["texte"]) + (EQ_IMAGE if a.get("image") else 0) for a in arts)
    if total <= budget:
        return arts
    images = sum(EQ_IMAGE for a in arts if a.get("image"))
    par_article = max((budget - images) // len(arts), 400)
    return [{**a, "texte": _truncate(a["texte"], par_article)} if len(a["texte"]) > par_article
            else a for a in arts]


def _bloc_article(a: dict, section: str) -> str:
    """Un article pleine largeur, à plat : texte complet en deux colonnes,
    puis l'image en bloc après le texte (aucun chevauchement)."""
    e = html.escape
    img = f"<img src='{e(a['image'])}' alt=''>" if a.get("image") else ""
    return (f"<article class='journal'><p class='article-meta'>"
            f"{_ligne_source(a, section)}</p><h2>{e(a['titre'])}</h2>"
            f"<div class='colonnes'><p>{e(a['texte'])}</p></div>{img}"
            f"<p class='suite'>Source : {e(a['lien'])}</p></article>")


def page_html(journal: dict, css: str = CSS) -> str:
    """Le journal : une page 1 seule (manchette + briefing), puis chaque
    thématique dans sa propre feuille commençant sur une nouvelle page,
    en 2 à 3 pages maximum par section. Les articles y sont pleine largeur,
    à plat, image après le texte. En-têtes et pieds de page courants sont
    des margin boxes @page (le running head reprend le nom de la section)."""
    e = html.escape
    feuilles = [f"<section class='sheet une-sheet'>{_manchette()}"
                f"<main class='page-content'>{_une(journal)}</main></section>"]
    for section, arts in journal["flux"].items():
        if not arts:
            continue
        corps = (_running_head(section)
                 + _entete_section(section, "Les articles du jour, à plat")
                 + "".join(_bloc_article(a, section) for a in _limite_section(arts)))
        feuilles.append(f"<section class='sheet section-sheet'>"
                        f"<main class='page-content'>{corps}</main></section>")

    return ("<!doctype html><html lang='fr'><meta charset='utf-8'>"
            f"<title>{e(CONFIG['titre'])} - {e(_date_fr(TODAY))}</title>"
            f"<style>{css}</style><body><div class='publication'>"
            f"{''.join(feuilles)}</div></body></html>")


def epub(journal: dict, chemin: str):
    from ebooklib import epub
    livre = epub.EpubBook()
    livre.set_identifier(f"journal-{TODAY.isoformat()}")
    livre.set_title(f"{CONFIG['titre']} - {TODAY.isoformat()}")
    livre.set_language("fr")
    livre.add_item(epub.EpubNcx()); livre.add_item(epub.EpubNav())
    chapitres = []
    for section, arts in journal["flux"].items():
        if not arts:
            continue
        corps = f"<h1>{html.escape(section)}</h1>"
        for a in arts:
            corps += f"<h2>{html.escape(a['titre'])}</h2>"
            corps += f"<p><i>{html.escape(a['source'])}</i></p>"
            corps += f"<p>{html.escape(a['texte'])}</p>"
            corps += f"<p><a href='{html.escape(a['lien'])}'>Source</a></p>"
        chap = epub.EpubHtml(title=section, file_name=f"{section.replace(' ', '_')}.xhtml",
                             lang="fr", content=corps.encode())
        livre.add_item(chap); chapitres.append(chap)
    livre.toc = chapitres
    livre.add_item(epub.EpubItem(uid="style", file_name="style.css",
                                 media_type="text/css", content=CSS.encode()))
    livre.spine = ["nav"] + chapitres
    epub.write_epub(chemin, livre)

# ------------------------------------------------------------------ main ----

def main() -> int:
    journal = {
        "meteo": meteo(),
        "agenda": agenda(),
        "flux": flux_rss(),
        "mot": mot_du_jour(),
        "quiz": quiz_du_matin(),
    }
    os.makedirs("docs", exist_ok=True)
    base = f"docs/journal-{TODAY.isoformat()}"

    htm = page_html(journal)
    with open(f"{base}.html", "w", encoding="utf-8") as f:
        f.write(htm)
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(htm)  # dernière édition en page d'accueil

    # Édition e-ink : même contenu, noir/blanc pur pour liseuses
    htm_eink = page_html(journal, css=CSS_EINK)
    with open(f"{base}-eink.html", "w", encoding="utf-8") as f:
        f.write(htm_eink)

    try:
        from weasyprint import HTML
        HTML(string=htm, base_url=".").write_pdf(f"{base}.pdf")
        print(f"[ok] PDF : {base}.pdf")
    except Exception as exc:
        print(f"[warn] PDF indisponible : {exc}", file=sys.stderr)

    try:
        from weasyprint import HTML
        HTML(string=htm_eink, base_url=".").write_pdf(f"{base}-eink.pdf")
        print(f"[ok] PDF e-ink : {base}-eink.pdf")
    except Exception as exc:
        print(f"[warn] PDF e-ink indisponible : {exc}", file=sys.stderr)

    try:
        epub(journal, f"{base}.epub")
        print(f"[ok] EPUB : {base}.epub")
    except Exception as exc:
        print(f"[warn] EPUB indisponible : {exc}", file=sys.stderr)

    print(f"[ok] HTML : {base}.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
