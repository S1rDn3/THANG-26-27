#!/usr/bin/env python3
"""
Synchronise les réponses du Framaforms "English Theater 2026" vers Framacalc :
une feuille par date (16 et 17 décembre), sans les adresses @telecom-paris.fr.

Framaforms n'a pas d'API publique : le script se connecte avec votre compte
(propriétaire du formulaire), lit la page des résultats, filtre, puis envoie
chaque feuille via l'API d'EtherCalc (le logiciel derrière Framacalc).

Configuration (variables d'environnement) :
  FRAMAFORMS_USER / FRAMAFORMS_PASS   identifiants Framaforms
    ou FRAMAFORMS_COOKIE              cookie de session "SESSxxxx=yyyy" (si la connexion échoue)
  FRAMACALC_URL_16                    adresse de l'onglet "16 décembre"
  FRAMACALC_URL_17                    adresse de l'onglet "17 décembre"

Usage :
  python3 sync_framaforms_framacalc.py            # synchronise
  python3 sync_framaforms_framacalc.py --dry-run  # affiche les CSV sans rien envoyer
"""
import csv
import io
import os
import re
import sys
import unicodedata
from datetime import datetime
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

FORM_BASE = "https://framaforms.org"
NODE_ID = "1595368"
EXCLUDED_DOMAIN = "@telecom-paris.fr"

# (texte cherché dans "When are you coming?", titre de la feuille, variable d'env. de l'onglet)
SHEETS = [
    ("16th", "Mercredi 16 décembre", "FRAMACALC_URL_16"),
    ("17th", "Jeudi 17 décembre", "FRAMACALC_URL_17"),
]


def login(s: requests.Session) -> None:
    cookie = os.environ.get("FRAMAFORMS_COOKIE")
    if cookie:
        name, _, value = cookie.partition("=")
        s.cookies.set(name.strip(), value.strip(), domain="framaforms.org")
        return
    user, pwd = os.environ.get("FRAMAFORMS_USER"), os.environ.get("FRAMAFORMS_PASS")
    if not (user and pwd):
        sys.exit("Définissez FRAMAFORMS_USER et FRAMAFORMS_PASS (ou FRAMAFORMS_COOKIE).")
    r = s.get(f"{FORM_BASE}/user/login", timeout=30)
    r.raise_for_status()
    form = BeautifulSoup(r.text, "html.parser").find("form", id=re.compile("user-login"))
    if form is None:
        sys.exit("Formulaire de connexion introuvable : utilisez FRAMAFORMS_COOKIE.")
    data = {i["name"]: i.get("value", "") for i in form.find_all("input") if i.get("name")}
    data["name"], data["pass"] = user, pwd
    s.post(urljoin(FORM_BASE, form.get("action") or "/user/login"), data=data, timeout=30)
    if not any(c.name.startswith(("SESS", "SSESS")) for c in s.cookies):
        sys.exit("Connexion à Framaforms refusée (identifiants ? captcha ?) : utilisez FRAMAFORMS_COOKIE.")


