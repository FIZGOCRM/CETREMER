(() => {
  const dialog = document.getElementById("course-welcome");
  if (!dialog) return;
  const url = new URL(window.location.href);
  if (url.searchParams.has("boas-vindas")) {
    url.searchParams.delete("boas-vindas");
    history.replaceState(history.state, "", url);
  }
  dialog.showModal();
  dialog.addEventListener("close", () => document.getElementById("view").focus());
  window.addEventListener("pagehide", () => dialog.close(), { once: true });
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const colors = ["#78e3a9", "#ffc66b", "#fb7682"];
  for (let index = 0; index < 21; index++) {
    const piece = document.createElement("i");
    piece.className = "welcome__confetti";
    piece.setAttribute("aria-hidden", "true");
    piece.style.left = (3 + Math.random() * 94) + "%";
    piece.style.backgroundColor = colors[index % colors.length];
    piece.style.animationDelay = Math.random() * 0.3 + "s";
    piece.addEventListener("animationend", () => piece.remove(), { once: true });
    dialog.append(piece);
  }
})();
