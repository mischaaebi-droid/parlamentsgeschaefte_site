from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright
import requests
import json
import re
import time
from pathlib import Path
from datetime import datetime, timezone

CURIA_URL = "https://www.parlament.ch/de/ratsbetrieb/suche-curia-vista"
API_URL = "https://ws-old.parlament.ch/affairs/{}"

ANZAHL_AKTUALISIEREN = 400
TREFFER_PRO_SEITE = 10
PAUSE_API = 0.30

DATA_DIR = Path("data")
DATEI = DATA_DIR / "geschaefte.json"


def hole_aktuelle_geschaefte():
    """Liest die neuesten Geschäfte in der Reihenfolge von Curia Vista."""
    print("Öffne Curia Vista ...")

    alle = []
    gesehen = set()
    anzahl_seiten = (ANZAHL_AKTUALISIEREN + TREFFER_PRO_SEITE - 1) // TREFFER_PRO_SEITE

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        for seite in range(anzahl_seiten):
            start = seite * TREFFER_PRO_SEITE + 1
            url = f"{CURIA_URL}#k=#s={start}#l=1033"
            responses = []

            events = []
            def path_of(url):
                parts = urlsplit(url)
                return (parts.hostname or "") + parts.path[:150]

            def handle_response(response):
                if response.request.resource_type in ("document", "xhr", "fetch") or response.status >= 400:
                    events.append(f"HTTP {response.status} {path_of(response.url)}")
                if "ProcessQuery" in response.url:
                    try:
                        responses.append(response.text())
                    except Exception as exc:
                        events.append(f"ProcessQuery Lesefehler: {type(exc).__name__} {str(exc)[:160]}")

            def failed(request):
                events.append(f"Fehlgeschlagen: {path_of(request.url)} {request.failure}")

            def js_error(error):
                events.append(f"JavaScript: {str(error)[:180]}")

            def diagnose():
                print(f"DIAGNOSE Curia Vista Seite {seite + 1}", flush=True)
                print("Ziel:", path_of(page.url))
                print("ProcessQuery-Antworten:", len(responses))
                for event in events[:30]:
                    print(" ", event)
                try:
                    print("Titel:", page.title())
                    body = page.locator("body").inner_text(timeout=3000)
                    print("Seiteninhalt:", " ".join(body.split())[:1200])
                except Exception as exc:
                    print("Seiteninhalt nicht lesbar:", type(exc).__name__)
                print("ENDE DIAGNOSE", flush=True)

            page.on("response", handle_response)
            page.on("requestfailed", failed)
            page.on("pageerror", js_error)
            print(f"Curia Vista Seite {seite + 1}/{anzahl_seiten} (Treffer ab {start}) ...", flush=True)
            try:
                page.goto(url, wait_until="networkidle", timeout=60000)
                page.wait_for_timeout(1200)
                if seite == 0 and not responses:
                    print("Noch keine ProcessQuery-Antwort. Warte bis zu 10 Sekunden zusätzlich.")
                    for _ in range(20):
                        page.wait_for_timeout(500)
                        if responses:
                            print("Verspätete Antwort eingetroffen.")
                            break
                if seite == 0 or (not responses and seite < 3):
                    diagnose()
            except Exception:
                diagnose()
                raise
            finally:
                page.remove_listener("response", handle_response)
                page.remove_listener("requestfailed", failed)
                page.remove_listener("pageerror", js_error)

            if not responses:
                print(f"Warnung: Seite {seite + 1} lieferte keine Daten.")
                continue

            affairs = []

            def extrahiere(obj):
                if isinstance(obj, dict):
                    if all(k in obj for k in (
                        "PdAffairId",
                        "PdAffairIdFormatted",
                        "PdAffairTypeId",
                        "PdAffairTypeName"
                    )):
                        if str(obj["PdAffairId"]).isdigit():
                            affairs.append((
                                str(obj["PdAffairId"]),
                                str(obj["PdAffairIdFormatted"]),
                                str(obj["PdAffairTypeId"] or ""),
                                str(obj["PdAffairTypeName"] or "")
                            ))

                    for value in obj.values():
                        extrahiere(value)

                elif isinstance(obj, list):
                    for value in obj:
                        extrahiere(value)

                elif isinstance(obj, str):
                    if obj.strip().startswith(("{", "[")):
                        try:
                            extrahiere(json.loads(obj))
                        except (ValueError, TypeError):
                            pass

            for text in responses:
                try:
                    extrahiere(json.loads(text))
                except (ValueError, TypeError):
                    pass

            
            if not affairs and seite == 0:
                print("DIAGNOSE: Keine Geschäfte erkannt.")
                print(f"Aktuelle URL: {page.url}")
                print(f"Seitentitel: {page.title()}")
                print(f"Anzahl Antworten: {len(responses)}")

                for nr, text in enumerate(responses):
                    print(f"Antwort {nr}: {len(text)} Zeichen")
                    pos = text.find("PdAffairId")

                    if pos >= 0:
                        print("PdAffairId gefunden!")
                        print(text[max(0, pos - 300):pos + 2500])
                    else:
                        print("PdAffairId NICHT gefunden.")
                        print(text[:2000])

                print("Sichtbarer Seiteninhalt:")
                print(page.locator("body").inner_text()[:4000])






            neu_auf_seite = 0
            for affair_id, formatted_id, type_id, type_name in affairs:
                if affair_id in gesehen:
                    continue

                gesehen.add(affair_id)
                alle.append({
                    "id": int(affair_id),
                    "formatted_id": formatted_id,
                    "type_id": type_id,
                    "type_name": type_name,
                    "curia_rank": len(alle) + 1,
                })
                neu_auf_seite += 1

                if len(alle) >= ANZAHL_AKTUALISIEREN:
                    break

            print(f"  {neu_auf_seite} Geschäfte gefunden")
            if len(alle) >= ANZAHL_AKTUALISIEREN:
                break

        browser.close()

    if not alle:
        raise RuntimeError("Keine aktuellen Geschäfte in Curia Vista gefunden.")

    print(f"{len(alle)} aktuelle Geschäfte gefunden.")
    return alle[:ANZAHL_AKTUALISIEREN]


