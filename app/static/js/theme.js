// Why: loaded in <head> before the stylesheets, so a light-theme reader never sees a dark flash.
(function () {
    var theme = 'dark';
    try { theme = localStorage.getItem('virgil-theme') || 'dark'; } catch (e) {}
    document.documentElement.setAttribute('data-theme', theme);
    // Why: the status bar matches the page header in each theme, not one fixed colour.
    window.applyThemeColor = function (name) {
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.content = name === 'light' ? '#ffffff' : '#06080d';
    };
    document.addEventListener('DOMContentLoaded', function () { window.applyThemeColor(theme); });
})();
