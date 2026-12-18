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
  window.settingsChanged({notice:'draft'});
  get('settings-close').onclick();
  assert(!get('preferences').open && get('settings-open').focused);
  assert.equal(get('link-url').value,'unfinished');
  get('tab-files').onclick();
  get('settings-open').onclick();
  get('settings-close').onclick();
  assert(!get('files').hidden && get('links').hidden);
  console.log(platform,'OK');
}
