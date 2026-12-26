// Go to a page as if a link to it had been clicked
function go(url) {
  document.getElementById("go")?.remove();
  const link = Object.assign(document.createElement("a"), { id: "go", href: url, hidden: true });
  document.body.append(link);
  htmx.process(link);
  link.click();
}

// A play in the list of a day: scroll there and mark it
function showAnchor() {
  document.querySelector(".log .marked")?.classList.remove("marked");
  const entry = location.hash && document.getElementById(location.hash.slice(1));
  if (!entry) return;
  entry.classList.add("marked");
  entry.scrollIntoView();
}
document.addEventListener("DOMContentLoaded", showAnchor);
// htmx scrolls to the top after this event
document.addEventListener("htmx:afterSettle", (event) => {
  if (event.target.id === "main") setTimeout(showAnchor);
});

// Arrow keys: on a song to what was most often played before or after it, elsewhere to
// the previous or next page
document.addEventListener("keydown", (event) => {
  if (event.target.matches("input") || event.altKey || event.ctrlKey || event.metaKey) return;
  const target = {
    ArrowLeft: ".before a, a[rel=prev]",
    ArrowRight: ".after a, a[rel=next]",
  }[event.key];
  if (target) document.querySelector(target)?.click();
});
