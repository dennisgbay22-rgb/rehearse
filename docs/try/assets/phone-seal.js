"use strict";
/* What a phone and a computer that share a secret need to talk in private. The computer's side is rehearse/phone.py, and the two do exactly
   the same: HMAC-SHA-256 makes the keys, HKDF-SHA-256 the key stream that hides a message, and HMAC-SHA-256 its signature.
   The keys are kept in this browser in a form that no script can read out again. */
const Sealed = (() => {
  const S = crypto.subtle, HMAC = {name: "HMAC", hash: "SHA-256"}, bytes = (t) => new TextEncoder().encode(t);
  const join = (...a) => { const out = new Uint8Array(a.reduce((n, x) => n + x.length, 0)); let at = 0; for (const x of a) { out.set(x, at); at += x.length; } return out; };
  const b64 = (a) => { let t = ""; for (const x of a) t += String.fromCharCode(x); return btoa(t).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); };
  const unb64 = (t) => Uint8Array.from(atob(t.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  const root = (secret) => S.importKey("raw", secret, HMAC, false, ["sign"]);
  const make = async (key, what) => new Uint8Array(await S.sign("HMAC", key, join(bytes("rehearse phone 1: "), what)));

  async function keys(secret) {
    const from = await root(secret), get = (t) => make(from, bytes(t));
    const both = async (t) => ({hide: await S.importKey("raw", await get(t + ", hide"), "HKDF", false, ["deriveBits"]),
      sign: await S.importKey("raw", await get(t + ", sign"), HMAC, false, ["sign", "verify"])});
    return {room: b64((await get("room")).slice(0, 16)), password: b64(await get("password")),
      out: await both("message to computer"), in: await both("message to phone"), alert: await both("alert to phone")};
  }
  // the first few messages of a pairing go under the code, which only brings the two together; the key itself is agreed and never travels
  const fromCode = async (code) => new Uint8Array(await S.digest("SHA-256", bytes("rehearse code 1: " + code)));
  const EC = {name: "ECDH", namedCurve: "P-256"};
  async function mine() {
    const k = await S.generateKey(EC, false, ["deriveBits"]);
    return {private: k.privateKey, public: new Uint8Array(await S.exportKey("raw", k.publicKey))};
  }
  async function agreed(me, computers, salt) {
    const z = new Uint8Array(await S.deriveBits({name: "ECDH", public: await S.importKey("raw", computers, EC, false, [])}, me.private, 256));
    return new Uint8Array(await S.sign("HMAC", await root(z), join(bytes("rehearse pairing 1"), me.public, computers, salt)));
  }
  async function number(secret, salt) {  // which both show, so that a person sees whether it is really these two
    const d = await make(await root(secret), join(bytes("number "), salt));
    let n = 0n;
    for (const x of d.slice(0, 8)) n = n * 256n + BigInt(x);
    const t = String(n % 1000000n).padStart(6, "0");
    return t.slice(0, 3) + " " + t.slice(3);
  }
  async function under(key, nonce, data) {
    const out = new Uint8Array(data.length), most = 8160;  // what HKDF gives at once
    await Promise.all(Array.from({length: Math.ceil(data.length / most)}, async (_, n) => {
      const info = new Uint8Array([n >>> 24, n >>> 16, n >>> 8, n]), at = n * most, size = Math.min(most, data.length - at);
      const stream = new Uint8Array(await S.deriveBits({name: "HKDF", hash: "SHA-256", salt: nonce, info}, key, size * 8));
      for (let i = 0; i < size; i++) out[at + i] = data[at + i] ^ stream[i];
    }));
    return out;
  }
  async function close(k, data) {
    const nonce = crypto.getRandomValues(new Uint8Array(24)), text = join(nonce, await under(k.hide, nonce, data));
    return join(text, new Uint8Array(await S.sign("HMAC", k.sign, text)));
  }
  async function open(k, sealed) {  // null when it isn't from the other side
    const text = sealed.subarray(0, sealed.length - 32);
    if (sealed.length < 56 || !await S.verify("HMAC", k.sign, sealed.subarray(sealed.length - 32), text)) return null;
    return under(k.hide, text.subarray(0, 24), text.subarray(24));
  }
  const pack = (head, body) => join(bytes(JSON.stringify(head) + "\n"), body || new Uint8Array());
  function unpack(data) {
    const at = data.indexOf(10);
    return [JSON.parse(new TextDecoder().decode(data.subarray(0, at < 0 ? data.length : at))), at < 0 ? new Uint8Array() : data.subarray(at + 1)];
  }

  // the computers that this phone may approve for
  const shelf = () => new Promise((yes, no) => {
    const r = indexedDB.open("rehearse-phone", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("computers", {keyPath: "room"});
    r.onsuccess = () => yes(r.result); r.onerror = () => no(r.error);
  });
  const on = async (mode, do_) => {
    const db = await shelf();
    try {
      return await new Promise((yes, no) => {
        const t = db.transaction("computers", mode), r = do_(t.objectStore("computers"));
        t.oncomplete = () => yes(r.result); t.onerror = t.onabort = () => no(t.error);
      });
    } finally { db.close(); }
  };
  const book = {all: () => on("readonly", (s) => s.getAll()), get: (room) => on("readonly", (s) => s.get(room)),
    put: (c) => on("readwrite", (s) => s.put(c)), drop: (room) => on("readwrite", (s) => s.delete(room))};
  return {keys, number, fromCode, mine, agreed, close, open, pack, unpack, b64, unb64, bytes, book, hash: async (d) => new Uint8Array(await S.digest("SHA-256", d))};
})();
