const tip = document.getElementById("tip");

document.addEventListener("mousemove", (event) => {
  const target = event.target.closest("[data-tip]");
  tip.hidden = !target;
  if (!target) return;
  tip.textContent = target.dataset.tip;
  const left = Math.min(event.clientX + 14, window.innerWidth - tip.offsetWidth - 8);
  const below = event.clientY + 18;
  tip.style.left = `${left}px`;
  tip.style.top = `${below + tip.offsetHeight > window.innerHeight ? event.clientY - tip.offsetHeight - 10 : below}px`;
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
    event.preventDefault();
    return;
  }
  setTimeout(() => form.querySelectorAll("button").forEach((b) => (b.disabled = true)), 0);
});

setInterval(() => {
  document.querySelectorAll("[data-seconds]").forEach((node) => {
    const left = Math.max(0, Number(node.dataset.seconds) - 1);
    node.dataset.seconds = left;
    const whole = Math.round(left);
    node.textContent = whole >= 60 ? `${Math.floor(whole / 60)} min ${whole % 60} s` : `${whole} s`;
  });
}, 1000);

let refreshing = false;
let again = false;

function someoneIsTyping() {
  const active = document.activeElement;
  return active && active.closest("main") && ["INPUT", "SELECT", "TEXTAREA"].includes(active.tagName);
}

async function refresh() {
  if (refreshing) {
    again = true;
    return;
  }
  if (someoneIsTyping()) {
    setTimeout(refresh, 3000);
    return;
  }
  refreshing = true;
  try {
    const response = await fetch(window.location.href, { headers: { Accept: "text/html", "X-Refresh": "1" } });
    if (response.redirected && response.url.endsWith("/signin")) {
      window.location.href = "/signin";
      return;
    }
    if (response.ok) {
      const open = [...document.querySelectorAll("details[open]")].map((d) => d.id);
      const flash = document.querySelector(".flash");
      const fresh = new DOMParser().parseFromString(await response.text(), "text/html").getElementById("page");
      document.getElementById("page").replaceWith(fresh);
      if (flash && !fresh.querySelector(".flash")) fresh.querySelector(".strip")?.after(flash);
      open.forEach((id) => document.getElementById(id)?.setAttribute("open", ""));
      tip.hidden = true;
    }
  } catch {
    again = false;
  } finally {
    refreshing = false;
    if (again) {
      again = false;
      refresh();
    }
  }
}

if (document.body.dataset.live) {
  const source = new EventSource("/live");
  source.addEventListener("changed", refresh);
  setInterval(() => {
    if (source.readyState !== EventSource.OPEN) refresh();
  }, 10000);
}
