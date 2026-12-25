"use strict";
(() => {
  // The film plays while it's on the screen
  const film = document.getElementById("film"), pause = document.getElementById("pause");
  if (film) {
    let stopped = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const label = () => { pause.classList.toggle("off", film.paused); pause.setAttribute("aria-label", film.paused ? "Play the film" : "Pause the film"); };
    pause.hidden = false;
    label();
    film.addEventListener("play", label);
    film.addEventListener("pause", label);
    film.addEventListener("ended", () => setTimeout(() => { if (!stopped) { film.currentTime = 0; film.play().catch(() => {}); } }, 2200));
    for (const it of [pause, film]) it.addEventListener("click", () => { stopped = !film.paused; stopped ? film.pause() : film.play(); });
    new IntersectionObserver(([e]) => { if (e.isIntersecting && !stopped) film.play().catch(() => {}); else film.pause(); }, { threshold: .35 }).observe(film);
  }
  for (const b of document.querySelectorAll(".cmd button")) b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.previousElementSibling.textContent); b.textContent = "Copied"; } catch (x) { getSelection().selectAllChildren(b.previousElementSibling); b.textContent = "Selected"; }
    setTimeout(() => { b.textContent = "Copy"; }, 1800);
  });
  const menu = document.querySelector("nav details");
  menu.addEventListener("click", (e) => { if (e.target.closest("a")) menu.open = false; });
  document.addEventListener("click", (e) => { if (!menu.contains(e.target)) menu.open = false; });
})();
