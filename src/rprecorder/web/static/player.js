// The player: the audio stream of a channel and what is known about the current song.
// It sits outside of #main and therefore survives walking from page to page.
(() => {
  // Seconds between requests. The server knows the exact end 10 s before it is heard.
  const POLL = 8;
  const RETRIES = 5;
  const $ = (id) => document.getElementById(id);
  const audio = new Audio();
  let channel = null; // {id, stream, name}
  let wanted = false; // the listener wants to hear something
  let retries = 0;
  let current = ""; // artist and title on display
  let shown = ""; // the HTML on display, without the remaining time
  let ends = null; // when the current song is over, in ms
  let refresh, reconnect;

  function buttons() {
    for (const button of document.querySelectorAll("[data-listen]")) {
      button.setAttribute("aria-pressed", wanted && button.dataset.listen === channel?.id);
    }
    $("toggle").setAttribute("aria-pressed", wanted);
  }

  function connect() {
    clearTimeout(reconnect);
    $("status").textContent = "Connecting…";
    audio.src = channel.stream;
    audio.play().catch((error) => {
      // A failed stream also fires the error event; AbortError means it was stopped
      if (error.name === "NotAllowedError") stop("The browser blocked the sound. Press play.");
    });
  }

  function start() {
    wanted = true;
    retries = 0;
    connect();
    update();
    buttons();
  }

  // A live stream cannot be paused: stopping closes the connection
  function stop(message = "") {
    wanted = false;
    clearTimeout(reconnect);
    clearTimeout(refresh);
    audio.removeAttribute("src");
    audio.load();
    ends = null;
    $("status").textContent = message;
    buttons();
  }

  function lost() {
    if (!wanted) return;
    if (++retries > RETRIES) return stop("No connection to the stream. Press play to try again.");
    $("status").textContent = "Connection lost, trying again…";
    clearTimeout(reconnect);
    reconnect = setTimeout(connect, 2000 * retries);
  }

  async function update() {
    clearTimeout(refresh);
    const asked = channel;
    let wait = POLL;
    try {
      const response = await fetch(`/player/${asked.id}`);
      if (!response.ok) throw new Error(response.status);
      const html = await response.text();
      if (asked !== channel || !wanted) return;
      wait = show(html) ?? POLL;
    } catch {
      if (asked !== channel || !wanted) return;
      ends = null;
      if (!current) {
        $("now").textContent = `${asked.name}: the current song is not known.`;
        shown = "";
      }
    }
    clearTimeout(refresh);
    refresh = setTimeout(update, (Math.min(wait, POLL) + 0.5) * 1000);
  }

  // Returns the seconds until the song ends, if known
  function show(html) {
    const content = html.replace(/ data-remaining="\d*"/, "");
    if (content !== shown) {
      $("now").innerHTML = html;
      htmx.process($("now"));
      shown = content;
    }
    const remaining = html.match(/ data-remaining="(\d*)"/)[1];
    const { song, title, artist, album, cover } = $("now").firstElementChild.dataset;
    ends = remaining === "" ? null : Date.now() + remaining * 1000;
    countdown();
    const name = `${channel.id} ${artist} - ${title}`;
    if (name !== current) {
      current = name;
      if ("mediaSession" in navigator) {
        const artwork = cover ? [{ src: cover }] : [];
        navigator.mediaSession.metadata = new MediaMetadata({ title, artist, album, artwork });
      }
      if ($("follow").checked && song) go(`/song/${song}`);
    }
    return remaining === "" ? null : Number(remaining);
  }

  function countdown() {
    const left = $("left");
    if (!left) return;
    const seconds = ends === null ? 0 : Math.max(0, Math.round((ends - Date.now()) / 1000));
    const text = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    left.textContent = seconds ? `· ${text} left` : "";
  }

  function close() {
    stop();
    channel = null;
    current = "";
    $("follow").checked = false;
    $("now").replaceChildren();
    shown = "";
    $("player").hidden = true;
    if ("mediaSession" in navigator) navigator.mediaSession.metadata = null;
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-listen]");
    if (button) {
      const { listen: id, stream, name } = button.dataset;
      if (wanted && channel.id === id) return stop();
      if (channel?.id !== id) {
        channel = { id, stream, name };
        current = "";
        $("now").textContent = name;
        shown = "";
      }
      $("player").hidden = false;
      start();
    } else if (event.isTrusted && event.target.closest("a")) {
      // Whoever takes a path of their own does not want to be pulled away from it
      $("follow").checked = false;
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key.startsWith("Arrow") && !event.target.matches("input")) {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") $("follow").checked = false;
    }
  });
  addEventListener("popstate", () => ($("follow").checked = false));

  $("toggle").addEventListener("click", () => (wanted ? stop() : start()));
  $("close").addEventListener("click", close);
  $("follow").addEventListener("change", (event) => {
    const song = $("now").querySelector(".playing")?.dataset.song;
    if (event.target.checked && song) go(`/song/${song}`);
  });
  $("volume").addEventListener("input", (event) => {
    audio.volume = event.target.value;
    localStorage.setItem("volume", event.target.value);
  });
  $("volume").value = audio.volume = localStorage.getItem("volume") ?? 0.8;

  audio.addEventListener("playing", () => {
    retries = 0;
    $("status").textContent = "";
  });
  audio.addEventListener("waiting", () => wanted && ($("status").textContent = "Buffering…"));
  audio.addEventListener("error", lost);
  audio.addEventListener("ended", lost);
  if ("mediaSession" in navigator) {
    navigator.mediaSession.setActionHandler("play", () => channel && start());
    navigator.mediaSession.setActionHandler("pause", () => stop());
    navigator.mediaSession.setActionHandler("stop", () => stop());
  }
  setInterval(countdown, 1000);
  // Pages bring their own buttons
  document.addEventListener("htmx:afterSettle", buttons);
  document.addEventListener("htmx:historyRestore", buttons);
})();
