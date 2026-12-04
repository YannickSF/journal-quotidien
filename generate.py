#!/usr/bin/env python3
"""Journal quotidien : agrège agenda, météo et flux RSS,
plus mot du jour et quiz, puis génère un journal au style presse
en HTML + PDF + EPUB, avec une édition e-ink à fort contraste.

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
    MISTRAL_API_KEY    : optionnel, active les résumés IA des articles
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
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
    from googleapiclient.discovery import build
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


# ---------------------------------------------------------------- rendu -----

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
                articles.append({
                    "titre": html.unescape(re.sub("<[^>]+>", "", e.get("title", ""))),
                    "resume": html.unescape(re.sub(
                        "<[^>]+>", "", e.get("summary", ""))[:dens["resume"]]),
                    "lien": e.get("link", ""),
                    "source": feedparser.parse(url).feed.get("title", url),
                    "date": date_pub,
                })
        articles.sort(key=lambda a: a["date"] or datetime.min.replace(tzinfo=timezone.utc),
                      reverse=True)
        sections[section] = articles[:dens["articles"] * 2]
    return sections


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


def resume_ia(texte: str) -> str | None:
    """Résumé court via Mistral API (optionnel : requiert MISTRAL_API_KEY)."""
    if not os.environ.get("MISTRAL_API_KEY"):
        return None
    try:
        from mistralai import Mistral
        rep = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
        out = rep.chat.complete(
            model="mistral-small-latest",
            messages=[{"role": "user", "content":
                       f"Résume en une phrase percutante, en français :\n{texte}"}])
        return out.choices[0].message.content.strip()
    except Exception as exc:
        print(f"[warn] résumé IA : {exc}", file=sys.stderr)
        return None

# ---------------------------------------------------------------- rendu -----

CSS = """
@page { size: 6in 9in; margin: 0.55in; }
body { font-family: Georgia, 'Times New Roman', serif; color: #1a1a1a;
       line-height: 1.45; font-size: 10.5pt; }
header { text-align: center; border-bottom: 3px double #1a1a1a;
         padding-bottom: 8px; margin-bottom: 14px; }
header h1 { font-size: 26pt; margin: 0; letter-spacing: 2px; }
header .sous-titre { font-style: italic; font-size: 10pt; }
.colophon { font-size: 8pt; text-transform: uppercase; letter-spacing: 1px; }
section { margin-bottom: 16px; }
h2 { font-variant: small-caps; letter-spacing: 2px; border-bottom: 1px solid #1a1a1a;
     font-size: 13pt; margin: 12px 0 6px; }
