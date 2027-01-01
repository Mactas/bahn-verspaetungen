# Fahrgastrechte: automatisch ausgefülltes Formular

Das Tool füllt das **offizielle DB-Fahrgastrechte-Formular** automatisch aus und lädt es
herunter. Grundlage ist die Recherche in `Fahrgastrechte_Automatisierung_Recherche.md`
und das Referenzskript `fahrgastrechte_form.py`.

## Was das Tool kann – und was nicht

| | |
|---|---|
| **Kann** | Das PDF-Formular vollständig ausfüllen (60 AcroForm-Felder), für eine einzelne Fahrt oder alle anspruchsberechtigten Fahrten auf einmal; Anspruch berechnen (25 % ab 60 min, 50 % ab 120 min, 4-€-Mindestbetrag) |
| **Kann nicht** | Die **Unterschrift** leisten (Feld `signature` bleibt leer), **Belege** beilegen, den Antrag **einreichen**. Die DB hat kein öffentliches API dafür; die Einreichung läuft über Post, Reisezentrum oder EU-Formular per E-Mail. |

## Bedienung

1. **Angaben einmalig eintragen** (Abschnitt „Fahrgastrechte-Formular“ auf der Seite):
   - *Person*: Anrede, Titel, Vor-/Nachname, Straße + Hausnr., PLZ, Wohnort, Staat, Telefon, E-Mail
   - *Ticket*: digitales Ticket (Auftragsnummer), BahnCard 100 (+ Geburtsdatum), Zeitkarte,
     BahnBonus, anderes Ticket
   - *Entschädigung*: Geldauszahlung (Kontoinhaber, IBAN, BIC) oder Gutschein
   - *Optional*: Aktenzeichen, Fahrpreis (für die Anspruchsberechnung), Zusatzausgaben
     (Zusatzticket, Taxi, Übernachtung), Reservierung/Fahrrad, Sonstiges, Datum
2. **„Angaben speichern“** – die Daten werden als Cookie `fgdata` (ein Jahr) und zusätzlich
   in `localStorage` gespeichert. „Gespeicherte Angaben löschen“ räumt beides weg.
3. **Abfrage starten** – die Mindestverspätung ist standardmäßig **60 min**.
4. In der Ergebnistabelle auf **„PDF“** klicken (nur bei Fahrten mit ≥ 60 min Verspätung oder
   Ausfall sichtbar) oder **„Fahrgastrechte-PDFs“** für alle auf einmal. Die Datei heißt
   `fahrgastrechte_ice2812_2026-11-03.pdf` und wird direkt heruntergeladen.

## Wie es technisch funktioniert

