// Why: public pages only (#179), and a page view carries no query string, fragment or referrer.
window.plausible = window.plausible || function () {
    (window.plausible.q = window.plausible.q || []).push(arguments);
};
window.plausible.init = window.plausible.init || function (options) {
    window.plausible.o = options || {};
};

var plausiblePagePaths = ["/", "/welcome", "/privacy", "/terms"];

window.plausible.init({
    autoCapturePageviews: true,
    captureOnLocalhost: false,
    fileDownloads: false,
    formSubmissions: false,
    hashBasedRouting: false,
    logging: false,
    outboundLinks: false,
    transformRequest: function (payload) {
        if (payload.n !== "pageview" || plausiblePagePaths.indexOf(window.location.pathname) === -1) {
            return null;
        }
        payload.u = window.location.origin + window.location.pathname;
        payload.r = null;
        delete payload.p;
        delete payload.$;
        return payload;
    },
});
