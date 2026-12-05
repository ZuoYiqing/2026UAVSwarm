if (new URLSearchParams(location.search).get("mode") === "lightweight") {
  document.querySelector(".simulation-shell").replaceWith(
    document.querySelector("#lightweight-template").content.cloneNode(true),
  );
  await import("./lightweight-view.js");
} else {
  await import("./main.js");
}
