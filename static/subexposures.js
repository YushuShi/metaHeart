(() => {
    const dialog = document.getElementById('analysis-settings-dialog');
    document.getElementById('open-analysis-settings')?.addEventListener('click', () => dialog.show());
    document.getElementById('close-analysis-settings')?.addEventListener('click', () => dialog.close());
    document.addEventListener('keydown', event => { if (event.key === 'Escape' && dialog?.open) dialog.close(); });
    document.addEventListener('click', event => {
        if (dialog?.open && !dialog.contains(event.target) && !event.target.closest('#open-analysis-settings')) dialog.close();
    });
    const button = document.getElementById('include-subexposures-toggle');
    if (!button) return;
    let include = button.getAttribute('aria-pressed') !== 'false';
    window.metaIncludeSubexposures = () => include;
    function syncLinks() {
        document.querySelectorAll('a[href]').forEach(link => {
            const url = new URL(link.href, location.href);
            if (url.origin === location.origin && (url.pathname === '/' || url.pathname === '/about' || url.pathname.startsWith('/summary'))) {
                url.searchParams.set('include_subexposures', include ? 'yes' : 'no');
                link.href = url.href;
            }
        });
    }
    syncLinks();
    button.addEventListener('click', () => {
        include = !include;
        button.setAttribute('aria-pressed', String(include));
        const label = include ? 'Yes' : 'No';
        button.querySelector('span').textContent = window.MetaHeartI18n?.t ? window.MetaHeartI18n.t(label) : label;
        document.cookie = `include_subexposures=${include ? 'yes' : 'no'}; Path=/; Max-Age=31536000; SameSite=Lax`;
        const url = new URL(location.href);
        url.searchParams.set('include_subexposures', include ? 'yes' : 'no');
        if (location.pathname.startsWith('/summary')) {
            location.assign(url.href);
            return;
        }
        history.replaceState(null, '', url.href);
        syncLinks();
        document.dispatchEvent(new CustomEvent('subexposureschange', {detail: {include}}));
    });
})();
