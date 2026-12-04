#!/usr/bin/env python3
"""Journal quotidien : agrège agenda, météo et flux RSS, plus mot du jour et
quiz, puis génère un journal au style grand quotidien (une en cartes et
encarts, une page par thématique avec articles complets) en HTML + PDF +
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
    "titre": "Le Journal de Yannick",
    "sous_titre": f"Édition du {TODAY.strftime('%A %d %B %Y')}",
    "ville": "Vieux-Fort, Guadeloupe",
    "lat": 15.996, "lon": -61.72,
    "calendrier_id": "primary",
    # Densité : "compact" (~10 min), "standard" (~20 min), "extended" (~30 min)
    "densite": "standard",
    # Récupérer le texte complet des articles depuis le site source
    "recuperer_texte": True,
    "longueur_article": 3500,   # caractères max par article dans les pages
    "flux_rss": {
        "Guadeloupe / Antilles": [
            "https://la1ere.francetvinfo.fr/guadeloupe/rss",
            "https://www.rciguadeloupe.fr/rss.xml",
        ],
        "Tech & IA": [
            "https://www.lemondeinformatique.fr/rss/rss.xml",
            "https://feeds.arstechnica.com/arstechnica/index",
        ],
        "Sciences": [
            "https://www.science-et-vie.com/feed",
            "https://phys.org/rss-feed/",
        ],
    },
}

# Densité : nombre d'articles retenus par section et longueur des résumés
DENSITES = {
    "compact":   {"articles": 2, "resume": 150},
    "standard":  {"articles": 4, "resume": 300},
    "extended":  {"articles": 6, "resume": 450},
}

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
        return events
    except Exception as exc:
        print(f"[warn] agenda indisponible : {exc}", file=sys.stderr)
        return []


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

def _texte_complet(url: str, secours: str) -> str:
    """Récupère le texte de l'article : priorité au contenu RSS enrichi,
    sinon télécharge la page et en extrait les paragraphes."""
    if not CONFIG["recuperer_texte"]:
        return secours
    try:
        page = requests.get(url, timeout=20,
                            headers={"User-Agent": "Mozilla/5.0 (journal perso)"}).text
        page = re.sub(r"<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>",
                      "", page, flags=re.S | re.I)
        paragraphes = re.findall(r"<p[^>]*>(.*?)</p>", page, flags=re.S | re.I)
        texte = " ".join(html.unescape(re.sub("<[^>]+>", " ", p)).strip()
                        for p in paragraphes)
        texte = re.sub(r"\s+", " ", texte).strip()
        return texte[:CONFIG["longueur_article"]] if len(texte) > 200 else secours
    except Exception:
        return secours


def flux_rss() -> dict[str, list[dict]]:
    """Récupère et trie les derniers articles de chaque flux, selon la densité."""
    dens = DENSITES.get(CONFIG["densite"], DENSITES["standard"])
    sections = {}
    for section, urls in CONFIG["flux_rss"].items():
        articles = []
        for url in urls:
            for e in feedparser.parse(url).entries[:dens["articles"]]:
                date_pub = None
                if getattr(e, "published", None):
                    try:
                        date_pub = parsedate_to_datetime(e.published)
                    except Exception:
                        pass
                resume = html.unescape(re.sub(
                    "<[^>]+>", " ", e.get("summary", "")))
                resume = re.sub(r"\s+", " ", resume)[:dens["resume"]].strip()
                contenu = ""
                if getattr(e, "content", None):
                    contenu = html.unescape(re.sub(
                        "<[^>]+>", " ", e.content[0].value))
                    contenu = re.sub(r"\s+", " ", contenu).strip()
                texte = contenu or resume
                articles.append({
                    "titre": html.unescape(re.sub("<[^>]+>", "", e.get("title", ""))),
                    "resume": resume,
                    "texte": texte,
                    "lien": e.get("link", ""),
                    "source": feedparser.parse(url).feed.get("title", url),
                    "date": date_pub,
                })
        articles.sort(key=lambda a: a["date"] or datetime.min.replace(tzinfo=timezone.utc),
                      reverse=True)
        articles = articles[:dens["articles"] * 2]
        # enrichit les articles retenus avec le texte complet
        for a in articles:
            if a["resume"] and len(a["texte"]) < len(a["resume"]) * 2:
                a["texte"] = _texte_complet(a["lien"], a["resume"])
            a["texte"] = a["texte"][:CONFIG["longueur_article"]]
        sections[section] = articles
    return sections

# ----------------------------------------------------------------- rendu ----

CSS = """
@page { size: 6in 9in; margin: 0.5in 0.55in; }
body { font-family: Georgia, 'Times New Roman', serif; color: #141414;
       line-height: 1.45; font-size: 9.5pt; margin: 0; }