.evt { border-left: 3px solid #888; padding-left: 8px; margin: 6px 0; }
.evt .h { font-weight: bold; }
.meteo { display: flex; gap: 16px; font-size: 11pt; }
article { margin: 8px 0; }
article h3 { font-size: 11.5pt; margin: 0; }
article .source { font-size: 8pt; color: #555; font-style: italic; }
article p { margin: 3px 0; text-align: justify; }
a { color: inherit; text-decoration: none; }
.mot { font-size: 11pt; }
.mot .terme { font-weight: bold; font-variant: small-caps; }
.quiz .question { font-style: italic; }
.quiz .reponse { font-size: 8pt; color: #444; transform: rotate(180deg);
                 display: inline-block; }
"""

# Variante e-ink : noir/blanc pur, fort contraste, aucune couleur ni gris
CSS_EINK = """
@page { size: 6in 9in; margin: 0.6in; }
body { font-family: Georgia, 'Times New Roman', serif; color: #000;
       background: #fff; line-height: 1.5; font-size: 11pt; }
header { text-align: center; border-bottom: 3px double #000; padding-bottom: 8px; }
header h1 { font-size: 26pt; margin: 0; letter-spacing: 2px; }
header .sous-titre { font-style: italic; }
h2 { font-variant: small-caps; letter-spacing: 2px; border-bottom: 2px solid #000;
     font-size: 13pt; }
article h3 { font-size: 11.5pt; }
a { color: #000; text-decoration: none; }
"""

def page_html(journal: dict, css: str = CSS) -> str:
    e = html.escape
    parties = [f"<header><div class='colophon'>{e(CONFIG['ville'])}</div>"
               f"<h1>{e(CONFIG['titre'])}</h1>"
               f"<div class='sous-titre'>{e(CONFIG['sous_titre'])}</div></header>"]
    m = journal["meteo"]
    parties.append(f"<section><h2>Météo à {e(CONFIG['ville'])}</h2>"
                   f"<div class='meteo'><span>🌡 {m['tmin']}–{m['tmax']} °C</span>"
                   f"<span>🌧 {m['pluie']} mm</span></div></section>")
    if journal["agenda"]:
        evts = "".join(f"<div class='evt'><span class='h'>{e(x['heure'])}</span> "
                       f"{e(x['titre'])}</div>" for x in journal["agenda"])
        parties.append(f"<section><h2>Agenda du jour</h2>{evts}</section>")
    if journal.get("mot"):
        parties.append(f"<section><h2>Le mot du jour</h2>"
                       f"<div class='mot'><span class='terme'>{e(journal['mot']['mot'])}</span> "
                       f"— {e(journal['mot']['definition'])}</div></section>")
    if journal.get("quiz"):
        parties.append(f"<section class='quiz'><h2>Quiz du matin</h2>"
                       f"<div class='question'>{e(journal['quiz']['question'])}</div>"
                       f"<div class='reponse'>{e(journal['quiz']['reponse'])}</div></section>")
    for section, arts in journal["flux"].items():
        if not arts:
            continue
        corps = "".join(
            f"<article><h3><a href='{e(a['lien'])}'>{e(a['titre'])}</a></h3>"
            f"<div class='source'>{e(a['source'])}</div>"
            f"<p>{e(a['resume'])}…</p></article>" for a in arts)
        parties.append(f"<section><h2>{e(section)}</h2>{corps}</section>")
    parties.append("<footer style='text-align:center;font-size:8pt'>"
                   "Généré automatiquement · Bonne journée !</footer>")
    return ("<!doctype html><html lang='fr'><meta charset='utf-8'>"
            f"<title>{e(CONFIG['titre'])}</title><style>{css}</style>"
            f"<body>{''.join(parties)}</body></html>")


def epub(journal: dict, chemin: str):
    from ebooklib import epub
    livre = epub.EpubBook()
    livre.set_identifier(f"journal-{TODAY.isoformat()}")
    livre.set_title(f"{CONFIG['titre']} - {TODAY.isoformat()}")
    livre.set_language("fr")
    style = epub.EpubItem(uid="style", file_name="style.css",
                           media_type="text/css", content=CSS.encode())
    livre.add_item(style)
    corps = ""
    if journal.get("mot"):
        corps += f"<h2>Le mot du jour</h2><p><b>{html.escape(journal['mot']['mot'])}</b> — {html.escape(journal['mot']['definition'])}</p>"
    if journal.get("quiz"):
        corps += f"<h2>Quiz du matin</h2><p><i>{html.escape(journal['quiz']['question'])}</i></p>"
    for section, arts in journal["flux"].items():
        corps += f"<h2>{html.escape(section)}</h2>"
        for a in arts:
            corps += f"<h3>{html.escape(a['titre'])}</h3>"
            corps += f"<p><i>{html.escape(a['source'])}</i></p>"
            corps += f"<p>{html.escape(a['resume'])}…</p>"
            corps += f"<p><a href='{html.escape(a['lien'])}'>Lire l'article</a></p>"
    livre.add_item(epub.EpubHtml(title="Journal", file_name="journal.xhtml",
                                 lang="fr", content=corps.encode()))
    livre.add_item(epub.EpubNcx()); livre.add_item(epub.EpubNav())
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
