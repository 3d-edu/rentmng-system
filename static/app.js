document.addEventListener("DOMContentLoaded", () => {
  // Home intro: five seconds. Dashboard delays are set on each dashboard loader.
  const loader = document.querySelector("#page-loader, .dashboard-loader");
  if (loader) {
    const delay = loader.id === "page-loader" ? 500 : Number(loader.dataset.delay || 0);
    window.setTimeout(() => {
      loader.classList.add("loader-hidden");
      window.setTimeout(() => loader.remove(), 45);
    }, delay);
  }
  // Gentle reveal for cards; respects reduced-motion preferences in CSS.
  document.querySelectorAll(".house-card, .stat-card, .property-item").forEach((el, i) => {
    el.style.setProperty("--reveal-delay", `${Math.min(i * 55, 33)}ms`);
    el.classList.add("reveal");
  });
});
