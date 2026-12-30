import express from 'express';
import path from 'path';
import { fileURLToPath } from 'url';
import fs from 'fs';
import { runLiveSync } from './ews/sync.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const app = express();
const PORT = Number(process.env.PORT) || 3000;
const HOST = '0.0.0.0';

app.disable('x-powered-by');

// Automatic background sync interval (default 15 minutes, minimum 5 minutes)
const AUTO_SYNC_MINUTES = Math.max(5, Number(process.env.AUTO_SYNC_MINUTES) || 15);
const AUTO_SYNC_MS = AUTO_SYNC_MINUTES * 60 * 1000;
const REFRESH_COOLDOWN_MS = 60 * 1000;

let lastRefreshAt = 0;
let nextSyncAt = null;
let activeRefreshPromise = null;

function scheduleNextTimestamp() {
  nextSyncAt = new Date(Date.now() + AUTO_SYNC_MS).toISOString();
  return nextSyncAt;
}

async function triggerRefresh(force = false) {
  if (activeRefreshPromise) return activeRefreshPromise;
  const now = Date.now();
  if (!force && lastRefreshAt > 0 && now - lastRefreshAt < REFRESH_COOLDOWN_MS) {
    return null;
  }
  const upcoming = scheduleNextTimestamp();
  activeRefreshPromise = runLiveSync({
    intervalMinutes: AUTO_SYNC_MINUTES,
    nextSyncAt: upcoming,
  })
    .then((result) => {
      lastRefreshAt = Date.now();
      return result;
    })
    .finally(() => {
      activeRefreshPromise = null;
    });
  return activeRefreshPromise;
}

// Serve only the public dashboard data and optional generated reports
const dataDir = path.join(__dirname, 'data');
app.use('/data', express.static(dataDir, {
  dotfiles: 'deny',
  maxAge: 0,
  setHeaders: (res) => {
    res.setHeader('Cache-Control', 'no-store');
  },
}));

const reportsDir = path.join(__dirname, 'reports');
if (fs.existsSync(reportsDir)) {
  app.use('/reports', express.static(reportsDir, { dotfiles: 'deny' }));
}
app.use('/data', (_req, res) => res.status(404).json({ error: 'Not found' }));
app.use('/reports', (_req, res) => res.status(404).type('text/plain').send('Weekly PDF report is not available yet.'));

app.get('/vendor/qrcode.js', (_req, res) => {
  res.setHeader('Cache-Control', 'public, max-age=86400');
  res.sendFile(path.join(__dirname, 'node_modules', 'qrcode-generator', 'dist', 'qrcode.js'));
});

app.get('/api/data', (_req, res) => {
  try {
    const risk = JSON.parse(fs.readFileSync(path.join(dataDir, 'risk_data.json'), 'utf-8'));
    const events = JSON.parse(fs.readFileSync(path.join(dataDir, 'events.json'), 'utf-8'));
    const history = JSON.parse(fs.readFileSync(path.join(dataDir, 'history.json'), 'utf-8'));
    risk.auto_sync = {
      enabled: true,
      interval_minutes: AUTO_SYNC_MINUTES,
      syncing: Boolean(activeRefreshPromise),
      last_sync_at: risk.updated_at || null,
      next_sync_at: nextSyncAt,
    };
    res.setHeader('Cache-Control', 'no-store');
    res.json({ risk, events, history });
  } catch {
    res.status(503).json({ error: 'Data files are not available yet.' });
  }
});

app.post('/api/refresh', async (_req, res) => {
  try {
    const result = await triggerRefresh(false);
    if (!result) {
      const waitSec = Math.max(1, Math.ceil((REFRESH_COOLDOWN_MS - (Date.now() - lastRefreshAt)) / 1000));
      return res.status(429).json({
        ok: false,
        retry_after_seconds: waitSec,
        message: `تم تحديث البيانات قبل قليل. يرجى الانتظار ${waitSec} ثانية قبل إعادة التحديث.`,
      });
    }
    return res.json({
      ok: true,
      updated_at: result.risk.updated_at,
      national_score: result.risk.national_score,
      events_summary: result.risk.events_summary,
      sources: result.risk.sources,
      risk: result.risk,
      events: result.events,
      history: result.history,
    });
  } catch (err) {
    console.error('Live sync error:', err.message);
    return res.status(502).json({
      ok: false,
      error: 'تعذّر إكمال التحديث من المصادر الخارجية حالياً.',
    });
  }
});

app.get('/', (_req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'));
});

app.get('/index.html', (_req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'));
});

app.get('/healthz', (_req, res) => {
  res.status(200).json({
    ok: true,
    auto_sync_minutes: AUTO_SYNC_MINUTES,
    next_sync_at: nextSyncAt,
    syncing: Boolean(activeRefreshPromise),
  });
});

app.use((_req, res) => {
  res.status(404).sendFile(path.join(__dirname, 'index.html'));
});

function needsInitialSync() {
  try {
    const current = JSON.parse(fs.readFileSync(path.join(dataDir, 'risk_data.json'), 'utf-8'));
    if (!Array.isArray(current.sectors) || !current.sectors.length) return true;
    if (current.sectors.some((s) => s.confidence === 'none' || !s.who_stats)) return true;
    if (!Array.isArray(current.diseases_live) || current.diseases_live.length < 48) return true;
    const upd = new Date(current.updated_at || 0).getTime();
    if (!upd || Date.now() - upd > AUTO_SYNC_MS) return true;
    return false;
  } catch {
    return true;
  }
}

app.listen(PORT, HOST, () => {
  console.log(`RASAD dashboard listening on http://${HOST}:${PORT} (auto-sync every ${AUTO_SYNC_MINUTES} min)`);
  scheduleNextTimestamp();

  if (needsInitialSync()) {
    triggerRefresh(true).catch((e) => console.warn('Initial auto-sync warning:', e.message));
  }

  // Periodic automatic background refresh for all values, weather, WHO stats, events, and all 48 diseases
  const timer = setInterval(() => {
    triggerRefresh(true).catch((e) => console.warn('Scheduled auto-sync warning:', e.message));
  }, AUTO_SYNC_MS);
  if (typeof timer.unref === 'function') timer.unref();
});