def lade_archiv():
    if not DATEI.exists():
        return []

    with DATEI.open("r", encoding="utf-8") as f:
        daten = json.load(f)

    if not isinstance(daten, list):
        raise RuntimeError(f"{DATEI} enthält keine JSON-Liste.")

    return daten


def hole_detail(affair):
    affair_id = affair["id"]
    r = requests.get(
        API_URL.format(affair_id),
        headers={"Accept": "application/json"},
        timeout=30,
    )

    if r.status_code != 200:
        print(f"FEHLER bei {affair['formatted_id']}: HTTP {r.status_code}")
        return None

    data = r.json()

    # Zusätzliche, stabile Felder für die Website.
    # Die vollständige Originalantwort der Parlaments-API bleibt erhalten.
    data["_site"] = {
        "formatted_id": affair["formatted_id"],
        "type_id": affair["type_id"],
        "type_name": affair["type_name"],
        "curia_rank": affair["curia_rank"],
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }

    return data


def main():
    DATA_DIR.mkdir(exist_ok=True)

    aktuell = hole_aktuelle_geschaefte()
    archiv = lade_archiv()

    print(f"\nBisher im Archiv: {len(archiv)}")
    print(f"Aktualisiere die neuesten {len(aktuell)} Geschäfte vollständig ...\n")

    aktualisiert = []
    fehlgeschlagen = set()

    for nummer, affair in enumerate(aktuell, start=1):
        data = hole_detail(affair)

        if data is None:
            fehlgeschlagen.add(str(affair["id"]))
        else:
            aktualisiert.append(data)
            print(
                f"{nummer}/{len(aktuell)} OK: "
                f"{affair['formatted_id']} [{affair['type_name']}] - "
                f"{data.get('title', 'ohne Titel')}"
            )

        time.sleep(PAUSE_API)

    # Bestehende Version eines Datensatzes behalten, falls sein neuer Abruf
    # ausnahmsweise fehlgeschlagen ist. Sonst werden die neuesten 400 ersetzt.
    aktualisierte_ids = {str(x.get("id")) for x in aktualisiert}

    alte_nicht_ersetzte = [
        x for x in archiv
        if str(x.get("id")) not in aktualisierte_ids
    ]

    # Reihenfolge: zuerst die aktuellen Curia-Vista-Treffer,
    # danach das bisherige Archiv in seiner bisherigen Reihenfolge.
    gesamt = aktualisiert + alte_nicht_ersetzte

    # Sicherheitshalber Duplikate entfernen.
    eindeutig = []
    gesehen = set()
    for x in gesamt:
        affair_id = str(x.get("id"))
        if not affair_id or affair_id == "None" or affair_id in gesehen:
            continue
        gesehen.add(affair_id)
        eindeutig.append(x)

    tmp = DATEI.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(eindeutig, f, ensure_ascii=False, indent=2)

    tmp.replace(DATEI)

    print(f"\nFertig.")
    print(f"Neu abgerufen/überschrieben: {len(aktualisiert)}")
    print(f"Fehlgeschlagene Abrufe: {len(fehlgeschlagen)}")
    print(f"Gesamtbestand: {len(eindeutig)}")
    print(f"Datei: {DATEI}")


if __name__ == "__main__":
    main()
