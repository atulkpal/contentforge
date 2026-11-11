const CF_SHORTCODE = /\/(p|reel|reels|tv)\/([A-Za-z0-9_-]+)(?:\/|$)/i;
function cfCollect(limit) {
  const reserved=new Set(['p','reel','reels','tv','stories','explore','accounts','direct','about','developer','challenge']);
  const parts=location.pathname.split('/').filter(Boolean);
  const creator=parts.length && !reserved.has(parts[0].toLowerCase()) ? parts[0].replace(/^@/,'') :
    (document.querySelector('meta[property="og:title"]')?.content || document.title || 'Instagram').split(/[|·]/)[0].replace(/^@/,'').trim();
  const byCode=new Map();
  for(const node of document.querySelectorAll('a[href],[role="link"][href]')) {
    for(const raw of [node.getAttribute('href'),node.href].filter(Boolean)) {
      let path; try { path=new URL(raw,location.origin).pathname; } catch { continue; }
      const m=path.match(CF_SHORTCODE); if(!m) continue;
      const route=m[1].toLowerCase(), code=m[2], kind=(route==='reel'||route==='reels')?'Reel':route==='tv'?'Video':'Post';
      const canonical=route==='reels'?'reel':route;
      const url=`https://www.instagram.com/${canonical}/${code}/`;
      if(!byCode.has(code)) byCode.set(code,{
        platform:'Instagram',creator,title:`Instagram ${kind} ${code}`,source_url:url,extractor_id:code,
        upload_date:null,duration:null,view_count:null,description:null,thumbnail:null,
        metadata_json:JSON.stringify({shortcode:code,username:creator,subcategory:kind.toLowerCase(),url,discovered_from:location.href})
      });
    }
  }
  return {creator,items:[...byCode.values()].slice(0,limit),page:location.href,anchors_seen:document.querySelectorAll('a[href],[role="link"][href]').length};
}
async function cfProgressiveScan(limit,requestId) {
  const start=Date.now(), found=new Map(); let stagnant=0,last=0;
  for(let round=0;round<45 && found.size<limit && Date.now()-start<150000;round++) {
    const batch=cfCollect(limit);
    for(const item of batch.items) found.set(item.extractor_id,item);
    if(found.size===last) stagnant++; else stagnant=0;
    last=found.size;
    if(stagnant>=7) break;
    window.scrollTo(0,document.body.scrollHeight);
    await new Promise(r=>setTimeout(r,1300));
  }
  const items=[...found.values()].slice(0,limit);
  return {ok:true,request_id:requestId,creator:cfCollect(limit).creator,items,page:location.href,message:`Collected ${items.length} media links.`};
}
chrome.runtime.onMessage.addListener((msg,sender,sendResponse)=>{
  if(msg?.type==='CONTENTFORGE_SCAN_PROFILE') {
    cfProgressiveScan(msg.limit||50,msg.request_id).then(sendResponse).catch(e=>sendResponse({ok:false,error:String(e)}));
    return true;
  }
});
