// The page has no inline script, because the Content-Security-Policy blocks it.
window.addEventListener("load", () => {
  window.SwaggerUIBundle({
    url: "./openapi.json",
    dom_id: "#swagger-ui",
    presets: [window.SwaggerUIBundle.presets.apis],
    validatorUrl: null,
  });
});
