/* Exercise the packaged scripts with the two native transports stubbed. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ui = __dirname + '/../macos/ui/';
const source = name => fs.readFileSync(ui + name,'utf8');
for (const platform of ['mac','windows']) {
  const calls = [], handlers = {}, elements = {};
  function element() {
    return {hidden:false,value:'',dataset:{},style:{},classList:{toggle(){}},
      addEventListener(){},setAttribute(){},removeAttribute(){},replaceChildren(){}, append(){},
      showModal(){this.open=true},close(){this.open=false;this.onclose()},focus(){this.focused=true}};
  }
  for(const [,id] of source('index.html').matchAll(/ id="([^"]+)"/g))elements[id]=element();
  const post = raw => calls.push(JSON.parse(raw));
  const window = {addEventListener(key,fn){(handlers[key]??=[]).push(fn)}};
  if(platform==='mac')window.webkit={messageHandlers:{app:{postMessage:post}}};
  const document = {getElementById:id=>elements[id],createElement:element,querySelector:element,addEventListener(){}};
  const context = vm.createContext({window,document,URL,setTimeout,clearTimeout,LinkPlatforms:require(ui+'platforms.js')});
  for(const file of ['app.js','settings.js']) vm.runInContext(source(file),context,{filename:file});
  if(platform==='windows'){
    window.pywebview={api:{dispatch:post}};
    handlers.pywebviewready.forEach(fn=>fn());
  }
  assert.equal(calls.shift().action,'ready');
  const get=id=>elements[id];
  window.updateProgress(37);
  assert(get('app-update').open);
  assert.equal(get('update-progress').value,37);
  assert(get('update-next').textContent.includes(platform==='windows'?'automàticament':'Aplicacions'));
  window.updateProgress(100);
  assert(get('update-label').textContent.includes('Verificant'));
  get('app-update').onclose = () => {};
  window.updateProgress(null);
  assert(!get('app-update').open);
  get('link-url').value='unfinished';
  get('settings-open').onclick();
  assert.equal(calls.shift().action,'settingsCheck');
  const update=get('settings-update'),retry=get('settings-retry');
  assert(update.hidden);
  window.settingsChanged({state:'current',installed:'4.6'});
  assert.equal(get('settings-state').textContent,'Estàs al dia');
  assert.equal(get('installed').textContent,'4.6');
  assert(update.hidden && retry.hidden);
  window.settingsChanged({state:'offline'});
  assert(update.hidden && !retry.hidden);
  retry.onclick();
  assert.equal(calls.shift().action,'settingsCheck');
  window.settingsChanged({state:'available',latest:'4.7'});
  assert(!update.hidden && retry.hidden);
  update.onclick();
  assert.deepEqual(calls.shift(),{action:'settingsDownload'});
  const msg=get('suggestion');
  msg.value='Un suggeriment';msg.oninput();
  assert.equal(calls.length,0);
  get('continue').onclick();
  assert.deepEqual(calls.shift(),{action:'settingsSuggest',message:msg.value});
  get('continue').onclick();
  assert.equal(calls.length,0);
  assert(get('continue').disabled && msg.readOnly);
  window.settingsChanged({notice:'unsent'});
  assert.equal(msg.value,'Un suggeriment');
  assert(!get('continue').disabled && !msg.readOnly);
  get('continue').onclick();
  assert.equal(calls.shift().action,'settingsSuggest');
  get('settings-close').onclick();
  window.settingsChanged({notice:'sent'});
  get('settings-open').onclick();
  assert.equal(calls.shift().action,'settingsCheck');
  assert.equal(msg.value,'');
  assert(get('continue').disabled);
  assert(get('settings-notice').textContent.includes('Gràcies'));
  assert(!source('index.html').includes('Continua a GitHub'));
  msg.value='Segon suggeriment';msg.oninput();
  get('continue').onclick();
  assert.equal(calls.shift().action,'settingsSuggest');
  window.settingsChanged({notice:'limited'});
  assert.equal(msg.value,'Segon suggeriment');
  assert(!msg.readOnly && !get('continue').disabled);
  assert(get('settings-notice').textContent.includes('minut'));
  get('continue').onclick();
  assert.equal(calls.shift().action,'settingsSuggest');
  msg.value='Nou text';
  window.settingsChanged({notice:'sent'});
  assert.equal(msg.value,'Nou text');
  assert(!get('continue').disabled);
  get('settings-close').onclick();
  assert(!get('preferences').open && get('settings-open').focused);
  assert.equal(get('link-url').value,'unfinished');
  get('tab-files').onclick();
  get('settings-open').onclick();
  get('settings-close').onclick();
  assert(!get('files').hidden && get('links').hidden);
  get('tab-links').onclick();
  const xPost = 'https://x.com/fixture/status/123456789';
  get('link-url').value = xPost;
  get('link-url').oninput();
  for (const format of ['mp3', 'mp4']) {
    get('fmt-' + format).onclick();
    get('link-convert').onclick();
    const request = calls.pop();
    assert.equal(request.action, 'prepare');
    assert.equal(request.row, 1);
    assert.equal(request.format, format);
    assert.equal(request.url, xPost);
    const message = 'X/Twitter (' + format.toUpperCase() + '). Resposta HTML';
    window.render({files: {items:[]}, rows:[{}, {message, error:true, format}, {}, {}, {}]});
    assert.equal(get('link-status').textContent, message);
    assert(!get('link-details').hidden);
    assert(get('auth').hidden && get('link-download').hidden);
  }
  window.render({files: {items:[]}, rows:[{}, {ready:true,choice:null,readyFormat:'mp3',message:'MP3 fet'}, {}, {}, {}]});
  assert(get('link-download').hidden && !get('link-convert').hidden);
  assert(!get('link-status').textContent.includes('MP3 fet'));
  window.render({files: {items:[]}, rows:[{}, {busy:true,error:true,choice:null}, {}, {}, {}]});
  assert(get('link-details').hidden);
  assert.equal(get('link-convert').textContent,'Atura');
  console.log(platform,'OK');
}
