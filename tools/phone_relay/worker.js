/* Rehearse, approve from your phone: the relay between a computer and the phones that it trusts.

It passes sealed messages from one side to the other. The key to them is only on that computer and on that phone, so nobody can read them
here, change them unnoticed, or make one. No message is kept, and nothing is written to a log.

What it does keep, for each pair: a fingerprint of the password that both use for this place, so that nobody else can listen in or
disturb them. It is gone after 90 days without use, or as soon as the computer forgets the phone.

    wss://.../1/ROOM/computer   and   wss://.../1/ROOM/phone   with the password as a second WebSocket subprotocol

ROOM and the password come from the key that the two share, in a way that doesn't lead back to it. */
import { DurableObject } from "cloudflare:workers";

const NAME = "rehearse-1", OTHER = {computer: "phone", phone: "computer"};
const MOST = {computer: 12, phone: 6};  // connections of one pair: rehearsals on that computer, open pages on that phone
const BIGGEST = 300 * 1024, DAY = 24 * 60 * 60 * 1000, KEPT = 90 * DAY;
const ENOUGH = {messages: 400, bytes: 24 * 1024 * 1024, seconds: 20};  // more than any person can need
const no = (status, text) => new Response(text + "\n", {status, headers: {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"}});

async function fingerprint(text) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode("rehearse relay 1: " + text)));
  return Array.from(d, (b) => b.toString(16).padStart(2, "0")).join("");
}

export class Pair extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));  // without waking this up
    this.used = {since: 0, messages: 0, bytes: 0};
  }

  async fetch(request) {
    const side = request.headers.get("X-Side"), mark = request.headers.get("X-Mark"), store = this.ctx.storage;
    const known = await store.get("mark");
    if (known === undefined && side !== "computer") return no(404, "That computer isn't here.");
    if (known !== undefined && known !== mark) return no(403, "Not for you.");
    const now = Date.now(), last = (await store.get("last")) || 0;
    if (known === undefined) await store.put("mark", mark);
    if (now - last > DAY) { await store.put("last", now); await store.setAlarm(now + KEPT); }
    if (this.ctx.getWebSockets(side).length >= MOST[side]) return no(429, "Too many at once.");
    const [theirs, ours] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(ours, [side]);
    this.tell(OTHER[side], "here");
    return new Response(null, {status: 101, webSocket: theirs, headers: {"Sec-WebSocket-Protocol": NAME}});
  }

  tell(side, what) {
    for (const s of this.ctx.getWebSockets(side)) try { s.send(what); } catch { /* it has just gone */ }
  }

  async webSocketMessage(socket, message) {
    const side = this.ctx.getTags(socket)[0], now = Date.now(), u = this.used;
    if (message === "forget" && side === "computer") {
      this.tell("phone", "forgotten");
      await this.ctx.storage.deleteAlarm();
      await this.ctx.storage.deleteAll();
      for (const s of this.ctx.getWebSockets()) try { s.close(4001, "forgotten"); } catch { /* gone already */ }
      return;
    }
    if (typeof message === "string") return;  // only what is sealed goes through
    if (now - u.since > ENOUGH.seconds * 1000) Object.assign(u, {since: now, messages: 0, bytes: 0});
    u.messages += 1; u.bytes += message.byteLength;
    if (message.byteLength > BIGGEST || u.messages > ENOUGH.messages || u.bytes > ENOUGH.bytes) return socket.close(1009, "too much");
    this.tell(OTHER[side], message);
  }

  async webSocketClose(socket, code) {
    if (this.ctx.getTags(socket)[0] === "computer") this.tell("phone", "gone");  // one of its rehearsals, so that nobody waits for its answer
    try { socket.close(code >= 1000 && code < 5000 && ![1004, 1005, 1006, 1015].includes(code) ? code : 1000); } catch { /* closed already */ }
  }

  async webSocketError(socket) {
    if (this.ctx.getTags(socket)[0] === "computer") this.tell("phone", "gone");
  }

  async alarm() {  // 90 days after the last day of use that was written down
    if (this.ctx.getWebSockets().length) return this.ctx.storage.setAlarm(Date.now() + KEPT);
    await this.ctx.storage.deleteAll();
  }
}

export default {
  async fetch(request, env) {
    const [, room, side] = new URL(request.url).pathname.match(/^\/1\/([\w-]{22})\/(computer|phone)$/) || [];
    if (!room) return no(404, "Rehearse's relay for approving from a phone. It only passes sealed messages. https://dennisgbay22-rgb.github.io/rehearse/");
    if (request.headers.get("Upgrade") !== "websocket") return no(426, "This is for WebSockets.");
    const [name, password] = (request.headers.get("Sec-WebSocket-Protocol") || "").split(",").map((s) => s.trim());
    if (name !== NAME || !/^[\w-]{43}$/.test(password || "")) return no(400, "Not Rehearse.");
    const from = request.headers.get("Origin");
    if (side === "phone" ? !env.SITES.split(" ").includes(from) : from !== null) return no(403, "Not from there.");
    if (env.CALLS && !(await env.CALLS.limit({key: request.headers.get("CF-Connecting-IP") || "?"})).success) return no(429, "Too often. Try again in a minute.");
    return env.PAIRS.getByName(room).fetch(new Request("https://pair/", {headers: {Upgrade: "websocket", "X-Side": side, "X-Mark": await fingerprint(password)}}));
  },
};
