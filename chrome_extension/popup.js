const statusEl = document.getElementById('status');
const BRIDGE = 'http://127.0.0.1:8765';
const tokenEl = document.getElementById('token');

async function savedToken() {
  const {bridgeToken} = await chrome.storage.local.get('bridgeToken');
  return bridgeToken || '';
}

(async () => {
  if (!(await savedToken())) {
    document.getElementById('setup').open = true;
    statusEl.textContent = 'First time: paste the bridge token below.';
  }
})();

document.getElementById('save').addEventListener('click', async () => {
  const value = tokenEl.value.trim();
  if (value.length < 20) { statusEl.textContent = 'That does not look like a ContentForge bridge token.'; return; }
  await chrome.storage.local.set({bridgeToken: value});
  tokenEl.value = '';
  document.getElementById('setup').open = false;
  statusEl.textContent = 'Token saved. You can collect links now.';
});

function extractVisibleInstagramItems() {
  const RESERVED = new Set(['p','reel','reels','tv','stories','explore','accounts','direct','about','developer','challenge']);
  const pathParts = location.pathname.split('/').filter(Boolean);
  const creator = pathParts.length && !RESERVED.has(pathParts[0].toLowerCase())
    ? pathParts[0].replace(/^@/, '')
    : (document.querySelector('meta[property="og:title"]')?.content || document.title || 'Instagram').split(/[|·]/)[0].replace(/^@/, '').trim();

  // Instagram's profile grid is a SPA and its anchors/selectors change frequently.
  // Inspect every linked element and normalise media paths instead of relying on CSS classes.
  const nodes = document.querySelectorAll('a[href], [role="link"][href]');
  const byShortcode = new Map();
  for (const node of nodes) {
    const candidates = [node.getAttribute('href'), node.href].filter(Boolean);
    for (const candidate of candidates) {
      let path;
      try { path = new URL(candidate, location.origin).pathname; } catch { continue; }
      const match = path.match(/\/(p|reel|reels|tv)\/([A-Za-z0-9_-]+)(?:\/|$)/i);
      if (!match) continue;
      const route = match[1].toLowerCase();
      const shortcode = match[2];
      const kind = (route === 'reel' || route === 'reels') ? 'Reel' : (route === 'tv' ? 'Video' : 'Post');
      const canonicalRoute = route === 'reels' ? 'reel' : route;
      const url = `https://www.instagram.com/${canonicalRoute}/${shortcode}/`;
      if (!byShortcode.has(shortcode)) {
        byShortcode.set(shortcode, {
          platform: 'Instagram', creator,
          title: `Instagram ${kind} ${shortcode}`,
          source_url: url, extractor_id: shortcode,
          upload_date: null, duration: null, view_count: null,
          description: null, thumbnail: null,
          metadata_json: JSON.stringify({shortcode, username: creator, subcategory: kind.toLowerCase(), url, discovered_from: location.href})
        });
      }
    }
  }
  const items = [...byShortcode.values()];
  return {
    creator, items, page: location.href,
    counts: {
      reels: items.filter(x => /\/reel\//.test(x.source_url)).length,
      posts: items.filter(x => /\/p\//.test(x.source_url)).length,
      videos: items.filter(x => /\/tv\//.test(x.source_url)).length
    },
    anchors_seen: nodes.length
  };
}

document.getElementById('scan').addEventListener('click', async () => {
  statusEl.textContent = 'Scanning Instagram page…';
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab?.id || !tab.url?.startsWith('https://www.instagram.com/')) {
      throw new Error('Open an Instagram profile in the active Chrome tab first.');
    }
    const execution = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: extractVisibleInstagramItems});
    const result = execution?.[0]?.result;
    if (!result) throw new Error('Chrome could not read the Instagram page. Reload the profile and retry.');
    if (!result.items?.length) {
      throw new Error(`No media links detected. Inspected ${result.anchors_seen} linked elements. Scroll the profile grid until thumbnails are visible, then collect again.`);
    }
    const token = await savedToken();
    if (!token) throw new Error('Paste the bridge token from ContentForge first (Bridge token, below).');
    const cookies = await chrome.cookies.getAll({domain: 'instagram.com'});
    const response = await fetch(`${BRIDGE}/catalogue`, {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-ContentForge-Token': token},
      body: JSON.stringify({items: result.items, page: result.page, cookies})
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 403) document.getElementById('setup').open = true;
    if (!response.ok) throw new Error(data.error || 'Local ContentForge bridge rejected the links.');
    const c = result.counts;
    statusEl.textContent = `Collected ${data.accepted} links from @${result.creator}\n${c.reels} Reels · ${c.posts} posts · ${c.videos} videos\n${data.total_pending} links waiting in ContentForge. Switch to ContentForge and click “Import Chrome links”.`;
  } catch (error) {
    statusEl.textContent = `Error: ${error.message}`;
  }
});
