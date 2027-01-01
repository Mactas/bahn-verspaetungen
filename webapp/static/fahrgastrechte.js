/* Fahrgastrechte: offizielles DB-Formular automatisch ausfüllen.
 *
 * Grundlage: Formular 2025 (ME/08/25) der DB Fernverkehr AG, ein AcroForm-PDF mit
 * 60 Feldern. Gefüllt wird im Browser mit pdf-lib (window.PDFLib) – dieselbe
 * Feldlogik wie im Referenzskript fahrgastrechte_form.py (PyMuPDF).
 *
 * Wichtig (aus der Recherche):
 *   - Datum/Zeit sind gestückelt (planned_day/-month/-year, 2-stelliges Jahr).
 *   - Werte über MaxLen schneidet der Reader ab -> wir kürzen vorab.
 *   - Comb-Felder verlieren in pdf.js die Leerzeichen -> /AP entfernen +
 *     NeedAppearances (siehe fill()).
 *   - Das Feld `signature` (/Sig) bleibt leer: Unterschrift nur von Hand.
 *
 * Verwendung:
 *   const bytes = await FGForm.fill(pdfTemplateBytes, data);
 *   // -> Uint8Array, als PDF speichern/herunterladen
 */
(function (global) {
  'use strict';

  // ---- Feldkatalog (aus dem Formular ausgelesen, Stand 2025 / ME 08/25) ----

  const TEXT_MAXLEN = {
    journey_brokenoff_station: 23, journey_cutshort_station: 23,
    planned_day: 2, planned_month: 2, planned_year: 2,
    planned_departure_station: 26, planned_departure_hours: 2,
    planned_departure_minutes: 2, planned_destination_station: 26,
    planned_destination_hours: 2, planned_destination_minutes: 2,
    arrived_day: 2, arrived_month: 2, arrived_year: 2,
    arrived_hours: 2, arrived_minutes: 2,
    further_text: 26,
    ticket_digital_number: 18, ticket_bahncard100_number: 18,
    ticket_bahncard100_day: 2, ticket_bahncard100_month: 2, ticket_bahncard100_year: 4,
    ticket_season_number: 18, ticket_bahnbonus_number: 18,
    compensation_accountholder: 41, compensation_iban: 34, compensation_bic: 11,
    compensation_referencenumber: 41, personal_company: 41, personal_academic: 20,
    personal_firstname: 20, personal_lastname: 20, personal_additional: 20,
    personal_telephone: 20, personal_street: 33, personal_housenumber: 7,
    personal_country: 3, personal_postcode: 5, personal_city: 28,
    personal_emailaddress: 41, date: 10,
  };

  // Radio-Gruppen: logischer Wert -> Beschriftung im PDF (pdf-lib liefert die
  // Optionen bereits dekodiert, also ohne #xx-Escapes).
  const RADIO = {
    journey: {
      verspaetung_ziel: 'Verspätung am Ziel (mind. 60 Minuten)',
      nicht_angetreten:
        'Reise nicht angetreten (Zugausfall oder erwartete Verspätung am Ziel von mind. 60 Minuten)',
      abgebrochen_start: 'Reise unterwegs abgebrochen und zurück zum Startbahnhof',
      unterbrochen_verkehrsmittel:
        'Reise unterbrochen und mit anderem Verkehrsmittel fortgesetzt, für das Zusatzkosten entstanden sind',
    },
    planned_direction: { hinfahrt: 'Hinfahrt', rueckfahrt: 'Rückfahrt' },
    compensation: { gutschein: 'Gutschein', geldauszahlung: 'Geldauszahlung/Überweisung' },
    personal: { frau: 'Frau', herr: 'Herr', neutral: 'Neutrale Anrede' },
  };

  const CHECKBOXES = [
    'additional_ticket', 'additional_transport', 'additional_overnight', 'additional_other',
    'further_noseat', 'further_nobicycle', 'further_other',
    'ticket_digital', 'ticket_bahncard100', 'ticket_season', 'ticket_bahnbonus', 'ticket_other',
    'personal_email', 'personal_englishreply',
  ];

  // ---- Helfer -------------------------------------------------------------

  function splitDate(iso) {                     // '2026-11-05' -> {day,month,year}
    const p = String(iso).slice(0, 10).split('-');
    return { day: p[2], month: p[1], year: p[0].slice(2) };   // Jahr 2-stellig!
  }

  function splitTime(hhmm) {                    // '08:12' -> {hours,minutes}
    const p = String(hhmm).slice(0, 5).split(':');
    return { hours: p[0], minutes: p[1] };
  }

  /** '2026-11-05 08:12' | '2026-11-05T08:12' | Date -> {date:'2026-11-05', time:'08:12'} */
  function splitStamp(v) {
    if (v == null) return null;
    if (v instanceof Date) {
      const iso = new Date(v.getTime()).toISOString();
      return { date: iso.slice(0, 10), time: iso.slice(11, 16) };
    }
    const s = String(v);
    return { date: s.slice(0, 10), time: s.slice(11, 16) };
  }

  function todayDe() {                          // '05.11.2026'
    const d = new Date();
    const p = (x) => String(x).padStart(2, '0');
    return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()}`;
  }

  /** Kürzt auf die MaxLen des PDF-Feldes (der Reader schneidet sonst stillschweigend ab). */
  function clamp(name, value) {
    const s = value == null ? '' : String(value);
    const max = TEXT_MAXLEN[name];
    return (max && s.length > max) ? s.slice(0, max) : s;
  }

  // ---- Anspruchsberechnung (VO (EU) 2021/782) -----------------------------

  /**
   * Entschädigung nach Verspätung am Ziel:
   *   60–119 min -> 25 %, ab 120 min -> 50 % des Fahrpreises, mind. 4 € Auszahlung.
   * @returns {{eligible:boolean, percent:number, amount:number|null, note:string}}
   */
  function entitlement(delayMin, ticketPrice) {
    const d = Number(delayMin);
    if (!isFinite(d) || d < 60) {
      return { eligible: false, percent: 0, amount: null,
               note: 'Kein Anspruch: unter 60 Minuten Verspätung am Ziel.' };
    }
    const percent = d >= 120 ? 50 : 25;
    let amount = null;
    let note = `${percent} % des Fahrpreises`;
    if (ticketPrice != null && isFinite(Number(ticketPrice)) && Number(ticketPrice) > 0) {
      amount = Math.round(Number(ticketPrice) * percent) / 100;
      if (amount < 4) {
        note = `${percent} % = ${amount.toFixed(2)} € – Beträge unter 4 € werden nicht ausgezahlt.`;
      } else {
        note = `${percent} % von ${Number(ticketPrice).toFixed(2)} € = ${amount.toFixed(2)} €`;
      }
    } else {
      note = `${percent} % des Fahrpreises (Fahrpreis nicht angegeben)`;
    }
    return { eligible: true, percent, amount, note };
  }

  // ---- Antragsdaten aus einer Fahrt + Personendaten bauen -----------------

  /**
   * @param {object} ride   Fahrt aus der Ergebnisliste, normalisiert:
   *        { from, to, depPlanned, depActual, arrPlanned, arrActual,
   *          cancelled, trainType, trainNumber }
   *        Zeiten dürfen 'YYYY-MM-DD HH:MM' oder Date/millis sein.
   * @param {object} person Personendaten + Ticket + Entschädigung (siehe Fields unten)
   * @returns {object} data-Dict für FGForm.fill()
   */
  function buildData(ride, person) {
    const p = person || {};
    const dep = splitStamp(ride.depPlanned);
    const arrP = splitStamp(ride.arrPlanned);
    const arrA = splitStamp(ride.arrActual) || arrP;
    const data = {};

    // Was ist passiert?
    if (ride.cancelled) {
      data.journey = 'nicht_angetreten';
    } else {
      data.journey = p.journey || 'verspaetung_ziel';
    }
    data.planned_direction = p.planned_direction || 'hinfahrt';

    // Geplante Reise
    if (dep) {
      const d = splitDate(dep.date), t = splitTime(dep.time);
      data.planned_date = dep.date;
      data.planned_departure_station = ride.from || p.planned_departure_station || '';
      data.planned_departure_time = dep.time;
      data._planned = { d, t };
    }
    if (arrP) {
      data.planned_destination_station = ride.to || p.planned_destination_station || '';
      data.planned_destination_time = arrP.time;
    }
    // Tatsächliche Ankunft (bei Nichtantritt leer lassen)
    if (!ride.cancelled && arrA) {
      data.arrived_date = arrA.date;
      data.arrived_time = arrA.time;
    }

    // Ticket
    const ticket = p.ticket || 'digital';
    if (ticket === 'digital') {
      data.ticket_digital = true;
      if (p.ticket_digital_number) data.ticket_digital_number = p.ticket_digital_number;
    } else if (ticket === 'bahncard100') {
      data.ticket_bahncard100 = true;
      if (p.ticket_bahncard100_number) data.ticket_bahncard100_number = p.ticket_bahncard100_number;
      if (p.birthdate) {
        const b = splitDate(p.birthdate);          // JJJJ wird hier 4-stellig gebraucht
        data.ticket_bahncard100_day = b.day;
        data.ticket_bahncard100_month = b.month;
        data.ticket_bahncard100_year = String(p.birthdate).slice(0, 4);
      }
    } else if (ticket === 'season') {
      data.ticket_season = true;
      if (p.ticket_season_number) data.ticket_season_number = p.ticket_season_number;
    } else if (ticket === 'bahnbonus') {
      data.ticket_bahnbonus = true;
      if (p.ticket_bahnbonus_number) data.ticket_bahnbonus_number = p.ticket_bahnbonus_number;
    } else if (ticket === 'other') {
      data.ticket_other = true;
    }

    // Entschädigung
    const comp = p.compensation || 'geldauszahlung';
    data.compensation = comp;
    if (comp === 'geldauszahlung') {
      data.compensation_accountholder = p.compensation_accountholder || '';
      data.compensation_iban = p.compensation_iban || '';
      data.compensation_bic = p.compensation_bic || '';
      if (p.compensation_referencenumber) {
        data.compensation_referencenumber = p.compensation_referencenumber;
      }
    }

    // Person
    data.personal = p.personal || 'frau';
    for (const k of ['personal_academic', 'personal_firstname', 'personal_lastname',
                     'personal_additional', 'personal_company', 'personal_telephone',
                     'personal_street', 'personal_housenumber', 'personal_country',
                     'personal_postcode', 'personal_city']) {
      if (p[k]) data[k] = p[k];
    }
    if (p.personal_emailaddress) {
      data.personal_email = true;
      data.personal_emailaddress = p.personal_emailaddress;
    }
    if (p.personal_englishreply) data.personal_englishreply = true;

    // Abschluss
    data.date = p.date || todayDe();

    // Zusatzangaben
    if (p.additional_ticket) data.additional_ticket = true;
    if (p.additional_transport) data.additional_transport = true;
    if (p.additional_overnight) data.additional_overnight = true;
    if (p.additional_other) data.additional_other = true;
    if (p.further_noseat) data.further_noseat = true;
    if (p.further_nobicycle) data.further_nobicycle = true;
    if (p.further_other) data.further_other = true;
    if (p.further_text) data.further_text = p.further_text;

    return data;
  }

  // ---- PDF füllen ---------------------------------------------------------

  /**
   * Füllt das AcroForm-PDF.
   * @param {Uint8Array} templateBytes  das leere Originalformular
   * @param {object} data               data-Dict (siehe buildData)
   * @returns {Promise<Uint8Array>}     gefülltes PDF
   */
  async function fill(templateBytes, data) {
    const PL = global.PDFLib;
    if (!PL) throw new Error('PDF-Bibliothek (pdf-lib) nicht geladen.');
    const doc = await PL.PDFDocument.load(templateBytes, { updateMetadata: false });
    const form = doc.getForm();
    const font = await doc.embedFont(PL.StandardFonts.Helvetica);

    // Textfelder
    for (const [name, max] of Object.entries(TEXT_MAXLEN)) {
      let v = data[name];
      if (v == null || v === '') continue;
      v = clamp(name, v);
      let field;
      try { field = form.getTextField(name); } catch { continue; }
      field.setText(v);
      field.setFontSize(8);
    }

    // Radio-Gruppen
    for (const [group, options] of Object.entries(RADIO)) {
      const wanted = data[group];
      if (!wanted) continue;
      const label = options[wanted];
      if (!label) continue;
      try { form.getRadioGroup(group).select(label); } catch { /* Gruppe nicht vorhanden */ }
    }

    // Checkboxen
    for (const name of CHECKBOXES) {
      if (!data[name]) continue;
      try { form.getCheckBox(name).check(); } catch { /* nicht vorhanden */ }
    }

    // Datum/Zeit aus den ISO-Werten in die gestückelten Felder schreiben
    const put = (name, value) => {
      if (value == null || value === '') return;
      try {
        const f = form.getTextField(name);
        f.setText(clamp(name, value));
        f.setFontSize(8);
      } catch { /* Feld fehlt */ }
    };
    if (data.planned_date) {
      const d = splitDate(data.planned_date);
      put('planned_day', d.day); put('planned_month', d.month); put('planned_year', d.year);
    }
    if (data.planned_departure_time) {
      const t = splitTime(data.planned_departure_time);
      put('planned_departure_hours', t.hours); put('planned_departure_minutes', t.minutes);
    }
    if (data.planned_destination_time) {
      const t = splitTime(data.planned_destination_time);
      put('planned_destination_hours', t.hours); put('planned_destination_minutes', t.minutes);
    }
    if (data.arrived_date) {
      const d = splitDate(data.arrived_date);
      put('arrived_day', d.day); put('arrived_month', d.month); put('arrived_year', d.year);
    }
    if (data.arrived_time) {
      const t = splitTime(data.arrived_time);
      put('arrived_hours', t.hours); put('arrived_minutes', t.minutes);
    }

    form.updateFieldAppearances(font);

    // Comb-Felder (40 der Textfelder, u. a. Bahnhof, Name, IBAN): Appearance
    // wieder verwerfen und stattdessen NeedAppearances setzen.
    //
    // Grund: pdf.js (Firefox) holt den anzuzeigenden Text aus dem
    // Appearance-Stream und entfernt bei Comb-Feldern jeden Weißraum
    // (pdf.mjs: `if (fieldFormattedValues && this.data.comb)
    //   fieldFormattedValues = fieldFormattedValues.replaceAll(/\s+/g, '')`).
    // Aus "Frankfurt (Main) Hbf" wird so "Frankfurt(Main)Hbf" – die Wörter
    // rutschen in der Zellenreihe zusammen und der Rest steht in falschen Zellen.
    // Ohne Appearance zeichnet der Viewer das Feld selbst: das Comb-Gitter bleibt,
    // die Leerzeichen stimmen.
    let stripped = 0;
    for (const field of form.getFields()) {
      // Kein `constructor.name`-Vergleich: im minifizierten Bundle heißt die
      // Klasse nur noch "t". Stattdessen auf die Methode prüfen.
      if (typeof field.isCombed !== 'function' || !field.isCombed()) continue;
      for (const widget of field.acroField.getWidgets()) {
        if (widget.dict.has(PL.PDFName.of('AP'))) {
          widget.dict.delete(PL.PDFName.of('AP'));
          stripped++;
        }
      }
    }
    if (stripped) {
      const acroForm = doc.catalog.AcroForm();
      if (acroForm) acroForm.set(PL.PDFName.of('NeedAppearances'), PL.PDFBool.True);
    }

    return doc.save();
  }

  // ---- Persistenz der Personendaten (Cookie, localStorage als Rückfall) ----

  const COOKIE = 'fgdata';
  const STORE_KEY = 'fgdata';
  const ONE_YEAR = 60 * 60 * 24 * 365;

  function b64encode(s) {
    return btoa(unescape(encodeURIComponent(s)));
  }
  function b64decode(s) {
    return decodeURIComponent(escape(atob(s)));
  }

  function savePersonal(data) {
    const json = JSON.stringify(data || {});
    // 1) Cookie (wie gewünscht) – funktioniert bei http(s), nicht bei file://
    try {
      const val = encodeURIComponent(b64encode(json));
      document.cookie = `${COOKIE}=${val}; max-age=${ONE_YEAR}; path=/; SameSite=Lax`;
    } catch { /* Cookies gesperrt */ }
    // 2) localStorage als Rückfall (v. a. für file:// und gesperrte Cookies)
    try { global.localStorage.setItem(STORE_KEY, json); } catch { /* gesperrt */ }
  }

  function loadPersonal() {
    // Cookie bevorzugen
    try {
      const m = document.cookie.match(new RegExp('(?:^|; )' + COOKIE + '=([^;]*)'));
      if (m && m[1]) {
        const json = b64decode(decodeURIComponent(m[1]));
        const obj = JSON.parse(json);
        if (obj && typeof obj === 'object') return obj;
      }
    } catch { /* kaputtes Cookie */ }
    try {
      const raw = global.localStorage.getItem(STORE_KEY);
      if (raw) {
        const obj = JSON.parse(raw);
        if (obj && typeof obj === 'object') return obj;
      }
    } catch { /* gesperrt */ }
    return {};
  }

  function clearPersonal() {
    try { document.cookie = `${COOKIE}=; max-age=0; path=/; SameSite=Lax`; } catch {}
    try { global.localStorage.removeItem(STORE_KEY); } catch {}
  }

  global.FGForm = {
    TEXT_MAXLEN, RADIO, CHECKBOXES,
    splitDate, splitTime, splitStamp, todayDe, clamp,
    entitlement, buildData, fill,
    savePersonal, loadPersonal, clearPersonal,
  };
})(typeof window !== 'undefined' ? window : globalThis);
