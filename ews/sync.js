import fs from 'fs';
import path from 'path';
import crypto from 'crypto';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, '..');

const CONFIG_PATH = path.join(ROOT, 'ews', 'config.json');
const REGISTRY_PATH = path.join(ROOT, 'ews', 'registry.json');
const BASELINE_PATH = path.join(ROOT, 'data', 'baseline.json');
const MANUAL_PATH = path.join(ROOT, 'data', 'epi_manual.json');
const OUT_RISK_PATH = path.join(ROOT, 'data', 'risk_data.json');
const OUT_EVENTS_PATH = path.join(ROOT, 'data', 'events.json');
const OUT_HISTORY_PATH = path.join(ROOT, 'data', 'history.json');

const HEADERS = { 'User-Agent': 'RASAD-EWS/1.0 (+https://health-impact.github.io)' };
const FETCH_TIMEOUT_MS = 12000;

const WHO_GHO_INDICATORS = [
  { code: 'IMM-06', indicator: 'WHS3_62', mode: 'cases', label: 'Measles reported cases' },
  { code: 'IMM-11', indicator: 'WHS3_57', mode: 'cases', label: 'Rubella reported cases' },
  { code: 'IMM-04', indicator: 'WHS3_41', mode: 'cases', label: 'Diphtheria reported cases' },
  { code: 'IMM-17', indicator: 'WHS3_43', mode: 'cases', label: 'Pertussis reported cases' },
  { code: 'IMM-01', indicator: 'VACCINEPREVENTABLE_WILDPOLIO', mode: 'cases', label: 'Wild poliovirus reported cases' },
  { code: 'WKL-17', indicator: 'WHS3_53', mode: 'cases', label: 'Mumps reported cases' },
  { code: 'WKL-15', indicator: 'MALARIA_EST_INCIDENCE', casesIndicator: 'MALARIA_EST_CASES', mode: 'incidence_per_1k', label: 'Malaria incidence per 1,000' },
  { code: 'WKL-19', indicator: 'TB_e_inc_num', incIndicator: 'MDG_0000000020', mode: 'cases_tb', label: 'TB estimated annual cases' },
];

const DIRECTIVE = {
  green: 'مواصلة الرصد الروتيني وتسجيل القادمين عبر المنافذ، مع متابعة المؤشرات الوبائية الرسمية.',
  yellow: 'تفعيل الرصد النشط وفحص الوافدين فوراً، وتأمين المخزون الوقائي بمستشفى القطاع.',
  orange: 'تطبيق الفحص الإجباري للعابرين وتفعيل غرف العزل والفرز الميداني ورفع جاهزية المستشفيات.',
  red: 'إعلان حالة الطوارئ الصحية ونشر فرق الاستجابة السريعة وتنسيق الحجر الميداني.',
};

function clamp(x, lo = 0, hi = 1) {
  return Math.max(lo, Math.min(hi, x));
}

function readJson(filePath, fallback = null) {
  try {
    return JSON.parse(fs.readFileSync(filePath, 'utf-8'));
  } catch {
    return fallback;
  }
}

function writeJsonAtomic(filePath, data) {
  const dir = path.dirname(filePath);
  const tmp = path.join(dir, `.${path.basename(filePath)}.tmp.${process.pid}`);
  fs.writeFileSync(tmp, JSON.stringify(data, null, 2) + '\n', 'utf-8');
  fs.renameSync(tmp, filePath);
}

function utcStamp(date = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return `${date.getUTCFullYear()}-${p(date.getUTCMonth() + 1)}-${p(date.getUTCDate())} ${p(date.getUTCHours())}:${p(date.getUTCMinutes())} UTC`;
}

function safeUrl(raw) {
  if (!raw || typeof raw !== 'string') return '';
  try {
    const u = new URL(raw.trim());
    if (u.protocol === 'https:' || u.protocol === 'http:') return u.toString();
    return '';
  } catch {
    return '';
  }
}

function decodeXmlEntities(str) {
  return String(str || '')
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&#(\d+);/g, (_m, n) => {
      const code = Number(n);
      return Number.isFinite(code) && code > 0 && code < 0x10ffff ? String.fromCodePoint(code) : '';
    });
}

function extractTag(block, tag) {
  const re = new RegExp(`<${tag}(?:\\s[^>]*)?>([\\s\\S]*?)<\\/${tag}>`, 'i');
  const m = block.match(re);
  return m ? decodeXmlEntities(m[1]).trim() : '';
}

