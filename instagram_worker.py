"""ContentForge Instagram worker.
Launches the installed Google Chrome with a dedicated local profile and CDP port.
The user logs in and navigates normally; scanning reads the currently active tab only.
"""
import argparse, json, re, time, shutil, subprocess, os, urllib.request
from pathlib import Path
from urllib.parse import urlparse

import instagram

ROOT=Path(__file__).resolve().parent
DATA=ROOT/'data'; PROFILE=DATA/'instagram_browser_profile'
STATE=DATA/'instagram_browser_state.json'; CONTROL=DATA/'instagram_browser_control.json'
COOKIE_FILE=DATA/'instagram_session_cookies.txt'
PROFILE_PROGRESS=DATA/'instagram_profile_progress.json'
SHORTCODE=re.compile(r'(?:^|/)(?:[^/?#]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)', re.I)
PORT=9222

def write_json(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True); tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(path)
def state(**kw):
    cur={}
    if STATE.exists():
        try: cur=json.loads(STATE.read_text(encoding='utf-8'))
        except Exception: pass
    cur.update(kw); cur['updated_at']=time.strftime('%Y-%m-%d %H:%M:%S'); write_json(STATE,cur)
def control():
    try: return json.loads(CONTROL.read_text(encoding='utf-8'))
    except Exception: return {}
def chrome_path():
    candidates=[]
    if os.name=='nt':
        for env in ('PROGRAMFILES','PROGRAMFILES(X86)','LOCALAPPDATA'):
            base=os.environ.get(env)
            if base: candidates.append(Path(base)/'Google/Chrome/Application/chrome.exe')
    else:
        for name in ('google-chrome','google-chrome-stable','chromium','chromium-browser'):
            hit=shutil.which(name)
            if hit: return hit
    for p in candidates:
        if p.is_file(): return str(p)
    for name in ('chrome','chrome.exe'):
        hit=shutil.which(name)
        if hit: return hit
    raise RuntimeError('Google Chrome was not found. Install Chrome or add chrome.exe to PATH.')
def cdp_ready():
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{PORT}/json/version',timeout=1) as r: return r.status==200
    except Exception: return False

def import_extension_cookies(context):
    """Reuse the locally captured extension session when available; credentials stay on this PC."""
    if not COOKIE_FILE.is_file():
        return 0
    cookies=[]
    for line in COOKIE_FILE.read_text(encoding='utf-8',errors='ignore').splitlines():
        if not line or line.startswith('#') and not line.startswith('#HttpOnly_'):
            continue
        parts=line.split('\t')
        if len(parts) != 7:
            continue
        domain, _subdomains, path, secure, expires, name, value = parts
        if domain.startswith('#HttpOnly_'):
            domain=domain[len('#HttpOnly_'):]
        item={"domain":domain,"path":path or "/", "secure":secure.upper()=="TRUE",
              "name":name, "value":value}
        try:
            expiry=int(float(expires))
            if expiry > 0: item["expires"]=expiry
        except Exception:
            pass
        cookies.append(item)
    if cookies:
        try:
            context.add_cookies(cookies)
            return len(cookies)
        except Exception:
            return 0
    return 0

def answer(request, status, message, items=None):
    """Publish one outcome under its task ID, then retire the request."""
    task_id = str(request.get('task_id') or '')
    if not task_id:
        return
    instagram.write_scan_result(task_id, status, message, items or [])
    instagram.finish_scan_request(task_id)

IDLE_CLOSE_SECONDS=60

def idle_close_due(armed, idle_since, now, idle_close, pending):
    """Close Chrome once a successful scan has been followed by ``idle_close``
    seconds with nothing queued. Never armed by a launch or a failed scan, so a
    window opened for signing in stays open."""
    return bool(armed) and not pending and idle_close > 0 and now - idle_since >= idle_close

