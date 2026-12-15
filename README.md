# TTS Showcase

Ein schlankes, lokales Web-Interface zur Live-Steuerung von **Szenen**, **Charakter-Portraits (Links / Mitte / Rechts)** und einem **NPC-Initiative-/HP-Tracker** in **Tabletop Simulator** über die eingebaute External Editor API – ganz ohne separates Workshop-Mod.

## Features

- **Szenen-Steuerung:** Kompakte Szenen-Liste mit Drag-&-Drop-Sortierung, Ausblenden und direktem Setzen auf den TTS-Tisch.
- **Dynamische Portraits:** Bis zu 4 Portraits links, 1 groß in der Mitte und 4 rechts; optionaler TTS-Anzeigename pro Portrait.
- **Szenen-Cast & Portrait-Presets:** Pro Szene einen Cast festlegen sowie komplette Links/Mitte/Rechts-Portrait-Setups speichern und mit einem Klick setzen.
- **NPC-Tracker:** Gruppen & einzelne NPCs pro Szene mit HP, Initiative und optionalem D20-Initiative-Würfel direkt in TTS.
- **GitHub Image-Sync:** Bilder direkt aus dem Tool in ein eigenes GitHub-Repository hochladen, damit auch Mitspieler online alle Bilder sehen.
- **Auto-Update:** Prüft beim Start auf neue Versionen auf GitHub und installiert Updates per Klick – ohne `settings.json`, `github.json`, `urls.json` oder eigene Bilder zu überschreiben.

## Voraussetzungen

- **Tabletop Simulator** (mit aktiver External Editor API auf Port `39999` – ist in TTS standardmäßig aktiv, sobald ein Spiel geladen ist).
- **Python 3** (unter Windows installiert `Start_Showcase.bat` fehlendes Python 3 bei Bedarf automatisch über `winget`; es werden keine `pip`-Pakete benötigt).

## Schnellstart (Windows)

1. Projekt herunterladen oder klonen.
2. **`Start_Showcase.bat`** per Doppelklick starten.
3. Der Browser öffnet automatisch `http://127.0.0.1:8765`.
4. Über `☰ → Einstellungen` die eigenen Ordner für `Scenes` und `Portraits` wählen (Standard: `Scenes/` und `Portraits/`).

### Nutzung im LAN (z. B. Tablet / Zweitgerät)

Aus Sicherheitsgründen bindet der Server standardmäßig nur an `127.0.0.1` (lokaler PC). Für Zugriff aus dem eigenen Heimnetz mit `--lan` starten:

```bat
python server.py --lan --open
```

*(Hinweis: Im LAN-Modus sollte das Tool nur in vertrauenswürdigen Netzwerken betrieben werden, da keine Benutzeranmeldung vorgeschaltet ist.)*

## Updates

Beim Start prüft das Tool automatisch `version.json` auf `mtpear/tts-showcase`. Sobald eine neue Version verfügbar ist, erscheint oben rechts ein grünes Update-Badge (zusätzlich jederzeit über `☰ → Nach Updates suchen`).

## Hinweis zu Bild-Assets

Jeder Nutzer ist für die Rechte an den verwendeten Szenen- und Portrait-Bildern sowie hochgeladenen URLs selbst verantwortlich. Dieses Repository enthält keine urheberrechtlich geschützten Artworks.

## Lizenz

PolyForm Noncommercial License 1.0.0 (nicht-kommerzielle Nutzung erlaubt, Verkauf / kommerzielle Nutzung untersagt) – siehe [LICENSE](LICENSE).
