/* Static-site adapter.
 * Inside Claude, Tape reads live data through connectors (window.claude.use("mcp")).
 * On GitHub Pages there are no connectors, so this file answers the same calls from the
 * JSON/CSV files that the GitHub Actions pipeline writes once each weekday.
 * It is only loaded by the static build (tools/build_site.py); the Claude artifact never loads it.
 */
(function () {
  "use strict";
  var files = {};
  function get(path, asText) {
    if (!files[path]) {
      files[path] = fetch(path, { cache: "no-store" }).then(function (r) {
        if (!r.ok) throw { code: "av", message: "This site has no daily file for that yet." };
        return asText ? r.text() : r.json();
      });
      files[path].catch(function () { delete files[path]; });
    }
    return files[path];
  }
  var S = (window.__tapeStatic = { asof: "" });
  var metaP = get("meta.json").then(function (m) {
    S.asof = (m && m.updated || "").slice(0, 10);
    return m;
  }).catch(function () { return null; });
  function storedAt() {
    return metaP.then(function (m) {
      var t = m && Date.parse(m.updated);
      return isFinite(t) ? t : Date.now();
    });
  }
  function wrap(payload) {
    return storedAt().then(function (at) { return { payload: payload, cache: { storedAt: at } }; });
  }
  var notHere = function (what) {
    return Promise.reject({ code: "av", message: what + " needs the Claude version of Tape; this public site updates once a day." });
  };

  S.listTools = function () {
    return metaP.then(function () {
      return { servers: [{ server: "Alpha Vantage MCP Server", authStatus: "ok", tools: [{ name: "static" }] }] };
    });
  };

  S.callTool = function (server, tool, input) {
    input = input || {};
    if (server === "Google Drive") return get("quotes.csv", true).then(wrap);
    switch (tool) {
      case "TIME_SERIES_DAILY":
        return get("history.json").then(function (h) {
          var s = h && h.series && h.series[input.symbol];
          if (!s || s.length < 2) throw { code: "av", message: "No saved price history for " + input.symbol + " on this site yet." };
          var ts = {};
          s.forEach(function (p) { ts[p[0]] = { "4. close": String(p[1]), "2. high": String(p[1]), "3. low": String(p[1]) }; });
          return wrap({ "Time Series (Daily)": ts });
        });
      case "TREASURY_YIELD":
        return get("av/yield_" + input.maturity + ".json").then(wrap);
      case "TOP_GAINERS_LOSERS":
        return get("av/movers.json").then(wrap);
      case "GLOBAL_QUOTE":
        return notHere("A quote for a ticker outside the site's list");
      case "NEWS_SENTIMENT":
        return notHere("Live headlines");
      default:
        return notHere(tool);
    }
  };
})();