def close_chrome(browser, context):
    """Quit the dedicated Chrome itself, not just this CDP connection."""
    try:
        browser.new_browser_cdp_session().send('Browser.close'); return
    except Exception:
        pass
    for pg in list(context.pages):
        try: pg.close()
        except Exception: pass

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--limit',type=int,default=50)
    ap.add_argument('--idle-close',type=float,default=IDLE_CLOSE_SECONDS,help='seconds idle after a scan before Chrome closes; 0 keeps it open')
    args=ap.parse_args()
    try:
        from playwright.sync_api import sync_playwright
        PROFILE.mkdir(parents=True,exist_ok=True); DATA.mkdir(parents=True,exist_ok=True)
        if not cdp_ready():
            chrome=chrome_path()
            # This is the AUTOMATIC acquisition browser. It deliberately does not
            # load the manual Chrome collector extension; Playwright navigates/scans it.
            cmd=[chrome,f'--remote-debugging-port={PORT}','--remote-allow-origins=*',f'--user-data-dir={PROFILE}',
                 '--no-first-run','--no-default-browser-check','--new-window','https://www.instagram.com/']
            # Do not pass --no-sandbox: this is native desktop Chrome on Windows.
            subprocess.Popen(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
            for _ in range(60):
                if cdp_ready(): break
                time.sleep(1)
        if not cdp_ready(): raise RuntimeError('Chrome started but its local debugging endpoint did not become ready.')
        with sync_playwright() as p:
            browser=p.chromium.connect_over_cdp(f'http://127.0.0.1:{PORT}')
            context=browser.contexts[0] if browser.contexts else browser.new_context()
            imported_cookie_count = import_extension_cookies(context)
            pages=context.pages
            page=pages[-1] if pages else context.new_page()
            state(status='ready',message=f'Dedicated automatic Chrome is ready. Imported {imported_cookie_count} locally stored session cookies when available; sign in here if prompted once.',browser_url=page.url,limit=args.limit,result=[],browser_pid=os.getpid())
            last=None
            armed=False; idle_since=time.time()
            while True:
                ctl=control()
                if ctl.get('action')=='close' and ctl.get('requested_at')!=last:
                    last=ctl.get('requested_at')
                    state(status='closed',message='ContentForge worker detached. Close the dedicated Chrome window when finished.',browser_url=page.url)
                    return 0
                # One request file per task: two profile scans can never
                # overwrite each other, and an unanswered request survives a crash.
                request = instagram.next_scan_request()
                if idle_close_due(armed, idle_since, time.time(), args.idle_close, request is not None):
                    state(status='closing',message='No scans queued; closing the dedicated Chrome window.',browser_url='about:blank')
                    if instagram.next_scan_request() is None:
                        close_chrome(browser, context)
                        state(status='closed',message=f'Closed after {int(args.idle_close)}s with no scans queued. The next DISCOVER reopens it.',browser_url='about:blank',result=[])
                        return 0
                    state(status='ready',message='A scan arrived while closing; staying open.')
                    armed=False
                    continue
                req = (request.get('task_id'), request.get('requested_at')) if request else None
                if request and req != last:
                    last = req
                    armed = False  # re-armed only by a successful scan below
                    target_url = str(request.get('url') or '').strip()
                    action = 'scan_profile' if target_url else 'scan'
                    try:
                        if action == 'scan_profile':
                            parsed_target = urlparse(target_url)
                            if (parsed_target.hostname or '').lower() not in {'instagram.com','www.instagram.com'} or not target_url:
                                raise RuntimeError('Invalid Instagram profile URL submitted through Sheets.')
                            profile_parts = [x for x in parsed_target.path.split('/') if x]
                            if len(profile_parts) != 1 or profile_parts[0].lower() in {'p','reel','reels','tv','stories','explore'}:
                                raise RuntimeError('The submitted URL is not an Instagram profile URL.')
                            ig_tabs = [pg for pg in context.pages if not pg.is_closed() and 'instagram.com' in (urlparse(pg.url).hostname or '')]
                            page = ig_tabs[-1] if ig_tabs else context.new_page()
                            page.goto(target_url, wait_until='domcontentloaded', timeout=60000)
                            page.wait_for_timeout(3500)
                        # Select the most recently active tab that is on Instagram. Never navigate away.
                        pages=[pg for pg in context.pages if not pg.is_closed()]
                        ig=[pg for pg in pages if 'instagram.com' in (urlparse(pg.url).hostname or '')]
                        if not ig:
                            answer(request,'error','No Instagram tab found. Open Instagram in this Chrome window, sign in, navigate to a profile, then scan again.')
                            state(status='login_required',message='No Instagram tab found. Open Instagram in this Chrome window, sign in, navigate to a profile, then scan again.',browser_url=page.url)
                            continue
                        page=ig[-1]
                        current_url=page.url
                        parsed=urlparse(current_url); parts=[x for x in parsed.path.split('/') if x]
                        if not parts or parts[0] in {'accounts','direct','explore','reels','stories'}:
                            answer(request,'error','The current tab is not an Instagram profile. Navigate to a public or accessible profile page first.')
                            state(status='login_required',message='The current tab is not an Instagram profile. Navigate to a public or accessible profile page first.',browser_url=current_url)
                            continue
                        username=parts[0].lstrip('@')
                        if re.search(r'/(?:p|reel|reels|tv)/',parsed.path):
                            answer(request,'error','You are on an individual media page. Open the creator profile to scan its media grid, or use the individual-link catalogue.')
                            state(status='ready',message='You are on an individual media page. Open the creator profile to scan its media grid, or use the individual-link catalogue.',browser_url=current_url)
                            continue
                        state(status='scanning',message=f'Scanning currently open profile @{username}…',browser_url=current_url)
                        # Discover beyond the delivery batch. The batch limit controls
                        # how many NEW links are returned, not how far the profile is scanned.
                        links=[]; link_set=set(); stagnant=0; previous=0
                        for _ in range(160):
                            if page.is_closed(): break
                            found=page.locator('a[href*="/reel/"],a[href*="/reels/"],a[href*="/p/"],a[href*="/tv/"]').evaluate_all('els => els.map(a => a.href)')
                            for href in found:
                                parsed_href=urlparse(href)
                                parts_href=[x for x in parsed_href.path.split('/') if x]
                                if len(parts_href) >= 2 and parts_href[-2].lower() in {'p','reel','reels','tv'}:
                                    shortcode=parts_href[-1]
                                    if re.fullmatch(r'[A-Za-z0-9_-]+', shortcode):
                                        kind=parts_href[-2].lower()
                                        canonical_kind='reel' if kind in {'reel','reels'} else kind
                                        canonical=f'https://www.instagram.com/{canonical_kind}/{shortcode}/'
                                        if canonical not in link_set:
                                            link_set.add(canonical); links.append(canonical)
                            stagnant=stagnant+1 if len(links)==previous else 0
                            if stagnant>=9: break
                            previous=len(links)
                            page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
                            page.wait_for_timeout(1200)
                        cookies=context.cookies()
                        lines=['# Netscape HTTP Cookie File']
                        for c in cookies:
                            d=c.get('domain',''); lines.append('\t'.join([d,'TRUE' if d.startswith('.') else 'FALSE',c.get('path','/'),'TRUE' if c.get('secure') else 'FALSE',str(int(c.get('expires',0) or 0)),c.get('name',''),c.get('value','')]))
                        COOKIE_FILE.write_text('\n'.join(lines)+'\n',encoding='utf-8')
                        try: COOKIE_FILE.chmod(0o600)
                        except OSError: pass
                        # Persist links already handed to the catalogue per profile.
                        # Repeated DISCOVER commands therefore advance to the next batch.
                        try:
                            progress=json.loads(PROFILE_PROGRESS.read_text(encoding='utf-8')) if PROFILE_PROGRESS.exists() else {}
                        except Exception:
                            progress={}
                        profile_key=username.casefold()
                        profile_state=progress.setdefault(profile_key, {'emitted': []})
                        emitted=set(profile_state.get('emitted') or [])
                        fresh=[link for link in links if link not in emitted]
                        try: batch_limit=max(1,int(request.get('limit') or args.limit))
                        except (TypeError,ValueError): batch_limit=args.limit
                        batch=fresh[:batch_limit]
                        emitted.update(batch)
                        profile_state['emitted']=sorted(emitted)
                        profile_state['last_scan_at']=time.strftime('%Y-%m-%d %H:%M:%S')
                        profile_state['last_scan_found']=len(links)
                        PROFILE_PROGRESS.parent.mkdir(parents=True,exist_ok=True)
                        tmp=PROFILE_PROGRESS.with_suffix('.json.tmp')
                        tmp.write_text(json.dumps(progress,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(PROFILE_PROGRESS)
                        items=[]
                        for link in batch:
                            parsed_link=urlparse(link)
                            parts_link=[x for x in parsed_link.path.split('/') if x]
                            if len(parts_link) < 2 or parts_link[-2].lower() not in {'p','reel','reels','tv'}:
                                continue
                            shortcode=parts_link[-1]
                            if not re.fullmatch(r'[A-Za-z0-9_-]+', shortcode):
                                continue
                            kind='Reel' if parts_link[-2].lower() in {'reel','reels'} else ('Video' if parts_link[-2].lower()=='tv' else 'Post')
                            meta={'id':shortcode,'shortcode':shortcode,'username':username,'subcategory':kind.lower(),'url':link}
                            import json as _json
                            items.append({'platform':'Instagram','creator':username,'title':f'Instagram {kind} {shortcode}','source_url':link,'extractor_id':shortcode,'upload_date':None,'duration':None,'view_count':None,'description':None,'thumbnail':None,'metadata_json':_json.dumps(meta,ensure_ascii=False),'requested_creator':username})
                        message=(f'Profile scan: {len(items)} new links from @{username}; {len(links)} unique links visible in this scan. Run DISCOVER again for the next batch.' if items else f'No unseen links in the currently accessible portion of @{username}. The profile may be fully scanned or Instagram may have limited loading.')
                        answer(request,'scanned',message,items)
                        armed=True; idle_since=time.time()
                        state(status='ready',message=message,result=[],browser_url=current_url,profile=username,discovered_total=len(links),new_batch_count=len(items))
                        # The result lives in its own file, so the profile tab can
                        # close immediately instead of waiting for a Sheets poll.
                        # Never close the last tab: Chrome would exit and take
                        # the rest of the scan queue with it.
                        if action == 'scan_profile':
                            try:
                                others = [pg for pg in context.pages if not pg.is_closed() and pg is not page]
                                if others:
                                    page.close(); page = others[-1]
                                else:
                                    page.goto('about:blank')
                            except Exception: pass
                    except Exception as exc:
                        message=f'Scan failed: {exc}'
                        answer(request,'error',message)
                        state(status='error',message=message,browser_url=getattr(page,'url',''))
                        armed=False
                if not cdp_ready():
                    state(status='closed',message='Chrome debugging connection closed. Reopen the Instagram browser.',browser_url=getattr(page,'url',''))
                    return 0
                time.sleep(.5)
    except Exception as exc:
        state(status='error',message=f'Instagram Chrome worker failed: {exc}')
        return 1
if __name__=='__main__': raise SystemExit(main())
