"use strict";
(() => {
  // A film plays while it's on the screen. Of two films, the one that shows more of itself plays
  const reels = [...document.querySelectorAll(".reel")].map((box) => {
    const film = box.querySelector("video"), pause = box.querySelector("button"), me = { film, shows: 0, stopped: matchMedia("(prefers-reduced-motion: reduce)").matches };
    const label = () => { pause.classList.toggle("off", film.paused); pause.setAttribute("aria-label", film.paused ? "Play the film" : "Pause the film"); };
    pause.hidden = false;
    label();
    film.addEventListener("play", label);
    film.addEventListener("pause", label);
    film.addEventListener("ended", () => setTimeout(() => { if (!me.stopped) { film.currentTime = 0; film.play().catch(() => {}); } }, 2200));
    for (const it of [pause, film]) it.addEventListener("click", () => { me.stopped = !film.paused; me.stopped ? film.pause() : film.play(); });
    return me;
  });
  const watch = new IntersectionObserver((seen) => {
    for (const e of seen) reels.find((r) => r.film === e.target).shows = e.intersectionRatio;
    const best = reels.reduce((a, b) => (b.shows > a.shows ? b : a));
    for (const r of reels) if (r === best && r.shows >= .35) { if (!r.stopped) r.film.play().catch(() => {}); } else r.film.pause();
  }, { threshold: [0, .2, .35, .5, .65, .8, 1] });
  for (const r of reels) watch.observe(r.film);
  for (const b of document.querySelectorAll(".cmd button")) b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.previousElementSibling.textContent); b.textContent = "Copied"; } catch (x) { getSelection().selectAllChildren(b.previousElementSibling); b.textContent = "Selected"; }
    setTimeout(() => { b.textContent = "Copy"; }, 1800);
  });
  const menu = document.querySelector("nav details");
  menu.addEventListener("click", (e) => { if (e.target.closest("a")) menu.open = false; });
  document.addEventListener("click", (e) => { if (!menu.contains(e.target)) menu.open = false; });
})();
