"use strict";
/* Approve from your phone. This page talks to Rehearse on a paired computer, through a relay that can't read a word of it, and shows the same
   review page as that computer does. Only data comes from the computer, and it is shown in a frame that can reach nothing else. */
const RELAY = "wss://rehearse-phone.dennisgbay22.workers.dev";
const $ = (id) => document.getElementById(id), {b64, unb64, bytes, book} = Sealed;
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const sleep = (ms) => new Promise((yes) => setTimeout(yes, ms)), newId = () => b64(crypto.getRandomValues(new Uint8Array(16)));
const many = (n, one, more) => n + " " + (n === 1 ? one : more);

// a line to the relay, for one computer

class Line {
  constructor(keys, heard) { Object.assign(this, {keys, heard, asked: new Map(), wait: 1000, open: false, over: false}); this.dial(); }
  nudge() { if (Date.now() - this.tried > 3000) this.dial(); }  // somebody waits for it: try now, but not all the time
  dial() {
    clearTimeout(this.again);
    if (this.over || (this.ws && this.ws.readyState < 2)) return;
    this.tried = Date.now();
    const ws = this.ws = new WebSocket(RELAY + "/1/" + this.keys.room + "/phone", ["rehearse-1", this.keys.password]);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => { this.open = true; this.wait = 1000; this.last = Date.now(); this.heard("open"); };
    ws.onclose = () => {
      if (ws !== this.ws) return;
      const was = this.open;
      this.open = false;
      for (const q of this.asked.values()) q.no(new Error("the connection was lost"));
      this.asked.clear();
      this.heard("closed", was);
      if (!this.over) this.again = setTimeout(() => this.dial(), this.wait = Math.min(this.wait * 1.7, 30000));
    };
    ws.onmessage = (e) => { this.last = Date.now(); typeof e.data === "string" ? e.data === "pong" || this.heard(e.data) : this.read(new Uint8Array(e.data)); };
    clearInterval(this.beat);
    this.beat = setInterval(() => {
      if (ws.readyState !== 1) return;
      if (Date.now() - this.last > 70000) { ws.onclose(); ws.close(); return; }
      ws.send("ping");
    }, 25000);
  }
  async read(sealed) {
    const said = await Sealed.open(this.keys.in, sealed);
    if (!said) return;
    const [head, body] = Sealed.unpack(said), q = this.asked.get(head.id);
    if (!q) return;
    const parts = q.parts[head.from] = q.parts[head.from] || [];
    parts[head.part || 0] = body;
    if ((head.parts || 1) > Object.keys(parts).length) return;
    const all = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    parts.reduce((at, p) => (all.set(p, at), at + p.length), 0);
    delete q.parts[head.from];
    q.yes(head, new TextDecoder().decode(all));
  }
  async say(head, body, yes, no = () => {}) {
    const id = head.id = head.id || newId();
    this.asked.set(id, {yes, no, parts: {}});
    const sealed = await Sealed.close(this.keys.out, Sealed.pack(head, body));
    if (this.ws.readyState !== 1) { this.asked.delete(id); throw new Error("the connection was lost"); }
    this.ws.send(sealed);
    return id;
  }
  ask(head, body, ms = 60000) {  // one question to one rehearsal, and its answer
    return new Promise((yes, no) => {
      const done = (f) => (...a) => { clearTimeout(t); this.asked.delete(head.id); f(...a); };
      const t = setTimeout(done(() => no(new Error("your computer didn’t answer"))), ms);
      this.say(head, body && bytes(JSON.stringify(body)), done((h, text) => yes({head: h, text})), done(no)).catch(done(no));
    });
  }
  async who() {  // which rehearsals are open there; each of them answers
    const found = [];
    const id = await this.say({ask: "who"}, null, (head, text) => found.push(Object.assign(JSON.parse(text), {line: head.from})));
    for (let i = 0; i < 40 && !found.length; i++) await sleep(100);
    await sleep(350);
    this.asked.delete(id);
    return found;
  }
  close() { this.over = true; clearTimeout(this.again); clearInterval(this.beat); this.ws.close(); }
}

