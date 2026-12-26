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