- **PDF-Bibliothek:** [pdf-lib](https://pdf-lib.js.org/) (MIT). In der Standalone-Datei
  eingebettet (`window.PDFLib`), in der Server-Variante aus `webapp/static/pdf-lib.bundle.js`
  (Build-Erzeugnis, `build.py --rebuild-lib`) – fehlt die Datei, wird sie vom CDN
  (jsDelivr) nachgeladen. Kein Server nötig – funktioniert auch per `file://` und auf
  GitHub Pages.
- **Formular-Vorlage:** das Originalformular 2025 (ME 08/25) liegt **nicht** im Repository
  (~92 kB, fremdes Dokument). `webapp/fgform.py` lädt es bei Bedarf von der offiziellen
  URL der DB (`cms.static-bahn.de/…/Fahrgastrechte-Formular_deutsch-feb25-2.pdf`) und
  prüft die SHA-1 der getesteten Fassung. Die Server-Variante liefert es über
  `GET /api/fahrgastrechte/vorlage`, die Standalone-Datei bettet es beim Bauen
  als base64 ein.
- **Gemeinsames Modul:** `webapp/static/fahrgastrechte.js` (`window.FGForm`) wird von **beiden**
  Varianten genutzt: `buildData()` baut die Formulardaten aus Fahrt + Person, `fill()` füllt
  das PDF, `entitlement()` rechnet den Anspruch, `savePersonal()`/`loadPersonal()` kümmern
  sich um Cookie + localStorage.

### Vier Fallstricke (im Code berücksichtigt)

1. **Datum/Zeit sind gestückelt** – `planned_day/-month/-year` (Jahr **2-stellig**, 2026 → `26`)
   und `_hours`/`_minutes`. `splitDate()`/`splitTime()` in `fahrgastrechte.js` erledigen das.
2. **MaxLen** – der PDF-Reader schneidet Überlanges stillschweigend ab. `clamp()` kürzt vorab
   auf die Feldlänge (z. B. IBAN 34, BIC 11, PLZ 5, Straße 33).
3. **Radio-Optionen** – pdf-lib liefert die Beschriftungen bereits ohne `#xx`-Escapes, deshalb
   werden sie exakt über `RADIO[...]` gesetzt (z. B. „Geldauszahlung/Überweisung“).
4. **Comb-Felder verlieren in pdf.js die Leerzeichen.** 40 der Textfelder (Bahnhof, Name,
   Adresse, IBAN, Auftragsnummer …) haben das Comb-Flag (`/Ff` Bit 25) und zeichnen jedes
   Zeichen in eine eigene Zelle. pdf.js (Firefox) holt den anzuzeigenden Text aus dem
   Appearance-Stream und entfernt dort bei Comb-Feldern **jeden Weißraum**
   (`pdf.mjs`: `if (fieldFormattedValues && this.data.comb)
   fieldFormattedValues = fieldFormattedValues.replaceAll(/\s+/g, '')`). Aus
   „Frankfurt (Main) Hbf“ wird so „Frankfurt(Main)Hbf“ – die Wörter rutschen in der
   Zellenreihe zusammen, und das nächste Wort steht in der falschen Zelle.
   **Lösung:** Nach `updateFieldAppearances()` wird bei Comb-Feldern das `/AP` wieder
   gelöscht und `/NeedAppearances true` gesetzt. Der Viewer zeichnet das Feld dann selbst:
   das Comb-Gitter bleibt (MuPDF, Poppler, PDFium zeigen es unverändert), und die
   Leerzeichen stimmen.
   *Nebenbefund:* Die Feldauswahl darf dafür **nicht** über `field.constructor.name`
   laufen – im minifizierten Bundle heißt die Klasse nur noch `t`. Geprüft wird deshalb
   über `typeof field.isCombed === 'function'`.

### Anspruchsberechnung

| Verspätung am Ziel | Entschädigung |
|---|---|
| < 60 min | kein Anspruch |
| 60–119 min | 25 % des Fahrpreises |
| ≥ 120 min | 50 % des Fahrpreises |

Beträge unter **4 €** werden nicht ausgezahlt (Hinweis in der Statuszeile). Bei Ausfall
(„Reise nicht angetreten“) wird `journey = nicht_angetreten` gesetzt und die tatsächliche
Ankunft leer gelassen.

## Datenschutz

Die Personendaten verlassen den Browser **nicht**: kein Server-Aufruf, keine Logs. Sie liegen
im Cookie `fgdata` (base64-kodiertes JSON, `max-age` 1 Jahr, `SameSite=Lax`) und in
`localStorage['fgdata']` – der Rückfall greift vor allem bei `file://` und gesperrten Cookies.
Auf einem geteilten Rechner „Gespeicherte Angaben löschen“ klicken.

## Rechtlicher Hinweis

Die automatisierte *Verarbeitung* passiert beim Servicecenter Fahrgastrechte (DB Dialog GmbH),
nicht beim Antragsteller. Das Formular muss unterschrieben werden; wer fremde Anträge
einreicht, braucht eine Vollmacht. Frist: **12 Monate** nach Ablauf der Gültigkeit der Fahrkarte.
