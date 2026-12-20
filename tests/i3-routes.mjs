// All connections are loopback-only. Never log request bodies, credentials or cookies.
import http from "node:http";
import https from "node:https";
import { createRequire } from "node:module";
import { existsSync, readFileSync } from "node:fs";

const cfg = JSON.parse(readFileSync(0, "utf8"));
const hosts = ["monino", "admin.monino", "api.monino", "stage", "www.stage", "cms", "smeta"];
const isMonino = name => name.endsWith("monino");
const portFor = (name, plain) => cfg.old
  ? cfg.old.ports["PUBLIC_" + (isMonino(name) ? "MONINO_" : "") + (plain ? "HTTP" : "HTTPS")]
  : plain ? cfg.http : cfg.https;
const origin = name => "https://" + name + ".localhost:" + portFor(name, false);
const trust = name => cfg.legacy ? (isMonino(name) ? cfg.old.moninoCA : cfg.old.ca) : cfg.ca;
const auth = {Authorization: "Basic " + Buffer.from("manager:" + cfg.password).toString("base64")};
let step = "setup";

function check(condition) {
  if (!condition) throw Error("check failed");
}

function probe(name, path, {plain=false, headers={}, method="GET"}={}) {
  const host = name+".localhost";
  const port = portFor(name,plain);
  return new Promise((resolve, reject) => {
    const req = (plain ? http : https).request({
      host: "127.0.0.1", port, path, method, servername: host, ca: trust(name), agent: false,
      headers: {Host: host+":"+port, ...headers},
    }, res => {
      res.resume();
      resolve(res);
    });
    req.setTimeout(15000, () => req.destroy(Error("timeout")));
    req.on("error", reject);
    req.end();
  });
}

async function expect(name, path, status, options) {
  step = name + " " + path + " expected " + status;
  const res = await probe(name, path, options);
  step += " got " + res.statusCode;
  check(res.statusCode === status);
  return res.headers;
}

async function privateHosts() {
  for (const name of ["directus","pgadmin.monino","postgres","minio","storage"]) {
    await expect(name, "/", 404, {plain:true});
    step = name+" HTTPS";
    let denied = false;
    try {
      const result = await probe(name,"/");
      step += " HTTP "+result.statusCode;
      denied = [404,421].includes(result.statusCode);
    } catch (error) {
      // Node wraps TLS alerts from peers without a matching certificate in EPROTO.
      step += " "+error.code;
      denied = ["EPROTO","ERR_SSL_TLSV1_ALERT_INTERNAL_ERROR","ERR_SSL_TLSV1_UNRECOGNIZED_NAME"]
        .includes(error.code) && /alert (internal error|unrecognized name|number (80|112))/i.test(error.message);
    }
    check(denied);
    console.log("OK: private",step);
  }
  if (!cfg.legacy) await expect("stage","/",421,{headers:{Host:"smeta.localhost:"+portFor("smeta",false)}});
}

async function routes() {
  for (const name of hosts) {
    const path = "/check?q=1";
    const headers = await expect(name, path, 308, {plain:true});
    check(headers.location === origin(name)+path);
  }
  const www = await expect("www.stage", "/?a=1", 301);
  check(www.location === origin("stage")+"/?a=1");
  for (const [name, path] of [
    ["monino","/"], ["admin.monino","/"], ["api.monino","/health"],
    ["stage","/"], ["cms","/api/pages/public-index"], ["smeta","/leads"],
  ]) {
    const h = await expect(name, path, 200, name === "smeta" ? {headers:auth} : {});
    step = name+" response headers";
    if (cfg.legacy && isMonino(name)) continue;
    check(!h.server && h["x-content-type-options"] === "nosniff" &&
          h["x-frame-options"] === "SAMEORIGIN" && h["referrer-policy"] === "strict-origin-when-cross-origin");
  }
  await expect("admin.monino","/healthz",200);
  await expect("api.monino","/auth/profile",401);
  await expect("api.monino","/auth/reg",404,{method:"POST"});
  await expect("api.monino","/category",200);
  await expect("api.monino","/file/image/test.png",200);
  await expect("monino","/drills",200);
  await expect("monino","/drills/drill",200);
  const challenge = await expect("smeta","/leads",401);
  check(/^Basic /i.test(challenge["www-authenticate"]));
  await expect("smeta","/leads",401,{headers:{Authorization:"Basic "+Buffer.from("manager:invalid").toString("base64")}});
  for (const path of ["/api/integration","/api/integration/bundles?limit=1"]) {
    await expect("smeta",path,404);
    await expect("smeta",path,404,{headers:auth});
  }
  await expect("smeta","/api/integration/page-leads",404,{method:"POST",headers:auth});
  console.log("OK: TLS, HTTP and www redirects, headers, Monino, CMS, Manager, blocked routes");
}

function browserOptions(chromium) {
  return {
    executablePath: existsSync(chromium.executablePath()) ? chromium.executablePath() :
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args:["--no-proxy-server", "--disable-background-networking",
          "--host-resolver-rules=MAP *.localhost 127.0.0.1, MAP * ~NOTFOUND"],
  };
}

