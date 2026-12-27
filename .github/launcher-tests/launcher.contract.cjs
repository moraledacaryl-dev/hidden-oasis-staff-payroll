'use strict';
const { chromium } = require('playwright');
const AxeBuilder = require('@axe-core/playwright').default;
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const crypto = require('node:crypto');
const http = require('node:http');
const { once } = require('node:events');

const file = path.resolve(__dirname, '../release-assets/hiddenoasis-launcher/index.html');
const artifact = process.env.LAUNCHER_ARTIFACT_DIR || path.resolve(__dirname, '../../launcher-test-results');
const appUrls = [
  'https://operations.hiddenoasis.app',
  'https://pos.hiddenoasis.app',
  'https://inventory.hiddenoasis.app',
  'https://accounting.hiddenoasis.app',
  'https://staff.hiddenoasis.app',
];
const labels = ['Operations','POS','Inventory','Accounting','Staff'];

test('public launcher is static and contains only the five verified direct app URLs', async () => {
  const html=fs.readFileSync(file,'utf8');
  assert(!/<(?:script|form|input|iframe|object|embed)\b/i.test(html));
  assert(!/\son[a-z]+\s*=/i.test(html));
  assert(!/password=|token=|logincode=|api[_-]?key=/i.test(html));
  assert(html.includes("default-src 'none'"));
  console.log('LAUNCHER_CANDIDATE_SHA256='+crypto.createHash('sha256').update(html).digest('hex'));
  const server=http.createServer((req,res)=>{
    if(req.url!=='/'){res.writeHead(404);res.end();return;}
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});res.end(html);
  });
  server.listen(0,'127.0.0.1');await once(server,'listening');
  const origin='http://127.0.0.1:'+server.address().port;
  const browser=await chromium.launch({headless:true});
  try {
    fs.mkdirSync(artifact,{recursive:true});
    const cases=[[1920,1080],[1536,864],[1024,768],[768,1024],[390,844],[320,640]];
    for (const [width,height] of cases) {
      const context=await browser.newContext({viewport:{width,height},deviceScaleFactor:1});
      const page=await context.newPage();
      const requests=[];
      page.on('request',request=>requests.push(request.url()));
      await page.goto(origin+'/');
      const nav=page.getByRole('navigation',{name:'Open a work app'});
      const links=await nav.getByRole('link').all();
      assert.equal(links.length,5);
      const sizes=await page.evaluate(()=>({width:document.documentElement.scrollWidth,height:document.documentElement.scrollHeight}));
      assert(sizes.width<=width,'Horizontal overflow at '+width);
      if(width>=1024&&height>=768) assert(sizes.height<=height,'Desktop launcher requires scrolling at '+width+'×'+height);
      const boxes=[];
      for(let i=0;i<links.length;i++){
        const link=links[i];
        assert.equal(await link.getAttribute('href'),appUrls[i]);
        assert.equal(await link.getAttribute('target'),'_blank');
        assert.equal(await link.getAttribute('rel'),'noopener noreferrer');
        assert((await link.innerText()).startsWith(labels[i]));
        const box=await link.boundingBox();
        assert(box&&box.width>=44&&box.height>=44);
        assert(box.x>=0&&box.x+box.width<=width+1);
        boxes.push(box);
      }
      for(let i=0;i<boxes.length;i++)for(let j=i+1;j<boxes.length;j++){
        const a=boxes[i],b=boxes[j];
        const overlap=Math.min(a.x+a.width,b.x+b.width)-Math.max(a.x,b.x)>0.5&&Math.min(a.y+a.height,b.y+b.height)-Math.max(a.y,b.y)>0.5;
        assert(!overlap,'Launcher cards overlap at '+width);
      }
      assert(requests.every(url=>url.startsWith(origin+'/')),'Launcher silently contacted an external service');
      for(let i=0;i<links.length;i++){
        await page.keyboard.press('Tab');
        assert.equal(await page.evaluate(()=>document.activeElement.getAttribute('href')),appUrls[i]);
        assert.equal(await page.evaluate(()=>getComputedStyle(document.activeElement).outlineStyle),'solid');
      }
      // axe checks real markup, names, roles, contrast and focusable controls.
      const axeResult=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21a','wcag21aa']).analyze();
      assert.deepEqual(axeResult.violations.map(v=>({id:v.id,impact:v.impact,targets:v.nodes.map(n=>n.target)})),[]);
      await page.evaluate(()=>document.activeElement?.blur());
      await page.screenshot({path:path.join(artifact,`launcher-${width}x${height}.png`),fullPage:width<541});
      await context.close();
    }
  } finally {await browser.close();server.close();await once(server,'close');}
});
