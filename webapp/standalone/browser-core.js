/* Browser-Kernlogik: Verspätungen direkt aus dem Parquet-Archiv (Hugging Face) lesen.
 *
 * Verwendet hyparquet (siehe HY-Global) und arbeitet ausschließlich mit HTTP-Range-Requests:
 * es werden nur die Row-Groups geladen, deren Zeitstatistiken das gewählte Datumsfenster
 * überlappen, und davon nur die benötigten Spalten.
 *
 * Zeitstempel: Der Datensatz enthält naive deutsche Ortszeit (Europe/Berlin). hyparquet
 * wandelt sie in JS-Date-Objekte um, deren UTC-Felder genau diese Ortszeit abbilden.
 * Deshalb rechnen wir durchgehend mit Date.UTC(...) ("Ortszeit als UTC") – ein Vergleich
 * mit Date.UTC(year, month-1, day) entspricht damit dem lokalen Kalendertag.
 */
(function (global) {
  'use strict';

  const HF_BASE = 'https://huggingface.co/datasets/piebro/deutsche-bahn-data/resolve/main/monthly_processed_data/';
  const HF_TREE = 'https://huggingface.co/api/datasets/piebro/deutsche-bahn-data/tree/main/monthly_processed_data';
  const DAY = 86400000;

  const ALLOWED_TYPES = ['ICE', 'IC', 'EC', 'ECE', 'RJ', 'RJX', 'FLX', 'NJ', 'EN', 'TGV'];

  // Spalten, die für die Auswertung gebraucht werden (alles andere wird nie geladen)
  const COLUMNS = [
    'eva', 'train_type', 'train_number', 'final_destination_station',
    'train_line_station_num',
    'arrival_planned_time', 'arrival_change_time',
    'departure_planned_time', 'departure_change_time',
    'arrival_is_canceled', 'departure_is_canceled',
    'is_additional_stop', 'is_replacement_train',
    'has_plan_record', 'replaced_train_type', 'replaced_train_number',
    'id',
  ];

  // Zeitspalten als Millisekunden-Zahlen (statt Date-Objekte) -> deutlich weniger Speicher
  const PARSERS = {
    timestampFromNanoseconds(n) { const q = n / 1000000n; return Number(n % 1000000n < 0n ? q - 1n : q); },
    timestampFromMicroseconds(n) { const q = n / 1000n; return Number(n % 1000n < 0n ? q - 1n : q); },
    timestampFromMilliseconds(n) { return Number(n); },
  };

  // --- kleine Helfer -------------------------------------------------------

  function isoDate(ms) {
    const d = new Date(ms);
    const p = (x) => String(x).padStart(2, '0');
    return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())}`;
  }

  function fmtDateTime(ms) {
    if (ms == null) return null;
    const d = new Date(ms), p = (x) => String(x).padStart(2, '0');
    return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
  }

  function parseDay(s) {            // 'YYYY-MM-DD' -> ms (Ortszeit als UTC)
    const [y, m, d] = s.split('-').map(Number);
    return Date.UTC(y, m - 1, d);
  }

  function monthsBetween(a, b) {
    const out = [];
    let y = a.getUTCFullYear(), m = a.getUTCMonth() + 1;
    const ey = b.getUTCFullYear(), em = b.getUTCMonth() + 1;
    while (y < ey || (y === ey && m <= em)) {
      out.push(`${y}-${String(m).padStart(2, '0')}`);
      m += 1; if (m === 13) { y += 1; m = 1; }
    }
    return out;
  }

  function rideKey(id) {            // "<fahrt>-<halt-nr>" -> "<fahrt>"
    const i = id.lastIndexOf('-');
    return i < 0 ? id : id.slice(0, i);
  }

  // --- Monatsliste ---------------------------------------------------------

  let _monthsCache = null;

  async function availableMonths() {
    if (_monthsCache) return _monthsCache;
    try {
      const r = await fetch(HF_TREE, { headers: { Accept: 'application/json' } });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const list = await r.json();
      const set = new Set();
      for (const e of list) {
        const m = /data-(\d{4}-\d{2})\.parquet$/.exec(e.path || '');
        if (m) set.add(m[1]);
      }
      _monthsCache = [...set].sort();
    } catch (err) {
      _monthsCache = [];
    }
    return _monthsCache;
  }

  // --- Row-Group-Auswahl über Zeitstatistiken ------------------------------

  function columnStats(rg, name) {
    for (const c of rg.columns) {
      if (c.meta_data && c.meta_data.path_in_schema.join('.') === name) {
        const st = c.meta_data.statistics;
        if (!st) return null;
        const mn = st.min_value ?? st.min;
        const mx = st.max_value ?? st.max;
        const a = mn && mn.getTime ? mn.getTime() : (typeof mn === 'number' ? mn : null);
        const b = mx && mx.getTime ? mx.getTime() : (typeof mx === 'number' ? mx : null);
        return (a == null || b == null) ? null : { min: a, max: b };
      }
    }
    return null;
  }

  // Row-Groups, die irgendein Ereignis (Ankunft ODER Abfahrt) im Fenster [t0, t1] haben
  function selectRowGroups(md, t0, t1) {
    const out = [];
    let start = 0;
    md.row_groups.forEach((rg, i) => {
      const n = Number(rg.num_rows);
      const sDep = columnStats(rg, 'departure_planned_time');
      const sArr = columnStats(rg, 'arrival_planned_time');
      let keep = false;
      if (!sDep && !sArr) keep = true;                       // keine Statistik -> sicherheitshalber lesen
      else if (sDep && sDep.max >= t0 && sDep.min <= t1) keep = true;
      else if (sArr && sArr.max >= t0 && sArr.min <= t1) keep = true;
      if (keep && n > 0) out.push({ index: i, rowStart: start, rowEnd: start + n });
      start += n;
    });
    return out;
  }

  function estimateBytes(md, groups) {
    const need = new Set(COLUMNS);
    let total = 0;
    for (const g of groups) {
      for (const c of md.row_groups[g.index].columns) {
        if (need.has(c.meta_data.path_in_schema.join('.'))) total += Number(c.meta_data.total_compressed_size);
      }
    }
    return total;
  }

  // --- Daten laden ---------------------------------------------------------

  async function ensureFile(url, cache) {
    if (cache.has(url)) return cache.get(url);
    const HY = global.HY;
    const file = global.HY.cachedAsyncBuffer
      ? global.HY.cachedAsyncBuffer(await HY.asyncBufferFromUrl({ url }))
      : await HY.asyncBufferFromUrl({ url });
    cache.set(url, file);
    return file;
  }

  /**
   * Liest alle Zeilen eines Row-Groups spaltenweise und behält nur die relevanten.
   * (spaltenweise Reduktion statt 1 Objekt pro Zeile -> deutlich weniger Speicher)
   */
  async function readGroup(file, md, group, fromSet, toSet, typeSet) {
    const HY = global.HY;
    const cols = COLUMNS;
    const n = group.rowEnd - group.rowStart;
    const buf = {};                       // Spalte -> Array(n)
    for (const c of cols) buf[c] = new Array(n);

    await HY.parquetRead({
      file, metadata: md, compressors: HY.compressors,
      columns: cols, rowStart: group.rowStart, rowEnd: group.rowEnd,
      rowFormat: 'object',
      parsers: PARSERS,
      onComplete: () => {},
      onChunk: (chunk) => {
        const name = chunk.columnName;
        const arr = buf[name];
        if (!arr) return;
        const off = chunk.rowStart - group.rowStart;
        const data = chunk.columnData;
        for (let i = 0; i < data.length; i++) arr[off + i] = data[i];
      },
    });

    const out = [];
    for (let i = 0; i < n; i++) {
      const eva = buf.eva[i];
      const isFrom = fromSet.has(eva), isTo = toSet.has(eva);
      if (!isFrom && !isTo) continue;
      if (!typeSet.has(buf.train_type[i])) continue;
      const dep = buf.departure_planned_time[i];
      const arr = buf.arrival_planned_time[i];
      if (dep == null && arr == null) continue;
      out.push({
        eva, from: isFrom, to: isTo,
        tt: buf.train_type[i], tn: buf.train_number[i],
        dest: buf.final_destination_station[i],
        stop: buf.train_line_station_num[i],
        dep, arr,
        dch: buf.departure_change_time[i], ach: buf.arrival_change_time[i],
        dcanc: !!buf.departure_is_canceled[i], acanc: !!buf.arrival_is_canceled[i],
        dadd: !!buf.is_additional_stop[i], aadd: !!buf.is_additional_stop[i],
        repl: !!buf.is_replacement_train[i],
        rtt: buf.replaced_train_type[i], rtn: buf.replaced_train_number[i],
        key: rideKey(buf.id[i]),
      });
    }
    return out;
  }

  // --- Abfrage -------------------------------------------------------------

  /**
   * @param {object} p
   * @param {string[]} p.fromEvas  alle EVA-Nummern des Startbahnhofs
   * @param {string[]} p.toEvas
   * @param {string[]} p.types
   * @param {string} p.start  'YYYY-MM-DD'
   * @param {string} p.end
   * @param {number} p.minDelay
   * @param {boolean} p.includeCancelled
   * @param {string} p.measure  'max' | 'arrival' | 'departure'
   * @param {function} [p.onProgress]  (fraction, text) => void
   * @param {function} [p.shouldCancel]
   */
  async function query(p) {
    const HY = global.HY;
    if (!HY) throw new Error('Parquet-Bibliothek nicht geladen.');
    const fromSet = new Set(p.fromEvas), toSet = new Set(p.toEvas), typeSet = new Set(p.types);
    const warnings = [];

    const tStart = parseDay(p.start);
    const tEnd = parseDay(p.end) + DAY;          // exklusiv
    const monthFrom = new Date(tStart), monthTo = new Date(tEnd - DAY);

    const have = new Set(await availableMonths());
    const wanted = monthsBetween(monthFrom, monthTo);
    const months = wanted.filter((m) => have.size === 0 || have.has(m));
    const missing = wanted.filter((m) => have.size && !have.has(m));
    if (missing.length) warnings.push('Für folgende Monate liegen (noch) keine Daten vor: ' + missing.join(', '));
    if (have.size === 0) warnings.push('Monatsliste konnte nicht geladen werden (offline?) – versuche gewählte Monate direkt.');

    const progress = (f, text) => { if (p.onProgress) p.onProgress(f, text); };
    const fileCache = p.fileCache || new Map();

    // 1) Dateien öffnen, Row-Groups bestimmen
    const plan = [];   // {month, md, groups, bytes}
    let totalBytes = 0;
    for (let i = 0; i < months.length; i++) {
      const m = months[i];
      progress(0.02 + 0.10 * (i / Math.max(1, months.length)), `Öffne ${m} …`);
      const url = HF_BASE + `data-${m}.parquet`;
      let file;
      try {
        file = await ensureFile(url, fileCache);
      } catch (err) {
        warnings.push(`Monat ${m} konnte nicht geladen werden: ${err.message}`);
        continue;
      }
      const md = await HY.parquetMetadataAsync(file);
      // Monatsdateien enthalten die angrenzenden Randtage -> Fenster leicht erweitern
      const groups = selectRowGroups(md, tStart - DAY, tEnd + DAY);
      if (!groups.length) continue;
      const bytes = estimateBytes(md, groups);
      totalBytes += bytes;
      plan.push({ month: m, md, groups, bytes, file });
    }

    if (!plan.length) {
      return { trains: [], stats: emptyStats(), warnings: warnings.concat(['Kein Datenmonat im gewählten Zeitraum verfügbar.']),
               range: { start: p.start, end: p.end }, usedMonths: [], params: p };
    }
    // Aufwand abschätzen (nur Metadaten gelesen) und ggf. abbrechen/hinweisen
    if (p.maxBytes && totalBytes > p.maxBytes) {
      const err = new Error(`Zu viele Daten (${(totalBytes / 1e6).toFixed(0)} MB). Bitte Zeitraum verkleinern ` +
        `(im Browser sinnvoll: bis ~10 Tage) oder den Server-Modus verwenden.`);
      err.code = 'TOO_MUCH_DATA';
      err.bytes = totalBytes;
      throw err;
    }
    if (p.onPlan) p.onPlan({ bytes: totalBytes, groups: plan.reduce((s, x) => s + x.groups.length, 0) });

    // 2) Zeilen lesen und vorfiltern
    const groupsFlat = [];
    for (const pl of plan) for (const g of pl.groups) groupsFlat.push([pl, g]);
    const rows = [];
    for (let i = 0; i < groupsFlat.length; i++) {
      if (p.shouldCancel && p.shouldCancel()) throw Object.assign(new Error('Abgebrochen'), { code: 'CANCELLED' });
      const [pl, g] = groupsFlat[i];
      progress(0.12 + 0.68 * (i / groupsFlat.length),
        `Lese ${pl.month} · Block ${g.index + 1} (${(pl.bytes / groupsFlat.length / 1e6).toFixed(1)} MB) …`);
      const got = await readGroup(pl.file, pl.md, g, fromSet, toSet, typeSet);
      for (const r of got) rows.push(r);
    }

    // 3) Fahrten paaren: Abfahrt am Start + Ankunft am Ziel, Ziel liegt nach Start
    progress(0.82, 'Paare bilden …');
    const byRide = new Map();
    for (const r of rows) {
      let g = byRide.get(r.key);
      if (!g) { g = { dep: [], arr: [] }; byRide.set(r.key, g); }
      if (r.from && r.dep != null) g.dep.push(r);
      if (r.to && r.arr != null) g.arr.push(r);
    }
    const pairs = [];
    for (const g of byRide.values()) {
      for (const d of g.dep) for (const a of g.arr) {
        if (d.stop < a.stop) pairs.push([d, a]);
      }
    }

    // 4) Zeitraum + Auswertung
    progress(0.90, 'Auswerten …');
    const all = [];
    for (const [d, a] of pairs) {
      if (d.dep < tStart || d.dep >= tEnd) continue;
      all.push(mkTrain(d, a, p.measure));
    }
    // Dubletten (Fahrt steht in zwei Monatsdateien)
    const uniq = new Map();
    for (const t of all) uniq.set(`${t.key}|${t.depPlanned}|${t.arrPlanned}`, t);
    const trains = [...uniq.values()].sort((x, y) => (x.depPlanned - y.depPlanned) || (x.number < y.number ? -1 : 1));

    for (const t of trains) t.cancelled = !!(t.depCanceled || t.arrCanceled);
    const listed = [];
    for (const t of trains) {
      if (t.cancelled) { if (p.includeCancelled) listed.push(t); continue; }
      if (t.delayMeasure != null && t.delayMeasure >= p.minDelay) listed.push(t);
    }

    const stats = computeStats(trains, listed);
    const gaps = gapDays(trains, p.start, p.end);
    if (gaps.length) {
      warnings.push('Achtung: Die Datenquelle hat an folgenden Tagen offenbar Lücken (deutlich weniger Abfahrten als üblich): '
        + gaps.join(', ') + '. Ursache sind fehlende Crawling-Stunden im Datensatz; Statistiken für diese Tage sind verzerrt.');
    }

    progress(1, `${listed.length} Treffer`);
    return {
      trains: listed,
      stats,
      warnings,
      range: { start: p.start, end: p.end },
      usedMonths: plan.map((x) => x.month),
      bytes: totalBytes,
      params: p,
    };
  }

  function mkTrain(d, a, measure) {
    const depDelay = mins(d.dep, d.dch);
    const arrDelay = mins(a.arr, a.ach);
    let m = null;
    if (!(d.dcanc || a.acanc)) {
      if (measure === 'arrival') m = arrDelay;
      else if (measure === 'departure') m = depDelay;
      else {
        const v = [arrDelay, depDelay].filter((x) => x != null);
        m = v.length ? Math.max(...v) : null;
      }
    }
    return {
      key: d.key, type: d.tt, number: d.tn,
      fromStation: d.station || '', toStation: a.station || '',
      finalDestination: d.dest || null,
      depPlanned: d.dep, depActual: d.dch, arrPlanned: a.arr, arrActual: a.ach,
      depDelay, arrDelay, delayMeasure: m,
      depCanceled: d.dcanc, arrCanceled: a.acanc,
      depAdditional: d.dadd, arrAdditional: a.aadd,
      isReplacement: d.repl, replacedType: d.rtt, replacedNumber: d.rtn,
      depDate: isoDate(d.dep),
    };
  }

  function mins(a, b) { return (a == null || b == null) ? null : Math.round((b - a) / 60000); }

  function emptyStats() {
    return { matched: 0, operating: 0, listed: 0, canceled: 0, mean: null, median: null, p90: null, max: null,
             pctOnTime: null, byType: {} };
  }

  function computeStats(all, listed) {
    const operating = all.filter((t) => !t.cancelled);
    const canceled = all.length - operating.length;
    const delays = operating.map((t) => t.delayMeasure).filter((v) => v != null).sort((x, y) => x - y);
    const n = delays.length;
    const byType = {};
    for (const t of all) byType[t.type] = (byType[t.type] || 0) + 1;
    if (!n) return { ...emptyStats(), matched: all.length, operating: operating.length, listed: listed.length, canceled, byType };
    const sum = delays.reduce((s, v) => s + v, 0);
    const median = n % 2 ? delays[(n - 1) / 2] : (delays[n / 2 - 1] + delays[n / 2]) / 2;
    return {
      matched: all.length, operating: operating.length, listed: listed.length, canceled,
      mean: sum / n, median,
      p90: delays[Math.min(n - 1, Math.round(0.9 * (n - 1)))],
      max: delays[n - 1],
      pctOnTime: 100 * delays.filter((v) => v <= 6).length / n,
      byType,
    };
  }

  function gapDays(trains, start, end) {
    const perDay = new Map();
    for (let t = parseDay(start); t <= parseDay(end); t += DAY) perDay.set(isoDate(t), 0);
    for (const tr of trains) if (perDay.has(tr.depDate)) perDay.set(tr.depDate, perDay.get(tr.depDate) + 1);
    const counts = [...perDay.values()].sort((a, b) => a - b);
    if (counts.length < 3) return [];
    const median = counts[Math.floor(counts.length / 2)];
    if (median < 5) return [];
    return [...perDay.entries()].filter(([, c]) => c < median * 0.35).map(([d]) => d);
  }

  global.DBCore = {
    ALLOWED_TYPES, COLUMNS, HF_BASE,
    availableMonths, query, estimateBytes, selectRowGroups, parseDay, isoDate, fmtDateTime, rideKey,
  };
})(typeof window !== 'undefined' ? window : globalThis);