function parseRssItems(xml, defaultSource = '') {
  const items = [];
  const itemRe = /<item(?:\s[^>]*)?>([\s\S]*?)<\/item>/gi;
  let match;
  while ((match = itemRe.exec(xml)) !== null) {
    const block = match[1];
    const title = extractTag(block, 'title');
    const link = safeUrl(extractTag(block, 'link'));
    const pubDateRaw = extractTag(block, 'pubDate');
    const sourceTagMatch = block.match(/<source(?:\s+[^>]*url=["']([^"']+)["'][^>]*)?>([\s\S]*?)<\/source>/i);
    const sourceUrl = sourceTagMatch && sourceTagMatch[1] ? safeUrl(decodeXmlEntities(sourceTagMatch[1])) : '';
    const sourceTag = (sourceTagMatch && sourceTagMatch[2] ? decodeXmlEntities(sourceTagMatch[2]).trim() : '') || extractTag(block, 'News:Source') || defaultSource;
    const desc = extractTag(block, 'description').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
    const dt = pubDateRaw ? new Date(pubDateRaw) : null;
    if (title && link) {
      let host = '';
      try { host = new URL(sourceUrl || link).hostname.replace(/^www\./, '').toLowerCase(); } catch { /* ignore */ }
      let source = sourceTag.trim();
      if (!source && title.includes(' - ')) {
        source = title.split(' - ').pop().trim();
      }
      items.push({
        title: title.slice(0, 260),
        desc: desc.slice(0, 300),
        url: link,
        date: dt && !isNaN(dt.getTime()) ? dt.toISOString() : null,
        source: (source || host || defaultSource).slice(0, 80),
        host,
      });
    }
  }
  return items;
}

