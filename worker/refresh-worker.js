/* Cloudflare Worker that updates the site: on a click of the refresh button, and on a timer. Setup: worker/README.md
   Timer (Cron Trigger, every 30 minutes): runs the full update if the last one is FULL_EVERY_MIN old,
   otherwise the quick GoFundMe update. The schedules in .github/workflows stay on as a backup.
   GET  /         shows whether the Worker is up and the key is saved
   POST /refresh  starts the "Auto-refresh tracker data" workflow, at most once per COOLDOWN_MIN for everyone
   GET  /status   latest run of that workflow
   GET  /dataset  dataset.json straight from the main branch (no wait for GitHub Pages)
   Secret needed: GITHUB_TOKEN (fine-grained, this repository only, Actions: read and write) */
const SITE = 'https://shinrajp.github.io';
const API = 'https://api.github.com/repos/shinrajp/we-are-jacky-liang';
const FULL = API + '/actions/workflows/auto-refresh.yml';
const QUICK = API + '/actions/workflows/gofundme-hourly.yml';
const COOLDOWN_MIN = 10;     // button: shortest gap between full updates
const FULL_EVERY_MIN = 355;  // timer: full update about every 6 hours
const RETRY_MIN = 55;        // timer: try again about an hour after a failed full update
let lastStart = 0, cached = null; // best effort, per Worker instance

const gh = (env, url, init = {}) => fetch(url, { ...init, headers: {
  Authorization: 'Bearer ' + env.GITHUB_TOKEN, Accept: 'application/vnd.github+json',
  'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'jacky-liang-refresh', ...init.headers } });

async function latestRun(env, fresh) {
  if (!fresh && cached && Date.now() - cached.at < 8000) return cached.run;
  const r = await gh(env, FULL + '/runs?per_page=1&branch=main');
  if (!r.ok) throw new Error('GitHub HTTP ' + r.status);
  const w = (await r.json()).workflow_runs[0];
  const run = w ? { id: w.id, done: w.status === 'completed', ok: w.conclusion === 'success', created: w.created_at } : null;
  cached = { at: Date.now(), run };
  return run;
}

async function start(env, flow) {
  const r = await gh(env, flow + '/dispatches', { method: 'POST', body: JSON.stringify({ ref: 'main' }) });
  if (!r.ok) throw new Error('GitHub HTTP ' + r.status);
  cached = null;
}

async function tick(env) {
  const run = await latestRun(env, true);
  if (run && !run.done) return 'busy';
  const age = run ? (Date.now() - Date.parse(run.created)) / 60000 : Infinity;
  const full = age >= (run && !run.ok ? RETRY_MIN : FULL_EVERY_MIN);
  await start(env, full ? FULL : QUICK);
  return full ? 'full' : 'quick';
}

async function refresh(env) {
  const run = await latestRun(env, true), now = Date.now(), wait = COOLDOWN_MIN * 60000;
  if (run && !run.done) return { state: 'running', run };
  if (run && now - Date.parse(run.created) < wait) return { state: 'recent', run };
  if (now - lastStart < 60000) return { state: 'started', after: run ? run.id : 0 };
  lastStart = now;
  try { await start(env, FULL); } catch (e) { lastStart = 0; throw e; }
  return { state: 'started', after: run ? run.id : 0 };
}

export default {
  async scheduled(event, env) {
    console.log('timer:', await tick(env));
  },
  async fetch(req, env) {
    const cors = { 'Access-Control-Allow-Origin': SITE, Vary: 'Origin', 'Cache-Control': 'no-store' };
    const json = (o, status = 200) => Response.json(o, { status, headers: cors });
    if (req.method === 'GET' && new URL(req.url).pathname === '/')
      return Response.json({ worker: 'running', key: env.GITHUB_TOKEN ? 'saved' : 'missing' });
    if (req.headers.get('Origin') !== SITE) return json({ error: 'forbidden' }, 403);
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: { ...cors, 'Access-Control-Allow-Methods': 'GET, POST' } });
    const route = req.method + ' ' + new URL(req.url).pathname;
    try {
      if (route === 'POST /refresh') return json(await refresh(env));
      if (route === 'GET /status') return json({ run: await latestRun(env) });
      if (route === 'GET /dataset') {
        const r = await gh(env, API + '/contents/dataset.json?ref=main', { headers: { Accept: 'application/vnd.github.raw+json' } });
        if (!r.ok) throw new Error('GitHub HTTP ' + r.status);
        return new Response(r.body, { headers: { ...cors, 'Content-Type': 'application/json; charset=utf-8' } });
      }
      return json({ error: 'not found' }, 404);
    } catch (e) {
      console.error(e);
      return json({ error: 'upstream' }, 502);
    }
  },
};
