/* PocketPanel 2.0 frontend — no frameworks, no build step. */
(function () {
  "use strict";

  var STATS_INTERVAL = 10000;
  var IMMICH_INTERVAL = 15000;
  var statsTimer = null;
  var immichTimer = null;

  function $(id) {
    return document.getElementById(id);
  }

  function setText(id, value) {
    var node = $(id);
    if (node) node.textContent = value;
  }

  function setWidth(id, percent) {
    var node = $(id);
    if (node) node.style.width = Math.max(0, Math.min(100, percent)) + "%";
  }

  function setBadge(id, label, tone) {
    var node = $(id);
    if (!node) return;
    node.textContent = label;
    node.className = "badge" + (tone ? " badge-" + tone : "");
  }

  function setDot(id, tone) {
    var node = $(id);
    if (!node) return;
    node.className = "dot" + (tone ? " dot-" + tone : "");
  }

  function bytes(value) {
    if (!value || value <= 0) return "0 B";
    var units = ["B", "KB", "MB", "GB", "TB"];
    var index = Math.floor(Math.log(value) / Math.log(1024));
    index = Math.min(index, units.length - 1);
    var amount = value / Math.pow(1024, index);
    var digits = amount >= 100 ? 0 : amount >= 10 ? 1 : 2;
    return amount.toFixed(digits) + " " + units[index];
  }

  function uptime(seconds) {
    if (!seconds || seconds < 0) return "—";
    var days = Math.floor(seconds / 86400);
    var hours = Math.floor((seconds % 86400) / 3600);
    var minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0) return days + "d " + hours + "h";
    if (hours > 0) return hours + "h " + minutes + "m";
    return minutes + "m";
  }

  function percent(value) {
    return (Math.round(value * 10) / 10).toFixed(1) + "%";
  }

  function showLink(anchor, url) {
    if (!anchor) return;
    if (url) {
      anchor.href = url;
      anchor.hidden = false;
    } else {
      anchor.hidden = true;
      anchor.removeAttribute("href");
    }
  }

  function refreshStats() {
    return fetch("/api/stats", { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (stats) {
        var loadPercent = stats.cpu_cores ? (stats.load1 / stats.cpu_cores) * 100 : 0;
        setText("statLoad", stats.load1.toFixed(2));
        setWidth("barLoad", loadPercent);
        var parts = [stats.cpu_cores + " cores"];
        if (stats.cpu_freq_mhz) parts.push(stats.cpu_freq_mhz + " MHz");
        if (stats.cpu_percent !== null) parts.push("CPU " + percent(stats.cpu_percent));
        setText("subLoad", parts.join(" · "));

        setText("statMem", percent(stats.mem_percent));
        setWidth("barMem", stats.mem_percent);
        setText("subMem", bytes(stats.mem_used) + " of " + bytes(stats.mem_total));

        setText("statDisk", percent(stats.disk_percent));
        setWidth("barDisk", stats.disk_percent);
        setText("subDisk", bytes(stats.disk_used) + " of " + bytes(stats.disk_total));

        setText("statUptime", uptime(stats.uptime_secs));
        setText("subUptime", stats.device + " · " + stats.android);

        setText("devModel", stats.device);
        setText("devAndroid", stats.android);
        setText("devHost", stats.hostname);
        setText("devIp", stats.ip);
        setText("devLoad", stats.load1.toFixed(2) + " / " + stats.load5.toFixed(2) + " / " + stats.load15.toFixed(2));
        setText("devTemp", stats.temperature_c === null ? "n/a" : stats.temperature_c.toFixed(1) + " °C");

        setText("heroHost", stats.hostname);
        setText("heroStatus", "ONLINE");
        setText("footerStatus", "ONLINE // refreshed " + new Date().toLocaleTimeString());
        setText("lastUpdate", new Date().toLocaleTimeString());
      })
      .catch(function () {
        setText("heroStatus", "DEGRADED");
        setText("footerStatus", "DEGRADED // stats unavailable");
      });
  }

  function refreshImmich() {
    return fetch("/api/immich/status", { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (info) {
        var hint = $("immichHint");
        var text = $("immichText");

        if (!info.configured) {
          setBadge("badgeImmich", "NOT SET", "warn");
          setBadge("immichBadge", "NOT SET", "warn");
          setDot("dotImmich", "warn");
          if (hint) hint.textContent = "Immich is not configured. Set IMMICH_URL on the server and restart PocketPanel.";
          if (text) text.textContent = "Photo and video backup. Not configured yet — set IMMICH_URL to your Immich host.";
          showLink($("navImmich"), null);
          showLink($("heroImmich"), null);
          showLink($("immichLink"), null);
          showLink($("quickImmich"), null);
          return;
        }

        if (info.online) {
          setBadge("badgeImmich", "ONLINE", "on");
          setBadge("immichBadge", "ONLINE", "on");
          setDot("dotImmich", "on");
          if (hint) hint.textContent = "Immich responded in " + info.latency_ms + " ms.";
          if (text) text.textContent = "Photo and video backup, running at " + info.url + ".";
          showLink($("navImmich"), info.url);
          showLink($("heroImmich"), info.url);
          showLink($("immichLink"), info.url);
          showLink($("quickImmich"), info.url);
          return;
        }

        setBadge("badgeImmich", "OFFLINE", "off");
        setBadge("immichBadge", "OFFLINE", "off");
        setDot("dotImmich", "off");
        if (hint) {
          hint.textContent = info.status === "https-unsupported"
            ? "Immich URL uses HTTPS, which this probe does not support. Use plain HTTP over Tailscale."
            : "No response from " + info.url + " (" + info.status + ").";
        }
        if (text) text.textContent = "Configured at " + info.url + " but not responding right now.";
        // Keep the link visible: the service may be starting.
        showLink($("navImmich"), info.url);
        showLink($("heroImmich"), info.url);
        showLink($("immichLink"), info.url);
        showLink($("quickImmich"), info.url);
      })
      .catch(function () {
        setBadge("immichBadge", "UNKNOWN", "");
        setDot("dotImmich", "warn");
      });
  }

  function startTimers() {
    stopTimers();
    refreshStats();
    refreshImmich();
    statsTimer = window.setInterval(refreshStats, STATS_INTERVAL);
    immichTimer = window.setInterval(refreshImmich, IMMICH_INTERVAL);
  }

  function stopTimers() {
    if (statsTimer) window.clearInterval(statsTimer);
    if (immichTimer) window.clearInterval(immichTimer);
    statsTimer = null;
    immichTimer = null;
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      stopTimers();
    } else {
      startTimers();
    }
  });

  document.addEventListener("DOMContentLoaded", startTimers);
})();