// what the person sees

// where a page can't show alerts: in Safari on an iPhone until it stands on the Home Screen, and inside another app
const UA = navigator.userAgent, homeScreen = navigator.standalone === true || matchMedia("(display-mode: standalone)").matches;
// With "Desktop site" ticked in its menu, a phone's browser says that it is a computer. It still has a finger and no mouse
const iPhone = /iPhone|iPad/.test(UA) || (/Macintosh/.test(UA) && navigator.maxTouchPoints > 1), Android = /Android/.test(UA) || (/Linux/.test(UA) && matchMedia("(pointer: coarse)").matches);
const elsewhere = iPhone && !homeScreen ? "home" : /; wv\)|FBA[NV]|Instagram|Line\//.test(UA) ? "browser" : "";
const computers = [];  // {name, keys, line, found, state}
let shown = null, wanted = "";  // the rehearsal in the frame: {computer, line, folder, kept, frame}
let had = [], said = "";  // the computers that this phone knew when a link with a code brought it here, and why that code didn't work

let written = "";
addEventListener("beforeinstallprompt", (e) => e.preventDefault());  // the browser would lay its own "install this" over the changes. Its menu still has it

const room = (html) => {
  $("stage").hidden = true; $("room").hidden = false; document.body.className = ""; $("back").hidden = true; $("name").textContent = "Rehearse";
  if (written !== html) $("room").innerHTML = written = html;  // what stays the same isn't touched, so that nothing jumps under a finger
};

function better(code) {  // the code isn't used up here, so that it still works in the better place
  room("<h1>" + (elsewhere === "home" ? "First, onto your Home Screen" : "First, open your browser") + "</h1><p>" + (elsewhere === "home" ?
    "An iPhone lets this page tell you that something waits only when it stands on your Home Screen. Press <strong>Share</strong>, then <strong>Add to Home Screen</strong>, and open Rehearse from there." :
    "This page is open inside another app, where it can’t tell you that something waits. Open your browser, and go to <strong>" + esc(location.host + location.pathname) + "</strong>.") +
    '</p><p>Then type this code there:</p><p class="same"><button data-copy="' + code.slice(0, 4) + "-" + code.slice(4) + '" title="Copy it">' + code.slice(0, 4) + "-" + code.slice(4) + "</button></p>" +
    '<p><button class="link" data-here="' + code + '">Go on here, without alerts</button></p>');
}

const small = () => Android && innerWidth > 1.4 * screen.width ? '<div class="told"><p>Is everything very small here? Then “Desktop site” is ticked in your browser’s menu. Untick it, and this page fits your phone.</p></div>' : "";
let byHand = false;  // whoever has given a code by hand finds the field open again
let adding = false;  // one more computer is being paired, and news of the others doesn't take the page away meanwhile
function welcome(trouble) {
  const onItsOwn = iPhone && homeScreen;  // there the camera can't lead back to this page, so the code is the way
  const form = '<form id="typed"><label for="code">Type or paste the code from your computer</label><p class="muted">It stands below the picture, has 8 letters and numbers, and works once, within 5 minutes. You can also send it to yourself in a message, copy it on this phone, and press Paste.</p>' +
    '<div class="row"><input id="code" name="code" autocomplete="off" autocapitalize="characters" spellcheck="false" required>' + (navigator.clipboard && navigator.clipboard.readText ? '<button type="button" class="quiet" id="paste">Paste</button>' : "") + '<button class="go">Pair</button></div></form>' +
    '<p class="muted">Only your own computer can give you a code. That keeps strangers out.</p>';
  room((trouble ? '<div class="told bad"><p>' + trouble + "</p></div>" : "") +
    small() + "<h1>Approve from your phone</h1><p>Leave your desk while your AI works. Your phone tells you when something waits, shows you every change, and you decide there.</p>" +
    (elsewhere === "home" ? '<div class="told"><p>On an iPhone, put this page on your Home Screen first: press <strong>Share</strong>, then <strong>Add to Home Screen</strong>, and open it from there. Only then may it alert you.</p></div>' : "") +
    "<ol><li>On the computer where your AI works, open Rehearse’s review page. Type <code>/rehearse:review</code> in your AI app (in Codex, <code>$rehearse:review</code>), or <code>rehearse review</code> in a terminal.</li><li>Press <strong>On your phone</strong>, at the top, and then <strong>Pair my phone</strong>.</li><li>" +
    (onItsOwn ? "Type or paste the code that stands below the picture." : "Point this phone’s camera at the picture that it shows, and open the page that the camera finds.") + "</li></ol>" +
    (onItsOwn ? form : "<details" + (byHand ? " open" : "") + "><summary>Can’t scan it? Use the code instead</summary>" + form + "</details>") +
    '<p class="muted">New to Rehearse? <a href="./">See what it does</a>. Approving from a phone comes with the <a href="./#pricing">Pro plan</a>, and the first 14 days are free.</p>');
  $("back").hidden = !adding;
}

