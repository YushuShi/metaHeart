(() => {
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
        button.querySelector('span').textContent = include ? 'Yes' : 'No';
        document.cookie = `include_subexposures=${include ? 'yes' : 'no'}; Path=/; SameSite=Lax`;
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