async function forms(only) {
  step = "Chromium launch";
  const {chromium} = createRequire(new URL("../../4stage/apps/cms/package.json", import.meta.url))("@playwright/test");
  const browser = await chromium.launch(browserOptions(chromium));
  try {
    for (const [index, width] of [1280, 390].entries()) {
      if (only !== undefined && index !== only) continue;
      // TLS trust and names were checked by the Node probes. This temporary browser
      // context accepts the ephemeral CA only on the allowlisted local origins.
      step = "page "+width;
      const context = await browser.newContext({ignoreHTTPSErrors:true, serviceWorkers:"block",
        viewport:{width,height:900},httpCredentials:{origin:origin("smeta"),username:"manager",password:cfg.password}});
      await context.route("**/*", route => {
        const allowed = ["stage","cms","smeta"].map(origin);
        return allowed.includes(new URL(route.request().url()).origin) ? route.continue() : route.abort();
      });
      const page = await context.newPage();
      page.setDefaultTimeout(12000);
      await page.goto(origin("stage")+"/", {waitUntil:"networkidle"});
      step = "form "+width;
      const form = page.locator("form").nth(index);
      const label = "I3 test "+width;
      await form.locator("input").first().fill(label);
      await form.locator("[type=tel]").fill("+79991234567");
      if (index) await form.locator("textarea").first().fill("Проверка I3");
      await form.locator("[type=checkbox]").evaluate(el => el.click());
      const [res] = await Promise.all([
        page.waitForResponse(r => r.url() === origin("stage")+"/api/lead"),
        form.locator("[type=submit]").click(),
      ]);
      step = "submission "+width+" status "+res.status();
      check(res.status() === 200);
      const body = res.request().postDataJSON();
      const session = (await context.cookies()).find(c => c.name === "lead-session");
      check(session?.httpOnly && session.secure && session.sameSite === "Lax");
      const results = await page.evaluate(async input => {
        const post = async body => (await fetch("/api/lead", {method:"POST",
          headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).status;
        return [await post(input), await post({...input,name:"Changed"}),
                await post({...input,requestId:crypto.randomUUID()})];
      }, body);
      step = "repeat "+width+" status "+results.join("/");
      check(results.join("/") === "200/409/429");
      step = "manager card "+width;
      await page.goto(origin("smeta")+"/leads/"+body.requestId);
      await page.getByText(label,{exact:true}).first().waitFor();
      await page.getByText(/ID комплекта/).first().waitFor();
      if (cfg.cards) cfg.cards.push({path:"/leads/"+body.requestId, label});
      await context.close();
      console.log("OK: form, session, replay, conflict, cooldown, bundle", width);
    }
  } finally {
    await browser.close();
  }
}

async function limit() {
  step = "shared client IP limit";
  for (let i=1; i<=16; i++) {
    const address = "192.0.2."+i;
    const res = await probe("stage","/api/lead-session",{method:"POST",
      headers:{"X-Real-IP":address,"X-Forwarded-For":address}});
    if (res.statusCode === 429) {
      check(res.headers["retry-after"] === "20");
      console.log("OK: shared Nginx IP limit despite changing client headers");
      return;
    }
    check(res.statusCode === 204);
  }
  throw Error("missing limit");
}

async function joint() {
  if (!cfg.joint) return;
  const {get, upload, checkCards} = await import("./i3-switch.mjs");
  const ctx = {cfg, origin, portFor, trust};
  step = "Payload login and upload";
  const media = cfg.media ?? await upload(ctx);
  if (cfg.recheck) {
    step = "saved Manager cards";
    check(cfg.cards.length === 2);
    await checkCards({...ctx, browserOptions});
  }
  cfg.media = media;
  step = "MinIO and Monino file hashes";
  for (const [host, path, expected] of [
    ["cms", media.path, media.digest], ["api.monino", "/file/image/test.png", cfg.imageHash],
  ]) {
    const file = await get(ctx, host, path);
    check(file.status === 200 && file.digest === expected);
  }
  console.log("OK: both file hashes");
  const {request} = createRequire(new URL("../../4stage/apps/cms/package.json", import.meta.url))("@playwright/test");
  const api = await request.newContext({baseURL:origin("api.monino"), ignoreHTTPSErrors:true, timeout:10000});
  try {
    const options = {maxRedirects:0};
    step = "Monino login";
    const login = await api.post("/auth/login", {...options, data:{name:"fixture", password:"local-fixture"}});
    step += " HTTP "+login.status();
    check(login.ok());
    step = "Monino profile";
    const profile = await api.get("/auth/profile", options);
    check(profile.ok() && (await profile.json()).role === "admin");
    step = "Monino logout";
    check((await api.post("/auth/logout", options)).status() === 204);
    check((await api.get("/auth/profile", options)).status() === 401);
    step = "Monino product content";
    const card = await api.get(origin("monino")+"/drills/drill", options);
    check(card.ok() && (await card.text()).includes("Drill"));
    console.log("OK: Monino admin session, logout and product content");
  } finally {
    await api.dispose();
  }
}

async function drill() {
  step = "switch rehearsal";
  cfg.cards = [];
  const {switchBack} = await import("./i3-switch.mjs");
  await switchBack({cfg, auth, browserOptions, routes, forms, limit, privateHosts, portFor, trust, origin,
                    mark: value => { step = value; }});
}

for (const test of (cfg.old ? [drill] : cfg.preflight ? [privateHosts] : cfg.recheck ? [routes, joint] : [privateHosts, routes, joint, forms, limit])) {
  try {
    await test();
  } catch (err) {
    console.error("Failed:", step, err.name, err.code ?? "");
    process.exitCode = 1;
  }
}

// Parent keeps the synthetic references in memory for later read-only comparisons.
if (cfg.capture && !process.exitCode) {
  console.log(JSON.stringify({cards:cfg.cards, media:cfg.media}));
}
