const BRIDGE = 'http://127.0.0.1:8765';
let busy = false;
chrome.runtime.onInstalled.addListener(() => chrome.alarms.create('contentforge-poll', {periodInMinutes: 0.05}));
chrome.runtime.onStartup.addListener(() => chrome.alarms.create('contentforge-poll', {periodInMinutes: 0.05}));
chrome.alarms.create('contentforge-poll', {periodInMinutes: 0.05});

async function poll() {
  if (busy) return;
  busy = true;
  try {
    const response = await fetch(`${BRIDGE}/next-profile-scan`, {cache:'no-store'});
    if (!response.ok) return;
    const command = await response.json();
    if (!command || !command.request_id || !command.url) return;
    const tab = await chrome.tabs.create({url: command.url, active: true});
    await waitForTab(tab.id);
    await new Promise(r => setTimeout(r, 3500));
    const result = await chrome.tabs.sendMessage(tab.id, {
      type:'CONTENTFORGE_SCAN_PROFILE', request_id:command.request_id,
      limit:Math.min(Math.max(Number(command.limit)||50,1),300)
    });
    if (!result || !result.ok) throw new Error(result?.error || 'Instagram content script did not respond.');
    const cookies = await chrome.cookies.getAll({domain:'instagram.com'});
    await fetch(`${BRIDGE}/catalogue`, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({items:result.items || [], page:result.page, cookies})
    });
    await fetch(`${BRIDGE}/profile-result`, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...result, request_id:command.request_id})
    });
  } catch (e) {
    // Keep service worker alive only for this task; next poll can retry a future request.
    console.warn('ContentForge profile scan:', e);
  } finally { busy = false; }
}
function waitForTab(tabId) {
  return new Promise((resolve,reject) => {
    const timeout=setTimeout(()=>{chrome.tabs.onUpdated.removeListener(listener);reject(new Error('Instagram page load timed out.'));},60000);
    function listener(id,info) {
      if(id===tabId && info.status==='complete') {
        clearTimeout(timeout); chrome.tabs.onUpdated.removeListener(listener); resolve();
      }
    }
    chrome.tabs.onUpdated.addListener(listener);
  });
}
chrome.alarms.onAlarm.addListener(a => { if(a.name==='contentforge-poll') poll(); });