const codeOf = (typed) => {  // also out of the link, or of a message that has it in it. Letters that look like a digit are none
  const [, it] = typed.match(/#1\.(\w{8})\b/) || typed.match(/\b(\w{4}-\w{4})\b/) || [, typed];
  return it.toUpperCase().replace(/O/g, "0").replace(/[IL]/g, "1").replace(/[^0-9A-Z]/g, "");
};
const isCode = (code) => /^[0-9A-HJKMNP-TV-Z]{8}$/.test(code);
document.addEventListener("input", (e) => {  // whoever pastes the whole link sees the code that is in it
  if (e.target.id === "code" && /#1\./.test(e.target.value) && isCode(codeOf(e.target.value))) e.target.value = codeOf(e.target.value).replace(/^..../, "$&-");
});
async function paste() {
  let had;
  try { had = await navigator.clipboard.readText(); } catch { return trouble("Your browser didn’t let this page see what you copied. Press long on the field, and choose “Paste”."); }
  const code = codeOf(had);
  if (!isCode(code)) return trouble("There is no code in what you copied last. Copy the code, or the link with it, and press Paste again.");
  $("room").querySelectorAll(".told.bad").forEach((x) => x.remove());
  $("code").value = code.replace(/^..../, "$&-");
}
document.addEventListener("submit", (e) => {
  e.preventDefault();
  const code = codeOf($("code").value);
  byHand = true;
  isCode(code) ? pair(code) : trouble("The code from your computer has 8 letters and numbers. Look there once more.");
});

// both show it, and the person says on the computer whether it is the same. This page may be left or closed meanwhile
const asking = (c) => room('<h1>Does your computer show this number?</h1><p class="same"><button data-copy="' + esc(c.number) + '" title="Copy it">' + esc(c.number) + "</button></p><p>If it does, press <strong>Yes, it’s my phone</strong> there. You can leave this page meanwhile.</p>" +
  '<p><button class="link" data-forget="' + computers.indexOf(c) + '">Start again</button></p>');

function home() {
  if (adding) return;
  const open = computers.find((c) => c.number);
  if (open) return asking(open);
  const parts = computers.map((c, i) => {
    let h = '<section class="computer"><h2>' + esc(c.name) + "</h2>";
    if (c.state === "forgotten") return h + '<p>This computer no longer knows this phone. Pair it again from the review page there, if you like.</p><button class="quiet" data-forget="' + i + '">Take it off the list</button></section>';
    h += (c.found || []).map((f) => '<button class="card" data-open="' + i + " " + esc(f.line) + '"><strong>' + esc(f.folder) + '</strong><span class="n' + (f.waiting ? "" : " none") + '">' +
      (f.waiting ? many(f.waiting, "change waits", "changes wait") + " for you" : "Nothing waits") + "</span></button>").join("");
    if (!(c.found || []).length) h += c.state === "looking" ? '<p class="muted">Looking for it.</p>' :
      "<p>Nothing is open there right now. When Rehearse runs on it, and the computer is awake, its changes appear here by themselves.</p>";
    return h + '<div class="row">' + alertsButton(c, i) + '<button class="link" data-forget="' + i + '">Forget this computer</button></div></section>';
  });
  room(small() + (said ? '<div class="told"><p>' + said + "</p></div>" : "") + "<h1>" + (computers.some((c) => (c.found || []).some((f) => f.waiting)) ? "Waiting for you" : "All quiet") + "</h1>" + parts.join("") + '<p><button class="link" data-more>Pair another computer</button></p>');
}

const canAlert = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const alertsButton = (c, i) => c.alerts ? '<span class="muted">Alerts are on</span>' : !(c.found || []).length ? "" : canAlert() ? '<button class="go" data-alerts="' + i + '">Tell me when something waits</button>' :
  '<p class="muted">' + (elsewhere === "home" ? "To be told when something waits, put this page on your Home Screen and pair it there." : "This browser has no alerts.") +
    ' <a href="https://github.com/dennisgbay22-rgb/rehearse#alerts">Or use the free ntfy app</a>.</p>';

async function alerts(c) {
  if (await Notification.requestPermission() !== "granted") return trouble("This phone doesn’t let Rehearse show alerts. You can change that in your browser’s settings for this site.");
  const reg = await navigator.serviceWorker.register("phone-worker.js", {scope: "./phone/" + c.keys.room + "/"});
  await new Promise((yes) => { const w = reg.active || reg.waiting || reg.installing, look = () => w.state === "activated" && yes(); w.addEventListener("statechange", look); look(); });
  const key = unb64(c.found[0].push), had = await reg.pushManager.getSubscription();
  if (had) await had.unsubscribe();
  const to = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
  const {head, text} = await c.line.ask({ask: "push", to: c.found[0].line}, to.toJSON(), 15000);
  if (head.status !== 200) throw new Error(JSON.parse(text).error);
  c.alerts = true;
  await keep(c);
}

const keep = (c) => book.put({room: c.keys.room, name: c.name, keys: c.keys, alerts: !!c.alerts, added: c.added, number: c.number || ""});

async function forget(c) {
  if (c.found && c.found.length) await c.line.ask({ask: "leave", to: c.found[0].line}, null, 4000).catch(() => {});
  c.line.close();
  await book.drop(c.keys.room);
  const reg = await (navigator.serviceWorker && navigator.serviceWorker.getRegistration("./phone/" + c.keys.room + "/"));
  if (reg && reg.scope.includes(c.keys.room)) await reg.unregister();
  computers.splice(computers.indexOf(c), 1);
  computers.length ? home() : welcome();
}

function trouble(text) {
  const p = document.createElement("div");
  p.className = "told bad"; p.textContent = text;
  $("room").querySelectorAll(".told.bad").forEach((x) => x.remove());
  $("room").prepend(p);
  p.scrollIntoView({block: "nearest"});  // the field is further down, and a keyboard may lie over half the page
}

// the review page itself, in a frame that can only ask for what the computer allows a phone

async function newest(version) {
  const has = async (v) => (await fetch("phone/" + v + ".html", {method: "HEAD"}).catch(() => ({}))).ok;
  if (/^[\w.]+$/.test(version) && await has(version)) return version;
  return (await (await fetch("phone/versions.json")).json()).at(-1);
}

async function show(c, f) {
  const frame = document.createElement("iframe");
  frame.title = "The changes in " + f.folder;
  frame.sandbox = "allow-scripts allow-popups allow-popups-to-escape-sandbox";
  shown = {c, line: f.line, folder: f.folder, session: f.session, kept: new Map(), frame};
  frame.src = "phone/" + await newest(f.version) + ".html";
  $("stage").querySelectorAll("iframe").forEach((x) => x.remove());
  $("stage").append(frame);
  $("room").hidden = true; $("stage").hidden = false; $("lost").hidden = true; $("back").hidden = false;
  document.body.className = "open";
  $("name").textContent = f.folder + ", " + c.name;
}

function lost(text) { $("lost").textContent = text || ""; $("lost").hidden = !text; }

async function answer(s, {id, path, body}) {
  const say = (status, text) => s.frame.contentWindow && s.frame.contentWindow.postMessage({id, status, text}, "*");
  try {
    const had = body ? null : s.kept.get(path);
    const {head, text} = await s.c.line.ask({ask: body ? "POST" : "GET", to: s.line, path, have: had && had.mark}, body);
    if (head.same) return say(200, had.text.replace(/"now": [0-9.]+/, '"now": ' + head.now));
    if (!body && head.status === 200) s.kept.set(path, {mark: head.mark, text});
    if (s === shown) lost();
    say(head.status, text);
  } catch (e) {
    say(0, JSON.stringify({error: e.message}));
    if (s === shown) { lost("Your computer can’t be reached right now. Nothing is lost: it all waits there."); s.c.line.nudge(); }
  }
}
// Passkeys belong to this page's address, so this page asks for the finger. What it signs is what the computer has asked about: exactly the changes that
// the person has ticked there. The computer checks it, and this page keeps nothing of it. The key can stay in this phone alone: nobody signs in with it
const to64 = (b) => b64(new Uint8Array(b));
async function device(what, o) {
  if (!window.PublicKeyCredential) throw new Error("This browser has no passkeys. Chrome, Safari, Edge and Firefox have them.");
  // It is this phone itself that is meant. An Android phone that doesn't hear that asks for a separate key, held to its back
  const same = {challenge: unb64(o.challenge), timeout: o.seconds * 1000, hints: ["client-device"]}, those = o.passkeys.map((p) => ({type: "public-key", id: unb64(p.id), transports: ["internal"]}));
  if (what === "sign") {
    const c = await navigator.credentials.get({publicKey: Object.assign(same, {rpId: o.site, allowCredentials: those, userVerification: "required"})}), r = c.response;
    return {id: to64(c.rawId), client: to64(r.clientDataJSON), device: to64(r.authenticatorData), signature: to64(r.signature)};
  }
  const c = await navigator.credentials.create({publicKey: Object.assign(same, {rp: {id: o.site, name: "Rehearse"}, user: {id: unb64(o.user), name: o.person, displayName: o.person},
    pubKeyCredParams: o.algorithms.map((alg) => ({type: "public-key", alg})), excludeCredentials: those, attestation: "none",
    authenticatorSelection: {authenticatorAttachment: "platform", userVerification: "required", residentKey: "discouraged"}})}), r = c.response;
  return {id: to64(c.rawId), client: to64(r.clientDataJSON), device: to64(r.getAuthenticatorData()), alg: r.getPublicKeyAlgorithm(), key: to64(r.getPublicKey()), ways: ["internal"]};
}
// Older iPhones and iPads only ask for the finger right after a press on the page that asks, and this press was in the frame. One more press does it
const press = () => new Promise((yes, no) => {
  const d = document.createElement("dialog");
  d.innerHTML = '<h1>Now it’s your turn</h1><p>Your phone asks for your finger or your face as soon as you press this, or for the code that unlocks it.</p><button class="go">Go on</button><button class="link">Not now</button>';
  d.addEventListener("click", (e) => { if (e.target.tagName === "BUTTON") { const on = e.target.className === "go"; d.close(); on ? yes() : no(new DOMException("", "AbortError")); } });
  d.addEventListener("close", () => { d.remove(); no(new DOMException("", "AbortError")); });
  document.body.append(d);
  d.showModal();
});
async function finger(what, o) {
  const since = Date.now();
  try { return await device(what, o); } catch (x) {
    if (x.name !== "NotAllowedError" || Date.now() - since > 1000) throw x;  // nobody says no that fast
    await press();
    return device(what, o);
  }
}
addEventListener("message", (e) => {
  if (!shown || e.source !== shown.frame.contentWindow || !e.data) return;
  if (typeof e.data.path === "string") answer(shown, e.data);
  else if (e.data.device === "sign" || e.data.device === "make") {
    const say = (status, j) => e.source.postMessage({id: e.data.id, status, text: JSON.stringify(j)}, "*");
    finger(e.data.device, e.data.about).then((j) => say(200, j), (x) => say(0, {error: {InvalidStateError: "this device has a passkey for Rehearse already", NotAllowedError: "not allowed", AbortError: "not allowed"}[x.name] || x.message}));
  }
});

// one paired computer

async function look(c) {
  if (c.looking) { c.more = true; return; }
  c.looking = true;
  try {
    const found = await c.line.who().catch(() => []);
    if (c.state === "forgotten") return;  // that came while we were asking
    c.found = found;
    c.state = "";
    if (c.number) { c.number = ""; await keep(c); }  // the relay knows this pair, so the computer has said yes
    if (c.found.length) { const name = c.found[0].computer; if (name && name !== c.name) { c.name = name; keep(c); } }
    if (shown && shown.c === c) {
      const f = c.found.find((x) => x.line === shown.line) || c.found.find((x) => x.session === shown.session);
      if (f) { shown.line = f.line; lost(); } else lost("Rehearse isn’t open there right now. Nothing is lost: it all waits on your computer.");
      return;
    }
    if (shown) return;
    const all = computers.flatMap((x) => (x.found || []).map((f) => [x, f])), mine = c.found.filter((f) => f.waiting);
    if (wanted === c.keys.room && c.found.length) { wanted = ""; if (mine.length === 1 || c.found.length === 1) return show(c, mine[0] || c.found[0]); }
    if (adding || computers.some((x) => x.number)) return home();
    if (!c.alerts && canAlert()) return home();  // first things first: without alerts, nobody knows when to look
    all.length === 1 && !computers.some((x) => x.state === "looking") ? show(...all[0]) : home();
  } finally {
    c.looking = false;
    if (c.more) { c.more = false; look(c); }
  }
}

function join(kept) {
  const c = Object.assign({state: "looking"}, kept);
  c.line = new Line(c.keys, (what) => {
    if (what === "open" || what === "here" || what === "gone") look(c);
    else if (what === "forgotten") { c.state = "forgotten"; c.found = []; c.line.close(); if (shown && shown.c === c) shown = null; if (!shown) home(); }
    else if (what === "closed" && c.state === "looking" && !shown && !c.number) { c.state = ""; home(); }
  });
  computers.push(c);
  return c;
}

// pairing

const phoneName = () => {
  const ua = UA, on = /iPhone/.test(ua) ? "an iPhone" : /iPad/.test(ua) ? "an iPad" : iPhone ? "an iPhone or iPad" : Android ? "Android" : "a computer";
  return (/SamsungBrowser/.test(ua) ? "Samsung Internet" : /EdgA?\/|EdgiOS/.test(ua) ? "Edge" : /Firefox|FxiOS/.test(ua) ? "Firefox" : /CriOS|Chrome/.test(ua) ? "Chrome" : /Safari/.test(ua) ? "Safari" : "A browser") + " on " + on;
};

async function pair(code) {
  room("<h1>One moment</h1><p>Looking for your computer.</p>");
  const keys = await Sealed.keys(await Sealed.fromCode(code)), me = await Sealed.mine(), id = newId();
  let line, begun = false, ended = false, c = null;
  const fail = (text) => {
    if (ended) return;
    ended = true;
    line.close();
    if (computers.length || !had.length) return welcome(text);
    said = text + " This phone is still paired with the " + (had.length > 1 ? "computers" : "computer") + " below.";  // such a link works once, and people press it again to come back
    had.forEach(join);
    home();
  };
  const start = async () => {
    if (begun || ended) return;
    begun = true;
    try {
      let salt = null;
      await line.say({ask: "pair", id, name: phoneName(), commit: b64(await Sealed.hash(me.public))}, null, async (head) => {
        if (head.salt && !salt) {
          salt = unb64(head.salt);
          const secret = await Sealed.agreed(me, unb64(head.key), salt), kept = {name: "Your computer", keys: await Sealed.keys(secret), added: Date.now(), number: await Sealed.number(secret, salt)};
          line.ws.send(await Sealed.close(keys.out, Sealed.pack({ask: "key", id, key: b64(me.public)})));
          await keep(kept);  // from here on nothing depends on this page staying open: once the computer says yes, it can be found under the new key
          c = join(kept);
          adding = false;
          asking(c);
        } else if (head.paired === false) {
          if (c) { c.line.close(); computers.splice(computers.indexOf(c), 1); await book.drop(c.keys.room); }
          fail("Your computer said no. Try again with a new code.");
        } else if (head.paired && c) {
          ended = true;
          line.close();
          c.line.wait = 1000;
          c.line.dial();
        }
      });
      setTimeout(() => { if (!salt) fail("That code was used already, or its time is up. Show a new one on your computer."); }, 12000);
    } catch (e) { fail("That didn’t work: " + esc(e.message) + "."); }
  };
  let tries = 0;
  line = new Line(keys, (what) => {
    if (what === "open") start();
    else if (c && what !== "here") line.over = true;  // the rest goes the other way
    else if (what === "forgotten") setTimeout(() => fail("That code was used already, or its time is up. Show a new one on your computer."), 800);
    else if (what === "closed" && !begun && ++tries > 2) fail("Your computer isn’t showing that code any more. Show a new one there.");
    else if (what === "closed" && begun && !ended) setTimeout(() => fail("The connection was lost on the way. Try again with a new code."), 800);
  });
}

document.addEventListener("click", (e) => {
  const t = e.target.closest("button");
  if (!t) return;
  const d = t.dataset;
  said = "";
  if (t.id === "paste") return paste();
  if (t.id === "back") { adding = false; $("stage").querySelectorAll("iframe").forEach((x) => x.remove()); shown = null; home(); computers.forEach(look); return; }
  if (d.open) { const [i, line] = d.open.split(" "), c = computers[+i]; show(c, c.found.find((f) => f.line === line)); return; }
  if (d.here) { pair(d.here); return; }
  if ("more" in d) { adding = true; welcome(); return; }
  if (d.copy) { navigator.clipboard.writeText(d.copy).then(() => { t.textContent = "Copied"; setTimeout(() => { t.textContent = d.copy; }, 1200); }, () => {}); return; }
  if (d.forget) { t.disabled = true; forget(computers[+d.forget]); return; }
  if (d.alerts) {
    const c = computers[+d.alerts];
    t.disabled = true;
    alerts(c).then(() => home(), (x) => { t.disabled = false; trouble("Alerts couldn’t be switched on: " + x.message + "."); });
  }
});
document.addEventListener("visibilitychange", () => {  // a phone puts pages to sleep, and their connections with them
  if (document.visibilityState === "visible") for (const c of computers) { c.line.wait = 1000; c.line.open ? look(c) : c.line.nudge(); }
});
addEventListener("online", () => computers.forEach((c) => c.line.nudge()));
if ("serviceWorker" in navigator) navigator.serviceWorker.addEventListener("message", (e) => {
  const c = e.data && computers.find((x) => x.keys.room === e.data.open);
  if (c && !(shown && shown.c === c)) { shown = null; wanted = c.keys.room; look(c); }
});

// a link from the camera or an alert, opened while this page was there already, as happens when it is installed as an app
addEventListener("hashchange", () => /^#(1|open)\./.test(location.hash) && location.reload());

(async () => {
  if (top !== self) return;  // not inside another site
  const [, kind, what] = location.hash.match(/^#(?:(1)\.([0-9A-Z]{8})|(open)\.([\w-]{22}))$/)?.filter(Boolean) || [];
  if (kind) history.replaceState(null, "", location.pathname);  // the code isn't left lying about in the address
  let kept;
  try { kept = await book.all(); } catch { return welcome("This browser keeps nothing, which it has to for this. Is it a private window?"); }
  if (kind === "open") wanted = what;
  kept = kept.filter((x) => !x.number || Date.now() - x.added < 3600000 || void book.drop(x.room)).sort((a, b) => a.added - b.added);  // nobody said yes for an hour
  if (kind === "1") { had = kept; return elsewhere ? better(what) : pair(what); }
  if (!kept.length) return welcome();
  kept.forEach(join);
  home();
})();