/* --- manchette --- */
.manchette { text-align: center; border-bottom: 4px double #141414;
             padding-bottom: 6px; margin-bottom: 8px; }
.manchette h1 { font-size: 24pt; margin: 0; letter-spacing: 3px;
                font-variant: small-caps; }
.manchette .ligne-edition { font-size: 7.5pt; text-transform: uppercase;
                           letter-spacing: 2px; border-top: 1px solid #141414;
                           margin-top: 5px; padding-top: 4px;
                           display: flex; justify-content: space-between; }

/* --- une : cartes et encarts --- */
.une { margin-bottom: 10px; }
.rang { display: flex; gap: 8px; margin-bottom: 8px; }
.carte-une { flex: 2.2; border-top: 3px solid #141414; padding-top: 4px; }
.carte-une h2 { font-size: 15pt; line-height: 1.2; margin: 4px 0; font-weight: bold; }
.colonne-une { flex: 1; display: flex; flex-direction: column; gap: 8px; }
.encart { border: 1.5px solid #141414; padding: 6px 8px; }
.encart h3 { font-size: 8pt; text-transform: uppercase; letter-spacing: 1.5px;
             margin: 0 0 4px; border-bottom: 1px solid #141414; }
.encart p, .encart div { font-size: 8.5pt; margin: 2px 0; }
.encart-gris { border: none; background: #ececec; }

.carte { flex: 1; border-top: 1px solid #141414; padding-top: 4px; }
.carte h4 { font-size: 10.5pt; margin: 2px 0; line-height: 1.25; }
.carte .source { font-size: 7pt; color: #555; font-style: italic; }
.carte p { font-size: 8.5pt; margin: 3px 0; }

/* --- pages thématiques --- */
.page { page-break-before: always; }
.page h1.section { text-align: center; font-variant: small-caps; font-size: 16pt;
                  border-bottom: 3px double #141414; padding-bottom: 4px;
                  margin: 0 0 8px; letter-spacing: 2px; }
article.journal { margin: 10px 0; border-top: 1px solid #999; padding-top: 6px; }
article.journal:first-of-type { border-top: none; }
article.journal h2 { font-size: 12.5pt; margin: 0 0 2px; line-height: 1.2; }
article.journal .meta { font-size: 7.5pt; color: #555; font-style: italic;
                       border-bottom: 1px dotted #999; padding-bottom: 3px;
                       margin-bottom: 4px; }
article.journal p { margin: 4px 0; text-align: justify; }
.suite { font-size: 8pt; font-style: italic; }
a { color: inherit; text-decoration: none; }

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
CSS_EINK = CSS + """
body { color: #000; background: #fff; }
.carte .source, article.journal .meta { color: #000; }
.encart-gris { background: #fff; border: 1.5px solid #000; }
"""


def _cartes_une(sections: dict) -> str:
    """Sélectionne l'article de une et les cartes secondaires."""
    toutes = [(s, a) for s, arts in sections.items() for a in arts]
    if not toutes:
        return "<div class='une'><p>Aucun article aujourd'hui.</p></div>"
    e = html.escape
    une = toutes[0][1]
    html_une = (
        f"<div class='rang'><div class='carte-une'>"
        f"<div class='source'>{e(une['source'])} · À la une</div>"
        f"<h2>{e(une['titre'])}</h2>"
        f"<p>{e(une['resume'][:400])}…</p></div>")
    secondaires = toutes[1:5]
    if secondaires:
        html_une += "<div class='colonne-une'>"
        for _, a in secondaires:
            html_une += (f"<div class='encart'><h3>{e(a['source'])}</h3>"
                         f"<p><b>{e(a['titre'])}</b></p></div>")
        html_une += "</div>"
    html_une += "</div>"
    # rangée de cartes résumés
    if toutes[5:8]:
        html_une += "<div class='rang'>"
        for _, a in toutes[5:8]:
            html_une += (f"<div class='carte'><div class='source'>{e(a['source'])}</div>"
                         f"<h4>{e(a['titre'])}</h4>"
                         f"<p>{e(a['resume'][:150])}…</p></div>")
        html_une += "</div>"
    return f"<div class='une'>{html_une}</div>"


def _encarts(journal: dict) -> str:
    """Encarts agenda / météo / mot du jour / quiz pour la une."""
    e = html.escape
    m = journal["meteo"]
    blocs = [f"<div class='encart encart-gris'><h3>Météo</h3>"
              f"<div class='meteo-ligne'>{e(CONFIG['ville'])}<br>"
              f"{m['tmin']}–{m['tmax']} °C · {m['pluie']} mm</div></div>"]
    if journal["agenda"]:
        evts = "".join(f"<div class='evt'><span class='h'>{e(x['heure'])}</span> "
                       f"{e(x['titre'])}</div>" for x in journal["agenda"][:6])
        blocs.append(f"<div class='encart'><h3>Agenda du jour</h3>{evts}</div>")
    if journal.get("mot"):
        blocs.append(f"<div class='encart'><h3>Le mot du jour</h3>"
                     f"<p><b>{e(journal['mot']['mot'])}</b> — "
                     f"{e(journal['mot']['definition'])}</p></div>")
    if journal.get("quiz"):
        blocs.append(f"<div class='encart quiz'><h3>Quiz du matin</h3>"
                     f"<p>{e(journal['quiz']['question'])}</p>"
                     f"<p class='reponse'>{e(journal['quiz']['reponse'])}</p></div>")
    return f"<div class='rang'>{''.join(blocs)}</div>"


def page_html(journal: dict, css: str = CSS) -> str:
    """Une en cartes/encarts + une page par thématique avec articles complets."""
    e = html.escape
    parties = [
        f"<div class='manchette'><h1>{e(CONFIG['titre'])}</h1>"
        f"<div class='ligne-edition'><span>{e(CONFIG['ville'])}</span>"
        f"<span>{e(CONFIG['sous_titre'])}</span><span>Édition du lecteur</span></div></div>",
        _cartes_une(journal["flux"]),
        _encarts(journal),
    ]
    for section, arts in journal["flux"].items():
        if not arts:
            continue
        corps = "".join(
            f"<article class='journal'><h2>{e(a['titre'])}</h2>"
            f"<div class='meta'>{e(a['source'])} · {e(section)}</div>"
            f"<p>{e(a['texte'])}</p>"
            f"<p class='suite'>Source : {e(a['lien'])}</p></article>"
            for a in arts)
        parties.append(f"<div class='page'><h1 class='section'>{e(section)}</h1>{corps}</div>")
    parties.append("<footer class='journal'>Généré automatiquement · Bonne journée !</footer>")
    return ("<!doctype html><html lang='fr'><meta charset='utf-8'>"
            f"<title>{e(CONFIG['titre'])}</title><style>{css}</style>"
            f"<body>{''.join(parties)}</body></html>")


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
