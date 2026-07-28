(function (window) {
  "use strict";

  async function request(input, init) {
    return window.fetch(input, init);
  }

  async function getJson(input, init) {
    const response = await request(input, init);
    return response.json();
  }

  async function postJson(input, payload, init) {
    const headers = Object.assign(
      { "Content-Type": "application/json" },
      (init && init.headers) || {}
    );
    return request(input, Object.assign({}, init, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    }));
  }

  window.AppApi = Object.freeze({
    getJson,
    postJson,
    request,
  });
})(window);
