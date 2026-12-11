(() => {
'use strict';
const wanted=__WANTED_URL__,reading=__READING__,cached=new Map();let last='';
function post(body){try{window.webkit.messageHandlers.instagram.postMessage(JSON.stringify(body))}catch{}}
function current(){const p=location.pathname.split('/').filter(Boolean),w=new URL(wanted).pathname.split('/').filter(Boolean);return {ok:p[0]==='stories'&&p[1]?.toLowerCase()===w[1]?.toLowerCase()&&(!w[2]||p[2]===w[2]),id:w[2]||p[2]||''};}
function walk(node,inherited='',depth=0){
 if(!node||typeof node!=='object'||depth>55)return;
 if(Array.isArray(node)){for(const item of node)walk(item,inherited,depth+1);return;}
 const id=String(node.pk||node.media_id||node.id||inherited).split('_')[0];
 if(id&&(node.video_versions||node.video_resources||node.video_url||node.video_dash_manifest||node.dash_info)){
  const data={id,video_versions:node.video_versions,video_resources:node.video_resources,video_url:node.video_url,video_dash_manifest:node.video_dash_manifest,dash_info:node.dash_info};
  cached.set(id,data);if(cached.size>64)cached.delete(cached.keys().next().value);
 }
 for(const value of Object.values(node))walk(value,id,depth+1);
}
function parse(text){if(typeof text!=='string'||text.length>3000000)return;text=text.trimStart();if(text.startsWith(")]}'"))text=text.slice(text.indexOf('\n')+1);text=text.replace(/^for\s*\(;;\);\s*/,'');try{walk(JSON.parse(text))}catch{for(const line of text.split('\n'))try{walk(JSON.parse(line))}catch{}}}
// Observe only responses already requested by Instagram in this private view.
// Never inspect forms, password fields, the clipboard, or Safari's own profile.
if(reading){
 const originalFetch=window.fetch;
 if(originalFetch)window.fetch=function(...args){return originalFetch.apply(this,args).then(response=>{try{const url=new URL(response.url);if(url.hostname==='instagram.com'||url.hostname.endsWith('.instagram.com'))response.clone().text().then(parse).catch(()=>{});}catch{}return response;});};
 const originalOpen=XMLHttpRequest.prototype.open,originalSend=XMLHttpRequest.prototype.send;
 XMLHttpRequest.prototype.open=function(...args){this.__audioUrl=String(args[1]||'');return originalOpen.apply(this,args)};
 XMLHttpRequest.prototype.send=function(...args){this.addEventListener('load',()=>{try{const url=new URL(this.responseURL);if((url.hostname==='instagram.com'||url.hostname.endsWith('.instagram.com'))&&(!this.responseType||this.responseType==='text'))parse(this.responseText);else if(this.responseType==='json')walk(this.response)}catch{}});return originalSend.apply(this,args)};
}
function snapshot(){
 post({kind:'page',href:location.href,userAgent:navigator.userAgent});
 if(!reading)return;const here=current();if(!here.ok)return;
 let src='';const videos=[];
 for(const element of document.querySelectorAll('video,audio')){
  const r=element.getBoundingClientRect(),style=getComputedStyle(element),area=Math.max(0,Math.min(r.right,innerWidth)-Math.max(r.left,0))*Math.max(0,Math.min(r.bottom,innerHeight)-Math.max(r.top,0));
  const playing=!element.paused&&!element.ended&&element.readyState>=2;
  if(area<=0||style.visibility==='hidden'||style.display==='none')continue;
  const url=element.currentSrc||element.src||element.querySelector('source')?.src||'';
  if(url.startsWith('https://'))videos.push({url,area,playing,element});
 }
 videos.sort((a,b)=>Number(b.playing)-Number(a.playing)||b.area-a.area);
 if(videos[0]){src=videos[0].url;if(videos[0].playing)videos[0].element.pause();}
 for(const script of document.querySelectorAll('script[type="application/json"]')){const data=script.textContent||'';if(here.id&&data.includes(here.id))parse(data);}
 const metadata=here.id?cached.get(here.id):null;
 if(src||metadata){const body={kind:'media',href:location.href,source:src,metadata:metadata||null};const key=JSON.stringify(body);if(key!==last){post(body);last=key;}}
}
setInterval(snapshot,600);addEventListener('DOMContentLoaded',snapshot);snapshot();
})();
