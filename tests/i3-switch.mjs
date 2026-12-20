// Test-only TCP listeners. Each accepted connection keeps its selected upstream.
import net from "node:net";
import https from "node:https";
import { once } from "node:events";
import { setTimeout as wait } from "node:timers/promises";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

const loopback = "127.0.0.1";
const hash = bytes => createHash("sha256").update(bytes).digest("hex");
function requireTrue(ok, message) {
  if (!ok) throw Error(message);
}

async function listeners(cfg, servers, sockets) {
  const ports = cfg.old.ports;
  for (const group of ["", "MONINO_"]) {
    for (const protocol of ["HTTP","HTTPS"]) {
      const server = net.createServer(client => {
        const port = cfg.legacy ? ports["OLD_"+group+protocol] : ports[protocol+"_PORT"];
        const upstream = net.connect(port, loopback);
        for (const [a,b] of [[client,upstream],[upstream,client]]) {
          sockets.add(a);
          a.on("error", () => b.destroy());
          a.on("close", () => { sockets.delete(a); b.destroy(); });
          a.pipe(b);
        }
      });
      servers.push(server);
      server.listen(ports["PUBLIC_"+group+protocol], loopback);
      await once(server, "listening");
    }
  }
}

export function get(ctx, name, path, monitor=false) {
  const host = name+".localhost", port = ctx.portFor(name,false);
  const {cfg} = ctx;
  // Individual acceptance requests trust only the selected proxy's CA.
  // In-flight monitor requests may finish on either side of a cutover.
  const ca = monitor ? [cfg.ca, cfg.old.ca, cfg.old.moninoCA] : ctx.trust(name);
  return new Promise((resolve,reject) => {
    const req = https.get({host:loopback, port, servername:host, path, agent:false, ca,
      headers:{Host:host+":"+port, ...(name === "smeta" ? ctx.auth : {})}}, res => {
      const chunks = [];
      res.on("data", c => chunks.push(c));
      res.on("error", reject);
      res.on("end", () => resolve({status:res.statusCode, digest:hash(Buffer.concat(chunks))}));
    });
    req.on("error",reject);
    req.setTimeout(6000, () => req.destroy(Error("timeout")));
  });
}

const targets = [
  ["monino","/",200], ["api.monino","/health",200], ["admin.monino","/healthz",200],
  ["stage","/",200], ["www.stage","/",301], ["cms","/api/pages/public-index",200],
  ["smeta","/api/health",200], ["smeta","/api/integration/bundles",404],
];

async function observe(ctx, state) {
  while (!state.done) {
    const sample = state.samples[state.phase];
    await Promise.all(targets.map(async ([name,path,status],i) => {
      const start = performance.now();
      try {
        if ((await get(ctx,name,path,true)).status !== status) sample.errors++;
      } catch {
        sample.errors++;
      }
      sample.counts[i]++;
      sample.max = Math.max(sample.max, performance.now()-start);
    }));
    await wait(300);
  }
}

export async function checkCards(ctx) {
  const {chromium} = createRequire(new URL("../../4stage/apps/cms/package.json", import.meta.url))("@playwright/test");
  const browser = await chromium.launch(ctx.browserOptions(chromium));
  try {
    const manager = ctx.origin("smeta");
    const page = await browser.newPage({
      ignoreHTTPSErrors:true, serviceWorkers:"block",
      httpCredentials:{origin:manager, username:"manager", password:ctx.cfg.password},
    });
    page.setDefaultTimeout(10000);
    await page.route("**/*", route =>
      new URL(route.request().url()).origin === manager ? route.continue() : route.abort());
    for (const {path,label} of ctx.cfg.cards) {
      await page.goto(manager+path);
      await page.getByText(label,{exact:true}).first().waitFor();
      await page.getByText(/ID комплекта/).first().waitFor();
    }
  } finally {
    await browser.close();
  }
  console.log("OK: previously created Manager cards",ctx.cfg.cards.length);
}

