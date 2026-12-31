/* Offline regression of the shipped single-field UI. Synthetic paste events only. */
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {pathToFileURL} = require('node:url');
const {join} = require('node:path');
const routes = require('../macos/ui/platforms.js');

(async () => {
  const x = 'https://x.com/clip/statuses/1234';
  const ig = 'https://m.instagram.com/reel/Ab_c-d/';
  const yt = 'https://www.youtube.com/embed/BaW_jenozKc?t=4';
  const tt = 'https://vm.tiktok.com/ZGe-test/';
  const examples = [
    ['Ho he trobat a X\n'+x+' 🎧', x, 'X'],
    ['Mira això ('+ig+')', ig, 'Instagram'],
    ['Vídeo del dia «'+yt+'»', yt, 'YouTube'],
    ['Comparteix '+tt+' a TikTok', tt, 'TikTok'],
  ];
  if (routes.radio) examples.push(['Reportatge\nhttps://www.3cat.cat/3cat/prova/video/1234/',
    'https://www.3cat.cat/3cat/prova/video/1234/', '3Cat']);
  for (const [text, url] of examples) assert.equal(routes.pastedText(text), url);
  for (const wrong of [x, x+' '+ig, 'http://x.com/clip/status/1234',
    'https://example.invalid/?url='+ig, 'Mira https://x.com.invalid/clip/statuses/1234',
    'prefix'+x, 'Mira https://user@x.com/clip/statuses/1234']) assert.equal(routes.pastedText(wrong), null);
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    for (const target of ['Mac', 'Windows']) {
      const bad = [];
      const page = await browser.newPage({offline:true,viewport:{width:760,height:680}});
      page.setDefaultTimeout(4500);
      page.on('pageerror', e => bad.push(e.message));
      page.on('request', req => { if (/^https?:/.test(req.url())) bad.push('Unexpected request'); });
      await page.addInitScript(target => {
        window.calls = [];
        const post = raw => window.calls.push(JSON.parse(raw));
        if (target === 'Mac') window.webkit = {messageHandlers:{app:{postMessage:post}}};
        else window.pywebview = {api:{dispatch:post}};
      },target);
      await page.goto(pathToFileURL(join(__dirname,'../macos/ui/index.html')).href);
      await page.evaluate(() => window.render({rows:LinkPlatforms.platforms.map(()=>({})), files:{items:[]}}));
      const paste = async (text,all=true) => page.locator('#link-url').evaluate((input,[text,all]) => {
        input.focus();
        input.setSelectionRange(0, all ? input.value.length : 1);
        const clipboardData = new DataTransfer();
        clipboardData.setData('text/plain',text);
        return !input.dispatchEvent(new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true}));
      },[text,all]);
      for (const [text,url,name] of examples) {
        assert.equal(await paste(text),true);
        assert.equal(await page.inputValue('#link-url'),url);
        assert.equal(await page.textContent('#platform-name'),name);
        await page.locator('#platform-logo').evaluate(img => img.decode());
        assert.equal(await page.isVisible('#platform-badge'),true);
        assert.equal(await page.isDisabled('#link-convert'),false);
      }
      assert.equal(await paste('Només canvia una part '+ig,false),false);
      await page.evaluate(()=>window.calls=[]);
      assert.equal(await paste(yt+'\r\n'+x),true);
      assert.equal(await page.isVisible('#platform-badge'),false);
      assert.equal(await page.isDisabled('#link-convert'),true);
      assert.equal(await page.textContent('#link-hint'),'Enganxa un sol enllaç.');
      assert.equal(await paste('Peça compartida '+yt),true);
      await page.waitForTimeout(155);
      const probes=()=>page.evaluate(()=>window.calls.filter(c=>c.action==='probe').map(c=>c.url));
      assert.deepEqual(await probes(),[]);
      await page.locator('#link-convert').click();
      const last=await page.evaluate(()=>window.calls.filter(c=>c.action==='prepare').at(-1));
      assert.equal(last.url,yt);
      assert.equal(last.format,'mp3');
      assert.deepEqual(await probes(),[]);
      await page.locator('#fmt-mp4').click();
      await page.waitForFunction(()=>window.calls.some(c=>c.action==='probe'));
      assert.deepEqual(await probes(),[yt]);
      await page.evaluate(url=>window.render({
        rows:LinkPlatforms.platforms.map(()=>({})), files:{items:[]},
        probe:{url,notice:'YouTube demana una verificació humana.'}
      }),yt);
      assert.equal(await page.textContent('#link-status'),'YouTube demana una verificació humana.');
      await page.locator('#fmt-mp3').click();
      await page.locator('#fmt-mp4').click();
      await page.waitForTimeout(155);
      assert.deepEqual(await probes(),[yt]);
      await page.locator('#link-convert').click();
      const retry=await page.evaluate(()=>window.calls.filter(c=>c.action==='prepare').at(-1));
      assert.equal(retry.retryProbe,true);
      assert.equal(retry.format,'mp4');
      assert.equal(retry.url,yt);
      await page.locator('#link-url').fill('https://open.spotify.com/track/0123456789012345678901');
      assert.equal(await page.textContent('#platform-name'),'Spotify');
      assert.equal(await page.isVisible('#link-hint'),false);
      assert.equal(await page.isDisabled('#fmt-mp4'),true);
      assert.doesNotMatch(await page.locator('body').innerText(),/YouTube| \u00b7 /);
      assert.equal(await page.isEnabled('#link-convert'),true);
      await page.locator('#link-convert').click();
      const spotify=await page.evaluate(()=>window.calls.filter(c=>c.action==='prepare').at(-1));
      assert.equal(spotify.row,3);
      assert.equal(spotify.format,'mp3');
      assert.deepEqual(await probes(),[yt]);
      assert.deepEqual(bad,[]);
      console.log('[paste]',target,examples.length,'titles removed and logos decoded, exact URL sent, multiple links blocked, no audio probe, manual retry and Spotify label OK');
      await page.close();
    }
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