function escapeRegExp(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function compileDiseaseMatchers(registry) {
  const matchers = [];
  const diseases = registry.diseases || {};
  for (const [code, info] of Object.entries(diseases)) {
    const keywords = (info.keywords || []).filter(Boolean);
    if (!keywords.length) continue;
    const pattern = keywords.map((k) => {
      const esc = escapeRegExp(k.trim()).replace(/\s+/g, '\\s+');
      return `\\b${esc}\\b`;
    }).join('|');
    matchers.push({
      code,
      ar: info.ar,
      en: info.en,
      tier: info.tier || 'weekly',
      regex: new RegExp(pattern, 'i'),
    });
  }
  return matchers;
}

function compileCountryMatchers(config) {
  return (config.countries || []).map((c) => {
    let regex;
    try {
      regex = new RegExp(c.regex, 'i');
    } catch {
      regex = new RegExp(`\\b${escapeRegExp(c.en)}\\b`, 'i');
    }
    return {
      id: c.id,
      ar: c.ar,
      en: c.en,
      iso3: c.iso3,
      role: c.role || 'sector',
      regex,
    };
  });
}

function isOfficialItem(item, officialDomains) {
  const host = (item.host || '').toLowerCase();
  const src = (item.source || '').toLowerCase();
  return officialDomains.some((d) => {
    const dom = d.toLowerCase();
    return host === dom || host.endsWith(`.${dom}`) || src.includes(dom.split('.')[0] === 'who' ? 'world health organization' : dom);
  });
}

function levelForScore(score, thresholds) {
  if (score >= thresholds.red) return 'red';
  if (score >= thresholds.orange) return 'orange';
  if (score >= thresholds.yellow) return 'yellow';
  return 'green';
}

function climateSuitability(kind, weather) {
  if (!weather || weather.temp_c == null) return 0.35;
  const t = Number(weather.temp_c);
  const h = Number(weather.humidity ?? 40);
  const r = Number(weather.rain_mm ?? 0);

  switch (kind) {
    case 'waterborne': {
      const tempScore = clamp((t - 10) / 22);
      const rainScore = clamp(r / 10);
      const humScore = clamp(h / 100);
      return Number(clamp(0.45 * tempScore + 0.35 * rainScore + 0.20 * humScore).toFixed(2));
    }
    case 'vector': {
      const tempOpt = t < 15 ? clamp((t - 8) / 14) : (t <= 32 ? 1 - Math.abs(t - 25) / 18 : clamp((42 - t) / 12));
      const humScore = clamp((h - 15) / 70);
      const rainScore = clamp(r / 8);
      return Number(clamp(0.45 * tempOpt + 0.40 * humScore + 0.15 * rainScore).toFixed(2));
    }
    case 'dry': {
      const dryScore = clamp((65 - h) / 50);
      const warmScore = clamp((t - 10) / 25);
      return Number(clamp(0.70 * dryScore + 0.30 * warmScore).toFixed(2));
    }
    case 'cool': {
      const coolScore = clamp((28 - t) / 20);
      const humScore = clamp(h / 100);
      return Number(clamp(0.65 * coolScore + 0.35 * humScore).toFixed(2));
    }
    default:
      return 0.35;
  }
}

async function fetchText(url) {
  const r = await fetch(url, {
    headers: HEADERS,
    signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
  });
  if (!r.ok) {
    throw new Error(`HTTP ${r.status}`);
  }
  return r.text();
}

async function fetchJson(url) {
  const txt = await fetchText(url);
  return JSON.parse(txt);
}

async function fetchWeatherAll(sectors) {
  const results = {};
  let ok = 0;
  await Promise.all(sectors.map(async (s) => {
    const [lat, lon] = s.coords;
    const url = `https://api.open-meteo.com/v1/forecast?latitude=${encodeURIComponent(lat)}&longitude=${encodeURIComponent(lon)}&current=temperature_2m,relative_humidity_2m,precipitation&timezone=UTC`;
    try {
      const j = await fetchJson(url);
      const cur = j.current || {};
      results[s.id] = {
        temp_c: cur.temperature_2m != null ? Number(cur.temperature_2m) : null,
        humidity: cur.relative_humidity_2m != null ? Math.round(Number(cur.relative_humidity_2m)) : null,
        rain_mm: cur.precipitation != null ? Number(cur.precipitation) : 0,
      };
      ok += 1;
    } catch {
      results[s.id] = null;
    }
  }));
  return { results, ok, total: sectors.length };
}

async function fetchWhoGhoIndicator(indicatorCode, iso3List) {
  const filter = encodeURIComponent(iso3List.map((c) => `SpatialDim eq '${c}'`).join(' or '));
  const url = `https://ghoapi.azureedge.net/api/${encodeURIComponent(indicatorCode)}?$filter=${filter}&$orderby=TimeDim%20desc&$top=120`;
  const j = await fetchJson(url);
  const latest = {};
  for (const row of (j.value || [])) {
    const iso = row.SpatialDim;
    if (!iso || latest[iso]) continue;
    if (row.NumericValue !== null && row.NumericValue !== undefined && Number.isFinite(Number(row.NumericValue))) {
      latest[iso] = {
        year: Number(row.TimeDim),
        value: Number(row.NumericValue),
      };
    }
  }
  return latest;
}

async function fetchWhoGhoAll(sectors) {
  const iso3List = sectors.map((s) => s.iso3).filter(Boolean);
  const data = {}; // data[iso3][diseaseCode] = { value, year, indicator, cases, incidence }
  for (const iso of iso3List) data[iso] = {};

  let okIndicators = 0;
  let lastErr = '';

  const fetches = [];
  for (const spec of WHO_GHO_INDICATORS) {
    fetches.push((async () => {
      try {
        const primary = await fetchWhoGhoIndicator(spec.indicator, iso3List);
        let secondary = null;
        if (spec.casesIndicator) {
          secondary = await fetchWhoGhoIndicator(spec.casesIndicator, iso3List).catch(() => null);
        } else if (spec.incIndicator) {
          secondary = await fetchWhoGhoIndicator(spec.incIndicator, iso3List).catch(() => null);
        }
        for (const iso of iso3List) {
          if (!primary[iso]) continue;
          const entry = {
            indicator: spec.indicator,
            label: spec.label,
            mode: spec.mode,
            year: primary[iso].year,
            value: primary[iso].value,
          };
          if (spec.mode === 'incidence_per_1k') {
            entry.incidence_per_1k = Number(primary[iso].value.toFixed(1));
            entry.annual_cases = secondary && secondary[iso] ? Math.round(secondary[iso].value) : null;
          } else if (spec.mode === 'cases_tb') {
            entry.annual_cases = Math.round(primary[iso].value);
            entry.incidence_per_100k = secondary && secondary[iso] ? Math.round(secondary[iso].value) : null;
          } else {
            entry.annual_cases = Math.round(primary[iso].value);
          }
          data[iso][spec.code] = entry;
        }
        okIndicators += 1;
      } catch (e) {
        lastErr = e.message;
      }
    })());
  }
  await Promise.all(fetches);

  return { data, ok: okIndicators, total: WHO_GHO_INDICATORS.length, error: lastErr };
}

const NOISE_RE = /\b(no cases|zero cases|no new cases|no hospital admissions|no exceptional measures|licensable picture|stock photo|private equity|completes .* exit|hotel|tourism|reopen|free of|eliminat(?:ed|es)|certified .* free|preparedness for potential)\b/i;
const SIGNAL_RE = /\b(outbreak|epidemic|surge|spreading|deaths?|died|fatalit|confirmed|reported|new cases?|hospitali[sz]ed|wave|cases? of|detects? .* (?:case|virus|variant)|records? .* cases?|decline in .* cases?|cholera cases?|malaria cases?|measles cases?)\b/i;

async function fetchWhoDon(countryMatchers, diseaseMatchers) {
  const url = 'https://www.who.int/api/news/diseaseoutbreaknews?sf_culture=en&$orderby=PublicationDateAndTime%20desc&$top=60';
  const j = await fetchJson(url);
  const events = [];
  for (const row of (j.value || [])) {
    const title = String(row.Title || '').trim();
    if (!title || NOISE_RE.test(title)) continue;
    const itemUrl = row.ItemDefaultUrl
      ? safeUrl(`https://www.who.int/emergencies/disease-outbreak-news/item${row.ItemDefaultUrl}`)
      : 'https://www.who.int/emergencies/disease-outbreak-news';
    const dt = row.PublicationDateAndTime ? new Date(row.PublicationDateAndTime) : null;
    const dateIso = dt && !isNaN(dt.getTime()) ? dt.toISOString() : null;

    for (const c of countryMatchers) {
      if (!c.regex.test(title)) continue;
      for (const d of diseaseMatchers) {
        if (!d.regex.test(title)) continue;
        events.push({
          title,
          url: itemUrl,
          date: dateIso,
          source: 'WHO DON',
          host: 'who.int',
          official: true,
          country_id: c.id,
          country: c.ar,
          role: c.role,
          disease_code: d.code,
          disease: d.ar,
          tier: d.tier,
        });
      }
    }
  }
  return events;
}

async function fetchNewsFeedForCountries(provider, countryMatchers, diseaseMatchers, officialDomains) {
  const events = [];
  let okCountries = 0;

  await Promise.all(countryMatchers.map(async (c) => {
    const query = encodeURIComponent(`${c.en} (outbreak OR epidemic OR cholera OR measles OR malaria OR meningitis OR diphtheria OR polio OR dengue OR "yellow fever" OR mpox OR covid)`);
    const url = provider === 'google'
      ? `https://news.google.com/rss/search?q=${query}&hl=en&gl=US&ceid=US:en`
      : `https://www.bing.com/news/search?q=${query}&format=rss`;

    try {
      const xml = await fetchText(url);
      const items = parseRssItems(xml, provider === 'google' ? 'Google News' : 'Bing News');
      okCountries += 1;
      for (const item of items.slice(0, 40)) {
        // Strict title matching prevents false cross-disease attribution and filters denials/noise
        if (!c.regex.test(item.title)) continue;
        if (NOISE_RE.test(item.title)) continue;
        if (!SIGNAL_RE.test(item.title)) continue;

        const official = isOfficialItem(item, officialDomains);
        for (const d of diseaseMatchers) {
          if (!d.regex.test(item.title)) continue;
          events.push({
            title: item.title,
            url: item.url,
            date: item.date,
            source: item.source,
            host: item.host,
            official,
            country_id: c.id,
            country: c.ar,
            role: c.role,
            disease_code: d.code,
            disease: d.ar,
            tier: d.tier,
          });
        }
      }
    } catch {
      /* individual country failure tolerated */
    }
  }));

  return { events, okCountries, totalCountries: countryMatchers.length };
}

function daysAgo(isoDate, nowMs) {
  if (!isoDate) return Infinity;
  const t = new Date(isoDate).getTime();
  if (isNaN(t)) return Infinity;
  return (nowMs - t) / 86400000;
}

function deduplicateAndVerifyEvents(rawEvents, config, nowMs) {
  const minSources = (config.news && config.news.verify_min_sources) || 2;
  const officialMaxDays = (config.news && config.news.official_max_days) || 180;
  const newsMaxDays = (config.news && config.news.news_max_days) || 45;
  const storeLimit = (config.news && config.news.store_items) || 80;

  const seen = new Set();
  const unique = [];
  for (const ev of rawEvents) {
    const age = daysAgo(ev.date, nowMs);
    if (ev.official && age > officialMaxDays) continue;
    if (!ev.official && age > newsMaxDays) continue;

    const normTitle = ev.title.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim().slice(0, 70);
    const dedupKey = `${ev.country_id}|${ev.disease_code}|${normTitle}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);

    const id = crypto.createHash('sha1').update(`${dedupKey}|${ev.url}`).digest('hex').slice(0, 12);
    unique.push({ ...ev, id });
  }

  // Group distinct sources by (country_id, disease_code)
  const sourceGroups = new Map();
  for (const ev of unique) {
    const gKey = `${ev.country_id}|${ev.disease_code}`;
    if (!sourceGroups.has(gKey)) sourceGroups.set(gKey, new Set());
    const srcKey = (ev.source || ev.host || '').toLowerCase().trim();
    if (srcKey) sourceGroups.get(gKey).add(srcKey);
  }

  const enriched = unique.map((ev) => {
    const gKey = `${ev.country_id}|${ev.disease_code}`;
    const count = sourceGroups.get(gKey) ? sourceGroups.get(gKey).size : 1;
    const verified = Boolean(ev.official || count >= minSources);
    return {
      id: ev.id,
      date: ev.date,
      country_id: ev.country_id,
      country: ev.country,
      role: ev.role,
      disease_code: ev.disease_code,
      disease: ev.disease,
      tier: ev.tier,
      title: ev.title,
      source: ev.source,
      url: ev.url,
      official: ev.official,
      sources_count: count,
      verified,
    };
  });

  enriched.sort((a, b) => (b.date || '').localeCompare(a.date || ''));
  return enriched.slice(0, storeLimit);
}

function getManualEntry(manualData, sectorId, diseaseCode, defaultCode, staleDays, nowMs) {
  if (!manualData || !manualData.sectors) return null;
  const sec = manualData.sectors[sectorId];
  if (!sec || typeof sec !== 'object') return null;

  let candidate = null;
  if (sec[diseaseCode] && typeof sec[diseaseCode] === 'object') {
    candidate = sec[diseaseCode];
  } else if (diseaseCode === defaultCode && sec.cases_14d !== undefined) {
    candidate = sec;
  }
  if (!candidate || candidate.cases_14d == null || !candidate.as_of) return null;
  const age = daysAgo(candidate.as_of, nowMs);
  if (age > staleDays || age < -2) return null;
  return {
    cases_14d: Number(candidate.cases_14d),
    cfr_percent: candidate.cfr_percent != null ? Number(candidate.cfr_percent) : null,
    as_of: candidate.as_of,
    source: candidate.source || 'إدخال يدوي',
  };
}

function countRecentManual(manualData, staleDays, nowMs) {
  let count = 0;
  const sectors = (manualData && manualData.sectors) || {};
  for (const val of Object.values(sectors)) {
    if (!val || typeof val !== 'object') continue;
    if (val.cases_14d != null && val.as_of && daysAgo(val.as_of, nowMs) <= staleDays) count += 1;
    for (const [k, sub] of Object.entries(val)) {
      if (sub && typeof sub === 'object' && k !== 'cases_14d' && sub.cases_14d != null && sub.as_of && daysAgo(sub.as_of, nowMs) <= staleDays) {
        count += 1;
      }
    }
  }
  return count;
}

function computeWhoGhoActivity(entry, casesRef) {
  if (!entry) return 0;
  if (entry.mode === 'incidence_per_1k') {
    // Annual incidence per 1,000 (WHO Malaria) scaled gently so endemic burden sits in green/early yellow range unless combined with outbreaks
    const inc = Number(entry.incidence_per_1k || 0);
    if (inc <= 0) return 0;
    return Number(clamp(inc / 900, 0.04, 0.48).toFixed(3));
  }
  const annual = Number(entry.annual_cases || 0);
  if (annual <= 0) return 0;
  const est14d = annual / 26;
  const ref = Math.max(50, Number(casesRef || 1000));
  return Number(clamp(est14d / ref, 0.03, 0.50).toFixed(3));
}

function computeEventActivity(matchingEvents, sigCfg, nowMs) {
  let best = 0;
  let count = 0;
  let bestEvent = null;
  for (const ev of matchingEvents) {
    if (!ev.verified) continue;
    const age = daysAgo(ev.date, nowMs);
    let signal = 0;
    if (ev.official) {
      if (age <= sigCfg.official_hot_days) signal = 0.8;
      else if (age <= sigCfg.official_warm_days) signal = 0.4;
    } else {
      if (age <= sigCfg.verified_hot_days) signal = 0.6;
      else if (age <= sigCfg.verified_warm_days) signal = 0.3;
    }
    if (signal > 0) {
      count += 1;
      if (signal > best || (signal === best && (!bestEvent || (ev.date || '') > (bestEvent.date || '')))) {
        best = signal;
        bestEvent = ev;
      }
    }
  }
  return { signal: best, count, latest: bestEvent };
}

export async function runLiveSync(meta = {}) {
  const now = new Date();
  const nowMs = now.getTime();
  const config = readJson(CONFIG_PATH, {});
  const registry = readJson(REGISTRY_PATH, { diseases: {} });
  const baseline = readJson(BASELINE_PATH, { countries: {} });
  const manual = readJson(MANUAL_PATH, { sectors: {} });

  const thresholds = config.thresholds || { yellow: 25, orange: 50, red: 75 };
  const sigCfg = config.event_signals || {
    official_hot_days: 60,
    official_warm_days: 180,
    verified_hot_days: 14,
    verified_warm_days: 45,
  };
  const manualStaleDays = config.manual_stale_days || 30;
  const officialDomains = config.official_domains || ['who.int', 'ecdc.europa.eu', 'africacdc.org', 'reliefweb.int'];

  const countryById = new Map((config.countries || []).map((c) => [c.id, c]));
  const sectorsCfg = (config.sectors || []).map((s) => ({
    ...s,
    iso3: (countryById.get(s.id) || {}).iso3 || '',
  }));

  const countryMatchers = compileCountryMatchers(config);
  const diseaseMatchers = compileDiseaseMatchers(registry);

  const stamp = utcStamp(now);
  const sources = [];

  // Fetch all real sources in parallel
  const [weatherRes, whoGhoRes, whoDonRes, googleRes, bingRes] = await Promise.all([
    fetchWeatherAll(sectorsCfg),
    fetchWhoGhoAll(sectorsCfg),
    fetchWhoDon(countryMatchers, diseaseMatchers).then(
      (events) => ({ ok: true, events, error: '' }),
      (e) => ({ ok: false, events: [], error: e.message })
    ),
    fetchNewsFeedForCountries('google', countryMatchers, diseaseMatchers, officialDomains),
    fetchNewsFeedForCountries('bing', countryMatchers, diseaseMatchers, officialDomains),
  ]);

  sources.push({
    name: 'Open-Meteo',
    status: weatherRes.ok > 0 ? 'ok' : 'error',
    last_sync: stamp,
    note: `${weatherRes.ok}/${weatherRes.total} قطاعات`,
  });

  sources.push({
    name: 'WHO GHO',
    status: whoGhoRes.ok > 0 ? 'ok' : 'error',
    last_sync: stamp,
    note: whoGhoRes.ok > 0
      ? `${whoGhoRes.ok}/${whoGhoRes.total} مؤشرات رسمية`
      : (whoGhoRes.error || 'تعذّر الاتصال'),
  });

  sources.push({
    name: 'WHO DON',
    status: whoDonRes.ok ? 'ok' : 'error',
    last_sync: stamp,
    note: whoDonRes.ok ? `${whoDonRes.events.length} إشعار مطابق لدول الرصد` : (whoDonRes.error || 'تعذّر الاتصال'),
  });

  sources.push({
    name: 'أخبار (Google News)',
    status: googleRes.okCountries > 0 ? 'ok' : 'error',
    last_sync: stamp,
    note: `${googleRes.okCountries}/${googleRes.totalCountries} دول`,
  });

  sources.push({
    name: 'أخبار (Bing News)',
    status: bingRes.okCountries > 0 ? 'ok' : 'error',
    last_sync: stamp,
    note: `${bingRes.okCountries}/${bingRes.totalCountries} دول`,
  });

  const manualCount = countRecentManual(manual, manualStaleDays, nowMs);
  sources.push({
    name: 'إدخال يدوي',
    status: manualCount > 0 ? 'ok' : 'idle',
    last_sync: stamp,
    note: manualCount > 0 ? `${manualCount} إدخالات حديثة` : 'اختياري — لا توجد إدخالات حالياً',
  });

  const allRawEvents = [
    ...(whoDonRes.events || []),
    ...(googleRes.events || []),
    ...(bingRes.events || []),
  ];
  const finalEvents = deduplicateAndVerifyEvents(allRawEvents, config, nowMs);

  const diseasesMap = registry.diseases || {};
  const baselineCountries = (baseline && baseline.countries) || {};
  const baselineFactor = { 1: 0.10, 2: 0.16, 3: 0.24 };

  const sectorResults = sectorsCfg.map((sec) => {
    const weather = weatherRes.results[sec.id] || null;
    const mobility = Number(sec.mobility ?? 0.5);
    const secEvents = finalEvents.filter((e) => e.country_id === sec.id);
    const verifiedEvents30d = secEvents.filter((e) => e.verified && daysAgo(e.date, nowMs) <= 30).length;
    const isoStats = (whoGhoRes.data[sec.iso3]) || {};
    const secBaseline = baselineCountries[sec.id] || {};

    const evaluatedDiseases = [];

    for (const [dCode, dInfo] of Object.entries(diseasesMap)) {
      const severity = Number(dInfo.severity ?? 0.4);
      const clim = climateSuitability(dInfo.climate || 'default', weather);

      const manualEntry = getManualEntry(manual, sec.id, dCode, sec.threat_code, manualStaleDays, nowMs);
      const dEvents = secEvents.filter((e) => e.disease_code === dCode);
      const evEval = computeEventActivity(dEvents, sigCfg, nowMs);
      const whoEntry = isoStats[dCode] || null;
      const whoAct = computeWhoGhoActivity(whoEntry, dInfo.cases_ref);
      const baseLvl = secBaseline[dCode] ? Number(secBaseline[dCode]) : 0;
      const baseAct = baseLvl ? (baselineFactor[baseLvl] || 0.10) : 0;

      let activity = 0;
      let evidence = 'none';
      let cases14d = null;
      let cfrPercent = null;
      let asOf = null;
      let win = null;

      if (manualEntry && manualEntry.cases_14d > 0) {
        activity = clamp(manualEntry.cases_14d / Math.max(50, Number(dInfo.cases_ref || 1000)), 0.05, 1.0);
        evidence = 'manual';
        cases14d = manualEntry.cases_14d;
        cfrPercent = manualEntry.cfr_percent;
        asOf = manualEntry.as_of;
        win = '14d';
      } else if (evEval.signal > 0 && evEval.signal >= whoAct) {
        activity = evEval.signal;
        evidence = 'events';
        asOf = evEval.latest && evEval.latest.date ? evEval.latest.date.slice(0, 10) : null;
        win = 'events';
      } else if (whoAct > 0) {
        activity = whoAct;
        evidence = 'who_gho';
        asOf = String(whoEntry.year);
        win = 'annual_who_gho';
      } else if (baseAct > 0) {
        activity = baseAct;
        evidence = 'baseline';
        win = 'baseline';
      }

      if (activity <= 0) continue;

      const score = Number((100 * activity * (0.45 * severity + 0.20 * clim + 0.35 * mobility)).toFixed(1));
      evaluatedDiseases.push({
        code: dCode,
        name: dInfo.ar,
        en: dInfo.en,
        score,
        activity: Number(activity.toFixed(3)),
        severity,
        climate_suitability: clim,
        evidence,
        events: evEval.count,
        as_of: asOf,
        window: win,
        cases_14d: cases14d,
        cfr_percent: cfrPercent,
        who_stat: whoEntry || null,
      });
    }

    // Prefer real evidence (manual / verified events / official WHO GHO) over structural baseline
    const rank = { manual: 4, events: 3, who_gho: 2, baseline: 1, none: 0 };
    const realEvidence = evaluatedDiseases.filter((d) => d.evidence !== 'baseline');
    const pool = realEvidence.length ? realEvidence : evaluatedDiseases;
    pool.sort((a, b) => (b.score - a.score) || ((rank[b.evidence] || 0) - (rank[a.evidence] || 0)));
    evaluatedDiseases.sort((a, b) => (b.score - a.score) || ((rank[b.evidence] || 0) - (rank[a.evidence] || 0)));

    const top = pool[0] || {
      code: sec.threat_code,
      name: (diseasesMap[sec.threat_code] || {}).ar || sec.threat_code,
      score: 0,
      activity: 0,
      severity: Number((diseasesMap[sec.threat_code] || {}).severity ?? 0.5),
      climate_suitability: climateSuitability((diseasesMap[sec.threat_code] || {}).climate || 'default', weather),
      evidence: 'none',
      events: 0,
      as_of: null,
      window: null,
      cases_14d: null,
      cfr_percent: null,
    };

    const confidence = top.evidence === 'manual' ? 'high'
      : top.evidence === 'events' ? 'medium'
      : top.evidence === 'who_gho' ? 'who_gho'
      : top.evidence === 'baseline' ? 'baseline'
      : 'none';

    const level = levelForScore(top.score, thresholds);
    const latestEvent = secEvents.find((e) => e.verified) || secEvents[0] || null;

    // Build concise official WHO GHO summary array for auditing in the UI
    const whoStatsList = Object.entries(isoStats).map(([code, entry]) => ({
      code,
      disease: (diseasesMap[code] || {}).ar || code,
      year: entry.year,
      annual_cases: entry.annual_cases ?? null,
      incidence_per_1k: entry.incidence_per_1k ?? null,
      incidence_per_100k: entry.incidence_per_100k ?? null,
    })).sort((a, b) => (b.annual_cases || 0) - (a.annual_cases || 0));

    return {
      id: sec.id,
      iso3: sec.iso3,
      name: sec.name,
      ports: sec.ports,
      municipalities: sec.municipalities,
      threat: `${top.name} (${top.code})`,
      threat_code: top.code,
      score: top.score,
      level,
      confidence,
      coords: sec.coords,
      weather,
      epi: {
        cases_14d: top.cases_14d,
        cfr_percent: top.cfr_percent,
        as_of: top.as_of,
        window: top.window,
        climate_suitability: top.climate_suitability,
        activity: top.activity,
        severity: top.severity,
        mobility,
        evidence: top.evidence,
        events: top.events,
      },
      diseases: evaluatedDiseases,
      who_stats: whoStatsList,
      verified_events_30d: verifiedEvents30d,
      latest_event: latestEvent ? {
        title: latestEvent.title,
        date: latestEvent.date,
        source: latestEvent.source,
        verified: latestEvent.verified,
        url: latestEvent.url,
      } : null,
    };
  });

  sectorResults.sort((a, b) => b.score - a.score);

  const nationalScore = sectorResults.length
    ? Number((sectorResults.reduce((sum, s) => sum + s.score, 0) / sectorResults.length).toFixed(1))
    : 0;

  const topSec = sectorResults[0];
  const weatherLine = topSec && topSec.weather && topSec.weather.temp_c != null
    ? `${topSec.weather.temp_c}°C، رطوبة ${topSec.weather.humidity ?? '—'}%`
    : 'غير متاح لحظياً';

  const flashReport = topSec
    ? [
        '🚨 بلاغ عاجل لإدارة الرصد والاستجابة السريعة:',
        `المرض: ${topSec.threat}`,
        `القطاع: ${topSec.name}`,
        `المنافذ المستهدفة: ${topSec.ports}`,
        `البلديات المهددة: ${(topSec.municipalities || []).join('، ')}`,
        `مؤشر التهديد المحسوب: ${topSec.score}% (المستوى: ${topSec.level.toUpperCase()})`,
        `الطقس الميداني بالمنفذ: ${weatherLine}`,
        `التوجيه: ${DIRECTIVE[topSec.level] || DIRECTIVE.green}`,
      ].join('\n')
    : 'لا توجد قطاعات مسجّلة.';

  const verifiedTotal = finalEvents.filter((e) => e.verified).length;
  const evRank = { manual: 4, events: 3, who_gho: 2, baseline: 1, none: 0 };

  // Build live status for all 48 diseases in the registry
  const diseasesLive = Object.entries(diseasesMap).map(([dCode, dInfo]) => {
    let maxScore = 0;
    let topSectorId = null;
    let topSectorName = null;
    let bestEvidence = 'none';
    const affectedSet = new Set();
    let whoTotalCases = 0;
    let hasWho = false;
    let whoYear = null;

    for (const sec of sectorResults) {
      const hit = (sec.diseases || []).find((x) => x.code === dCode);
      if (hit) {
        if (hit.score > maxScore || (hit.score === maxScore && (evRank[hit.evidence] || 0) > (evRank[bestEvidence] || 0))) {
          maxScore = hit.score;
          topSectorId = sec.id;
          topSectorName = (sec.name.split(' ')[1] || sec.name);
        }
        if ((evRank[hit.evidence] || 0) > (evRank[bestEvidence] || 0)) {
          bestEvidence = hit.evidence;
        }
      }
      const wHit = (sec.who_stats || []).find((w) => w.code === dCode);
      if (wHit) {
        hasWho = true;
        if (wHit.annual_cases != null) whoTotalCases += Number(wHit.annual_cases);
        if (wHit.year && (!whoYear || wHit.year > whoYear)) whoYear = wHit.year;
        if ((wHit.annual_cases || 0) > 0) {
          affectedSet.add(sec.name.split(' ')[1] || sec.name);
        }
      }
    }

    const dEvents = finalEvents.filter((e) => e.disease_code === dCode && e.verified);
    for (const e of dEvents) {
      if (e.country) affectedSet.add(e.country);
    }

    const level = levelForScore(maxScore, thresholds);
    const statusLabel = maxScore >= thresholds.red ? 'طوارئ قصوى'
      : maxScore >= thresholds.orange ? 'تأهب مرتفع'
      : maxScore >= thresholds.yellow ? 'تنبيه مبكر'
      : bestEvidence === 'events' ? 'أحداث موثَّقة'
      : bestEvidence === 'who_gho' ? 'رصد WHO رسمي'
      : bestEvidence === 'baseline' ? 'خط أساس متوطن'
      : 'بلا بلاغات حديثة';

    return {
      code: dCode,
      ar: dInfo.ar,
      en: dInfo.en,
      tier: dInfo.tier || 'weekly',
      severity: Number(dInfo.severity ?? 0.3),
      climate: dInfo.climate || 'default',
      max_score: Number(maxScore.toFixed(1)),
      level,
      top_sector_id: topSectorId,
      top_sector_name: topSectorName,
      evidence: bestEvidence,
      verified_events: dEvents.length,
      who_total_cases: hasWho ? Math.round(whoTotalCases) : null,
      who_year: whoYear,
      affected_countries: Array.from(affectedSet).slice(0, 6),
      status_label: statusLabel,
    };
  });

  diseasesLive.sort((a, b) => (b.max_score - a.max_score) || (b.verified_events - a.verified_events) || ((evRank[b.evidence] || 0) - (evRank[a.evidence] || 0)) || a.code.localeCompare(b.code));

  // Keep sector.diseases compact in JSON output after aggregating diseasesLive
  const compactSectors = sectorResults.map((sec) => ({
    ...sec,
    diseases: (sec.diseases || []).slice(0, 6),
  }));

  const riskPayload = {
    updated_at: now.toISOString(),
    national_score: nationalScore,
    national_max: topSec ? { id: topSec.id, score: topSec.score } : null,
    events_summary: {
      total: finalEvents.length,
      verified: verifiedTotal,
    },
    auto_sync: {
      enabled: true,
      interval_minutes: Number(meta.intervalMinutes || 15),
      next_sync_at: meta.nextSyncAt || null,
    },
    methodology: [
      'المؤشر العام = المتوسط الحسابي لمؤشرات القطاعات الست؛ ويُعرض أعلى قطاع بجانبه.',
      'لكل قطاع تُقيَّم الأمراض الـ 48، ومؤشر القطاع = أعلى مؤشر مرض: 100 × النشاط الوبائي × (0.45×الشدة + 0.20×الملاءمة المناخية + 0.35×حركة العبور).',
      'النشاط الوبائي = الأعلى من: إدخال يدوي حديث (≤30 يوماً)، أحداث موثَّقة (WHO DON / أخبار مؤكدة بمصدرين)، مؤشرات منظمة الصحة العالمية الرسمية (WHO GHO — آخر سنة منشورة)، أو خط الأساس البنيوي (data/baseline.json) عند غياب الدليل.',
      'الحدث الموثَّق = من مصدر رسمي (WHO DON) أو مؤكد من مصدرين مستقلين على الأقل لنفس الدولة والمرض مع مطابقة دقيقة للحدود اللفظية (تمنع خلط السودان بجنوب السودان أو النيجر بنيجيريا أو الأمراض ببعضها).',
      'مؤشرات WHO GHO الرسمية (الحصبة، الدفتيريا، السعال الديكي، الحصبة الألمانية، شلل الأطفال، النكاف، الملاريا، السل) تُحدَّث تلقائياً مع جدول الأمراض الـ 48 دون أي تدخل يدوي.',
      'المستويات: أقل من 25 رصد روتيني، 25–49 تنبيه مبكر، 50–74 تأهب مرتفع، 75 فأكثر طوارئ قصوى.',
    ],
    sources,
    sectors: compactSectors,
    diseases_live: diseasesLive,
    flash_report: flashReport,
  };

  const eventsPayload = {
    updated_at: now.toISOString(),
    events: finalEvents,
  };

  // Update today's row in history.json without fabricating past dates
  const todayStr = now.toISOString().slice(0, 10);
  const existingHistory = readJson(OUT_HISTORY_PATH, { daily: [] });
  const daily = Array.isArray(existingHistory.daily) ? existingHistory.daily.filter((d) => d && d.date !== todayStr) : [];
  const sectorMap = {};
  for (const s of sectorResults) sectorMap[s.id] = s.score;
  daily.push({
    date: todayStr,
    national: nationalScore,
    max: topSec ? topSec.score : 0,
    max_id: topSec ? topSec.id : '',
    sectors: sectorMap,
  });
  daily.sort((a, b) => a.date.localeCompare(b.date));
  const historyPayload = { daily: daily.slice(-90) };

  writeJsonAtomic(OUT_RISK_PATH, riskPayload);
  writeJsonAtomic(OUT_EVENTS_PATH, eventsPayload);
  writeJsonAtomic(OUT_HISTORY_PATH, historyPayload);

  return {
    risk: riskPayload,
    events: eventsPayload,
    history: historyPayload,
  };
}