export async function upload(ctx) {
  const {request} = createRequire(new URL("../../4stage/apps/cms/package.json", import.meta.url))("@playwright/test");
  const api = await request.newContext({baseURL:ctx.origin("cms"),ignoreHTTPSErrors:true,timeout:10000});
  try {
    const login = await api.post("/api/users/login", {maxRedirects:0,
      data:{email:"editor@example.com", password:ctx.cfg.editor}});
    requireTrue(login.ok(),"CMS login");
    const buffer = readFileSync(new URL("../../4stage/apps/web/public/logo_new.png", import.meta.url));
    const res = await api.post("/api/media", {maxRedirects:0, multipart:{
      _payload:JSON.stringify({alt:"I3 test"}), file:{name:"switch.png",mimeType:"image/png",buffer}
    }});
    requireTrue(res.ok(),"CMS upload");
    const {doc} = await res.json();
    const url = new URL(doc.url,ctx.origin("cms"));
    return {path:url.pathname+url.search, digest:hash(buffer)};
  } finally {
    await api.dispose();
  }
}

async function snapshot(ctx) {
  const {prefix} = ctx.cfg;
  requireTrue(/^ti3-[a-f0-9]{12}$/.test(prefix),"project");
  const docker = async (...args) => (await promisify(execFile)("docker",args,{timeout:12000})).stdout.trim();
  const containers = [];
  for (const project of ["monino","smeta","stage"]) {
    const ids = await docker("ps","--no-trunc","--filter","label=com.docker.compose.project="+prefix+"-"+project,
                             "--format","{{.ID}}");
    containers.push(...ids.split("\n").filter(Boolean));
  }
  requireTrue(containers.length === 12,"running services");
  const starts = await docker("inspect","--format","{{.Id}} {{.State.StartedAt}} {{.RestartCount}}",...containers.sort());
  const rows = await docker("exec",prefix+"-smeta-postgres-1","psql","-XAt","-U","i2","-d","i2","-c",
    "select md5(row_to_json(t)::text) from website_estimate_requests t order by id");
  return {starts, rows:rows ? rows.split("\n") : []};
}

export async function switchBack(ctx) {
  const {cfg,mark} = ctx;
  const servers = [], sockets = new Set();
  const phases = ["old","new","return"];
  const state = {phase:0, done:false, samples:phases.map(() => ({counts:targets.map(()=>0),errors:0,max:0}))};
  cfg.legacy = true;
  let monitor;
  try {
    await listeners(cfg, servers, sockets);
    const before = await snapshot(ctx);
    requireTrue(!before.rows.length,"expected empty fixture");
    monitor = observe(ctx,state);
    let media, file, saved = [];
    for (const [i,label] of phases.entries()) {
      console.log("Switch phase",label);
      state.phase = i;
      cfg.legacy = i !== 1;
      await ctx.routes();
      await ctx.privateHosts();
      if (i > 0) {
        mark("existing cards "+label);
        await checkCards(ctx);
      }
      mark("file comparison "+label);
      const image = await get(ctx,"api.monino","/file/image/test.png");
      file ??= image.digest;
      requireTrue(image.status === 200 && image.digest === file,"Monino file");
      if (i === 0) {
        mark("CMS upload");
        media = await upload(ctx);
      }
      mark("CMS file "+label);
      const read = await get(ctx,"cms",media.path);
      requireTrue(read.status === 200 && read.digest === media.digest,"CMS file");
      if (i < 2) await ctx.forms(i);
      mark("data and container comparison "+label);
      const after = await snapshot(ctx);
      requireTrue(before.starts === after.starts,"container restarted");
      requireTrue(after.rows.length === Math.min(i+1,2) && saved.every(row=>after.rows.includes(row)),
                  "lead mismatch");
      saved = after.rows;
      console.log("OK:",label,"unchanged containers, both files, preserved leads",saved.length);
      await wait(2500);
    }
    await ctx.limit();
  } finally {
    cfg.legacy = true;
    state.done = true;
    await monitor;
    for (const server of servers) server.close();
    for (const socket of sockets) socket.destroy();
    for (const [i,s] of state.samples.entries()) {
      console.log(phases[i],"probes",s.counts.reduce((a,b)=>a+b,0),"errors",s.errors,
                  "max ms",Math.round(s.max),"min per route",Math.min(...s.counts));
    }
  }
  mark("availability monitor");
  requireTrue(state.samples.every(s=>!s.errors && Math.min(...s.counts)>0),"availability");
}
