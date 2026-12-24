(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var COLORS = ["#16794b", "#d18a1f"];

  function svgElement(name, attributes, text) {
    var node = document.createElementNS(SVG_NS, name);
    Object.keys(attributes || {}).forEach(function (key) {
      node.setAttribute(key, attributes[key]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function addText(svg, x, y, value, anchor) {
    svg.appendChild(svgElement("text", {
      x: x,
      y: y,
      "text-anchor": anchor || "middle",
      class: "profile-chart-label"
    }, value));
  }

  function paintChart(mount) {
    var root = mount.closest("[data-profile-analytics]");
    var script = root && root.querySelector("#author-analytics-trend");
    if (!script) return;

    var data;
    try {
      data = JSON.parse(script.textContent);
    } catch (error) {
      mount.textContent = "Chart unavailable. Use the data table below.";
      return;
    }

    var labels = Array.isArray(data.labels) ? data.labels : [];
    var series = Array.isArray(data.series) ? data.series : [];
    if (!labels.length || !series.length) {
      mount.textContent = "No activity recorded in this period.";
      return;
    }

    var width = 760;
    var height = 280;
    var left = 42;
    var right = 14;
    var top = 16;
    var bottom = 40;
    var chartWidth = width - left - right;
    var chartHeight = height - top - bottom;
    var maxValue = 1;
    series.forEach(function (item) {
      (item.values || []).forEach(function (value) {
        maxValue = Math.max(maxValue, Number(value) || 0);
      });
    });
    var axisMax = Math.max(1, Math.ceil(maxValue / 4) * 4);
    var svg = svgElement("svg", {
      viewBox: "0 0 " + width + " " + height,
      role: "img",
      "aria-label": "Daily or weekly story publishing and view totals"
    });

    for (var tick = 0; tick <= 4; tick += 1) {
      var y = top + chartHeight * tick / 4;
      var value = Math.round(axisMax * (4 - tick) / 4);
      svg.appendChild(svgElement("line", {
        x1: left,
        y1: y,
        x2: width - right,
        y2: y,
        class: "profile-chart-gridline"
      }));
      addText(svg, left - 8, y + 4, String(value), "end");
    }

    var xFor = function (index) {
      return labels.length === 1
        ? left + chartWidth / 2
        : left + chartWidth * index / (labels.length - 1);
    };
    var yFor = function (value) {
      return top + chartHeight - chartHeight * (Number(value) || 0) / axisMax;
    };

    series.forEach(function (item, seriesIndex) {
      var values = Array.isArray(item.values) ? item.values : [];
      var points = values.map(function (value, index) {
        return xFor(index) + "," + yFor(value);
      }).join(" ");
      svg.appendChild(svgElement("polyline", {
        points: points,
        fill: "none",
        stroke: COLORS[seriesIndex % COLORS.length],
        "stroke-width": "2.5",
        "stroke-linejoin": "round",
        "stroke-linecap": "round"
      }));

      values.forEach(function (value, index) {
        var step = labels.length > 24 ? Math.ceil(labels.length / 12) : 1;
        if (index % step !== 0 && index !== labels.length - 1) return;
        var point = svgElement("circle", {
          cx: xFor(index),
          cy: yFor(value),
          r: "3.5",
          fill: COLORS[seriesIndex % COLORS.length]
        });
        point.appendChild(svgElement(
          "title",
          {},
          labels[index] + " · " + item.label + ": " + (Number(value) || 0)
        ));
        svg.appendChild(point);
      });
    });

    var labelStep = Math.max(1, Math.ceil(labels.length / 7));
    labels.forEach(function (label, index) {
      if (index % labelStep !== 0 && index !== labels.length - 1) return;
      addText(svg, xFor(index), height - 12, label, "middle");
    });

    var legend = document.createElement("div");
    legend.className = "profile-analytics-chart-legend";
    series.forEach(function (item, index) {
      var entry = document.createElement("span");
      var swatch = document.createElement("i");
      swatch.style.backgroundColor = COLORS[index % COLORS.length];
      entry.appendChild(swatch);
      entry.appendChild(document.createTextNode(item.label || item.key));
      legend.appendChild(entry);
    });

    mount.textContent = "";
    mount.appendChild(svg);
    mount.appendChild(legend);
  }

  function paintAll(root) {
    (root || document).querySelectorAll("[data-author-trend-chart]").forEach(paintChart);
  }

  document.addEventListener("DOMContentLoaded", function () { paintAll(); });
  document.addEventListener("htmx:afterSwap", function (event) {
    paintAll(event.detail && event.detail.target);
  });
})();
