"""Loopback-only bridge for ContentForge's Chrome extension."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json, threading, time, uuid
ROOT=Path(__file__).resolve().parent
DATA=ROOT/'data'
INBOX=DATA/'instagram_extension_inbox.json'
COOKIE_FILE=DATA/'instagram_session_cookies.txt'
SCAN_COMMAND=DATA/'instagram_profile_scan_command.json'
SCAN_RESULT=DATA/'instagram_profile_scan_result.json'
HOST,PORT='127.0.0.1',8765
_server=None
_lock=threading.Lock()

def _read(path, default):
    try: return json.loads(path.read_text(encoding='utf-8'))
    except Exception: return default

def queue_profile_scan(url, limit=50):
    DATA.mkdir(parents=True,exist_ok=True)
    request_id=uuid.uuid4().hex
    SCAN_RESULT.unlink(missing_ok=True)
    SCAN_COMMAND.write_text(json.dumps({'request_id':request_id,'url':url,'limit':int(limit),'created_at':time.time(),'claimed':False}),encoding='utf-8')
    return request_id

def get_profile_scan_result():
    return _read(SCAN_RESULT,{})

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_): pass
    def _cors(self,origin):
        self.send_header('Access-Control-Allow-Origin',origin)
        self.send_header('Vary','Origin')
        self.send_header('Access-Control-Allow-Headers','Content-Type')
        self.send_header('Access-Control-Allow-Methods','GET, POST, OPTIONS')
    def do_OPTIONS(self):
        origin=self.headers.get('Origin','')
        if not origin.startswith('chrome-extension://'): self.send_error(403); return
        self.send_response(204); self._cors(origin); self.end_headers()
    def do_GET(self):
        origin=self.headers.get('Origin','')
        if not origin.startswith('chrome-extension://'): self.send_error(403); return
        if self.path!='/next-profile-scan': self.send_error(404); return
        with _lock:
            cmd=_read(SCAN_COMMAND,{})
            if cmd and not cmd.get('claimed'):
                cmd['claimed']=True
                SCAN_COMMAND.write_text(json.dumps(cmd),encoding='utf-8')
            else: cmd={}
        self.send_response(200); self._cors(origin); self.send_header('Content-Type','application/json'); self.end_headers()
        self.wfile.write(json.dumps(cmd).encode())
    def do_POST(self):
        origin=self.headers.get('Origin','')
        if not origin.startswith('chrome-extension://'): self.send_error(403); return
        try:
            size=int(self.headers.get('Content-Length','0'))
            if size<1 or size>1_000_000: raise ValueError('Payload size invalid')
            payload=json.loads(self.rfile.read(size).decode('utf-8'))
            DATA.mkdir(parents=True,exist_ok=True)
            if self.path=='/profile-result':
                items=payload.get('items',[])
                if not isinstance(items,list) or len(items)>1000: raise ValueError('Invalid result list')
                with _lock:
                    existing=_read(INBOX,[])
                    seen={x.get('source_url') for x in existing}
                    accepted=[]
                    for x in items:
                        u=str(x.get('source_url',''))
                        if u.startswith(('https://www.instagram.com/p/','https://www.instagram.com/reel/','https://www.instagram.com/tv/')) and u not in seen:
                            clean={k:x.get(k) for k in ('platform','creator','title','source_url','extractor_id','upload_date','duration','view_count','description','thumbnail','metadata_json')}
                            clean['requested_creator']=payload.get('creator') or x.get('creator')
                            existing.append(clean); accepted.append(clean); seen.add(u)
                    INBOX.write_text(json.dumps(existing,ensure_ascii=False,indent=2),encoding='utf-8')
                    SCAN_RESULT.write_text(json.dumps({'request_id':payload.get('request_id'),'status':'scanned','message':f"Collected {len(items)} links from @{payload.get('creator','unknown')}; {len(accepted)} new links.",'result':items,'accepted':len(accepted),'total':len(existing),'creator':payload.get('creator')},ensure_ascii=False),encoding='utf-8')
                response={'accepted':len(accepted),'total_pending':len(existing)}
            elif self.path=='/catalogue':
                items=payload.get('items',[]); cookies=payload.get('cookies',[])
                if not isinstance(items,list) or len(items)>1000: raise ValueError('Invalid item list')
                with _lock:
                    existing=_read(INBOX,[]); seen={x.get('source_url') for x in existing}; clean=[]
                    for x in items:
                        u=str(x.get('source_url',''))
                        if u.startswith(('https://www.instagram.com/p/','https://www.instagram.com/reel/','https://www.instagram.com/tv/')):
                            clean.append({**{k:x.get(k) for k in ('platform','creator','title','source_url','extractor_id','upload_date','duration','view_count','description','thumbnail','metadata_json')}, 'requested_creator': x.get('creator')})
                    for x in clean:
                        if x['source_url'] not in seen: existing.append(x); seen.add(x['source_url'])
                    INBOX.write_text(json.dumps(existing,ensure_ascii=False,indent=2),encoding='utf-8')
                if isinstance(cookies,list) and cookies:
                    lines=['# Netscape HTTP Cookie File']
                    for c in cookies:
                        lines.append('\t'.join([c.get('domain',''),'TRUE' if str(c.get('domain','')).startswith('.') else 'FALSE',c.get('path','/'),'TRUE' if c.get('secure') else 'FALSE',str(int(c.get('expirationDate',0) or 0)),c.get('name',''),c.get('value','')]))
                    COOKIE_FILE.write_text('\n'.join(lines)+'\n',encoding='utf-8')
                response={'accepted':len(clean),'total_pending':len(existing)}
            else: self.send_error(404); return
            self.send_response(200); self._cors(origin); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(json.dumps(response).encode())
        except Exception as e:
            self.send_response(400); self._cors(origin); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(json.dumps({'error':str(e)}).encode())

def start_bridge():
    global _server
    if _server is not None: return True
    try:
        _server=ThreadingHTTPServer((HOST,PORT),Handler)
        threading.Thread(target=_server.serve_forever,daemon=True,name='ContentForge-Instagram-Bridge').start()
        return True
    except OSError: return False

def read_inbox(): return _read(INBOX,[])
def clear_inbox(): INBOX.unlink(missing_ok=True)
