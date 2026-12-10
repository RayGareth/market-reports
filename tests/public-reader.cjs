// End-to-end checks use only public study files; no credentials or private fixtures.
const {chromium}=require(process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES ? process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES+'/playwright' : 'playwright');
const fs=require('fs'), http=require('http'), path=require('path'), assert=require('assert/strict');
const {execFileSync}=require('node:child_process');
const root=path.resolve(__dirname,'..');
const quizPreview='/reports/daily/quiz-preview.html';
const quizHtml=execFileSync('python3',['-c',`
import json
from pathlib import Path
from scripts.build_public_reports import generate
with Path("content/daily/2026-12-09-r001.json").open(encoding="utf-8") as file:
    print(generate(json.load(file)))
`],{cwd:root});
const server=http.createServer((req,res)=>{
  if(req.url===quizPreview){res.setHeader('Content-Type','text/html');res.end(quizHtml);return;}
  let file=path.join(root,decodeURIComponent(req.url.split('?')[0]));
  if(file.endsWith('/'))file+='index.html';
  try {res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.json')?'application/json':file.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(file));}
  catch{res.statusCode=404;res.end('Not found');}
});
async function checkLegacyQuiz(page){
  const answer=await page.locator('#market-quiz').getAttribute('data-answer');
  await page.locator(`input[value="${answer}"]`).check();await page.getByRole('button',{name:'정답 확인'}).click();
  assert.match(await page.locator('#quiz-feedback').innerText(),/정답이야/);
  await page.getByRole('button',{name:'다시 풀기'}).click();assert(await page.locator('#quiz-feedback').isHidden());
  const wrong=String((Number(answer)+1)%3);await page.locator(`input[value="${wrong}"]`).check();await page.getByRole('button',{name:'정답 확인'}).click();
  assert.match(await page.locator('#quiz-feedback').innerText(),/정답은/);
}
async function checkNewsQuizzes(page, touch){
  const forms=page.locator('[data-interactive-quiz]');
  assert.equal(await forms.count(),2);
  const [first, second]=await forms.all();
  const submit=form=>form.getByRole('button',{name:'정답 및 해설 확인'});
  const feedback=form=>form.getByRole('status');
  const select=label=>touch?label.tap():label.click();
  const answer=async form=>Number(await form.getAttribute('data-answer'));

  assert(await submit(first).isDisabled());
  assert(await submit(second).isDisabled());
  const wrong=first.locator('label').nth((await answer(first))===0?1:0);
  const unselectedColor=await wrong.evaluate(label=>getComputedStyle(label).backgroundColor);
  await select(wrong);
  await page.waitForFunction(color=>
    getComputedStyle(document.querySelector('[data-interactive-quiz] label:has(:checked)')).backgroundColor!==color,
  unselectedColor);
  assert(await submit(first).isEnabled());
  assert(await submit(second).isDisabled());
  await submit(first).click();
  assert.match(await feedback(first).innerText(),/오답이에요.*정답/s);
  await select(second.locator('label').nth(await answer(second)));
  await submit(second).click();
  assert.match(await feedback(second).innerText(),/정답이에요/);
  assert(await feedback(first).isVisible());
  await select(first.locator('label').nth(await answer(first)));
  assert.equal(await first.locator('input:checked').count(),1);
  assert(await feedback(first).isHidden());
  await submit(first).click();
  assert.match(await feedback(first).innerText(),/정답이에요/);
  await first.getByRole('button',{name:'다시 풀기'}).click();
  assert.equal(await first.locator('input:checked').count(),0);
  assert(await submit(first).isDisabled());
  assert(await feedback(first).isHidden());
  assert(await feedback(second).isVisible());
  assert((await wrong.boundingBox()).height>=44);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
}
(async()=>{
 await new Promise(r=>server.listen(8765,'127.0.0.1',r));
 const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH||undefined,args:['--no-sandbox','--disable-dev-shm-usage','--disable-gpu']});
 const entries=JSON.parse(fs.readFileSync(path.join(root,'reports/index.json')));
 const results=[];
 for(const width of [320,360,390,768,1280]){
  const context=await browser.newContext({viewport:{width,height:844},isMobile:width<600,hasTouch:width<600});
  const page=await context.newPage();const errors=[],missing=[],privateRequests=[];
  page.on('pageerror',e=>errors.push(e.message));page.on('response',r=>{if(r.status()===404)missing.push(r.url())});
  page.on('request',r=>{if(/api.github.com|market-reports-private/.test(r.url()))privateRequests.push(r.url())});
  await page.route('https://fonts.googleapis.com/**',r=>r.abort());
  await page.goto('http://127.0.0.1:8765/');
  await page.waitForFunction(()=>document.querySelector('.quick-access-action').getAttribute('href').startsWith('reports/daily/'));
  assert.equal(await page.locator('#market-metrics .metric').count(),4);
  assert.equal(await page.locator('input[type=password]').count(),0);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'dashboard overflow '+width);
  await page.locator('.quick-access-action').click();
  assert(page.url().endsWith(entries[0].url));
  assert.equal(await page.locator('.report-article > section').count(),4);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'detail overflow '+width);
  const quiz=page.locator('.report-article > section').last();
  if(await quiz.locator('#market-quiz').count()){
   await checkLegacyQuiz(page);
  }else if(await quiz.locator('[data-interactive-quiz]').count()){
   assert(await quiz.getByRole('button',{name:'정답 및 해설 확인'}).first().isDisabled());
  }else{
   const solutions=quiz.getByText('정답과 해설 보기',{exact:true});
   if(await solutions.count()){
    assert((await solutions.count())<=2);
    await solutions.first().click();
    assert(await quiz.locator('details[open]').first().isVisible());
   }else{
    assert.match(await quiz.innerText(),/확인 대기/);
   }
  }
  if(process.env.MARKET_SCREENSHOT_DIR){fs.mkdirSync(process.env.MARKET_SCREENSHOT_DIR,{recursive:true});await page.evaluate(()=>scrollTo(0,0));await page.screenshot({path:path.join(process.env.MARKET_SCREENSHOT_DIR,`public-detail-${width}.png`),fullPage:true});}
  await page.getByRole('link',{name:'← 아카이브로 돌아가기'}).click();
  await page.locator('.report-row').first().waitFor();assert.equal(await page.locator('.report-row').count(),entries.length);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'archive overflow '+width);
  await page.locator('#search').fill(entries[1].date);assert.equal(await page.locator('.report-row').count(),1);
  await page.locator('.report-row').click();assert(page.url().endsWith(entries[1].url));
  await page.goBack();await page.locator('.report-row').first().waitFor();await page.locator('#search').fill('no-matching-note');assert(await page.locator('#no-results').isVisible());
  await page.locator('#search').fill('');
  const [year, month]=entries[0].date.split('-');
  await page.locator('#year').selectOption(year);await page.locator('#month').selectOption(month);
  assert.equal(await page.locator('.report-row').count(),entries.filter(entry=>entry.date.startsWith(year+'-'+month)).length);
  const emptyMonth=Array.from({length:12},(_,i)=>String(i+1).padStart(2,'0')).find(m=>!entries.some(entry=>entry.date.startsWith(year+'-'+m)));
  if(emptyMonth){await page.locator('#month').selectOption(emptyMonth);assert.equal(await page.locator('.report-row').count(),0);assert(await page.locator('#no-results').isVisible());}
  if(width===390||width===1280){
   await page.goto('http://127.0.0.1:8765'+quizPreview);
   await checkNewsQuizzes(page,width===390);
  }
  assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
  assert.deepEqual(errors,[]);assert.deepEqual(missing,[]);assert.deepEqual(privateRequests,[]);
  results.push({width,rows:entries.length,sections:4,quiz:true,search:true,noOverflow:true,credentials:false});await context.close();
 }
 // All dates resolve, contain only four sections, and have working relative assets.
 const page=await browser.newPage();
 for(const entry of entries){const r=await page.goto('http://127.0.0.1:8765/reports/'+entry.url);assert.equal(r.status(),200);assert.equal(await page.locator('.report-article > section').count(),4);}
 const legacy=entries.find(entry=>fs.readFileSync(path.join(root,'reports',entry.url),'utf8').includes('id="market-quiz"'));
 if(legacy){
  await page.goto('http://127.0.0.1:8765/reports/'+legacy.url);
  await checkLegacyQuiz(page);
 }
 const nojs=await browser.newContext({javaScriptEnabled:false});const fallback=await nojs.newPage();await fallback.goto('http://127.0.0.1:8765/');await fallback.locator('.quick-access-action').click();assert(fallback.url().endsWith('/reports/latest.html'));assert.equal(await fallback.locator('.report-article > section').count(),4);await fallback.getByRole('link',{name:'← 아카이브로 돌아가기'}).click();assert(fallback.url().endsWith('/reports/'));
 await nojs.close();await browser.close();server.close();console.log(JSON.stringify(results));
})().catch(e=>{console.error(e);server.close();process.exit(1)});
