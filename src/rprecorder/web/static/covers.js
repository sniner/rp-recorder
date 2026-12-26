// Radio Paradise lacks some covers in the medium size and has deleted others.
// Loaded before the page, because images can fail while it is still being read.
function coverMissing(img) {
  if (img.src.includes("/covers/m/")) {
    img.src = img.src.replace("/covers/m/", "/covers/l/");
  } else {
    img.onerror = null;
    img.src = "/static/record.svg";
  }
}
