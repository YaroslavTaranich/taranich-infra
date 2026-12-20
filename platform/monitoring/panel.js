"use strict";
const el = id => document.getElementById(id);
const states = {ok:"В норме", failed:"Сбой", unknown:"Нет данных", stale:"Устарело"};
const guidance = {
  integration:"Сайты доступны, но 4stage не может прочитать комплекты. Проверьте сеть интеграции и доступ Manager.",
  collector:"Сайты отвечают, но основной опрос устарел. Проверьте процесс сборщика и запись в SQLite.",
  unreachable:"Все три входа недоступны, свежих данных сборщика нет. Проверьте связь, общий вход и состояние VPS через независимый канал.",
  edge:"Три входа недоступны, основной опрос ещё свежий. Проверьте Caddy и сеть наблюдателя.",
  partial:"Часть входов не подтверждена. Проверьте отдельные маршруты и сертификаты.",
  inconclusive:"Опрос устарел, доступность подтверждена не для всех сайтов. Проверьте сборщик и маршруты.",
  no_observer:"Нет свежего ответа наблюдателя. Проверьте его процесс и доступ к истории.",
  no_baseline:"Основной опрос ещё не получен. Проверьте запуск сборщика."
};
const labels = {
  "edge.smeta":"Наблюдатель · Вход Make Smeta", "edge.monino":"Наблюдатель · Monino Tools",
  "collector.heartbeat":"Свежесть основного опроса",
  "edge.https":"Наблюдатель · HTTPS 4stage", "integration.bundles":"Интеграция · Чтение комплектов",
  "backup.fresh":"Резервные копии", "delivery.leads":"Доставка · Предложения",
  "delivery.page-leads":"Доставка · Формы страниц", "docker.engine":"Docker Engine",
  "disk.free":"Свободный диск", "memory.available":"Доступная память", "disk.inodes":"Свободные inode"
};
const label = k => labels[k] || k.replace(/^https\./,"HTTPS · ").replace(/^tls\./,"TLS · ").replace(/^docker\./,"Docker · ");
const stamp = t => t ? t.slice(0,19).replace("T"," ") : "нет данных";
const make = (tag, text, cls="") => {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  return node;
};
const pill = (state, text=states[state]) => make("span", text, "pill "+(state==="stale" ? "unknown" : state));
let filter = "all", latest, pending = false;
function chart(data) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox","0 0 220 32");
  svg.setAttribute("preserveAspectRatio","none");
  const valid = data.filter(Number.isFinite);
  const min = Math.min(...valid), delta = Math.max(...valid)-min;
  let path = "";
  data.forEach((v,i) => {
    if (!Number.isFinite(v)) return;
    const x = 220*i/Math.max(1,data.length-1), y = delta ? 28-24*(v-min)/delta : 16;
    path += (Number.isFinite(data[i-1]) ? " L" : " M")+x+" "+y+" h0.2";
  });
  const line = document.createElementNS(ns,"path");
  for (const [k,v] of Object.entries({d:path,stroke:"currentColor","stroke-width":2.2,"stroke-linecap":"round",fill:"none"})) line.setAttribute(k,v);
  svg.append(line);
  return svg;
}
function render(data) {
  document.querySelector(".env").textContent = data.profile === "demo" ? "Демонстрационные данные" : "Локальный стенд";
  const entries = Object.entries(data.sources);
  const rows = entries.flatMap(([,s]) => Object.entries(s.signals).map(([k,v])=>[k,s.stale?"stale":v]));
  const stale = entries.some(([,s])=>s.stale);
  const bad = rows.filter(([,v])=>v!=="ok").length;
  const state = rows.some(([,v])=>v==="failed") ? "failed" : stale || bad ? "unknown" : "ok";
  el("overall").className = state;
  el("overall").textContent = state==="ok" ? "Все проверки в норме" : stale ? "Данные неполные" : "Требуют внимания · "+bad;
  const message = guidance[data.diagnosis];
  el("warning").hidden = !stale && !message;
  el("warning").textContent = message || "Нет свежего опроса одного из источников. Последние известные значения могут быть устаревшими.";
  el("sources").replaceChildren();
  for (const [key,source] of entries) {
    const node = make("article",""), bar = make("div","","bar");
    const group = Object.values(source.signals);
    const status = source.stale ? "stale" : group.includes("failed") ? "failed" : group.includes("unknown") ? "unknown" : "ok";
    bar.append(make("b",key==="host"?"Основной опрос":"HTTPS-наблюдатель"), pill(status));
    node.append(bar,make("small","Последний опрос · "+stamp(source.at)),make("small","Последний успех · "+stamp(source.last_ok)));
    el("sources").append(node);
  }
  el("metrics").replaceChildren();
  for(const [k,title,unit] of [["disk.free","Свободный диск","ГиБ"],["memory.available","Доступная память","ГиБ"],["disk.inodes","Свободные inode","%"],["errors","Ошибки доставки · 15 мин",""]]) {
    const read = v => k==="errors" ? v["delivery.leads"]+v["delivery.page-leads"] : v[k];
    const n = read(data.sources.host.metrics), node = make("article","");
    node.append(make("small",title),make("div",Number.isFinite(n)?n.toLocaleString("ru",{maximumFractionDigits:2})+" "+unit:"—","value"),chart(data.trend.map(t=>read(t.values))));
    el("metrics").append(node);
  }
  el("count").textContent = rows.length;
  el("signals").replaceChildren();
  for(const [k,v] of rows.sort((a,b)=>Number(a[1]==="ok")-Number(b[1]==="ok"))) {
    if (filter!=="all" && (filter==="ok")!==(v==="ok")) continue;
    const row = make("div","","row");
    row.append(make("span",label(k)),pill(v));
    el("signals").append(row);
  }
  if (!el("signals").childElementCount) el("signals").append(make("p","Нет сигналов для этого фильтра","empty"));
  document.querySelectorAll("nav button").forEach(btn=>btn.setAttribute("aria-pressed",String(btn.dataset.filter===filter)));
  el("events").replaceChildren();
  for(const event of data.events) {
    const node = make("div","","event");
    node.append(make("div",label(event.signal)),pill(event.current,event.current==="ok"?"Восстановлено":states[event.current]),make("small",stamp(event.utc)));
    el("events").append(node);
  }
  if(!data.events.length) el("events").append(make("p","Изменений состояния пока нет","empty"));
}
async function refresh() {
  if (pending) return;
  pending = true;
  try {
    const res = await fetch("/status.json",{cache:"no-store",signal:AbortSignal.timeout(7000)});
    if (!res.ok) throw Error();
    latest = await res.json();
    render(latest);
  } catch {
    latest = null;
    el("overall").textContent = "Нет связи";
    el("overall").className = "unknown";
    el("warning").hidden = false;
    el("warning").textContent = "Не удалось обновить данные. Проверьте соединение и доступ.";
    for(const id of ["sources","metrics","signals","events","count"]) el(id).replaceChildren();
  } finally {pending=false;}
}
document.querySelectorAll("nav button").forEach(btn=>btn.onclick=()=>{filter=btn.dataset.filter;if(latest) render(latest);});
el("reload").onclick = refresh;
refresh();
setInterval(refresh,15000);
