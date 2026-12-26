"use strict";
/* Shows Rehearse's alerts on this phone, also while no page is open. What an alert says is sealed for this phone: neither the service that brings
   it nor anybody on the way can read it. */
importScripts("assets/phone-seal.js");
addEventListener("install", () => skipWaiting());
addEventListener("push", (e) => e.waitUntil((async () => {
  let say = {title: "Rehearse", lines: ["Something waits for you on your computer."], where: ""}, room = "";
  try {
    const data = e.data.text();
    room = data.slice(0, 22);
    const from = await Sealed.book.get(room), text = from && await Sealed.open(from.keys.alert, Sealed.unb64(data.slice(22)));
    if (text) say = JSON.parse(new TextDecoder().decode(text));
  } catch { /* then it says only that something waits */ }
  await registration.showNotification(say.title.replace(/^Rehearse: /, ""), {
    body: [...say.lines, say.where].filter(Boolean).join("\n"), tag: "rehearse-" + room, renotify: true, data: {room},
    icon: new URL("assets/icon-512.png", location).href, badge: new URL("assets/phone-badge.png", location).href});
})()));
addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const room = e.notification.data.room, at = new URL("phone.html", location).href;
    for (const c of await clients.matchAll({type: "window", includeUncontrolled: true})) if (c.url.split("#")[0] === at) {
      c.postMessage({open: room});
      return c.focus();
    }
    return clients.openWindow(at + "#open." + room);
  })());
});
