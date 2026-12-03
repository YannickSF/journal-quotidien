#!/usr/bin/env python3
"""Journal quotidien : agrège agenda, météo et flux RSS,
puis génère un journal au style presse en HTML + PDF + EPUB.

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
    "nb_articles_par_flux": 4,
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
    """Récupère et trie les derniers articles de chaque flux."""
    sections = {}
    for section, urls in CONFIG["flux_rss"].items():
        articles = []
        for url in urls:
            for e in feedparser.parse(url).entries[:CONFIG["nb_articles_par_flux"]]:
                date_pub = None
                if getattr(e, "published", None):
                    try:
                        date_pub = parsedate_to_datetime(e.published)
                    except Exception:
                        pass
                articles.append({
                    "titre": html.unescape(re.sub("<[^>]+>", "", e.get("title", ""))),
                    "resume": html.unescape(re.sub(
                        "<[^>]+>", "", e.get("summary", ""))[:300]),
                    "lien": e.get("link", ""),
                    "source": feedparser.parse(url).feed.get("title", url),
                    "date": date_pub,
                })
        articles.sort(key=lambda a: a["date"] or datetime.min.replace(tzinfo=timezone(None)),
                      reverse=True)
        sections[section] = articles[:CONFIG["nb_articles_par_flux"] * 2]
    return sections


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
"""

def page_html(journal: dict) -> str:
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
            f"<title>{e(CONFIG['titre'])}</title><style>{CSS}</style>"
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
    }
    os.makedirs("docs", exist_ok=True)
    base = f"docs/journal-{TODAY.isoformat()}"

    htm = page_html(journal)
    with open(f"{base}.html", "w", encoding="utf-8") as f:
        f.write(htm)
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(htm)  # dernière édition en page d'accueil

    try:
        from weasyprint import HTML
        HTML(string=htm, base_url=".").write_pdf(f"{base}.pdf")
        print(f"[ok] PDF : {base}.pdf")
    except Exception as exc:
        print(f"[warn] PDF indisponible : {exc}", file=sys.stderr)

    try:
        epub(journal, f"{base}.epub")
        print(f"[ok] EPUB : {base}.epub")
    except Exception as exc:
        print(f"[warn] EPUB indisponible : {exc}", file=sys.stderr)

    print(f"[ok] HTML : {base}.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
