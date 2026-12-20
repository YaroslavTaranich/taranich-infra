import {createRequire} from "node:module";
import {existsSync, readFileSync} from "node:fs";
import assert from "node:assert/strict";

const {chromium} = createRequire(new URL("../../4stage/apps/cms/package.json", import.meta.url))("@playwright/test");
const {port,password} = JSON.parse(readFileSync(0,"utf8"));
const origin = "http://127.0.0.1:"+port;
const browser = await chromium.launch({
  executablePath: existsSync(chromium.executablePath()) ? chromium.executablePath() :
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  args:["--disable-background-networking","--no-proxy-server",
  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
try {
  for(const width of [1280,390]) {
    const context = await browser.newContext({viewport:{width,height:860},
      httpCredentials:{username:"operator",password,origin}});
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror",()=>errors.push("js"));
    await page.route("**/*",route=>new URL(route.request().url()).origin===origin ? route.continue() : route.abort());
    await page.goto(origin);
    await page.locator("#signals .row").first().waitFor({timeout:5000});
    assert.equal(await page.locator("#signals .row").count(),39);
    assert.match(await page.locator("#warning").innerText(), /комплекты/);
    assert.equal(await page.locator(".event").count(),3);
    assert.equal(await page.locator("#metrics svg").count(),4);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if (process.env.I6_PREVIEW === "1") {
      await page.screenshot({path:".local/i6/preview-"+width+".png"});
    }
    await page.getByText("Требуют внимания",{exact:true}).click();
    assert.equal(await page.locator("#signals .row").count(),1);
    await page.getByText("Все",{exact:true}).click();
    const data=await (await context.request.get(origin+"/status.json")).json();
    data.sources.host.stale=true;
    data.diagnosis="collector";
    await page.route("**/status.json",route=>route.fulfill({json:data}));
    await page.getByText("Обновить",{exact:true}).click();
    await page.getByText(/Сайты отвечают/).waitFor({timeout:3000});
    data.diagnosis="unreachable";
    for(const key of Object.keys(data.sources.observer.signals)) data.sources.observer.signals[key]="failed";
    await page.getByText("Обновить",{exact:true}).click();
    await page.getByText(/Все три входа недоступны/).waitFor({timeout:3000});
    assert.equal(await page.locator("#overall").innerText(),"Данные неполные");
    assert.deepEqual(errors,[]);
    await context.close();
    console.log(width,"OK: layout, filters, events and stale source");
  }
} finally {await browser.close();}
