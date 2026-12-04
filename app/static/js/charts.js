window.virgilCharts = [];

// Why: one typographic voice for every chart: the app's face, nothing below 12px, labels that skip rather than tilt.
if (typeof Chart !== 'undefined') {
    Chart.defaults.font.family = "'DM Sans', system-ui, -apple-system, sans-serif";
    Chart.defaults.font.size = 12;
    Chart.defaults.scale.ticks.maxRotation = 0;
    Chart.defaults.scale.ticks.autoSkipPadding = 16;
    Chart.defaults.plugins.legend.labels.usePointStyle = true;
    Chart.defaults.plugins.legend.labels.boxWidth = 8;
    Chart.defaults.plugins.legend.labels.boxHeight = 8;
    Chart.defaults.plugins.legend.labels.padding = 16;
    // Why: a plain smoothed line overshot its points and ran flat along the chart edge where it was clipped.
    Chart.defaults.elements.line.cubicInterpolationMode = 'monotone';
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        Chart.defaults.animation = false;
    }
}

function getChartColors() {
    var style = getComputedStyle(document.documentElement);
    return {
        grid: style.getPropertyValue('--chart-grid').trim() || 'rgba(255,255,255,0.06)',
        text: style.getPropertyValue('--chart-text').trim() || '#8b8b9e',
    };
}

function registerChart(chart) {
    if (chart) window.virgilCharts.push(chart);
    return chart;
}

window.rebuildAllCharts = function() {
    window.virgilCharts.forEach(function(chart) {
        if (chart && chart.canvas) {
            var colors = getChartColors();
            Object.keys(chart.options.scales || {}).forEach(function(key) {
                var scale = chart.options.scales[key];
                if (scale.grid) scale.grid.color = colors.grid;
                if (scale.ticks) scale.ticks.color = colors.text;
                if (scale.angleLines) scale.angleLines.color = colors.grid;
                if (scale.pointLabels) scale.pointLabels.color = colors.text;
                if (scale.title && scale.title.display) scale.title.color = colors.text;
            });
            if (chart.options.plugins && chart.options.plugins.legend && chart.options.plugins.legend.labels) {
                chart.options.plugins.legend.labels.color = colors.text;
            }
            chart.update();
        }
    });
};

function createLineChart(canvasId, labels, datasets, options) {
    options = options || {};
    var ctx = document.getElementById(canvasId);
    if (!ctx) return null;
    var colors = getChartColors();
    var yScale = Object.assign({
        grid: { color: colors.grid },
        ticks: { color: colors.text, font: { size: 12 } }
    }, options.yScale || {});
    if (yScale.title) yScale.title = Object.assign({ color: colors.text, font: { size: 12 } }, yScale.title);
    var chart = new Chart(ctx, {
        type: 'line',
        data: { labels: labels, datasets: datasets },
        options: {
            responsive: true,
            interaction: { intersect: false, mode: 'index' },
            scales: {
                x: {
                    grid: { color: colors.grid },
                    ticks: { color: colors.text, font: { size: 12 } }
                },
                y: yScale
            },
            plugins: Object.assign({
                legend: {
                    display: datasets.length > 1,
                    labels: { color: colors.text }
                }
            }, options.plugins || {}),
            ...(options.chartOptions || {})
        }
    });
    return registerChart(chart);
}

function createRadarChart(canvasId, labels, datasets) {
    var ctx = document.getElementById(canvasId);
    if (!ctx) return null;
    var colors = getChartColors();
    var chart = new Chart(ctx, {
        type: 'radar',
        // Why: on one line the area labels took the plot's space at phone width (Chart.js reads an array as lines).
        data: {
            labels: labels.map(function(label) { return label.indexOf(' ') > 0 ? label.split(' ') : label; }),
            datasets: datasets
        },
        options: {
            responsive: true,
            // Why: monotone curves need x to rise along the line, and a radar's closed loop would get no path at all.
            elements: { line: { cubicInterpolationMode: 'default', tension: 0 } },
            // Why: a missing area is a gap the outline crosses, not a dip to zero.
            spanGaps: true,
            layout: { padding: { left: 12, right: 12 } },
            scales: {
                r: {
                    beginAtZero: true,
                    max: 10,
                    // Why: the scale's numbers collide with the points on a phone; the list beside the radar gives the exact values.
                    ticks: {
                        stepSize: 2,
                        display: false
                    },
                    grid: { color: colors.grid },
                    angleLines: { color: colors.grid },
                    pointLabels: {
                        font: { size: 12 },
                        color: colors.text
                    }
                }
            },
            plugins: {
                legend: {
                    labels: { color: colors.text }
                }
            }
        }
    });
    return registerChart(chart);
}

const refRangePlugin = {
    id: 'refRange',
    beforeDraw(chart) {
        const meta = chart.options.plugins.refRange;
        if (!meta || meta.low == null || meta.high == null) return;
        const { ctx, chartArea: { left, right }, scales: { y } } = chart;
        const yLow = y.getPixelForValue(meta.low);
        const yHigh = y.getPixelForValue(meta.high);
        ctx.save();
        ctx.fillStyle = 'rgba(34, 197, 94, 0.08)';
        ctx.fillRect(left, yHigh, right - left, yLow - yHigh);
        ctx.restore();
    }
};
Chart.register(refRangePlugin);
