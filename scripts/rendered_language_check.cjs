// rendered_language_check.cjs - renders index.html in headless Chrome in all 8 languages (posts expanded,
// details opened, news tab shown) and fails (exit 1) if unmasked strong profanity or slurs appear in the
// visible text. Uses the page's own maskProfanityDom logic for profanity and news_guard-style slur stems.
const { spawn } = require('child_process');
const port=9400+Math.floor(Math.random()*90);
const chrome=spawn('google-chrome',['--headless=new','--no-sandbox','--disable-gpu','--remote-debugging-port='+port,'--user-data-dir=/tmp/jlchk'+port,'about:blank'],{stdio:'ignore'});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const LANGS=['en','zh-Hant','zh-Hans','ko','ja','vi','tl','hi'];
const SLUR=["ch"+"ink","g"+"ook","sp"+"ic","k"+"ike","f"+"aggot","n"+"igger","n"+"igga","w"+"etback","c"+"oon","ch"+"ing ch"+"ong","r"+"etard","tr"+"anny"];
(async()=>{let v,page;for(let i=0;i<150;i++){try{const j=await(await fetch('http://127.0.0.1:'+port+'/json/list')).json();if(Array.isArray(j)){v=j;page=j.find(t=>t&&t.type==='page'&&t.webSocketDebuggerUrl);if(page)break}}catch(e){}await sleep(200)}
if(!page){try{chrome.kill()}catch(e){}console.log('rendered_language_check: ERROR - headless Chrome debugging endpoint not ready (no page target after 30 s)');process.exit(2)}
const ws=new WebSocket(page.webSocketDebuggerUrl);await new Promise(r=>ws.onopen=r);let id=0;const p={};
let errs=[];
ws.onmessage=m=>{const d=JSON.parse(m.data);if(d.method==='Runtime.exceptionThrown'){const x=d.params.exceptionDetails,u=x.url||(x.stackTrace&&x.stackTrace.callFrames[0]&&x.stackTrace.callFrames[0].url)||'';if(!/^https?:/.test(u))errs.push(String((x.exception&&x.exception.description)||x.text).split('\n')[0].slice(0,160))}if(d.id&&p[d.id]){p[d.id](d);delete p[d.id]}};
const send=(method,params={})=>new Promise(r=>{const i=++id;p[i]=r;ws.send(JSON.stringify({id:i,method,params}))});
const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:e,returnByValue:true});return r.result.exceptionDetails?'EXC '+JSON.stringify(r.result.exceptionDetails).slice(0,200):r.result.result.value};
await send('Page.enable');await send('Runtime.enable');
const file=require('path').resolve(process.argv[2]||require('path').join(__dirname,'..','index.html'));
let bad=0;
for(const L of LANGS){
 await send('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
 await send('Page.navigate',{url:'about:blank'});await sleep(200);
 errs=[];await send('Page.navigate',{url:'file://'+file+'?lang='+L});await sleep(2500);
 // A page whose own script fails, or that draws nothing, must not be published.
 const drawn=await ev('["updated","tl-body","nf-list"].filter(i=>{const e=document.getElementById(i);return e&&e.textContent.trim()}).length+"|"+document.documentElement.lang+"|"+document.querySelectorAll(".err").length+"|"+(document.querySelectorAll("a.src").length>=100&&["case_timeline","latest_news_feed","fact_check_rebuttals","elected_officials"].every(k=>(window.JLSite.state().D[k]||[]).length)?"full":"empty")');
 await ev('[...document.querySelectorAll("button[data-ampall]")].forEach(b=>b.click())');await sleep(600);
 await ev('document.querySelectorAll("details").forEach(d=>d.open=true)');await sleep(400);
 // d1214k: tabbed layout shows one tab at a time; reveal every page tab panel (and both Officials sub-views) and every story card before scanning.
 await ev('document.querySelectorAll(".pt-hide").forEach(e=>e.classList.remove("pt-hide"));document.querySelectorAll(".sd-card").forEach(c=>{c.classList.add("on");c.style.display="flex"})');await sleep(200);
 await ev('(()=>{const b=document.getElementById("t-news");if(b)b.click();for(let i=0;i<20;i++){const x=document.querySelector("#nf-more button");if(!x)break;x.click()}})()');await sleep(800);
 const expr=`(()=>{const out=[];const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);let n;
 const prof=[/(^|[^A-Za-z])(mother)?f(uc?k)(ing|ed|er|ers|in|s)?(?![A-Za-z])/i,/(^|[^A-Za-z])(bull|dip|horse)?shit\w*(?![A-Za-z])/i,/\u4ed6\u5988|\u4ed6\u5abd|\u5979\u5988|\u5979\u5abd/];
 const slurs=SLURS;
 while((n=w.nextNode())){const pe=n.parentElement;if(!pe||/^(SCRIPT|STYLE|TEXTAREA|NOSCRIPT)$/.test(pe.nodeName))continue;
  if(!pe.getClientRects().length && pe.tagName!=='BODY') {}
  const v=n.nodeValue||'';
  for(const rx of prof){if(rx.test(v)){out.push('profanity');break}}
  for(const s of slurs){const rx=new RegExp('(^|[^A-Za-z])'+s.replace(' ','\\s+')+'(s|es)?(?![A-Za-z])','i');if(rx.test(v)){out.push('slur');break}}}
 const attrs=[];document.querySelectorAll('[title],[aria-label],[alt]').forEach(e=>['title','aria-label','alt'].forEach(a=>{const v=e.getAttribute(a)||'';for(const rx of prof){if(rx.test(v)){attrs.push('profanity-attr');break}}}));
 return JSON.stringify({profanity:out.filter(x=>x==='profanity').length,slur:out.filter(x=>x==='slur').length,attrs:attrs.length,notes:document.querySelectorAll('.prof-note').length})})()`;
 const res=await ev(expr.replace('SLURS',JSON.stringify(SLUR)));
 let o;try{o=JSON.parse(res)}catch(e){o={error:res}}
 if(errs.length)o.scriptErrors=errs.slice(0,3);
 if(drawn!=='3|'+L+'|0|full')o.notDrawn=drawn;
 const fail=o.error||o.scriptErrors||o.notDrawn||o.profanity||o.slur||o.attrs;
 if(fail)bad++;
 console.log('rendered_language_check: '+L+' '+(fail?'FAIL ':'OK ')+JSON.stringify(o));
}
ws.close();chrome.kill();
console.log(bad?'rendered_language_check: FAILED':'rendered_language_check: OK (8 languages)');
process.exit(bad?1:0)})();