def parse_results(html: str) -> list[dict]:
    """Lit le tableau des résultats et renvoie une liste de réponses."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_=re.compile("webform")) or soup.find("table")
    if table is None or table.find("thead") is None:
        sys.exit("Tableau des résultats introuvable (session expirée ?).")
    headers = [th.get_text(" ", strip=True) for th in table.find("thead").find_all("th")]

    def col(keyword: str) -> int:
        for i, h in enumerate(headers):
            if keyword.lower() in h.lower():
                return i
        sys.exit(f"Colonne « {keyword} » introuvable. Colonnes vues : {headers}")

    i_num, i_date, i_name, i_mail, i_when = (
        0, col("Soumis"), col("Name"), col("E-mail"), col("When"))
    # Question "You are:" (étudiant / prof-staff / pas de Télécom), absente des anciennes réponses
    i_student = next((i for i, h in enumerate(headers)
                      if re.search(r"you are|t[ée]l[ée]com", h, re.I)), None)
    rows = []
    for tr in table.find("tbody").find_all("tr"):
        cells = [td.get_text("\n", strip=True) for td in tr.find_all("td")]
        if len(cells) != len(headers):  # ligne "Aucune soumission", etc.
            continue
        num = re.sub(r"\D", "", cells[i_num])
        rows.append({
            "num": int(num) if num else 0,
            "submitted": cells[i_date],
            "name": " ".join(cells[i_name].split()),
            "email": cells[i_mail].strip().lower(),
            "when": cells[i_when],
            "student": cells[i_student].strip().lower() if i_student is not None else "",
        })
    return rows


def filter_rows(rows: list[dict]) -> list[dict]:
    """Garde la réponse la plus récente par e-mail, puis ne retient que les personnes
    hors Télécom : réponse "Someone not from Télécom" ou question laissée vide,
    et adresse qui ne finit pas par @telecom-paris.fr."""
    kept = {}
    for r in sorted(rows, key=lambda r: r["num"], reverse=True):
        if not r["email"] or r["email"] in kept:
            continue
        kept[r["email"]] = r  # on mémorise même les exclus pour ignorer leurs anciennes réponses
    return [r for r in kept.values()
            if not r["email"].endswith(EXCLUDED_DOMAIN)
            and (r["student"] == "" or "not from" in r["student"])]


def sheet_csv(title: str, people: list[dict], now: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([title, f"{len(people)} personne(s)", f"Mis à jour le {now}"])
    w.writerow([])
    w.writerow(["Nom", "E-mail", "Inscrit le"])
    for p in sorted(people, key=lambda p: p["name"].lower()):
        w.writerow([p["name"], p["email"], p["submitted"]])
    return buf.getvalue()


def to_latin1(text: str) -> bytes:
    """Framacalc (EtherCalc) lit le CSV reçu en Latin-1 : on l'envoie donc en Latin-1.
    Les rares caractères hors Latin-1 (ex. ł, ő) sont remplacés par leur lettre sans accent."""
    out = []
    for ch in text:
        try:
            out.append(ch.encode("latin-1"))
        except UnicodeEncodeError:
            special = {"Ł": "L", "ł": "l", "Đ": "D", "đ": "d", "ı": "i",
                       "œ": "oe", "Œ": "OE", "’": "'", "‘": "'", "“": '"', "”": '"',
                       "–": "-", "—": "-"}
            base = (special.get(ch)
                    or unicodedata.normalize("NFKD", ch)).encode("latin-1", "ignore")
            out.append(base or b"?")
    return b"".join(out)


def push(calc_url: str, content: str) -> None:
    u = urlparse(calc_url)
    room = u.path.strip("/").split("/")[-1]
    api = f"{u.scheme}://{u.netloc}/_/{room}"
    r = requests.put(api, data=to_latin1(content),
                     headers={"Content-Type": "text/csv"}, timeout=30)
    r.raise_for_status()

    # L'envoi du CSV remet la mise en forme à zéro : on la réapplique juste après.
    try:
        r = requests.post(api, json={"command": format_commands(content)}, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"Avertissement : mise en forme non appliquée ({e})")


def format_commands(content: str) -> list[str]:
    """Largeur de chaque colonne calée sur son texte le plus long (+ titres en gras)."""
    rows = list(csv.reader(io.StringIO(content)))
    ncols = max(len(r) for r in rows)
    commands = []
    for i in range(ncols):
        longest = max((len(r[i]) for r in rows if i < len(r)), default=0)
        width = max(100, longest * 8 + 30)  # ~8 px par caractère + marge
        commands.append(f"set {chr(ord('A') + i)} width {width}")
    last_col = chr(ord("A") + ncols - 1)
    commands.append(f"set A1:{last_col}1 font normal bold * *")
    commands.append(f"set A3:{last_col}3 font normal bold * *")
    return commands


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    if "--from-file" in sys.argv:  # test hors ligne avec une page HTML enregistrée
        html = open(sys.argv[sys.argv.index("--from-file") + 1], encoding="utf-8").read()
    else:
        s = requests.Session()
        s.headers["User-Agent"] = "framaforms-to-framacalc/1.0"
        login(s)
        r = s.get(f"{FORM_BASE}/node/{NODE_ID}/webform-results/table",
                  params={"results": 0}, timeout=60)  # results=0 : tout sur une page
        r.raise_for_status()
        html = r.text

    people = filter_rows(parse_results(html))
    now = datetime.now(ZoneInfo("Europe/Paris")).strftime("%d/%m/%Y %H:%M")

    for keyword, title, env in SHEETS:
        selection = [p for p in people if keyword in p["when"]]
        content = sheet_csv(title, selection, now)
        if dry_run:
            print(f"===== {title} =====\n{content}")
            continue
        url = os.environ.get(env)
        if not url:
            sys.exit(f"Définissez {env} (adresse de l'onglet Framacalc).")
        push(url, content)
        print(f"{title} : {len(selection)} personne(s) envoyée(s)")


if __name__ == "__main__":
    main()
