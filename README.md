# PV Ertragsprognose (PV Forecast) für Home Assistant

Eine eigene Home-Assistant-Integration, die für mehrere PV-Anlagen (über [PVOutput.org](https://pvoutput.org)) eine Ertragsprognose für heute und die nächsten Tage berechnet – kalibriert auf die *eigenen* historischen Messdaten der Anlage statt auf ein generisches Panel-Orientierungsmodell.

## Funktionsweise

1. **Historie laden**: Für jede konfigurierte Anlage (PVOutput System-ID) werden Jahre an täglichen Ertragsdaten von PVOutput.org geladen und lokal gespeichert (Backfill läuft schrittweise über mehrere Update-Zyklen, um das PVOutput-API-Ratelimit nicht zu strapazieren).
2. **Wetterhistorie**: Für dieselben Tage werden historische Sonnenstunden von der kostenlosen [Open-Meteo](https://open-meteo.com) API geladen.
3. **Modell**: Pro Anlage und Kalendermonat wird eine lineare Regression `kWh = a + b × Sonnenstunden` aus den historischen Paaren gefittet (mit automatischem Ausweiten auf Nachbarmonate, falls zu wenig Datenpunkte vorhanden sind).
4. **Prognose**: Die Sonnenstunden-Vorhersage für heute und die nächsten Tage (Open-Meteo Forecast API) wird durch das Modell in eine kWh-Prognose übersetzt – pro Anlage und als Summe ("Gesamt").
5. **Stundenverteilung**: Zusätzlich wird die Tagesprognose anhand der stündlichen Einstrahlungs-Vorhersage auf Stunden verteilt (grobe, aber abhängigkeitsfreie Kurvenform) – Basis für den "Nächste Stunde"-Sensor und für das Home-Assistant-Energie-Dashboard.

## Funktionen

- Sensoren pro Anlage: Heute, Morgen, Übermorgen (bzw. so viele Tage wie konfiguriert), letzter bestätigter Ertrag, Anzahl Trainingsdaten
- Summensensoren ("Gesamt") über alle Anlagen, inkl. "Nächste Stunde"
- Integration in das Home-Assistant-**Energie-Dashboard** als Solar-Prognose-Quelle (ersetzt z. B. forecast.solar)
- Kein API-Key für die Wetterdaten nötig (Open-Meteo ist kostenlos für nicht-kommerzielle Nutzung)

## Installation

### Über HACS (eigenes Repository)

1. HACS → Integrationen → Menü (⋮) → *Benutzerdefinierte Repositories*
2. Repository-URL eintragen, Kategorie *Integration*
3. "PV Ertragsprognose" installieren, Home Assistant neu starten

### Manuell

1. Inhalt von `custom_components/pv_forecast` nach `<config>/custom_components/pv_forecast` kopieren
2. Home Assistant neu starten

## Einrichtung

Einstellungen → Geräte & Dienste → Integration hinzufügen → *PV Ertragsprognose*

Benötigt wird:
- **PVOutput.org API-Key** (kostenloser Account reicht, Limit bei Batch-Größe wird automatisch erkannt)
- **System-ID(s)** der Anlage(n) bei PVOutput (bis zu 3 im Setup-Formular, weitere über die Optionen)
- Optional: eigene Anzahl Jahre Historie, Prognosetage, Update-Intervall, Standort (Default: Home-Assistant-Standort)

## Für das Energie-Dashboard nutzen

Einstellungen → Dashboards → Energie → Solar-Produktion → als Prognosequelle den Eintrag "PV Ertragsprognose" auswählen.

## Hintergrund

Generische Ertragsprognosen (z. B. forecast.solar) müssen Ausrichtung, Verschattung und Verschmutzung der Module schätzen. Diese Integration umgeht das, indem sie direkt aus den *gemessenen* historischen Erträgen der eigenen Anlage lernt – auf Kosten davon, dass zunächst ausreichend Historie vorhanden sein muss (wird automatisch nachgeladen).

## Lizenz

MIT, siehe [LICENSE](LICENSE).
